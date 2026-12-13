"""Facebook Page videos through the official Graph API. Meta's API only supports Pages, never personal profiles.

Flow: upload the MP4 to the temporary media bucket (R2) -> POST /{page_id}/videos with file_url + description ->
wait until Facebook has fetched the file -> delete the temporary file (always) -> read the permalink.
"""

from __future__ import annotations

from campaign_poster import api_auth, media_host, netio
from campaign_poster.platforms import api_meta
from campaign_poster.platforms.api_instagram import InstagramApiAdapter
from campaign_poster.platforms.api_meta import GraphError
from campaign_poster.platforms.base import UploadJob, UploadResult

PERSONAL_PROFILE_NOTE = ("Meta's API only supports Facebook Pages, not personal profiles. Use platform facebook_page "
                         "with a Page you manage, or keep this account in browser mode.")


def _fetched(d: dict) -> bool:
    s = (d or {}).get("status") or {}
    up = (s.get("uploading_phase") or {}).get("status")
    return s.get("video_status") in ("ready", "error") or up in ("complete", "error")


class FacebookPageApiAdapter(InstagramApiAdapter):
    platform = "facebook_page"
    token_platform = "facebook_page"

    def _check_path(self, tok: dict) -> str:
        return tok["page_id"]

    def upload(self, job: UploadJob) -> UploadResult:
        tok, bad = self._token(job)
        if bad:
            return bad
        try:
            host = self.host_factory()
        except api_auth.MissingCredentials as exc:
            return UploadResult("failed", None, str(exc))
        token, page_id = tok["access_token"], tok["page_id"]
        stage, video_id, status = "upload", None, None
        try:
            with host.temporary(job.video) as video_url:
                stage = "publish"  # from here on the post may exist: never auto-retry
                video_id = api_meta.call("POST", f"{page_id}/videos", token, timeout=300, form={
                    "file_url": video_url, "description": job.full_caption[:5000], "published": "true"})["id"]
                stage = "processing"
                status = api_meta.wait_for(
                    lambda: api_meta.call("GET", video_id, token, params={"fields": "status,permalink_url"}, timeout=30),
                    _fetched, timeout_s=self.timeout_s, poll_s=self.poll_s, sleep=self.sleep, clock=self.clock)
        except media_host.MediaHostError as exc:
            return UploadResult("failed", None, str(exc))
        except (GraphError, netio.NetError, KeyError) as exc:
            if stage == "processing" and video_id:
                return UploadResult("processing", None, f"posted (video id {video_id}); status check failed: {exc}"[:400])
            return self._graph_fail(exc, job, after_publish=stage == "publish")
        st = (status or {}).get("status") or {}
        if st.get("video_status") == "error":
            return UploadResult("failed", None, f"Facebook couldn't process the video (id {video_id}): "
                                                f"{api_meta.describe(st.get('processing_phase'))}")
        link = (status or {}).get("permalink_url")
        if link and link.startswith("/"):
            link = "https://www.facebook.com" + link
        if status is None or st.get("video_status") != "ready":
            return UploadResult("processing", link, f"Facebook is still processing it (video id {video_id})",
                                extra={"video_id": video_id})
        return UploadResult("published", link, "", extra={"video_id": video_id})
