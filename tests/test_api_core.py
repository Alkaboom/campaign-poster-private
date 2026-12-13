"""Token store, credentials, SigV4 presigning, the R2 media host and the loopback OAuth helper."""

import datetime as dt
import json
import os
import stat
import threading
import urllib.request

import pytest

from campaign_poster import api_auth, media_host, netio
from tests.fakenet import FakeNet, resp


def test_presign_matches_the_aws_documented_example():
    url = media_host.presign_url(
        "GET", "examplebucket.s3.amazonaws.com", "/test.txt", region="us-east-1",
        access_key="AKIAIOSFODNN7EXAMPLE", secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", expires=86400,
        now=dt.datetime(2013, 5, 24, tzinfo=dt.timezone.utc))
    assert url.endswith("X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404")
    assert "X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20130524%2Fus-east-1%2Fs3%2Faws4_request" in url


def test_tokens_are_private_files_and_redacted(kit):
    p = api_auth.save_token("youtube", "yt1", {"access_token": "ya29.secret-access-value", "refresh_token": "1//refresh-value"})
    assert p == kit / "tokens" / "youtube_yt1.json"
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert api_auth.has_token("youtube", "yt1") and not api_auth.has_token("youtube", "other")
    assert api_auth.load_token("youtube", "yt1")["refresh_token"] == "1//refresh-value"
    assert api_auth.redact("got ya29.secret-access-value and 1//refresh-value") == "got *** and ***"
    api_auth.delete_token("youtube", "yt1")
    assert not api_auth.has_token("youtube", "yt1")


def test_credentials_file_env_override_and_clear_missing_message(kit, monkeypatch):
    cfg = kit / "config" / "api_credentials.json"
    cfg.parent.mkdir()
    cfg.write_text(json.dumps({"youtube": {"client_id": "file-id", "client_secret": "file-secret-123"}}))
    monkeypatch.setenv("CP_YOUTUBE_CLIENT_SECRET", "env-secret-456")
    c = api_auth.require("youtube", "client_id", "client_secret")
    assert c == {"client_id": "file-id", "client_secret": "env-secret-456"}
    assert api_auth.credentials_configured("youtube") and not api_auth.credentials_configured("tiktok")
    with pytest.raises(api_auth.MissingCredentials) as e:
        api_auth.require("tiktok", "client_key", "client_secret")
    assert "client_key, client_secret" in str(e.value) and "API_SETUP" in str(e.value)


def test_example_credentials_file_has_every_section():
    from pathlib import Path
    ex = json.loads((Path(__file__).resolve().parent.parent / "config" / "api_credentials.example.json").read_text())
    for section, fields in api_auth.SECTIONS.items():
        assert section in ex and set(fields) <= set(ex[section]) | {"account_id"}


def test_gitignore_keeps_tokens_and_credentials_out():
    from pathlib import Path
    gi = (Path(__file__).resolve().parent.parent / ".gitignore").read_text().split()
    assert "tokens/" in gi and "config/api_credentials.json" in gi


def r2_host(public=None):
    return media_host.S3MediaHost(media_host.S3Config(
        endpoint="https://acct.r2.cloudflarestorage.com", bucket="tmpbucket", access_key_id="AKIDEXAMPLE",
        secret_access_key="r2-secret-value-xyz", public_base_url=public))


def test_media_host_uploads_gives_url_and_deletes_on_success(tmp_path, monkeypatch):
    net = FakeNet().on("PUT", "r2.cloudflarestorage.com", resp(200)).on("DELETE", "r2.cloudflarestorage.com", resp(204))
    monkeypatch.setattr(netio, "request", net)
    v = tmp_path / "a.mp4"
    v.write_bytes(b"video-bytes")
    with r2_host().temporary(v) as url:
        assert url.startswith("https://acct.r2.cloudflarestorage.com/tmpbucket/campaign-poster-tmp/")
        assert "X-Amz-Signature=" in url and "r2-secret-value-xyz" not in url
        put = net.find("PUT", "r2")[0]
        assert put.data == b"video-bytes" and put.headers["Content-Length"] == "11"
        assert not net.find("DELETE", "r2")
    dels = net.find("DELETE", "r2")
    assert len(dels) == 1 and dels[0].url.split("?")[0] == put.url.split("?")[0]
    with r2_host(public="https://pub-abc.r2.dev").temporary(v) as url:
        assert url.startswith("https://pub-abc.r2.dev/campaign-poster-tmp/") and "?" not in url


