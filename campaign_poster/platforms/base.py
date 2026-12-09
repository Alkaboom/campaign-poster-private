from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

OK_STATUSES = {"published", "scheduled", "processing", "submitted"}
# needs_login: the account isn't logged in, nothing was tried. unknown: it may have posted, never retry.
NO_RETRY_STATUSES = {"needs_login", "unknown", "skipped"}


@dataclass
class UploadJob:
    platform: str
    profile: str
    video: Path
    title: str
    body: str  # caption text without hashtags
    hashtags: list[str]
    full_caption: str  # caption + hashtags, as it should appear
    headless: bool = False
    page: str | None = None
    visibility: str = "public"


@dataclass
class UploadResult:
    status: str  # published / processing / submitted / scheduled / unknown / failed / needs_login / skipped / dry-run
    url: str | None = None
    detail: str = ""
    screenshot: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in OK_STATUSES or self.status == "dry-run"

    @property
    def retryable(self) -> bool:
        return self.status == "failed"


class Adapter:
    platform = "base"

    def login(self, profile: str) -> bool:  # opens a visible browser; the user logs in
        raise NotImplementedError

    def has_session(self, profile: str) -> bool:  # cheap, no browser: is there a saved login at all?
        return True

    def check(self, profile: str) -> bool:
        raise NotImplementedError

    def upload(self, job: UploadJob) -> UploadResult:
        raise NotImplementedError
