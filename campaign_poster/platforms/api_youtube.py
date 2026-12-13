"""YouTube Shorts through the official YouTube Data API v3 (no browser).

Login: `campaign-poster login youtube:<profile> --api` runs Google's loopback OAuth flow and saves a refresh token.
Upload: resumable `videos.insert` in 8 MB chunks. A dropped connection before the last chunk is `failed` (safe to
retry, nothing is live); a problem while finishing the last chunk is `unknown` (it may be live, never retried).
"""

from __future__ import annotations

import re
import time
import urllib.parse
import webbrowser

from campaign_poster import api_auth, netio
from campaign_poster.platforms.base import Adapter, UploadJob, UploadResult

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
API_URL = "https://www.googleapis.com/youtube/v3"
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
CHUNK = 8 * 1024 * 1024  # must be a multiple of 256 KiB
MAX_RESUMES = 3


def _err(r: netio.Response) -> str:
    data = r.json()
    e = data.get("error")
    if isinstance(e, dict):
        reason = ((e.get("errors") or [{}])[0] or {}).get("reason", "")
        return api_auth.redact(f"HTTP {r.status} {reason}: {e.get('message', '')}".strip())[:300]
    if isinstance(e, str):
        return api_auth.redact(f"HTTP {r.status} {e}: {data.get('error_description', '')}")[:300]
    return f"HTTP {r.status}"


def clean_text(s: str, limit: int) -> str:
    return re.sub(r"[<>]", "", s or "").strip()[:limit]


def video_metadata(job: UploadJob) -> dict:
    title = clean_text(job.title, 100) or job.video.stem[:100]
    desc = clean_text(job.full_caption, 4900)
    if "#shorts" not in (title + " " + desc).lower():
        desc = (desc + "\n\n#Shorts").strip()
    tags = [clean_text(t, 100) for t in job.hashtags if t.strip()][:30]
    return {
        "snippet": {"title": title, "description": desc, "tags": tags, "categoryId": "22"},
        "status": {"privacyStatus": job.visibility or "public", "selfDeclaredMadeForKids": False},
    }