def test_media_host_deletes_even_when_the_api_step_fails(tmp_path, monkeypatch):
    net = FakeNet().on("PUT", "r2", resp(200)).on("DELETE", "r2", resp(204))
    monkeypatch.setattr(netio, "request", net)
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    with pytest.raises(RuntimeError):
        with r2_host().temporary(v):
            raise RuntimeError("meta said no")
    assert len(net.find("DELETE", "r2")) == 1


def test_media_host_upload_failure_raises_and_still_cleans_up(tmp_path, monkeypatch):
    net = FakeNet().on("PUT", "r2", resp(500)).on("DELETE", "r2", resp(404))
    monkeypatch.setattr(netio, "request", net)
    v = tmp_path / "a.mp4"
    v.write_bytes(b"x")
    with pytest.raises(media_host.MediaHostError):
        with r2_host().temporary(v):
            pytest.fail("must not get a URL when the upload failed")
    assert len(net.find("DELETE", "r2")) == 1


def test_media_host_from_credentials(kit, monkeypatch):
    with pytest.raises(api_auth.MissingCredentials):
        media_host.S3MediaHost.from_credentials()
    for k, v in {"ACCOUNT_ID": "acct", "ACCESS_KEY_ID": "AK", "SECRET_ACCESS_KEY": "SK-long-secret", "BUCKET": "b"}.items():
        monkeypatch.setenv(f"CP_R2_{k}", v)
    h = media_host.S3MediaHost.from_credentials()
    assert h.host == "acct.r2.cloudflarestorage.com" and h.cfg.region == "auto"


def test_loopback_code_returns_code_and_checks_state():
    def browser(url):
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(url).query)

        def hit():
            urllib.request.urlopen(f"{q['redirect_uri'][0]}?code=abc123&state={q['state'][0]}", timeout=5).read()
        threading.Thread(target=hit, daemon=True).start()

    code, redirect = api_auth.loopback_code(
        lambda r, s: "https://consent.example/?" + __import__("urllib.parse").parse.urlencode({"redirect_uri": r, "state": s}),
        open_url=browser, timeout_s=10)
    assert code == "abc123" and redirect.startswith("http://127.0.0.1:") and redirect.endswith("/callback/")


def test_loopback_code_rejects_wrong_state():
    def browser(url):
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(url).query)
        threading.Thread(target=lambda: urllib.request.urlopen(f"{q['r'][0]}?code=evil&state=nope", timeout=5).read(),
                         daemon=True).start()

    with pytest.raises(api_auth.NeedsLogin, match="state mismatch"):
        api_auth.loopback_code(lambda r, s: "https://x/?" + __import__("urllib.parse").parse.urlencode({"r": r}),
                               open_url=browser, timeout_s=10)


def test_pkce_pair_styles():
    import base64
    import hashlib
    v, c = api_auth.pkce_pair()
    assert c == base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
    v, c = api_auth.pkce_pair(hex_digest=True)
    assert c == hashlib.sha256(v.encode()).hexdigest() and 43 <= len(v) <= 128


def test_netio_reports_status_without_raising_and_hides_urls(monkeypatch):
    with pytest.raises(netio.NetError) as e:
        netio.request("GET", "http://127.0.0.1:1/secret-path?access_token=abc", timeout=2)
    assert "secret-path" not in str(e.value) and "abc" not in str(e.value)
