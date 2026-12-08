"""Platform adapters. Each one can log in, check a session and upload a video."""

from __future__ import annotations

from campaign_poster.platforms.base import Adapter, UploadJob, UploadResult
from campaign_poster.platforms.sau import SauAdapter
from campaign_poster.platforms.tiktok import TikTokAdapter


def get_adapter(platform: str) -> Adapter:
    if platform == "tiktok":
        return TikTokAdapter()
    return SauAdapter(platform)


__all__ = ["Adapter", "UploadJob", "UploadResult", "get_adapter"]
