from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

OK_STATUSES = {"published", "scheduled", "processing", "submitted"}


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
    status: str  # published / processing / submitted / scheduled / unknown / failed / dry-run
    url: str | None = None
    detail: str = ""
    screenshot: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in OK_STATUSES or self.status == "dry-run"


class Adapter:
    platform = "base"

    def login(self, profile: str) -> bool:  # opens a visible browser; the user logs in
        raise NotImplementedError

    def check(self, profile: str) -> bool:
        raise NotImplementedError

    def upload(self, job: UploadJob) -> UploadResult:
        raise NotImplementedError
