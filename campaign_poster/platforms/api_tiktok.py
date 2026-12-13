"""TikTok through the official Content Posting API v2 (no browser).

Two post modes (`post_mode` under "tiktok" in config/api_credentials.json):
- "inbox" (default, works for unaudited apps): the video is uploaded straight from the Mac (FILE_UPLOAD, chunked PUT,
  no media bucket) into the account's TikTok inbox. Open the TikTok app, tap the notification, paste the caption, Post.
- "direct" (audited apps only): posts publicly with the caption. Unaudited apps are limited to private (SELF_ONLY).
Other providers (e.g. a paid posting API) can be registered with `platforms.register_tiktok_provider()`.
"""

from __future__ import annotations

import time
import urllib.parse
import webbrowser

from campaign_poster import api_auth, netio
from campaign_poster.platforms.base import Adapter, UploadJob, UploadResult

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com/v2"
TOKEN_URL = f"{API}/oauth/token/"
DEFAULT_REDIRECT = "http://localhost:8723/callback/"
MIN_CHUNK = 5 * 1024 * 1024
CHUNK = 10 * 1024 * 1024
AUTH_ERRORS = {"access_token_invalid", "scope_not_authorized", "token_not_authorized_for_specified_deployment"}
PRIVACY = {"public": "PUBLIC_TO_EVERYONE", "unlisted": "MUTUAL_FOLLOW_FRIENDS", "private": "SELF_ONLY"}


