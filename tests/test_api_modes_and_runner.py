"""Mode resolution (auto/api/browser), parallel API posting in the runner, CLI flags and the dashboard badge."""

import json
import re
import sys
import threading
import time
from pathlib import Path

import pytest

import campaign_poster.runner as runner
from campaign_poster import api_auth, cli, platforms
from campaign_poster.config import ConfigError, load_campaign
from campaign_poster.platforms.base import Adapter, UploadResult
from tests.conftest import make_campaign
from tests.test_watch_and_run import dummy_mp4

ALL = [{"platform": "tiktok", "profile": "tt1"}, {"platform": "instagram", "profile": "ig1"},
       {"platform": "facebook_page", "profile": "fb1", "page": "My Page"}, {"platform": "youtube", "profile": "yt1"}]


def token(platform, profile):
    api_auth.save_token(platform, profile, {"access_token": f"tok-{platform}-{profile}-xyz"})


# ---------------- mode resolution ----------------
def test_resolve_mode(kit):
    assert platforms.resolve_mode("youtube", "yt1") == "browser"  # auto, no token: existing setups unchanged
    token("youtube", "yt1")
    assert platforms.resolve_mode("youtube", "yt1") == "api"
    assert platforms.resolve_mode("youtube", "yt1", "browser") == "browser"
    assert platforms.resolve_mode("instagram", "ig1", "api") == "api"
    token("facebook", "me")
    assert platforms.resolve_mode("facebook", "me") == "browser"  # personal profiles have no API


def test_config_mode_field_and_validation(kit):
    accounts = [{"platform": "tiktok", "profile": "a"}, {"platform": "youtube", "profile": "b", "mode": "browser"}]
    c = load_campaign(make_campaign(kit, "m", accounts=accounts, mode="api"))
    assert c.mode == "api" and [a.mode for a in c.accounts] == ["api", "browser"]
    assert load_campaign(make_campaign(kit, "d", accounts=accounts[:1])).accounts[0].mode == "auto"
    with pytest.raises(ConfigError, match="mode"):
        load_campaign(make_campaign(kit, "bad", accounts=[{"platform": "tiktok", "profile": "a", "mode": "fast"}]))
    with pytest.raises(ConfigError, match="only supports Facebook Pages"):
        load_campaign(make_campaign(kit, "fb", accounts=[{"platform": "facebook", "profile": "me", "mode": "api"}]))


def test_get_api_adapter_and_pluggable_tiktok_slot(kit, monkeypatch):
    from campaign_poster.platforms.api_tiktok import TikTokApiAdapter
    from campaign_poster.platforms.api_youtube import YouTubeApiAdapter
    assert isinstance(platforms.get_api_adapter("youtube"), YouTubeApiAdapter)
    tt = platforms.get_api_adapter("tiktok")
    assert isinstance(tt, TikTokApiAdapter) and tt.post_mode == "inbox"
    with pytest.raises(ConfigError, match="Facebook Pages"):
        platforms.get_api_adapter("facebook")

    class SaasTikTok(Adapter):
        platform, mode = "tiktok", "api"

    monkeypatch.setitem(platforms.TIKTOK_PROVIDERS, "saas", SaasTikTok)
    monkeypatch.setenv("CP_TIKTOK_POST_MODE", "saas")
    assert isinstance(platforms.get_api_adapter("tiktok"), SaasTikTok)
    monkeypatch.setenv("CP_TIKTOK_POST_MODE", "nope")
    with pytest.raises(ConfigError, match="post_mode"):
        platforms.get_api_adapter("tiktok")


# ---------------- runner ----------------
class Barriered:
    """API adapter whose uploads all wait for each other: only passes if they really run at the same time."""

    mode = "api"

    def __init__(self, barrier, seen):
        self.barrier, self.seen = barrier, seen

    def has_session(self, profile):
        return True

    def upload(self, job):
        self.seen.append(threading.current_thread().name)
        self.barrier.wait(timeout=5)
        return UploadResult("published", f"https://example/{job.platform}/{job.profile}")


class Browser:
    mode = "browser"

    def __init__(self, log):
        self.log = log

    def has_session(self, profile):
        return True

    def upload(self, job):
        self.log.append(job.platform)
        return UploadResult("published", f"https://example/browser/{job.platform}")


