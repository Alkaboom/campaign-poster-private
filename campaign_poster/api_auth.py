"""Official-API credentials and per-account OAuth tokens.

- App credentials (client IDs/secrets, R2 keys) live in config/api_credentials.json (git-ignored); any field can be
  overridden with an environment variable CP_<SECTION>_<FIELD>, e.g. CP_YOUTUBE_CLIENT_SECRET.
- One token file per account: tokens/<platform>_<profile>.json, written with 0600 permissions.
- Nothing here ever prints a token or secret. `redact()` scrubs any that are known from text before it's logged.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable

from campaign_poster import paths

SECTIONS: dict[str, tuple[str, ...]] = {
    "youtube": ("client_id", "client_secret"),
    "meta": ("app_id", "app_secret", "graph_version", "redirect_uri"),
    "r2": ("account_id", "access_key_id", "secret_access_key", "bucket", "endpoint", "public_base_url", "region"),
    "tiktok": ("client_key", "client_secret", "post_mode", "redirect_uri"),
}
SECRET_KEYS = ("access_token", "refresh_token", "client_secret", "app_secret", "secret_access_key", "page_access_token")
_known: set[str] = set()
_known_lock = threading.Lock()


class MissingCredentials(Exception):
    pass


class NeedsLogin(Exception):
    """No usable token for this account (missing, revoked or expired beyond refresh)."""


class TransientError(Exception):
    """Something that may work on a retry (network blip, 5xx)."""


# ---------- secrets hygiene ----------
def remember_secret(value) -> None:
    if isinstance(value, str) and len(value) >= 8:
        with _known_lock:
            _known.add(value)


def _remember_all(data: dict) -> None:
    for k, v in data.items():
        if k in SECRET_KEYS:
            remember_secret(v)


def redact(text: str) -> str:
    with _known_lock:
        known = sorted(_known, key=len, reverse=True)
    for s in known:
        text = text.replace(s, "***")
    return text


def _write_private(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ---------- app credentials ----------
def load_credentials(section: str) -> dict:
    data: dict = {}
    f = paths.API_CREDENTIALS
    if f.exists():
        try:
            raw = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise MissingCredentials(f"{f.name} is not valid JSON (line {exc.lineno})") from None
        data = dict(raw.get(section) or {})
    for field in SECTIONS.get(section, ()):
        env = os.environ.get(f"CP_{section.upper()}_{field.upper()}")
        if env:
            data[field] = env
    _remember_all(data)
    return {k: v for k, v in data.items() if v not in (None, "")}


def require(section: str, *fields: str) -> dict:
    creds = load_credentials(section)
    missing = [f for f in fields if not creds.get(f)]
    if missing:
        raise MissingCredentials(
            f"{section} API isn't set up: add {', '.join(missing)} under \"{section}\" in config/api_credentials.json "
            f"(see config/api_credentials.example.json and docs/API_SETUP.md)")
    return creds


def credentials_configured(section: str) -> bool:
    need = {"youtube": ("client_id", "client_secret"), "meta": ("app_id", "app_secret"),
            "r2": ("access_key_id", "secret_access_key", "bucket"), "tiktok": ("client_key", "client_secret")}[section]
    try:
        creds = load_credentials(section)
    except MissingCredentials:
        return False
    return all(creds.get(f) for f in need)


# ---------- per-account tokens ----------
def token_path(platform: str, profile: str) -> Path:
    return paths.TOKENS_DIR / f"{platform}_{profile}.json"


def has_token(platform: str, profile: str) -> bool:
    return token_path(platform, profile).is_file()


def load_token(platform: str, profile: str) -> dict | None:
    p = token_path(platform, profile)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    _remember_all(data)
    return data


def save_token(platform: str, profile: str, data: dict) -> Path:
    data = {**data, "saved_at": int(time.time())}
    _remember_all(data)
    p = token_path(platform, profile)
    _write_private(p, data)
    return p


def delete_token(platform: str, profile: str) -> None:
    token_path(platform, profile).unlink(missing_ok=True)


# ---------- OAuth helpers ----------
def pkce_pair(hex_digest: bool = False) -> tuple[str, str]:
    """(verifier, challenge). Google uses base64url(SHA256); TikTok's desktop flow uses hex(SHA256)."""
    verifier = secrets.token_urlsafe(48)[:64]
    digest = hashlib.sha256(verifier.encode("ascii"))
    challenge = digest.hexdigest() if hex_digest else base64.urlsafe_b64encode(digest.digest()).rstrip(b"=").decode()
    return verifier, challenge


def loopback_code(build_auth_url: Callable[[str, str], str], *, port: int = 0, host_name: str = "127.0.0.1",
                  path: str = "/callback/", open_url: Callable[[str], object] = webbrowser.open,
                  timeout_s: float = 300.0) -> tuple[str, str]:
    """Run a one-shot local web server, send the user to the consent page, wait for ?code=.

    build_auth_url(redirect_uri, state) returns the provider's consent URL. Returns (code, redirect_uri).
    port=0 picks a free port (fine for Google; Meta/TikTok need the exact registered redirect URI).
    """
    got: dict = {}
    state = secrets.token_urlsafe(16)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            url = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(url.query)
            if url.path.rstrip("/") != path.rstrip("/"):
                self.send_response(404)
                self.end_headers()
                return
            if q.get("state", [""])[0] != state:
                got["error"] = "state mismatch (ignored a request that didn't come from this login)"
            elif "code" in q:
                got["code"] = q["code"][0]
            else:
                got["error"] = q.get("error_description", q.get("error", ["login was cancelled"]))[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Logged in. You can close this tab." if "code" in got else "Login did not finish. You can close this tab."
            self.wfile.write(f"<html><body style='font-family:sans-serif'><h3>{msg}</h3></body></html>".encode())

        def log_message(self, *_a):  # keep codes out of the terminal
            pass

    server = HTTPServer(("127.0.0.1", port), Handler)
    server.timeout = 1.0
    redirect_uri = f"http://{host_name}:{server.server_address[1]}{path}"
    try:
        url = build_auth_url(redirect_uri, state)
        print("Opening the consent page in your browser. If it doesn't open, paste this into a browser:")
        print(url)
        open_url(url)
        deadline = time.monotonic() + timeout_s
        while "code" not in got and "error" not in got and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if "code" in got:
        return got["code"], redirect_uri
    raise NeedsLogin(got.get("error", "timed out waiting for the browser login"))
