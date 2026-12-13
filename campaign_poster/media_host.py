"""A temporary public home for a video, for APIs that fetch the file from a URL (Meta Graph API).

Uploads the MP4 to Cloudflare R2 (or any S3-compatible bucket) with an AWS SigV4 presigned PUT, hands out a URL
(the bucket's public base URL if set, else a presigned GET valid for an hour), and deletes the object afterwards.
Standard library only, no boto3.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from campaign_poster import api_auth, netio


class MediaHostError(Exception):
    pass


def _quote(s: str, safe: str = "-_.~") -> str:
    return urllib.parse.quote(s, safe=safe)


def presign_url(method: str, host: str, path: str, *, region: str, access_key: str, secret_key: str,
                expires: int = 3600, now: _dt.datetime | None = None, scheme: str = "https", service: str = "s3") -> str:
    """AWS Signature V4 query-string presign (UNSIGNED-PAYLOAD, only the host header signed)."""
    now = now or _dt.datetime.now(_dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = now.strftime("%Y%m%d")
    scope = f"{day}/{region}/{service}/aws4_request"
    canonical_uri = _quote(path, safe="/-_.~")
    query = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{access_key}/{scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(expires),
        "X-Amz-SignedHeaders": "host",
    }
    canonical_query = "&".join(f"{_quote(k)}={_quote(v)}" for k, v in sorted(query.items()))
    canonical_request = "\n".join([method, canonical_uri, canonical_query, f"host:{host}", "", "host", "UNSIGNED-PAYLOAD"])
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest()])

    def h(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k = h(h(h(h(("AWS4" + secret_key).encode(), day), region), service), "aws4_request")
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"{scheme}://{host}{canonical_uri}?{canonical_query}&X-Amz-Signature={signature}"


@dataclass
class S3Config:
    endpoint: str  # https://<account_id>.r2.cloudflarestorage.com
    bucket: str
    access_key_id: str
    secret_access_key: str
    region: str = "auto"
    public_base_url: str | None = None  # e.g. https://pub-xxxx.r2.dev (optional)
    prefix: str = "campaign-poster-tmp/"
    url_ttl_s: int = 3600

    @classmethod
    def from_credentials(cls) -> S3Config:
        c = api_auth.require("r2", "access_key_id", "secret_access_key", "bucket")
        endpoint = c.get("endpoint") or (f"https://{c['account_id']}.r2.cloudflarestorage.com" if c.get("account_id") else "")
        if not endpoint:
            raise api_auth.MissingCredentials("r2 API isn't set up: add account_id (or endpoint) under \"r2\" in "
                                              "config/api_credentials.json")
        return cls(endpoint=endpoint.rstrip("/"), bucket=c["bucket"], access_key_id=c["access_key_id"],
                   secret_access_key=c["secret_access_key"], region=c.get("region", "auto"),
                   public_base_url=(c.get("public_base_url") or "").rstrip("/") or None)


class S3MediaHost:
    def __init__(self, cfg: S3Config, *, now=None):
        self.cfg = cfg
        self._now = now  # callable returning an aware datetime (tests)
        u = urllib.parse.urlparse(cfg.endpoint)
        self.scheme, self.host, self.base_path = u.scheme or "https", u.netloc, u.path.rstrip("/")

    @classmethod
    def from_credentials(cls) -> S3MediaHost:
        return cls(S3Config.from_credentials())

    def _signed(self, method: str, key: str, expires: int = 900) -> str:
        return presign_url(method, self.host, f"{self.base_path}/{self.cfg.bucket}/{key}", region=self.cfg.region,
                           access_key=self.cfg.access_key_id, secret_key=self.cfg.secret_access_key, expires=expires,
                           now=self._now() if self._now else None, scheme=self.scheme)

    def new_key(self, video: Path) -> str:
        return f"{self.cfg.prefix}{time.strftime('%Y%m%d')}/{uuid.uuid4().hex}{video.suffix.lower() or '.mp4'}"

    def upload(self, video: Path, key: str) -> None:
        size = video.stat().st_size
        with open(video, "rb") as fh:
            try:
                r = netio.request("PUT", self._signed("PUT", key), data=fh, timeout=600,
                                  headers={"Content-Length": str(size), "Content-Type": "video/mp4"})
            except netio.NetError as exc:
                raise MediaHostError(f"upload to the media bucket failed: {exc}") from None
        if not r.ok:
            raise MediaHostError(f"upload to the media bucket failed: HTTP {r.status}")

    def url_for(self, key: str) -> str:
        if self.cfg.public_base_url:
            return f"{self.cfg.public_base_url}/{_quote(key, safe='/-_.~')}"
        return self._signed("GET", key, expires=self.cfg.url_ttl_s)

    def delete(self, key: str) -> bool:
        try:
            r = netio.request("DELETE", self._signed("DELETE", key), timeout=60)
        except netio.NetError:
            return False
        return r.ok or r.status == 404

    @contextmanager
    def temporary(self, video: Path):
        """Upload, yield a fetchable HTTPS URL, and always delete the object afterwards (success or failure)."""
        key = self.new_key(video)
        try:
            self.upload(video, key)
            yield self.url_for(key)
        finally:
            if not self.delete(key):
                print(f"Warning: could not delete the temporary media file {key} from the bucket; "
                      "it's harmless but you can remove it in the Cloudflare dashboard (or add a 1-day lifecycle rule).")