def test_api_accounts_post_in_parallel_with_no_delay(kit, monkeypatch):
    folder = make_campaign(kit, "c", accounts=ALL, delay_minutes=[3, 4])
    for p, prof in (("tiktok", "tt1"), ("instagram", "ig1"), ("youtube", "yt1")):
        token(p, prof)
    barrier, seen, browser_log = threading.Barrier(3), [], []
    monkeypatch.setattr(runner, "get_api_adapter", lambda p: Barriered(barrier, seen))
    monkeypatch.setattr(runner, "get_adapter", lambda p: Browser(browser_log))
    slept = []
    v = dummy_mp4(folder / "v.mp4")
    res = runner.post_video(load_campaign(folder), v, assume_yes=True, sleep=slept.append)
    assert all(r["status"] == "published" for r in res.values()), res
    assert {k: r["mode"] for k, r in res.items()} == {"tiktok:tt1": "api", "instagram:ig1": "api",
                                                      "facebook_page:fb1": "browser", "youtube:yt1": "api"}
    assert list(res) == ["tiktok:tt1", "instagram:ig1", "facebook_page:fb1", "youtube:yt1"]  # campaign order
    assert len(set(seen)) == 3 and browser_log == ["facebook_page"]
    assert slept == []  # one browser account: no gap; API accounts never wait
    log = (kit / "logs" / "posts.log").read_text().splitlines()
    assert len(log) == 4 and all(line.count(" | ") >= 5 for line in log)  # one whole line per account
    assert len((kit / "logs" / "posts.jsonl").read_text().splitlines()) == 4
    assert list((folder / "posted").glob("*_v.mp4"))


def test_many_api_accounts_log_thread_safely_and_browser_keeps_its_delay(kit, monkeypatch):
    accounts = [{"platform": "instagram", "profile": f"ig{i}"} for i in range(10)] + \
               [{"platform": "facebook_page", "profile": f"fb{i}", "page": "P"} for i in range(2)]
    folder = make_campaign(kit, "big", accounts=accounts, delay_minutes=[1, 1])
    for i in range(10):
        token("instagram", f"ig{i}")
    active, peak, lock = [0], [0], threading.Lock()

    class Slow:
        mode = "api"

        def has_session(self, profile):
            return True

        def upload(self, job):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05)
            with lock:
                active[0] -= 1
            return UploadResult("published", "https://example/" + job.profile)

    monkeypatch.setattr(runner, "get_api_adapter", lambda p: Slow())
    monkeypatch.setattr(runner, "get_adapter", lambda p: Browser([]))
    slept = []
    res = runner.post_video(load_campaign(folder), dummy_mp4(folder / "v.mp4"), assume_yes=True, sleep=slept.append, move=False)
    assert len(res) == 12 and all(r["status"] == "published" for r in res.values())
    assert 2 <= peak[0] <= runner.API_MAX_WORKERS
    assert slept == [60.0]  # exactly one gap, between the two browser accounts
    lines = (kit / "logs" / "posts.jsonl").read_text().splitlines()
    assert sorted(json.loads(x)["account"] for x in lines) == sorted(a["platform"] + ":" + a["profile"] for a in accounts)


def test_api_lane_keeps_retry_and_needs_login_rules(kit, monkeypatch):
    accounts = [{"platform": "tiktok", "profile": "a"}, {"platform": "instagram", "profile": "b"},
                {"platform": "youtube", "profile": "c", "mode": "api"}]
    folder = make_campaign(kit, "r", accounts=accounts)
    token("tiktok", "a")
    token("instagram", "b")
    from tests.test_watch_and_run import Scripted
    ads = {"tiktok": Scripted("failed", "published"), "instagram": Scripted("unknown")}
    monkeypatch.setattr(runner, "get_api_adapter", lambda p: ads.get(p) or platforms.get_api_adapter(p))
    monkeypatch.setattr(runner, "get_adapter", lambda p: pytest.fail("no browser for API accounts"))
    slept = []
    res = runner.post_video(load_campaign(folder), dummy_mp4(folder / "v.mp4"), assume_yes=True, sleep=slept.append, move=False)
    assert res["tiktok:a"]["status"] == "published" and ads["tiktok"].calls == 2 and slept == [runner.RETRY_WAIT_S]
    assert res["instagram:b"]["status"] == "unknown" and ads["instagram"].calls == 1
    # youtube is forced to api with no token: skipped straight away with the API login hint
    assert res["youtube:c"]["status"] == "needs_login" and "--api" in res["youtube:c"]["detail"]