def chunk_plan(size: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count) per TikTok's rules: under 5 MB goes whole; otherwise 10 MB chunks and the
    last chunk takes the remainder."""
    if size < MIN_CHUNK:
        return size, 1
    return CHUNK, max(1, size // CHUNK)


def chunk_ranges(size: int) -> list[tuple[int, int]]:
    chunk, count = chunk_plan(size)
    out = [(i * chunk, (i + 1) * chunk - 1) for i in range(count)]
    out[-1] = (out[-1][0], size - 1)
    return out


class TikTokApiAdapter(Adapter):
    platform = "tiktok"
    mode = "api"

    def __init__(self, post_mode: str | None = None, *, clock=time.time, sleep=time.sleep, poll_s: float = 3.0,
                 timeout_s: float = 300.0):
        self._post_mode = post_mode
        self.clock, self.sleep, self.poll_s, self.timeout_s = clock, sleep, poll_s, timeout_s

    @property
    def post_mode(self) -> str:
        return self._post_mode or api_auth.load_credentials("tiktok").get("post_mode", "inbox")

    @property
    def login_hint(self) -> str:
        return "run `campaign-poster login tiktok:<profile> --api`"

    def scopes(self) -> str:
        return "user.info.basic,video.upload" + (",video.publish" if self.post_mode == "direct" else "")

    # ----- tokens -----
    def has_session(self, profile: str) -> bool:
        return api_auth.has_token("tiktok", profile)

    def _save(self, profile: str, data: dict, old: dict | None = None) -> dict:
        tok = {**(old or {}), "access_token": data["access_token"],
               "refresh_token": data.get("refresh_token", (old or {}).get("refresh_token")),
               "expires_at": self.clock() + float(data.get("expires_in", 86400)),
               "refresh_expires_at": self.clock() + float(data.get("refresh_expires_in", 365 * 86400)),
               "open_id": data.get("open_id", (old or {}).get("open_id")), "scope": data.get("scope", (old or {}).get("scope", ""))}
        api_auth.save_token("tiktok", profile, tok)
        return tok

    def access_token(self, profile: str) -> str:
        tok = api_auth.load_token("tiktok", profile)
        if not tok or not tok.get("access_token"):
            raise api_auth.NeedsLogin(f"no TikTok API login for tiktok:{profile}")
        if float(tok.get("expires_at", 0)) - 60 > self.clock():
            return tok["access_token"]
        if not tok.get("refresh_token") or float(tok.get("refresh_expires_at", 0)) < self.clock():
            raise api_auth.NeedsLogin("TikTok login expired; log in again")
        creds = api_auth.require("tiktok", "client_key", "client_secret")
        try:
            r = netio.request("POST", TOKEN_URL, timeout=30, form={
                "client_key": creds["client_key"], "client_secret": creds["client_secret"],
                "grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
        except netio.NetError as exc:
            raise api_auth.TransientError(f"token refresh: {exc}") from None
        data = r.json()
        if "access_token" not in data:
            if data.get("error") in ("invalid_grant", "invalid_request") or r.status in (400, 401):
                raise api_auth.NeedsLogin(f"TikTok login was revoked or expired ({data.get('error', r.status)}); log in again")
            raise api_auth.TransientError(f"token refresh failed: HTTP {r.status} {data.get('error', '')}")
        return self._save(profile, data, tok)["access_token"]

    # ----- login / check -----
    def login(self, profile: str, *, open_url=webbrowser.open, **_kw) -> bool:
        creds = api_auth.require("tiktok", "client_key", "client_secret")
        redirect = creds.get("redirect_uri") or DEFAULT_REDIRECT
        u = urllib.parse.urlparse(redirect)
        verifier, challenge = api_auth.pkce_pair(hex_digest=True)

        def auth_url(redirect_uri: str, state: str) -> str:
            return AUTH_URL + "?" + urllib.parse.urlencode({
                "client_key": creds["client_key"], "scope": self.scopes(), "response_type": "code",
                "redirect_uri": redirect_uri, "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})

        try:
            code, redirect_uri = api_auth.loopback_code(auth_url, port=u.port or 80, host_name=u.hostname or "localhost",
                                                        path=u.path or "/", open_url=open_url)
            r = netio.request("POST", TOKEN_URL, timeout=30, form={
                "client_key": creds["client_key"], "client_secret": creds["client_secret"], "code": code,
                "grant_type": "authorization_code", "redirect_uri": redirect_uri, "code_verifier": verifier})
        except (api_auth.NeedsLogin, netio.NetError) as exc:
            print(f"TikTok login did not finish: {exc}")
            return False
        data = r.json()
        if "access_token" not in data:
            print(f"TikTok login failed: HTTP {r.status} {data.get('error', '')} {data.get('error_description', '')}".strip())
            return False
        self._save(profile, data)
        name = self.display_name(profile)
        print(f"Saved the TikTok API login for tiktok:{profile}" + (f" ({name})" if name else "")
              + f", post mode: {self.post_mode}")
        return True

    def display_name(self, profile: str) -> str | None:
        try:
            r = netio.request("GET", f"{API}/user/info/", params={"fields": "open_id,display_name"}, timeout=30,
                              headers={"Authorization": f"Bearer {self.access_token(profile)}"})
        except (api_auth.NeedsLogin, api_auth.TransientError, api_auth.MissingCredentials, netio.NetError):
            return None
        user = (r.json().get("data") or {}).get("user") or {}
        return user.get("display_name") if r.ok else None

    def check(self, profile: str) -> bool:
        return self.display_name(profile) is not None

    # ----- upload -----
    def _post(self, path: str, token: str, body: dict) -> tuple[int, dict, dict]:
        r = netio.request("POST", f"{API}/{path}", json=body, timeout=60, headers={"Authorization": f"Bearer {token}"})
        data = r.json()
        return r.status, data.get("data") or {}, data.get("error") or {}

    def upload(self, job: UploadJob) -> UploadResult:
        hint = self.login_hint.replace("<profile>", job.profile)
        try:
            token = self.access_token(job.profile)
        except api_auth.NeedsLogin as exc:
            return UploadResult("needs_login", None, f"{exc}: {hint}")
        except (api_auth.TransientError, api_auth.MissingCredentials) as exc:
            return UploadResult("failed", None, str(exc))
        size = job.video.stat().st_size
        chunk, count = chunk_plan(size)
        source = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}
        mode = self.post_mode
        try:
            if mode == "direct":
                status, info, err = self._post("post/publish/creator_info/query/", token, {})
                if err.get("code") in AUTH_ERRORS:
                    return UploadResult("needs_login", None, f"TikTok rejected the token ({err.get('code')}): {hint}")
                want = PRIVACY.get(job.visibility, "PUBLIC_TO_EVERYONE")
                allowed = info.get("privacy_level_options") or []
                if allowed and want not in allowed:
                    return UploadResult("failed", None, f"this TikTok app may only post as {', '.join(allowed)} (unaudited "
                                                        "apps are private-only); use post_mode \"inbox\" instead")
                body = {"post_info": {"title": job.full_caption[:2200], "privacy_level": want},
                        "source_info": source}
                status, data, err = self._post("post/publish/video/init/", token, body)
            else:
                status, data, err = self._post("post/publish/inbox/video/init/", token, {"source_info": source})
        except netio.NetError as exc:
            return UploadResult("failed", None, f"could not start the upload: {exc}")
        if err.get("code") in AUTH_ERRORS or status == 401:
            return UploadResult("needs_login", None, f"TikTok rejected the token ({err.get('code', status)}): {hint}")
        if err.get("code", "ok") != "ok" or not data.get("upload_url"):
            return UploadResult("failed", None, f"TikTok refused the upload: {err.get('code', status)} {err.get('message', '')}"[:400])
        publish_id, upload_url = data["publish_id"], data["upload_url"]

        ranges = chunk_ranges(size)
        with open(job.video, "rb") as fh:
            for i, (start, end) in enumerate(ranges):
                last = i == len(ranges) - 1
                fh.seek(start)
                part = fh.read(end - start + 1)
                try:
                    r = netio.request("PUT", upload_url, data=part, timeout=300, headers={
                        "Content-Type": "video/mp4", "Content-Length": str(len(part)),
                        "Content-Range": f"bytes {start}-{end}/{size}"})
                except netio.NetError as exc:
                    if last:
                        return UploadResult("unknown", None, f"lost the connection on the last chunk ({exc}); check the "
                                                             "TikTok app before posting again", extra={"publish_id": publish_id})
                    return UploadResult("failed", None, f"upload interrupted ({exc}); nothing was posted")
                if r.status not in (200, 201, 206):
                    return UploadResult("unknown" if last else "failed", None, f"chunk {i + 1}/{len(ranges)} refused: HTTP {r.status}",
                                        extra={"publish_id": publish_id})
        return self._finish(job, token, publish_id, mode)

    def _finish(self, job: UploadJob, token: str, publish_id: str, mode: str) -> UploadResult:
        done = {"SEND_TO_USER_INBOX", "PUBLISH_COMPLETE", "FAILED"}
        last: dict = {}
        deadline = self.clock() + self.timeout_s
        while True:
            try:
                _s, data, _e = self._post("post/publish/status/fetch/", token, {"publish_id": publish_id})
                last = data or last
            except netio.NetError:
                pass
            if last.get("status") in done or self.clock() >= deadline:
                break
            self.sleep(self.poll_s)
        st = last.get("status")
        extra = {"publish_id": publish_id, "caption": job.full_caption}
        if st == "FAILED":
            return UploadResult("failed", None, f"TikTok couldn't process the video: {last.get('fail_reason', 'unknown reason')}",
                                extra=extra)
        if mode != "direct":
            if st == "SEND_TO_USER_INBOX":
                return UploadResult("submitted", None, "in your TikTok inbox: open the TikTok app, tap the upload "
                                                       "notification, paste the caption and Post", extra=extra)
            return UploadResult("processing", None, f"uploaded; TikTok is still processing it ({st or 'no status yet'}). It "
                                                    "will appear in your TikTok inbox", extra=extra)
        if st == "PUBLISH_COMPLETE":
            ids = last.get("publicaly_available_post_id") or last.get("publicly_available_post_id") or []
            tok = api_auth.load_token("tiktok", job.profile) or {}
            user = tok.get("username")
            url = f"https://www.tiktok.com/@{user}/video/{ids[0]}" if ids and user else None
            return UploadResult("published", url, "" if url else f"published (post id {ids[0] if ids else '?'})", extra=extra)
        return UploadResult("processing", None, f"uploaded; TikTok is still processing it ({st or 'no status yet'})", extra=extra)
