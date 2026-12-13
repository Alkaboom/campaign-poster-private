"""YouTube, Instagram, Facebook Page and TikTok official-API adapters against a fake network."""

import json

import pytest

from campaign_poster import api_auth, netio
from campaign_poster.platforms import api_tiktok, api_youtube
from campaign_poster.platforms.api_facebook import FacebookPageApiAdapter
from campaign_poster.platforms.api_instagram import InstagramApiAdapter
from campaign_poster.platforms.base import UploadJob
from tests.fakenet import FakeNet, resp

NOW = 1_000_000.0


@pytest.fixture
def net(kit, monkeypatch):
    n = FakeNet()
    monkeypatch.setattr(netio, "request", n)
    cfg = kit / "config" / "api_credentials.json"
    cfg.parent.mkdir(exist_ok=True)
    cfg.write_text(json.dumps({
        "youtube": {"client_id": "cid", "client_secret": "yt-client-secret"},
        "meta": {"app_id": "111", "app_secret": "meta-app-secret", "graph_version": "v23.0"},
        "r2": {"account_id": "acct", "access_key_id": "AK", "secret_access_key": "r2-secret-key", "bucket": "tmp"},
        "tiktok": {"client_key": "ck", "client_secret": "tt-client-secret"},
    }))
    return n


