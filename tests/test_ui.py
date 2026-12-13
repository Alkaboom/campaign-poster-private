import http.client
import json
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from campaign_poster import paths, runner
from campaign_poster.platforms.base import UploadResult
from campaign_poster.ui import server
from tests.conftest import make_campaign


@pytest.fixture
def ui(kit, monkeypatch):
    app = server.App(0)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(app))
    app.port = httpd.server_address[1]
    httpd.RequestHandlerClass = server.make_handler(app)  # rebuild with the real port
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    make_campaign(kit, "brand-a", delay_minutes=[0, 0])
    yield app, kit
    httpd.shutdown()


def call(app, method, path, body=None, token=True, host=None, raw=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", app.port, timeout=10)
    h = {"Host": host or f"127.0.0.1:{app.port}", **(headers or {})}
    if token:
        h["X-CP-Token"] = app.token
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    if data is not None and raw is None:
        h["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=h)
    r = conn.getresponse()
    txt = r.read()
    try:
        return r.status, json.loads(txt)
    except ValueError:
        return r.status, txt.decode()


def wait_job(app, timeout=10):
    t = time.time()
    while time.time() - t < timeout:
        if app.job and app.job["state"] != "running":
            return app.job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_page_and_ping_and_guards(ui):
    app, _ = ui
    s, html = call(app, "GET", "/", token=False)
    assert s == 200 and app.token in html and "Campaign Poster" in html
    assert call(app, "GET", "/api/ping", token=False)[1] == {"app": server.APP_ID}
    assert call(app, "GET", "/api/state", token=False)[0] == 403           # no token
    assert call(app, "GET", "/api/state", host="evil.example:80")[0] == 403  # DNS rebinding
    assert call(app, "GET", "/api/state", headers={"Origin": "http://evil.example"})[0] == 403
    assert call(app, "POST", "/api/watcher", {"action": "stop"}, token=False)[0] == 403


def test_state_lists_campaign_accounts(ui):
    app, _ = ui
    s, st = call(app, "GET", "/api/state")
    assert s == 200 and st["campaigns"][0]["folder"] == "brand-a"
    keys = [a["key"] for a in st["campaigns"][0]["accounts"]]
    assert keys == ["tiktok:tt1", "instagram:ig1", "facebook_page:meta1", "youtube:yt1"]
    assert all(a["status"] is None for a in st["campaigns"][0]["accounts"])


def test_upload_dry_run_and_real_post_flow(ui, monkeypatch):
    app, kit = ui
    data = b"\x00" * 5000
    s, r = call(app, "POST", "/api/upload?campaign=brand-a&filename=../../evil%20clip.mp4", raw=data)
    assert s == 200 and r["name"] == "evil clip.mp4" and r["size"] == 5000
    staged = kit / "Campaigns" / "brand-a" / "staging" / "evil clip.mp4"
    assert staged.read_bytes() == data
    assert call(app, "POST", "/api/upload?campaign=brand-a&filename=x.exe", raw=b"abc")[0] == 400
    assert call(app, "POST", "/api/upload?campaign=nope&filename=x.mp4", raw=b"abc")[0] == 404
    assert call(app, "POST", "/api/upload?campaign=..&filename=x.mp4", raw=b"abc")[0] == 400

    # no confirmation flag -> refused, nothing runs
    body = {"campaign": "brand-a", "file": "evil clip.mp4", "caption": "Hi #x", "dry_run": False}
    assert call(app, "POST", "/api/post", body)[0] == 400 and app.job is None
    bad = call(app, "POST", "/api/post", {**body, "confirmed": True, "accounts": ["tiktok:nope"]})
    assert bad[0] == 400

    # dry run
    s, r = call(app, "POST", "/api/post", {**body, "dry_run": True, "confirmed": True})
    assert s == 200
    job = wait_job(app)
    assert job["state"] == "done" and {a["state"] for a in job["accounts"].values()} == {"dry-run"}
    assert staged.exists()  # dry run never moves the video
    assert (staged.with_suffix(".txt")).read_text().strip() == "Hi #x"

    # real (fake adapters) with only two accounts
    uploads = []

    class Fake:
        def __init__(self, p):
            self.p = p

        def upload(self, job):
            uploads.append(job.platform)
            return UploadResult("published", f"https://example/{job.platform}")

    monkeypatch.setattr(runner, "get_adapter", lambda p: Fake(p))
    s, _ = call(app, "POST", "/api/post", {**body, "confirmed": True, "accounts": ["tiktok:tt1", "youtube:yt1"]})
    assert s == 200
    job = wait_job(app)
    assert job["state"] == "done" and uploads == ["tiktok", "youtube"]
    assert not staged.exists() and list((kit / "Campaigns" / "brand-a" / "posted").glob("*evil clip.mp4"))
    st = call(app, "GET", "/api/state")[1]
    assert st["recent"][0]["status"] == "published" and st["recent"][0]["url"].startswith("https://example/")


def test_second_post_while_running_is_refused_and_cancel(ui, monkeypatch):
    app, kit = ui
    folder = kit / "Campaigns" / "brand-a"
    (folder / "staging").mkdir()
    for n in ("a.mp4", "b.mp4"):
        (folder / "staging" / n).write_bytes(b"x")
    cfg = json.loads((folder / "campaign.json").read_text())
    cfg["delay_minutes"] = [10, 10]
    (folder / "campaign.json").write_text(json.dumps(cfg))
    monkeypatch.setattr(runner, "get_adapter", lambda p: type("F", (), {"upload": lambda self, j: UploadResult("published")})())
    base = {"campaign": "brand-a", "caption": "c", "confirmed": True}
    assert call(app, "POST", "/api/post", {**base, "file": "a.mp4"})[0] == 200
    time.sleep(0.5)  # now waiting 10 minutes before account 2
    assert call(app, "POST", "/api/post", {**base, "file": "b.mp4"})[0] == 409
    assert call(app, "POST", "/api/cancel", {})[0] == 200
    job = wait_job(app)
    assert job["state"] == "cancelled" and (folder / "staging" / "a.mp4").exists()  # left in place


def test_save_campaign_validation_and_backup(ui):
    app, kit = ui
    cfg = kit / "Campaigns" / "brand-a" / "campaign.json"
    good = {"folder": "brand-a", "caption": "New cap", "hashtags": "#a, b", "title": "T", "delay_minutes": [1, 2],
            "headless": False, "accounts": [{"platform": "tiktok", "profile": "x1", "enabled": True},
                                           {"platform": "fb_page", "profile": "m", "page": "Pg", "page_id": "123"}]}
    assert call(app, "POST", "/api/campaign/save", good)[0] == 200
    saved = json.loads(cfg.read_text())
    assert saved["hashtags"] == ["a", "b"] and saved["accounts"][1]["page"] == "Pg" and saved["name"] == "brand-a"
    assert (cfg.with_name("campaign.json.bak")).exists()
    before = cfg.read_text()
    for bad in (
        {**good, "accounts": [{"platform": "facebook_page", "profile": "m"}]},         # page missing
        {**good, "accounts": [{"platform": "snapchat", "profile": "m"}]},              # unsupported
        {**good, "accounts": [{"platform": "tiktok", "profile": "a b"}]},              # space
        {**good, "accounts": [{"platform": "tiktok", "profile": "a"}, {"platform": "tiktok", "profile": "a"}]},
        {**good, "accounts": []},
        {**good, "delay_minutes": [5, 1]},
    ):
        s, r = call(app, "POST", "/api/campaign/save", bad)
        assert s == 400 and r["error"]
    assert cfg.read_text() == before  # nothing written on validation errors


def test_new_campaign(ui):
    app, kit = ui
    assert call(app, "POST", "/api/campaign/new", {"name": "brand-b"})[0] == 200
    assert call(app, "POST", "/api/campaign/new", {"name": "brand-b"})[0] == 400
    assert call(app, "POST", "/api/campaign/new", {"name": "../x"})[0] == 400
    assert (kit / "Campaigns" / "brand-b" / "campaign.json").exists()


def test_check_and_login_use_cli_without_stdin(ui, monkeypatch):
    app, kit = ui
    stub = (kit / "stub.py")
    stub.write_text("import sys,time\nif sys.argv[1]=='check':\n print(sys.argv[2]+': logged in')\nelse:\n"
                    " sys.stdin.read(); print('login ok'); time.sleep(0.3)\n")
    monkeypatch.setattr(app, "cli_cmd", lambda *a: [sys.executable, str(stub), *a])
    assert call(app, "POST", "/api/check", {"key": "tiktok:tt1"})[0] == 200
    t = time.time()
    while "tiktok:tt1" not in app.load_status() and time.time() - t < 10:
        time.sleep(0.1)
    assert app.load_status()["tiktok:tt1"]["ok"] is True
    # cooldown on window platforms
    call(app, "POST", "/api/check", {"key": "youtube:yt1"})
    t = time.time()
    while "youtube:yt1" not in app.load_status() and time.time() - t < 10:
        time.sleep(0.1)
    assert call(app, "POST", "/api/check", {"key": "youtube:yt1"})[0] == 429
    # login runs in background and finishes even though stdin is /dev/null
    assert call(app, "POST", "/api/login", {"key": "instagram:ig1"})[1]["started"] is True
    t = time.time()
    while app.logins["instagram:ig1"]["proc"].poll() is None and time.time() - t < 10:
        time.sleep(0.1)
    time.sleep(0.3)
    assert "Click Re-check" in app.load_status()["instagram:ig1"]["note"]


def test_watcher_start_stop(ui):
    app, kit = ui
    s, _ = call(app, "POST", "/api/watcher", {"action": "start", "dry_run": True})
    assert s == 200
    info = call(app, "GET", "/api/state")[1]["watcher"]
    assert info["running"] and info["dry_run"]
    assert call(app, "POST", "/api/watcher", {"action": "start"})[1].get("message") == "Already running"
    assert call(app, "POST", "/api/watcher", {"action": "stop"})[0] == 200
    assert not call(app, "GET", "/api/state")[1]["watcher"]["running"]
    assert paths.LOGS_DIR  # logs live under the temp kit


def test_post_to_all_one_click_skips_logged_out(ui, monkeypatch):
    app, kit = ui
    folder = kit / "Campaigns" / "brand-a"
    (folder / "staging").mkdir()
    (folder / "staging" / "a.mp4").write_bytes(b"x")
    app.set_status("facebook_page:meta1", False, "Not logged in")
    ran = []

    class Fake:
        def has_session(self, profile):
            return True

        def upload(self, job):
            ran.append(job.platform)
            return UploadResult("published", f"https://example/{job.platform}")

    monkeypatch.setattr(runner, "get_adapter", lambda p: Fake())
    # no accounts list, no extra confirm modal: just the one click's request
    s, r = call(app, "POST", "/api/post", {"campaign": "brand-a", "file": "a.mp4", "caption": "Hi #x", "confirmed": True})
    assert s == 200 and r["skipped"] == ["facebook_page:meta1"]
    job = wait_job(app)
    assert job["state"] == "done" and "facebook_page" not in ran and len(ran) == 3
    assert job["accounts"]["facebook_page:meta1"]["state"] == "needs_login"
    assert all(a["state"] == "published" for k, a in job["accounts"].items() if k != "facebook_page:meta1")


def test_everything_logged_out_is_refused(ui):
    app, kit = ui
    (kit / "Campaigns" / "brand-a" / "staging").mkdir()
    (kit / "Campaigns" / "brand-a" / "staging" / "a.mp4").write_bytes(b"x")
    for k in ("tiktok:tt1", "instagram:ig1", "facebook_page:meta1", "youtube:yt1"):
        app.set_status(k, False)
    s, r = call(app, "POST", "/api/post", {"campaign": "brand-a", "file": "a.mp4", "caption": "x", "confirmed": True})
    assert s == 400 and "logged in" in r["error"]
    dry = {"campaign": "brand-a", "file": "a.mp4", "caption": "x", "dry_run": True, "confirmed": True}
    assert call(app, "POST", "/api/post", dry)[0] == 200
    wait_job(app)


def test_index_has_one_click_buttons_and_no_post_modal():
    html = (Path(__file__).resolve().parent.parent / "campaign_poster/ui/index.html").read_text()
    assert "Post to all" in html and 'data-act="dry"' in html and "Log in needed" in html
    assert 'data-act="post"' in html and "Post this video for real?" not in html and "confirmPost" not in html
    assert 'd.act==="post"||d.act==="dry"){await postNow' in html


def test_campaign_check_all_button_rendered(ui):
    app, _ = ui
    s, html = call(app, "GET", "/", token=False)
    assert s == 200 and 'data-act="check-camp"' in html and ">Check all<"
