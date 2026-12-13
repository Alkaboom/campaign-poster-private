"""Platform adapters. Each one can log in, check a session and upload a video.

Two kinds: browser adapters (TikTok Studio, social-auto-upload) and official-API adapters (api_*.py). Which one an
account uses is its `mode`: "browser", "api", or "auto" (the default: API when that account has an API token saved,
browser otherwise, so existing setups keep working untouched).
"""

from __future__ import annotations

from typing import Callable

from campaign_poster import api_auth
from campaign_poster.config import ConfigError
from campaign_poster.platforms.base import Adapter, UploadJob, UploadResult
from campaign_poster.platforms.sau import SauAdapter
from campaign_poster.platforms.tiktok import TikTokAdapter

API_PLATFORMS = ("youtube", "instagram", "facebook_page", "tiktok")
MODES = ("auto", "api", "browser")


def _tiktok(post_mode: str) -> Callable[[], Adapter]:
    def make() -> Adapter:
        from campaign_poster.platforms.api_tiktok import TikTokApiAdapter
        return TikTokApiAdapter(post_mode)
    return make


# The TikTok slot is pluggable: register another provider (e.g. a paid posting API) and select it with
# "post_mode": "<name>" under "tiktok" in config/api_credentials.json. Nothing in the runner changes.
TIKTOK_PROVIDERS: dict[str, Callable[[], Adapter]] = {"inbox": _tiktok("inbox"), "direct": _tiktok("direct")}


def register_tiktok_provider(name: str, factory: Callable[[], Adapter]) -> None:
    TIKTOK_PROVIDERS[name] = factory


def get_adapter(platform: str) -> Adapter:
    """The browser adapter for a platform."""
    if platform == "tiktok":
        return TikTokAdapter()
    return SauAdapter(platform)


def get_api_adapter(platform: str) -> Adapter:
    """The official-API adapter for a platform."""
    if platform == "youtube":
        from campaign_poster.platforms.api_youtube import YouTubeApiAdapter
        return YouTubeApiAdapter()
    if platform == "instagram":
        from campaign_poster.platforms.api_instagram import InstagramApiAdapter
        return InstagramApiAdapter()
    if platform == "facebook_page":
        from campaign_poster.platforms.api_facebook import FacebookPageApiAdapter
        return FacebookPageApiAdapter()
    if platform == "tiktok":
        name = api_auth.load_credentials("tiktok").get("post_mode", "inbox")
        if name not in TIKTOK_PROVIDERS:
            raise ConfigError(f"unknown TikTok post_mode '{name}'. Use one of: {', '.join(TIKTOK_PROVIDERS)}")
        return TIKTOK_PROVIDERS[name]()
    if platform == "facebook":
        from campaign_poster.platforms.api_facebook import PERSONAL_PROFILE_NOTE
        raise ConfigError(PERSONAL_PROFILE_NOTE)
    raise ConfigError(f"no API adapter for {platform}")


def resolve_mode(platform: str, profile: str, mode: str = "auto") -> str:
    """"api" or "browser" for one account."""
    if mode in ("api", "browser"):
        return mode
    return "api" if platform in API_PLATFORMS and api_auth.has_token(platform, profile) else "browser"


__all__ = ["API_PLATFORMS", "MODES", "Adapter", "UploadJob", "UploadResult", "get_adapter", "get_api_adapter",
           "register_tiktok_provider", "resolve_mode"]