def test_dry_run_shows_lanes_and_posts_nothing(kit, monkeypatch, capsys):
    folder = make_campaign(kit, "d", accounts=ALL)
    token("youtube", "yt1")
    monkeypatch.setattr(runner, "get_api_adapter", lambda p: pytest.fail("dry run must not touch adapters"))
    monkeypatch.setattr(runner, "get_adapter", lambda p: pytest.fail("dry run must not touch adapters"))
    res = runner.post_video(load_campaign(folder), dummy_mp4(folder / "v.mp4"), dry_run=True)
    out = capsys.readouterr().out
    assert "YouTube Shorts: yt1 [API]" in out and "TikTok: tt1 [browser]" in out
    assert res["youtube:yt1"]["status"] == "dry-run" and "official API" in res["youtube:yt1"]["detail"]


def test_bad_api_config_fails_one_account_not_the_run(kit, monkeypatch):
    folder = make_campaign(kit, "x", accounts=[{"platform": "tiktok", "profile": "a"}, {"platform": "youtube", "profile": "b"}])
    token("tiktok", "a")
    monkeypatch.setenv("CP_TIKTOK_POST_MODE", "nope")
    monkeypatch.setattr(runner, "get_adapter", lambda p: Browser([]))
    res = runner.post_video(load_campaign(folder), dummy_mp4(folder / "v.mp4"), assume_yes=True, move=False)
    assert res["tiktok:a"]["status"] == "failed" and "post_mode" in res["tiktok:a"]["detail"]
    assert res["youtube:b"]["status"] == "published"


# ---------------- CLI ----------------
def test_cli_check_shows_mode_and_token_state(kit, monkeypatch, capsys):
    make_campaign(kit, "c", accounts=[{"platform": "youtube", "profile": "yt1"}, {"platform": "tiktok", "profile": "tt1"}])
    token("youtube", "yt1")

    class Ok:
        def check(self, profile):
            return profile == "yt1"

    monkeypatch.setattr(cli, "get_api_adapter", lambda p: Ok())
    monkeypatch.setattr(cli, "get_adapter", lambda p: Ok())
    assert cli.main(["check"]) == 1
    out = capsys.readouterr().out
    assert "youtube:yt1 [API, token saved]: logged in" in out
    assert "tiktok:tt1 [Browser]: NOT logged in - run: campaign-poster login tiktok:tt1" in out
    cli.main(["check", "tiktok:tt1", "--api"])
    assert "tiktok:tt1 [API, no token]: NOT logged in - run: campaign-poster login tiktok:tt1 --api" in capsys.readouterr().out
    cli.main(["list"])
    assert "youtube:yt1 [API]" in capsys.readouterr().out


def test_cli_login_flags(kit, monkeypatch, capsys):
    calls = []

    class Api:
        def login(self, profile, **kw):
            calls.append(("api", profile, kw))
            return True

    class Br:
        def login(self, profile):
            calls.append(("browser", profile))
            return True

    monkeypatch.setattr(cli, "get_api_adapter", lambda p: Api())
    monkeypatch.setattr(cli, "get_adapter", lambda p: Br())
    assert cli.main(["login", "instagram:ig1", "--api", "--page", "Brand Page"]) == 0
    assert calls[-1] == ("api", "ig1", {"page": "Brand Page", "paste_token": False})
    assert cli.main(["login", "instagram:ig1"]) == 0 and calls[-1] == ("browser", "ig1")
    make_campaign(kit, "c", accounts=[{"platform": "youtube", "profile": "yt9", "mode": "api"}])
    assert cli.main(["login", "youtube:yt9"]) == 0 and calls[-1][0] == "api"  # account set to api mode
    assert cli.main(["login", "youtube:yt9", "--browser"]) == 0 and calls[-1][0] == "browser"
    assert cli.main(["login", "facebook:me", "--api"]) == 2
    with pytest.raises(SystemExit):
        cli.main(["login", "youtube:yt9", "--api", "--browser"])