class YouTubeApiAdapter(Adapter):
    platform = "youtube"
    mode = "api"

    def __init__(self, clock=time.time, sleep=time.sleep):
        self.clock, self.sleep = clock, sleep

    @property
    def login_hint(self) -> str:
        return "run `campaign-poster login youtube:<profile> --api`"

    # ----- tokens -----
    def has_session(self, profile: str) -> bool:
        return api_auth.has_token("youtube", profile)

    def access_token(self, profile: str) -> str:
        tok = api_auth.load_token("youtube", profile)
        if not tok or not tok.get("refresh_token") and not tok.get("access_token"):
            raise api_auth.NeedsLogin(f"no YouTube API login for youtube:{profile}")
        if tok.get("access_token") and float(tok.get("expires_at", 0)) - 60 > self.clock():
            return tok["access_token"]
        if not tok.get("refresh_token"):
            raise api_auth.NeedsLogin("YouTube token expired and there's no refresh token; log in again")
        creds = api_auth.require("youtube", "client_id", "client_secret")
        try:
            r = netio.request("POST", TOKEN_URL, timeout=30, form={
                "client_id": creds["client_id"], "client_secret": creds["client_secret"],
                "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"})
        except netio.NetError as exc:
            raise api_auth.TransientError(f"token refresh: {exc}") from None
        data = r.json()
        if r.status in (400, 401) and data.get("error") in ("invalid_grant", "unauthorized_client", "invalid_client"):
            raise api_auth.NeedsLogin(f"YouTube login was revoked or expired ({data.get('error')}); log in again")
        if not r.ok or "access_token" not in data:
            raise api_auth.TransientError(f"token refresh failed: {_err(r)}")
        tok.update(access_token=data["access_token"], expires_at=self.clock() + float(data.get("expires_in", 3600)))
        api_auth.save_token("youtube", profile, tok)
        return tok["access_token"]

    # ----- login / check -----
    def login(self, profile: str, *, open_url=webbrowser.open, **_kw) -> bool:
        creds = api_auth.require("youtube", "client_id", "client_secret")
        verifier, challenge = api_auth.pkce_pair()

        def auth_url(redirect: str, state: str) -> str:
            return AUTH_URL + "?" + urllib.parse.urlencode({
                "client_id": creds["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
                "access_type": "offline", "prompt": "consent", "state": state,
                "code_challenge": challenge, "code_challenge_method": "S256"})

        try:
            code, redirect = api_auth.loopback_code(auth_url, open_url=open_url)
            r = netio.request("POST", TOKEN_URL, timeout=30, form={
                "code": code, "client_id": creds["client_id"], "client_secret": creds["client_secret"],
                "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier})
        except (api_auth.NeedsLogin, netio.NetError) as exc:
            print(f"YouTube login did not finish: {exc}")
            return False
        data = r.json()
        if not r.ok or not data.get("refresh_token"):
            print(f"YouTube login failed: {_err(r)}")
            return False
        api_auth.save_token("youtube", profile, {
            "access_token": data["access_token"], "refresh_token": data["refresh_token"],
            "expires_at": self.clock() + float(data.get("expires_in", 3600)), "scope": data.get("scope", "")})
        name = self.channel_title(profile)
        print(f"Saved the YouTube API login for youtube:{profile}" + (f" (channel: {name})" if name else ""))
        return True

    def channel_title(self, profile: str) -> str | None:
        try:
            r = netio.request("GET", f"{API_URL}/channels", params={"part": "snippet", "mine": "true"}, timeout=30,
                              headers={"Authorization": f"Bearer {self.access_token(profile)}"})
        except (api_auth.NeedsLogin, api_auth.TransientError, api_auth.MissingCredentials, netio.NetError):
            return None
        items = r.json().get("items") or []
        return items[0]["snippet"]["title"] if r.ok and items else None

    def check(self, profile: str) -> bool:
        return self.channel_title(profile) is not None

    # ----- upload -----
    def upload(self, job: UploadJob) -> UploadResult:
        try:
            token = self.access_token(job.profile)
        except api_auth.NeedsLogin as exc:
            return UploadResult("needs_login", None, f"{exc}: {self.login_hint.replace('<profile>', job.profile)}")
        except api_auth.MissingCredentials as exc:
            return UploadResult("failed", None, str(exc))
        except api_auth.TransientError as exc:
            return UploadResult("failed", None, str(exc))
        auth = {"Authorization": f"Bearer {token}"}
        meta = video_metadata(job)
        size = job.video.stat().st_size
        try:
            r = netio.request("POST", UPLOAD_URL, params={"uploadType": "resumable", "part": "snippet,status"}, json=meta,
                              headers={**auth, "X-Upload-Content-Type": "video/*", "X-Upload-Content-Length": str(size)},
                              timeout=60)
        except netio.NetError as exc:
            return UploadResult("failed", None, f"could not start the upload: {exc}")
        if r.status == 401:
            return UploadResult("needs_login", None, f"YouTube rejected the token: {self.login_hint.replace('<profile>', job.profile)}")
        if not r.ok or not r.headers.get("location"):
            return UploadResult("failed", None, f"could not start the upload: {_err(r)}")
        session = r.headers["location"]
        return self._send(job, session, size, auth, meta)

    def _send(self, job: UploadJob, session: str, size: int, auth: dict, meta: dict) -> UploadResult:
        offset, problems, sent_last, why = 0, 0, False, ""
        with open(job.video, "rb") as fh:
            while True:
                fh.seek(offset)
                chunk = fh.read(CHUNK)
                end = offset + len(chunk) - 1
                last = end >= size - 1
                sent_last = sent_last or last
                try:
                    r = netio.request("PUT", session, data=chunk, timeout=300, headers={
                        **auth, "Content-Length": str(len(chunk)), "Content-Range": f"bytes {offset}-{end}/{size}"})
                except netio.NetError as exc:
                    r = None
                    why = str(exc)
                if r is not None and r.status in (200, 201):
                    return self._done(r, meta)
                if r is not None and r.status == 308:
                    offset = self._next_offset(r)
                    continue
                if r is not None and r.status not in (500, 502, 503, 504):
                    if r.status == 401:
                        return UploadResult("needs_login" if not sent_last else "unknown", None,
                                            f"token rejected mid-upload: {_err(r)}")
                    return UploadResult("unknown" if sent_last else "failed", None, f"upload stopped: {_err(r)}")
                # 5xx or dropped connection: ask the server how much it has, then resume
                why = why if r is None else f"HTTP {r.status}"
                problems += 1
                if problems > MAX_RESUMES:
                    break
                self.sleep(min(2 ** problems, 10))
                try:
                    q = netio.request("PUT", session, data=b"", timeout=60,
                                      headers={**auth, "Content-Length": "0", "Content-Range": f"bytes */{size}"})
                except netio.NetError:
                    continue
                if q.status in (200, 201):
                    return self._done(q, meta)
                if q.status == 308:
                    offset = self._next_offset(q)
                    continue
                break
        if sent_last:
            return UploadResult("unknown", None, f"lost the connection while finishing the upload ({why}); "
                                                 "check YouTube Studio before posting again")
        return UploadResult("failed", None, f"upload interrupted ({why}); nothing was published")

    @staticmethod
    def _next_offset(r: netio.Response) -> int:
        rng = r.headers.get("range", "")
        return int(rng.rsplit("-", 1)[1]) + 1 if "-" in rng else 0

    @staticmethod
    def _done(r: netio.Response, meta: dict) -> UploadResult:
        data = r.json()
        vid = data.get("id")
        if not vid:
            return UploadResult("unknown", None, "YouTube answered without a video id; check YouTube Studio")
        url = f"https://www.youtube.com/shorts/{vid}"
        wanted = meta["status"]["privacyStatus"]
        got = (data.get("status") or {}).get("privacyStatus", wanted)
        if got != wanted:
            return UploadResult("submitted", url, f"uploaded, but YouTube set it to {got} (asked for {wanted}). Unverified "
                                                  "Google Cloud projects can be locked to private until the YouTube API "
                                                  "audit; see docs/API_SETUP.md", extra={"video_id": vid})
        return UploadResult("published", url, "", extra={"video_id": vid})
