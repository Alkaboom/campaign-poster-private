"""Instagram Reels through the official Instagram Graph API (Business/Creator accounts linked to a Facebook Page).

Flow: upload the MP4 to the temporary media bucket (R2) -> create a REELS container from its URL -> poll until
FINISHED -> media_publish -> read the permalink -> delete the temporary file (always, even on failure).
"""

from __future__ import annotations

import time
import webbrowser

from campaign_poster import api_auth, media_host, netio
from campaign_poster.platforms import api_meta
from campaign_poster.platforms.api_meta import GraphError
from campaign_poster.platforms.base import Adapter, UploadJob, UploadResult


class InstagramApiAdapter(Adapter):
    platform = "instagram"
    mode = "api"
    token_platform = "instagram"

    def __init__(self, host_factory=None, sleep=time.sleep, clock=time.monotonic, poll_s: float = 5.0,
                 timeout_s: float = 600.0):
        self.host_factory = host_factory or media_host.S3MediaHost.from_credentials
        self.sleep, self.clock, self.poll_s, self.timeout_s = sleep, clock, poll_s, timeout_s

    @property
    def login_hint(self) -> str:
        return f"run `campaign-poster login {self.token_platform}:<profile> --api`"

    def has_session(self, profile: str) -> bool:
        return api_auth.has_token(self.token_platform, profile)

    def login(self, profile: str, *, page: str | None = None, paste_token: bool = False, open_url=webbrowser.open, **_kw) -> bool:
        return api_meta.meta_login(self.token_platform, profile, page=page, paste_token=paste_token, open_url=open_url)

    def check(self, profile: str) -> bool:
        tok = api_auth.load_token(self.token_platform, profile)
        if not tok:
            return False
        try:
            api_meta.call("GET", self._check_path(tok), tok["access_token"], params={"fields": "id"}, timeout=30)
            return True
        except (GraphError, netio.NetError, KeyError):
            return False

    def _check_path(self, tok: dict) -> str:
        return tok["ig_user_id"]

    def _token(self, job: UploadJob) -> tuple[dict | None, UploadResult | None]:
        tok = api_auth.load_token(self.token_platform, job.profile)
        if not tok or not tok.get("access_token"):
            return None, UploadResult("needs_login", None, f"no API login for {self.token_platform}:{job.profile}: "
                                                           f"{self.login_hint.replace('<profile>', job.profile)}")
        return tok, None

    def _graph_fail(self, exc: Exception, job: UploadJob, *, after_publish: bool) -> UploadResult:
        if isinstance(exc, GraphError) and exc.auth:
            return UploadResult("needs_login" if not after_publish else "unknown", None,
                                f"Meta rejected the token ({exc}): {self.login_hint.replace('<profile>', job.profile)}")
        if after_publish and (isinstance(exc, netio.NetError) or getattr(exc, "server_side", False)):
            return UploadResult("unknown", None, f"no clear answer from Meta while publishing ({exc}); check the account "
                                                 "before posting again")
        return UploadResult("failed", None, str(exc)[:400])

    def upload(self, job: UploadJob) -> UploadResult:
        tok, bad = self._token(job)
        if bad:
            return bad
        try:
            host = self.host_factory()
        except api_auth.MissingCredentials as exc:
            return UploadResult("failed", None, str(exc))
        token, ig = tok["access_token"], tok["ig_user_id"]
        stage = "upload"
        try:
            with host.temporary(job.video) as video_url:
                stage = "container"
                c = api_meta.call("POST", f"{ig}/media", token, form={
                    "media_type": "REELS", "video_url": video_url, "caption": job.full_caption[:2200],
                    "share_to_feed": "true"})
                cid = c["id"]
                stage = "processing"
                st = api_meta.wait_for(
                    lambda: api_meta.call("GET", cid, token, params={"fields": "status_code,status"}, timeout=30),
                    lambda d: d.get("status_code") in ("FINISHED", "ERROR", "EXPIRED"),
                    timeout_s=self.timeout_s, poll_s=self.poll_s, sleep=self.sleep, clock=self.clock)
                if st is None:
                    return UploadResult("failed", None, f"Instagram was still processing the video after {int(self.timeout_s)}s; "
                                                        "nothing was published")
                if st.get("status_code") != "FINISHED":
                    return UploadResult("failed", None, f"Instagram couldn't process the video: {st.get('status_code')} "
                                                        f"{st.get('status', '')}".strip()[:400])
                stage = "publish"
                media_id = api_meta.call("POST", f"{ig}/media_publish", token, form={"creation_id": cid})["id"]
        except media_host.MediaHostError as exc:
            return UploadResult("failed", None, str(exc))
        except (GraphError, netio.NetError, KeyError) as exc:
            return self._graph_fail(exc, job, after_publish=stage == "publish")
        link = None
        try:
            link = api_meta.call("GET", media_id, token, params={"fields": "permalink"}, timeout=30).get("permalink")
        except (GraphError, netio.NetError):
            pass
        return UploadResult("published", link, "" if link else f"published (media id {media_id}); permalink not available yet",
                            extra={"media_id": media_id})