def test_cli_api_login_without_credentials_explains(kit, capsys):
    assert cli.main(["login", "youtube:yt1", "--api"]) == 2
    out = capsys.readouterr().out
    assert "client_id" in out and "api_credentials" in out


# ---------------- dashboard ----------------
def test_dashboard_state_has_mode_and_login_passes_api(kit, monkeypatch):
    from http.server import ThreadingHTTPServer

    from campaign_poster.ui import server
    from tests.test_ui import call
    app = server.App(0)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(app))
    app.port = httpd.server_address[1]
    httpd.RequestHandlerClass = server.make_handler(app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        make_campaign(kit, "brand-a", accounts=ALL)
        token("youtube", "yt1")
        accs = {a["key"]: a for a in call(app, "GET", "/api/state")[1]["campaigns"][0]["accounts"]}
        assert accs["youtube:yt1"]["mode"] == "api" and accs["youtube:yt1"]["api_token"] is True
        assert accs["tiktok:tt1"]["mode"] == "browser" and accs["tiktok:tt1"]["mode_setting"] == "auto"

        argv_file = kit / "argv.json"
        stub = kit / "stub.py"
        stub.write_text(f"import json,sys\njson.dump(sys.argv[1:], open({str(argv_file)!r}, 'w'))\n")
        monkeypatch.setattr(app, "cli_cmd", lambda *a: [sys.executable, str(stub), *a])
        assert call(app, "POST", "/api/login", {"key": "youtube:yt1"})[1]["started"] is True  # resolves to API
        app.logins["youtube:yt1"]["proc"].wait(timeout=10)
        assert json.loads(argv_file.read_text()) == ["login", "youtube:yt1", "--api"]
        time.sleep(0.2)
        assert app.load_status()["youtube:yt1"]["note"] == "API login saved"
        assert call(app, "POST", "/api/login", {"key": "tiktok:tt1"})[1]["started"] is True
        app.logins["tiktok:tt1"]["proc"].wait(timeout=10)
        assert json.loads(argv_file.read_text()) == ["login", "tiktok:tt1"]
        assert call(app, "POST", "/api/login", {"key": "instagram:ig1", "api": True})[1]["started"] is True
        app.logins["instagram:ig1"]["proc"].wait(timeout=10)
        assert json.loads(argv_file.read_text()) == ["login", "instagram:ig1", "--api"]

        # saving the campaign keeps each account's mode
        accounts = [{"platform": "tiktok", "profile": "tt1", "mode": "api"}, {"platform": "youtube", "profile": "yt1", "mode": "auto"}]
        s, _ = call(app, "POST", "/api/campaign/save", {"folder": "brand-a", "caption": "x", "hashtags": "", "accounts": accounts})
        assert s == 200
        saved = json.loads((kit / "Campaigns" / "brand-a" / "campaign.json").read_text())["accounts"]
        assert saved[0]["mode"] == "api" and "mode" not in saved[1]
    finally:
        httpd.shutdown()


def test_index_shows_mode_badges():
    html = (Path(__file__).resolve().parent.parent / "campaign_poster/ui/index.html").read_text()
    assert 'class="mode' in html and '"API":"Browser"' in html and 'data-api=' in html
    assert 'api:d.api==="1"' in html and "<th>Mode</th>" in html


# ---------------- docs and open-source hygiene ----------------
def test_api_setup_doc_is_linked():
    root = Path(__file__).resolve().parent.parent
    assert (root / "docs" / "API_SETUP.md").exists() and "docs/API_SETUP.md" in (root / "README.md").read_text()


def test_no_blocklisted_personal_words_outside_private():
    root = Path(__file__).resolve().parent.parent
    block = root / "private" / "blocklist.txt"
    if not block.exists():
        pytest.skip("no private/ folder in this copy")
    pats = [re.compile(p.strip(), re.I) for p in block.read_text().splitlines() if p.strip()]
    skip_dirs = {"private", ".git", ".venv", "engine", "profiles", "logs", "tokens", "__pycache__", ".pytest_cache", ".ruff_cache"}
    hits = []
    for f in root.rglob("*"):
        rel = f.relative_to(root)
        if not f.is_file() or any(p in skip_dirs for p in rel.parts) or rel.as_posix() == "config/api_credentials.json":
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        hits += [f"{rel}: {p.pattern}" for p in pats if p.search(text)]
    assert not hits, hits
