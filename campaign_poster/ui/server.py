"""The dashboard server. Python standard library only; binds to 127.0.0.1 and nothing else.

Safety: every request must carry a Host header of 127.0.0.1/localhost with our port (blocks DNS
rebinding), and every API call must carry the random per-run token that only our own page knows
(blocks other websites from poking the API). Nothing is posted without a request that says
`confirmed: true`, which the page only sends after an explicit click.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from campaign_poster import api_auth, paths, runner
from campaign_poster.config import PLATFORMS, ConfigError, discover_campaigns, load_campaign, normalise_platform, parse_account_key

APP_ID = "campaign-poster-ui"
DEFAULT_PORT = 4321
MAX_UPLOAD = 4 * 1024 ** 3
WINDOW_PLATFORMS = {"youtube", "facebook_page", "facebook"}  # their checks open a visible browser window
CHECK_COOLDOWN_S = 120
INDEX_HTML = Path(__file__).with_name("index.html")
SAFE_NAME = re.compile(r"[^A-Za-z0-9._ \-()]+")


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def rel_age(ts: float | None) -> str | None:
    return None if ts is None else time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


class App:
    def __init__(self, port: int):
        self.port = port
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.RLock()
        self.check_lock = threading.Lock()  # one browser window at a time
        self.checking: set[str] = set()
        self.logins: dict[str, dict] = {}
        self.job: dict | None = None
        self.cancel = threading.Event()
        self.watcher: subprocess.Popen | None = None
        self.watcher_dry = False
        self.watcher_started: float | None = None
        self.status_file = paths.LOGS_DIR / "status.json"

    # ---------- helpers ----------
    def cli_cmd(self, *args: str) -> list[str]:
        return [sys.executable, "-m", "campaign_poster", *args]

    def env(self) -> dict:
        return {**os.environ, "PYTHONPATH": f"{paths.KIT_DIR}{os.pathsep}{os.environ.get('PYTHONPATH', '')}",
                "PYTHONUNBUFFERED": "1"}

    def load_status(self) -> dict:
        try:
            return json.loads(self.status_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def set_status(self, key: str, ok: bool | None, note: str = "") -> None:
        with self.lock:
            data = self.load_status()
            data[key] = {"ok": ok, "checked_at": time.time(), "note": note}
            paths.LOGS_DIR.mkdir(parents=True, exist_ok=True)
            self.status_file.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def campaign_folder(self, name: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9._\-]+", name or "") or name.startswith("."):
            raise ApiError("Invalid campaign name")
        folder = paths.CAMPAIGNS_DIR / name
        if not (folder / "campaign.json").exists():
            raise ApiError(f"Campaign '{name}' not found", 404)
        return folder

    def staged(self, folder: Path) -> list[dict]:
        sdir = folder / "staging"
        if not sdir.is_dir():
            return []
        out = []
        for p in sorted(sdir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file() and p.suffix.lower() in paths.VIDEO_EXTS and not p.name.startswith("."):
                cap = p.with_suffix(".txt")
                out.append({"name": p.name, "size": p.stat().st_size,
                            "caption": cap.read_text(encoding="utf-8") if cap.exists() else None})
        return out

    # ---------- state ----------
    def state(self) -> dict:
        status = self.load_status()
        campaigns = []
        for folder in discover_campaigns(paths.CAMPAIGNS_DIR):
            entry: dict = {"folder": folder.name, "path": str(folder)}
            try:
                c = load_campaign(folder)
                entry.update(
                    name=c.name, caption=c.caption, hashtags=c.hashtags, title=c.title or "",
                    delay_minutes=list(c.delay_minutes), headless=c.headless, staged=self.staged(folder),
                    accounts=[{
                        "key": a.key, "platform": a.platform, "profile": a.profile, "page": a.page or "",
                        "page_id": a.page_id or "", "visibility": a.visibility, "enabled": a.enabled,
                        "status": status.get(a.key), "checking": a.key in self.checking,
                        "login": self.login_info(a.key), "mode": runner.account_mode(a), "mode_setting": a.mode,
                        "api_token": api_auth.has_token(a.platform, a.profile),
                    } for a in c.accounts],
                )
            except ConfigError as exc:
                entry["error"] = str(exc)
            campaigns.append(entry)
        with self.lock:
            job = json.loads(json.dumps(self.job)) if self.job else None
        return {
            "campaigns": campaigns, "job": job, "watcher": self.watcher_info(), "recent": self.recent(),
            "platforms": list(PLATFORMS), "campaigns_dir": str(paths.CAMPAIGNS_DIR), "now": time.time(),
        }

    def recent(self, limit: int = 60) -> list[dict]:
        f = paths.LOGS_DIR / "posts.jsonl"
        if not f.exists():
            return []
        rows = []
        for line in f.read_text(encoding="utf-8").splitlines()[-limit:]:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows[::-1]

    # ---------- checks ----------
    def start_check(self, key: str, force: bool = False) -> dict:
        platform, profile = parse_account_key(key)
        with self.lock:
            if key in self.checking:
                return {"started": False, "message": "Already checking"}
            prev = self.load_status().get(key)
            api_mode = runner.resolve_mode(platform, profile, self.account_mode_setting(key)) == "api"
            if (platform in WINDOW_PLATFORMS and not api_mode and prev and not force
                    and time.time() - prev.get("checked_at", 0) < CHECK_COOLDOWN_S):
                raise ApiError(f"Checked {int(time.time() - prev['checked_at'])}s ago. Wait a couple of minutes between "
                               f"{platform} checks (Meta/Google dislike repeated loads).", 429)
            self.checking.add(key)
        threading.Thread(target=self._check_worker, args=(key,), daemon=True).start()
        return {"started": True}

    def _check_worker(self, key: str) -> None:
        try:
            with self.check_lock:
                proc = subprocess.run(self.cli_cmd("check", key), cwd=paths.KIT_DIR, env=self.env(), capture_output=True,
                                      text=True, timeout=300, check=False, stdin=subprocess.DEVNULL)
            out = (proc.stdout or "") + (proc.stderr or "")
            ok = proc.returncode == 0 and "NOT logged in" not in out and "logged in" in out
            self.set_status(key, ok, "" if ok else "Not logged in (or the check could not finish)")
        except subprocess.TimeoutExpired:
            self.set_status(key, None, "Check timed out")
        except Exception as exc:  # never let a worker thread die silently
            self.set_status(key, None, f"Check error: {type(exc).__name__}")
        finally:
            with self.lock:
                self.checking.discard(key)

    def account_mode_setting(self, key: str) -> str:
        for folder in discover_campaigns(paths.CAMPAIGNS_DIR):
            try:
                for a in load_campaign(folder).accounts:
                    if a.key == key:
                        return a.mode
            except ConfigError:
                continue
        return "auto"

    # ---------- logins ----------
    def login_info(self, key: str) -> dict | None:
        info = self.logins.get(key)
        if not info:
            return None
        proc = info["proc"]
        running = proc.poll() is None
        return {"running": running, "started": info["started"], "exit": None if running else proc.returncode}

    def start_login(self, key: str, api: bool | None = None) -> dict:
        """Browser login by default; API (OAuth) login when asked or when the account is set to / resolves to API mode."""
        platform, profile = parse_account_key(key)
        if not api:
            setting = self.account_mode_setting(key)
            api = setting == "api" or runner.resolve_mode(platform, profile, setting) == "api"
        with self.lock:
            cur = self.logins.get(key)
            if cur and cur["proc"].poll() is None:
                return {"started": False, "message": "A login window for this account is already open"}
            paths.LOGS_DIR.mkdir(parents=True, exist_ok=True)
            log = open(paths.LOGS_DIR / f"login-{platform}-{profile}.log", "w", encoding="utf-8")
            args = ("login", key, "--api") if api else ("login", key)
            proc = subprocess.Popen(self.cli_cmd(*args), cwd=paths.KIT_DIR, env=self.env(), stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT)
            self.logins[key] = {"proc": proc, "started": time.time(), "api": api}
        threading.Thread(target=self._login_waiter, args=(key, proc, platform, api), daemon=True).start()
        return {"started": True}

    def _login_waiter(self, key: str, proc: subprocess.Popen, platform: str, api: bool = False) -> None:
        code = proc.wait()
        if code == 0 and api:
            self.set_status(key, True, "API login saved")
        elif code == 0 and platform == "tiktok":
            self.set_status(key, True, "Logged in just now")
        elif code == 0:
            self.set_status(key, None, "Login finished. Click Re-check once to confirm.")
        else:
            self.set_status(key, False, "Login did not finish. Try again.")

    # ---------- upload / post ----------
    def save_upload(self, handler: BaseHTTPRequestHandler, campaign: str, filename: str) -> dict:
        folder = self.campaign_folder(campaign)
        name = SAFE_NAME.sub("_", Path(filename).name).strip(" .") or "video.mp4"
        if Path(name).suffix.lower() not in paths.VIDEO_EXTS:
            raise ApiError("Only .mp4, .mov or .m4v videos")
        length = int(handler.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_UPLOAD:
            raise ApiError("Empty or too large file")
        sdir = folder / "staging"
        sdir.mkdir(exist_ok=True)
        dest = sdir / name
        if dest.exists():
            dest = sdir / f"{dest.stem}-{time.strftime('%H%M%S')}{dest.suffix}"
        part = sdir / f".{dest.name}.part"
        got = 0
        with open(part, "wb") as fh:
            while got < length:
                chunk = handler.rfile.read(min(1024 * 1024, length - got))
                if not chunk:
                    break
                fh.write(chunk)
                got += len(chunk)
        if got != length:
            part.unlink(missing_ok=True)
            raise ApiError("Upload was cut off, try again")
        os.replace(part, dest)
        return {"name": dest.name, "size": got}

    def staged_video(self, campaign: str, file: str) -> tuple[Path, Path]:
        folder = self.campaign_folder(campaign)
        video = folder / "staging" / Path(file).name
        if not video.is_file():
            raise ApiError("Video not found in staging", 404)
        return folder, video

    def discard(self, campaign: str, file: str) -> dict:
        _, video = self.staged_video(campaign, file)
        video.unlink()
        video.with_suffix(".txt").unlink(missing_ok=True)
        return {"ok": True}

    def start_post(self, body: dict) -> dict:
        """Post one staged video. The click on "Post to all" is the one approval (it sends confirmed: true).

        Default is every enabled account that isn't known to be logged out; those are reported as
        needs_login and skipped without failing the run. A dry run touches nothing.
        """
        if body.get("confirmed") is not True:
            raise ApiError("Posting needs an explicit click on the Post button", 400)
        folder, video = self.staged_video(body.get("campaign", ""), body.get("file", ""))
        campaign = load_campaign(folder)
        dry = bool(body.get("dry_run"))
        enabled = {a.key for a in campaign.accounts if a.enabled}
        wanted = body.get("accounts") or [a.key for a in campaign.accounts if a.enabled]
        if not wanted or any(k not in enabled for k in wanted):
            raise ApiError("Pick at least one enabled account")
        caption = (body.get("caption") or "").strip()
        if not dry and not caption and not campaign.caption:
            raise ApiError("TikTok and Instagram need a caption")
        status = self.load_status()
        skip = {} if dry else {k: f"not logged in: click Log in for {k} in the dashboard, then post again"
                               for k in wanted if (status.get(k) or {}).get("ok") is False}
        if not dry and len(skip) == len(wanted):
            raise ApiError("None of these accounts are logged in. Click Log in on them first.")
        with self.lock:
            if self.job and self.job["state"] == "running":
                raise ApiError("Another post is already running", 409)
            if caption:
                video.with_suffix(".txt").write_text(caption + "\n", encoding="utf-8")
            self.cancel.clear()
            ordered = [a.key for a in campaign.accounts if a.key in wanted]
            job = {
                "id": secrets.token_hex(4), "campaign": folder.name, "file": video.name, "dry_run": dry,
                "state": "running", "started": time.time(), "finished": None,
                "accounts": {k: {"state": "needs_login" if k in skip else "queued", "url": None,
                                 "detail": skip.get(k, "")} for k in ordered},
            }
            self.job = job
        threading.Thread(target=self._post_worker, args=(job, campaign, video, set(ordered), dry, skip), daemon=True).start()
        return {"started": True, "id": job["id"], "skipped": sorted(skip)}

    def _post_worker(self, job: dict, campaign, video: Path, only: set[str], dry: bool, skip: dict | None = None) -> None:
        def progress(key: str, phase: str, info: dict) -> None:
            with self.lock:
                acc = job["accounts"][key]
                if phase == "waiting":
                    acc.update(state="waiting", until=time.time() + info["seconds"])
                elif phase == "posting":
                    acc.update(state="posting", until=None)
                elif phase == "retrying":
                    acc.update(state="retrying", detail="first try failed; trying once more: " + str(info.get("detail", ""))[:200])
                else:
                    acc.update(state=info["status"], url=info.get("url"), detail=info.get("detail", ""))

        try:
            results = runner.post_video(campaign, video, dry_run=dry, assume_yes=True, only=only, move=not dry,
                                        sleep=lambda s: self.cancel.wait(s), on_progress=progress,
                                        should_stop=self.cancel.is_set, skip=skip)
            state = "cancelled" if self.cancel.is_set() and len(results) < len(only) else "done"
        except Exception as exc:  # report, don't crash the server
            state = "error"
            job["error"] = f"{type(exc).__name__}: {exc}"[:300]
        with self.lock:
            job["state"] = state
            job["finished"] = time.time()

    # ---------- watcher ----------
    def watcher_info(self) -> dict:
        from campaign_poster import pidfile
        pid = pidfile.running_pid()
        mine = self.watcher is not None and self.watcher.poll() is None and self.watcher.pid == pid
        return {"running": pid is not None, "pid": pid, "dry_run": self.watcher_dry if mine else False,
                "started": rel_age(self.watcher_started) if mine else None, "from_here": mine}

    def watcher_action(self, action: str, dry: bool) -> dict:
        from campaign_poster import pidfile
        info = self.watcher_info()
        if action == "start":
            if info["running"]:
                return {"ok": True, "message": "Already running"}
            paths.LOGS_DIR.mkdir(parents=True, exist_ok=True)
            args = ["watch", "--dry-run"] if dry else ["watch"]
            log = open(paths.LOGS_DIR / "watcher.log", "a", encoding="utf-8")
            self.watcher = subprocess.Popen(self.cli_cmd(*args), cwd=paths.KIT_DIR, env=self.env(), stdin=subprocess.DEVNULL,
                                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            self.watcher_dry, self.watcher_started = dry, time.time()
            for _ in range(30):  # wait for it to register itself
                time.sleep(0.2)
                if pidfile.running_pid() == self.watcher.pid or self.watcher.poll() is not None:
                    break
            if self.watcher.poll() is not None:
                raise ApiError("The watcher could not start (see logs/watcher.log)")
            return {"ok": True}
        if action == "stop":
            pid = info["pid"]
            if pid:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
                for _ in range(25):
                    time.sleep(0.2)
                    if pidfile.running_pid() is None:
                        break
            self.watcher = None
            return {"ok": True}
        raise ApiError("Unknown action")

    # ---------- campaign editing ----------
    def save_campaign(self, body: dict) -> dict:
        folder = self.campaign_folder(body.get("folder", ""))
        cfg_path = folder / "campaign.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        tags = body.get("hashtags", [])
        if isinstance(tags, str):
            tags = re.split(r"[\s,]+", tags)
        data["caption"] = str(body.get("caption", "")).strip()
        data["hashtags"] = [t.lstrip("#") for t in tags if t.strip()]
        title = str(body.get("title", "")).strip()
        if title:
            data["title"] = title
        else:
            data.pop("title", None)
        try:
            data["delay_minutes"] = [float(x) for x in body.get("delay_minutes", [2, 5])]
        except (TypeError, ValueError) as exc:
            raise ApiError("Delay must be two numbers") from exc
        data["headless"] = bool(body.get("headless", False))
        accounts = []
        for raw in body.get("accounts", []):
            acc = {"platform": raw.get("platform", ""), "profile": str(raw.get("profile", "")).strip()}
            if raw.get("page"):
                acc["page"] = str(raw["page"]).strip()
            if raw.get("page_id"):
                acc["page_id"] = str(raw["page_id"]).strip()
            if raw.get("platform") == "youtube":
                acc["visibility"] = raw.get("visibility", "public")
            if raw.get("mode") in ("api", "browser"):
                acc["mode"] = raw["mode"]
            if raw.get("enabled") is False:
                acc["enabled"] = False
            accounts.append(acc)
        data["accounts"] = accounts
        keys = []
        for acc in accounts:
            try:
                keys.append(f"{normalise_platform(acc['platform'])}:{acc['profile']}")
            except ConfigError as exc:
                raise ApiError(str(exc)) from exc
        if len(keys) != len(set(keys)):
            raise ApiError("The same platform + profile is listed twice")
        with tempfile.TemporaryDirectory() as tmp:  # validate with the same loader the poster uses
            (Path(tmp) / "campaign.json").write_text(json.dumps(data), encoding="utf-8")
            try:
                load_campaign(Path(tmp))
            except ConfigError as exc:
                raise ApiError(str(exc).replace(tmp + "/", "")) from exc
        (folder / "campaign.json.bak").write_text(cfg_path.read_text(encoding="utf-8"), encoding="utf-8")
        cfg_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return {"ok": True}

    def new_campaign(self, name: str) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,40}", name or ""):
            raise ApiError("Use letters, numbers, - or _ for the campaign folder name")
        folder = paths.CAMPAIGNS_DIR / name
        if folder.exists():
            raise ApiError("That folder already exists")
        folder.mkdir(parents=True)
        (folder / "campaign.json").write_text(json.dumps({
            "name": name, "caption": "", "hashtags": [], "delay_minutes": [2, 5], "headless": False,
            "accounts": [{"platform": "tiktok", "profile": f"{name}_tt", "enabled": False}],
        }, indent=2) + "\n", encoding="utf-8")
        return {"ok": True}


def make_handler(app: App):
    allowed_hosts = {f"127.0.0.1:{app.port}", f"localhost:{app.port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    class Handler(BaseHTTPRequestHandler):
        server_version = "CampaignPoster"

        def log_message(self, fmt, *args):  # keep the terminal quiet
            return

        def _send(self, status: int, payload, ctype="application/json") -> None:
            data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text") else ""))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'unsafe-inline' 'self'; script-src 'unsafe-inline' 'self'")
            self.end_headers()
            self.wfile.write(data)

        def _guard(self, need_token: bool) -> None:
            if self.headers.get("Host") not in allowed_hosts:
                raise ApiError("Bad host", 403)
            origin = self.headers.get("Origin")
            if origin and origin not in allowed_origins:
                raise ApiError("Bad origin", 403)
            if need_token and not secrets.compare_digest(self.headers.get("X-CP-Token", ""), app.token):
                raise ApiError("Bad token (reload the page)", 403)

        def _json_body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1024 * 1024:
                raise ApiError("Body too large")
            try:
                return json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError as exc:
                raise ApiError("Bad JSON") from exc

        def _run(self, fn) -> None:
            try:
                self._send(200, fn())
            except ApiError as exc:
                self._send(exc.status, {"error": str(exc)})
            except ConfigError as exc:
                self._send(400, {"error": str(exc)})
            except Exception as exc:  # last resort: tell the page, keep serving
                self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            try:
                if url.path == "/":
                    self._guard(False)
                    html = INDEX_HTML.read_text(encoding="utf-8").replace("__CP_TOKEN__", app.token)
                    return self._send(200, html.encode(), "text/html")
                if url.path == "/api/ping":
                    self._guard(False)
                    return self._send(200, {"app": APP_ID})
                self._guard(True)
            except ApiError as exc:
                return self._send(exc.status, {"error": str(exc)})
            if url.path == "/api/state":
                return self._run(app.state)
            if url.path == "/api/login-log":
                def log():
                    key = parse_qs(url.query).get("key", [""])[0]
                    platform, profile = parse_account_key(key)
                    f = paths.LOGS_DIR / f"login-{platform}-{profile}.log"
                    return {"log": f.read_text(encoding="utf-8")[-3000:] if f.exists() else ""}
                return self._run(log)
            self._send(404, {"error": "Not found"})

        def do_POST(self):  # noqa: N802
            url = urlparse(self.path)
            try:
                self._guard(True)
            except ApiError as exc:
                return self._send(exc.status, {"error": str(exc)})
            routes = {
                "/api/check": lambda: self._check(self._json_body()),
                "/api/login": lambda: (lambda b: app.start_login(b.get("key", ""), bool(b.get("api"))))(self._json_body()),
                "/api/post": lambda: app.start_post(self._json_body()),
                "/api/cancel": lambda: (app.cancel.set(), {"ok": True})[1],
                "/api/discard": lambda: app.discard(*(lambda b: (b.get("campaign", ""), b.get("file", "")))(self._json_body())),
                "/api/watcher": lambda: (lambda b: app.watcher_action(b.get("action", ""), bool(b.get("dry_run"))))(self._json_body()),
                "/api/campaign/save": lambda: app.save_campaign(self._json_body()),
                "/api/campaign/new": lambda: app.new_campaign(self._json_body().get("name", "")),
                "/api/upload": lambda: (lambda q: app.save_upload(self, q.get("campaign", [""])[0], q.get("filename", [""])[0]))(
                    parse_qs(url.query)),
            }
            fn = routes.get(url.path)
            if not fn:
                return self._send(404, {"error": "Not found"})
            self._run(fn)

        def _check(self, body: dict) -> dict:
            keys = body.get("keys") or ([body["key"]] if body.get("key") else [])
            if not keys:
                raise ApiError("No account given")
            started = []
            for k in keys:
                try:
                    if app.start_check(k)["started"]:
                        started.append(k)
                except ApiError as exc:
                    if len(keys) == 1:
                        raise
                    app.set_status(k, app.load_status().get(k, {}).get("ok"), f"Skipped: {exc}")
            return {"started": started}

    return Handler


def find_running(port: int) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            return json.loads(r.read()).get("app") == APP_ID
    except Exception:  # nothing there, or something else
        return False


def serve(port: int = DEFAULT_PORT, open_browser: bool = True) -> int:
    if find_running(port):
        print(f"Campaign Poster is already running: http://127.0.0.1:{port}")
        if open_browser:
            webbrowser.open(f"http://127.0.0.1:{port}")
        return 0
    httpd = None
    for p in range(port, port + 20):
        app = App(p)
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", p), make_handler(app))
            port = p
            break
        except OSError:
            continue
    if httpd is None:
        print("Could not find a free port.")
        return 1
    url = f"http://127.0.0.1:{port}"
    print(f"Campaign Poster dashboard: {url}   (Ctrl+C to stop; this window must stay open)")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
    return 0