def job(tmp_path, platform, size=2500, visibility="public"):
    v = tmp_path / "clip.mp4"
    v.write_bytes(bytes(range(256)) * (size // 256) + b"z" * (size % 256))
    return UploadJob(platform=platform, profile="p1", video=v, title="My title", body="Hello world",
                     hashtags=["one", "two"], full_caption="Hello world\n\n#one #two", visibility=visibility)


# ---------------- YouTube ----------------
def yt_token(expires_at=NOW + 3600):
    api_auth.save_token("youtube", "p1", {"access_token": "at-old-123", "refresh_token": "rt-123456", "expires_at": expires_at})


def yt_upload_routes(net, final=None):
    net.on("POST", "upload/youtube/v3/videos", resp(200, {}, {"Location": "https://upload.example/session-1"}))
    state = {"have": -1}

    def put(call):
        rng = call.headers["Content-Range"]
        if rng.startswith("bytes */"):
            return resp(308, b"", {"Range": f"bytes=0-{state['have']}"} if state["have"] >= 0 else {})
        start, rest = rng[len("bytes "):].split("-")
        end, total = rest.split("/")
        assert int(start) == state["have"] + 1 and len(call.data) == int(end) - int(start) + 1
        state["have"] = int(end)
        if int(end) == int(total) - 1:
            return final or resp(200, {"id": "vid42", "status": {"privacyStatus": "public"}})
        return resp(308, b"", {"Range": f"bytes=0-{end}"})
    net.on("PUT", "upload.example/session-1", put)
    return state


def test_youtube_resumable_upload_in_chunks(net, tmp_path, monkeypatch):
    monkeypatch.setattr(api_youtube, "CHUNK", 1024)
    yt_token()
    yt_upload_routes(net)
    res = api_youtube.YouTubeApiAdapter(clock=lambda: NOW).upload(job(tmp_path, "youtube"))
    assert res.status == "published" and res.url == "https://www.youtube.com/shorts/vid42"
    init = net.find("POST", "upload/youtube")[0]
    assert init.params == {"uploadType": "resumable", "part": "snippet,status"}
    assert init.headers["Authorization"] == "Bearer at-old-123" and init.headers["X-Upload-Content-Length"] == "2500"
    assert init.json["status"]["privacyStatus"] == "public" and init.json["snippet"]["tags"] == ["one", "two"]
    assert "#Shorts" in init.json["snippet"]["description"]
    assert [c.headers["Content-Range"] for c in net.find("PUT", "session-1")] == [
        "bytes 0-1023/2500", "bytes 1024-2047/2500", "bytes 2048-2499/2500"]


def test_youtube_refreshes_an_expired_token(net, tmp_path):
    yt_token(expires_at=NOW - 10)
    net.on("POST", "oauth2.googleapis.com/token", resp(200, {"access_token": "at-new-456", "expires_in": 3599}))
    yt_upload_routes(net)
    res = api_youtube.YouTubeApiAdapter(clock=lambda: NOW).upload(job(tmp_path, "youtube"))
    assert res.status == "published"
    refresh = net.find("POST", "oauth2")[0]
    assert refresh.form["grant_type"] == "refresh_token" and refresh.form["refresh_token"] == "rt-123456"
    assert net.find("POST", "upload/youtube")[0].headers["Authorization"] == "Bearer at-new-456"
    saved = api_auth.load_token("youtube", "p1")
    assert saved["access_token"] == "at-new-456" and saved["refresh_token"] == "rt-123456"


def test_youtube_needs_login_when_missing_or_revoked(net, tmp_path):
    a = api_youtube.YouTubeApiAdapter(clock=lambda: NOW)
    res = a.upload(job(tmp_path, "youtube"))
    assert res.status == "needs_login" and "--api" in res.detail and not net.calls
    yt_token(expires_at=NOW - 10)
    net.on("POST", "oauth2.googleapis.com/token", resp(400, {"error": "invalid_grant"}))
    assert a.upload(job(tmp_path, "youtube")).status == "needs_login"
    yt_token()
    net.on("POST", "upload/youtube/v3/videos", resp(401, {"error": {"message": "Invalid Credentials"}}))
    assert a.upload(job(tmp_path, "youtube")).status == "needs_login"


def test_youtube_errors_before_and_after_the_last_chunk(net, tmp_path, monkeypatch):
    monkeypatch.setattr(api_youtube, "CHUNK", 1024)
    yt_token()
    a = api_youtube.YouTubeApiAdapter(clock=lambda: NOW, sleep=lambda s: None)
    net.on("POST", "upload/youtube/v3/videos", resp(503, {"error": {"message": "backend", "errors": [{"reason": "backendError"}]}}))
    res = a.upload(job(tmp_path, "youtube"))
    assert res.status == "failed" and "backendError" in res.detail  # nothing started: safe to retry

    # small file = one (last) chunk; the connection drops and the status query can't reach YouTube either
    net.on("POST", "upload/youtube/v3/videos", resp(200, {}, {"Location": "https://upload.example/s2"}))
    net.on("PUT", "upload.example/s2", netio.NetError("ConnectionResetError"))
    res = a.upload(job(tmp_path, "youtube", size=500))
    assert res.status == "unknown" and "YouTube Studio" in res.detail  # may be live: never retried


def test_youtube_resumes_after_a_dropped_chunk(net, tmp_path, monkeypatch):
    monkeypatch.setattr(api_youtube, "CHUNK", 1024)
    yt_token()
    state = yt_upload_routes(net)
    real = net.routes[0][2]
    dropped = {"n": 0}

    def flaky(call):
        if call.headers["Content-Range"] == "bytes 1024-2047/2500" and not dropped["n"]:
            dropped["n"] = 1
            raise netio.NetError("TimeoutError")
        return real(call)
    net.on("PUT", "upload.example/session-1", flaky)
    res = api_youtube.YouTubeApiAdapter(clock=lambda: NOW, sleep=lambda s: None).upload(job(tmp_path, "youtube"))
    assert res.status == "published" and state["have"] == 2499
    assert any(c.headers["Content-Range"] == "bytes */2500" for c in net.find("PUT", "session-1"))


def test_youtube_flags_private_lock(net, tmp_path):
    yt_token()
    yt_upload_routes(net, final=resp(200, {"id": "v9", "status": {"privacyStatus": "private"}}))
    res = api_youtube.YouTubeApiAdapter(clock=lambda: NOW).upload(job(tmp_path, "youtube"))
    assert res.status == "submitted" and "private" in res.detail and res.url.endswith("/v9")


# ---------------- Meta: Instagram Reels ----------------
def r2_routes(net):
    net.on("PUT", "r2.cloudflarestorage.com", resp(200)).on("DELETE", "r2.cloudflarestorage.com", resp(204))


def ig_adapter():
    return InstagramApiAdapter(sleep=lambda s: None, poll_s=0, timeout_s=30)


def test_instagram_reel_full_flow_and_cleanup(net, tmp_path):
    api_auth.save_token("instagram", "p1", {"access_token": "page-token-abc", "ig_user_id": "1789"})
    r2_routes(net)
    net.on("POST", "/v23.0/1789/media", resp(200, {"id": "c1"}))
    net.on("POST", "/v23.0/1789/media_publish", resp(200, {"id": "m55"}))
    net.on("GET", "/v23.0/c1", [resp(200, {"status_code": "IN_PROGRESS"}), resp(200, {"status_code": "FINISHED"})])
    net.on("GET", "/v23.0/m55", resp(200, {"permalink": "https://www.instagram.com/reel/XYZ/"}))
    res = ig_adapter().upload(job(tmp_path, "instagram"))
    assert res.status == "published" and res.url == "https://www.instagram.com/reel/XYZ/"
    create = net.find("POST", "1789/media")[0]
    assert create.form["media_type"] == "REELS" and create.form["caption"] == "Hello world\n\n#one #two"
    assert create.form["video_url"].startswith("https://acct.r2.cloudflarestorage.com/tmp/")
    assert create.headers["Authorization"] == "Bearer page-token-abc" and "access_token" not in create.url
    order = [(c.method, c.url.split("?")[0].split("/")[-1]) for c in net.calls]
    assert order.index(("POST", "media_publish")) < [m for m, _ in order].index("DELETE")
    assert len(net.find("DELETE", "r2")) == 1 and len(net.find("GET", "/c1")) == 2


def test_instagram_processing_error_fails_and_cleans_up(net, tmp_path):
    api_auth.save_token("instagram", "p1", {"access_token": "page-token-abc", "ig_user_id": "1789"})
    r2_routes(net)
    net.on("POST", "/1789/media", resp(200, {"id": "c1"}))
    net.on("GET", "/c1", resp(200, {"status_code": "ERROR", "status": "Error: video too long"}))
    res = ig_adapter().upload(job(tmp_path, "instagram"))
    assert res.status == "failed" and "ERROR" in res.detail and not net.find("POST", "media_publish")
    assert len(net.find("DELETE", "r2")) == 1


def test_instagram_publish_with_no_answer_is_unknown(net, tmp_path):
    api_auth.save_token("instagram", "p1", {"access_token": "page-token-abc", "ig_user_id": "1789"})
    r2_routes(net)
    net.on("POST", "/1789/media", resp(200, {"id": "c1"}))
    net.on("POST", "/1789/media_publish", netio.NetError("TimeoutError"))
    net.on("GET", "/c1", resp(200, {"status_code": "FINISHED"}))
    res = ig_adapter().upload(job(tmp_path, "instagram"))
    assert res.status == "unknown" and len(net.find("DELETE", "r2")) == 1


def test_instagram_token_problems(net, tmp_path):
    assert ig_adapter().upload(job(tmp_path, "instagram")).status == "needs_login"
    api_auth.save_token("instagram", "p1", {"access_token": "page-token-abc", "ig_user_id": "1789"})
    r2_routes(net)
    net.on("POST", "/1789/media", resp(400, {"error": {"message": "Session has expired", "code": 190}}))
    res = ig_adapter().upload(job(tmp_path, "instagram"))
    assert res.status == "needs_login" and "page-token-abc" not in res.detail
    assert len(net.find("DELETE", "r2")) == 1


def test_instagram_without_r2_is_a_clear_failure(kit, tmp_path, monkeypatch):
    monkeypatch.setattr(netio, "request", FakeNet())
    api_auth.save_token("instagram", "p1", {"access_token": "page-token-abc", "ig_user_id": "1789"})
    res = ig_adapter().upload(job(tmp_path, "instagram"))
    assert res.status == "failed" and "r2" in res.detail


# ---------------- Meta: Facebook Page ----------------
def test_facebook_page_video_flow(net, tmp_path):
    api_auth.save_token("facebook_page", "p1", {"access_token": "fb-page-token", "page_id": "4242"})
    r2_routes(net)
    net.on("POST", "/v23.0/4242/videos", resp(200, {"id": "v77"}))
    net.on("GET", "/v23.0/v77", [resp(200, {"status": {"video_status": "processing", "uploading_phase": {"status": "in_progress"}}}),
                                 resp(200, {"status": {"video_status": "ready", "uploading_phase": {"status": "complete"}},
                                            "permalink_url": "/reel/777"})])
    res = FacebookPageApiAdapter(sleep=lambda s: None, poll_s=0, timeout_s=30).upload(job(tmp_path, "facebook_page"))
    assert res.status == "published" and res.url == "https://www.facebook.com/reel/777"
    post = net.find("POST", "4242/videos")[0]
    assert post.form["description"] == "Hello world\n\n#one #two" and post.form["file_url"].startswith("https://acct.r2")
    assert len(net.find("DELETE", "r2")) == 1


def test_facebook_page_error_after_post_is_never_retried(net, tmp_path):
    api_auth.save_token("facebook_page", "p1", {"access_token": "fb-page-token", "page_id": "4242"})
    r2_routes(net)
    net.on("POST", "/4242/videos", resp(500, {"error": {"message": "unknown error", "code": 1}}))
    res = FacebookPageApiAdapter(sleep=lambda s: None, poll_s=0).upload(job(tmp_path, "facebook_page"))
    assert res.status == "unknown" and len(net.find("DELETE", "r2")) == 1


def test_meta_login_with_pasted_token_saves_page_and_ig_ids(net, kit):
    from campaign_poster.platforms import api_meta
    net.on("GET", "oauth/access_token", resp(200, {"access_token": "long-lived-user-token"}))
    pages = [{"id": "1", "name": "Other Page", "access_token": "pt-1"},
             {"id": "2", "name": "Brand Page", "access_token": "pt-2",
              "instagram_business_account": {"id": "1789", "username": "brand"}}]
    net.on("GET", "me/accounts", resp(200, {"data": pages}))
    assert api_meta.meta_login("instagram", "p1", paste_token=True, input_fn=lambda _p: "short-token-xyz")
    tok = api_auth.load_token("instagram", "p1")
    assert tok["ig_user_id"] == "1789" and tok["access_token"] == "pt-2" and tok["page_id"] == "2"
    assert net.find("GET", "oauth/access_token")[0].params["fb_exchange_token"] == "short-token-xyz"
    # two Pages and no --page: refuse and list them instead of guessing
    assert not api_meta.meta_login("facebook_page", "p2", paste_token=True, input_fn=lambda _p: "short-token-xyz")
    assert api_meta.meta_login("facebook_page", "p2", page="brand page", paste_token=True, input_fn=lambda _p: "short-token-xyz")
    assert api_auth.load_token("facebook_page", "p2")["page_id"] == "2"


# ---------------- TikTok ----------------
def tt_token(expires_at=NOW + 3600):
    api_auth.save_token("tiktok", "p1", {"access_token": "act.tiktok-token", "refresh_token": "rft.tiktok-refresh",
                                         "expires_at": expires_at, "refresh_expires_at": NOW + 10**7})


def tt(mode="inbox"):
    return api_tiktok.TikTokApiAdapter(mode, clock=lambda: NOW, sleep=lambda s: None, poll_s=0, timeout_s=0.0)


def test_tiktok_chunk_plan_follows_the_rules():
    mb = 1024 * 1024
    assert api_tiktok.chunk_plan(3 * mb) == (3 * mb, 1)
    assert api_tiktok.chunk_plan(25 * mb) == (10 * mb, 2)
    assert api_tiktok.chunk_ranges(25 * mb) == [(0, 10 * mb - 1), (10 * mb, 25 * mb - 1)]
    assert api_tiktok.chunk_ranges(12 * mb) == [(0, 12 * mb - 1)]


def tt_put(call):
    span, total = call.headers["Content-Range"][len("bytes "):].split("/")
    return resp(201 if int(span.split("-")[1]) == int(total) - 1 else 206)


def tt_routes(net, statuses=("PROCESSING_UPLOAD", "SEND_TO_USER_INBOX")):
    ok = {"code": "ok", "message": ""}
    for path, pid in (("/v2/post/publish/inbox/video/init/", "pub1"), ("/v2/post/publish/video/init/", "pub2")):
        net.on("POST", path, resp(200, {"data": {"publish_id": pid, "upload_url": f"https://up.tiktok.example/{pid}"}, "error": ok}))
    net.on("PUT", "up.tiktok.example", tt_put)
    net.on("POST", "/v2/post/publish/status/fetch/", [resp(200, {"data": {"status": s}, "error": ok}) for s in statuses])


def test_tiktok_inbox_upload_chunked_straight_from_disk(net, tmp_path, monkeypatch):
    monkeypatch.setattr(api_tiktok, "MIN_CHUNK", 1000)
    monkeypatch.setattr(api_tiktok, "CHUNK", 1000)
    tt_token()
    tt_routes(net)
    a = api_tiktok.TikTokApiAdapter("inbox", clock=lambda: NOW, sleep=lambda s: None, poll_s=0, timeout_s=60)
    res = a.upload(job(tmp_path, "tiktok", size=2500))
    assert res.status == "submitted" and "TikTok app" in res.detail and res.extra["caption"].startswith("Hello world")
    init = net.find("POST", "inbox/video/init")[0]
    assert init.json == {"source_info": {"source": "FILE_UPLOAD", "video_size": 2500, "chunk_size": 1000, "total_chunk_count": 2}}
    assert init.headers["Authorization"] == "Bearer act.tiktok-token"
    puts = net.find("PUT", "up.tiktok.example")
    assert [p.headers["Content-Range"] for p in puts] == ["bytes 0-999/2500", "bytes 1000-2499/2500"]
    assert b"".join(p.data for p in puts) == (tmp_path / "clip.mp4").read_bytes()
    assert not net.find("PUT", "r2")  # no media bucket needed for TikTok
    assert net.find("POST", "status/fetch")[0].json == {"publish_id": "pub1"}


def test_tiktok_refreshes_token_and_handles_auth_errors(net, tmp_path):
    tt_token(expires_at=NOW - 5)
    net.on("POST", "/v2/oauth/token/", resp(200, {"access_token": "act.new", "refresh_token": "rft.new", "expires_in": 86400,
                                                  "refresh_expires_in": 31536000, "open_id": "o1"}))
    tt_routes(net)
    assert tt().upload(job(tmp_path, "tiktok", size=300)).ok
    assert net.find("POST", "oauth/token")[0].form["grant_type"] == "refresh_token"
    assert net.find("POST", "inbox/video/init")[0].headers["Authorization"] == "Bearer act.new"
    assert api_auth.load_token("tiktok", "p1")["refresh_token"] == "rft.new"

    net.on("POST", "/v2/post/publish/inbox/video/init/", resp(401, {"data": {}, "error": {"code": "access_token_invalid"}}))
    assert tt().upload(job(tmp_path, "tiktok", size=300)).status == "needs_login"
    api_auth.delete_token("tiktok", "p1")
    assert tt().upload(job(tmp_path, "tiktok", size=300)).status == "needs_login"


def test_tiktok_last_chunk_lost_is_unknown_and_failed_processing_is_failed(net, tmp_path):
    tt_token()
    tt_routes(net, statuses=("FAILED",))
    res = tt().upload(job(tmp_path, "tiktok", size=300))
    assert res.status == "failed"
    net.on("PUT", "up.tiktok.example", netio.NetError("ConnectionResetError"))
    assert tt().upload(job(tmp_path, "tiktok", size=300)).status == "unknown"


def test_tiktok_direct_mode_respects_privacy_options(net, tmp_path):
    tt_token()
    tt_routes(net, statuses=("PUBLISH_COMPLETE",))
    ok = {"code": "ok"}
    net.on("POST", "creator_info/query", resp(200, {"data": {"privacy_level_options": ["SELF_ONLY"]}, "error": ok}))
    res = tt("direct").upload(job(tmp_path, "tiktok", size=300))
    assert res.status == "failed" and "inbox" in res.detail and not net.find("POST", "/video/init")
    net.on("POST", "creator_info/query", resp(200, {"data": {"privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"]}, "error": ok}))
    res = tt("direct").upload(job(tmp_path, "tiktok", size=300))
    assert res.status == "published"
    init = net.find("POST", "publish/video/init")[0].json
    assert init["post_info"]["privacy_level"] == "PUBLIC_TO_EVERYONE" and init["post_info"]["title"].startswith("Hello world")
