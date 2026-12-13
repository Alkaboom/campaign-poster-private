"""Reading and checking campaign.json files."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

PLATFORMS = ("tiktok", "instagram", "facebook_page", "facebook", "youtube")
ALIASES = {
    "fb_page": "facebook_page",
    "facebook-page": "facebook_page",
    "fbpage": "facebook_page",
    "ig": "instagram",
    "yt": "youtube",
    "youtube_shorts": "youtube",
    "tt": "tiktok",
}


MODES = ("auto", "api", "browser")


class ConfigError(ValueError):
    pass


def normalise_platform(name: str) -> str:
    key = name.strip().lower()
    key = ALIASES.get(key, key)
    if key not in PLATFORMS:
        raise ConfigError(f"unknown platform '{name}'. Use one of: {', '.join(PLATFORMS)}")
    return key


@dataclass
class Account:
    platform: str
    profile: str
    page: str | None = None  # Facebook Page name (facebook_page only)
    page_id: str | None = None  # optional, for reference; the uploader picks the Page by name
    visibility: str = "public"  # YouTube only
    enabled: bool = True
    mode: str = "auto"  # auto (API if a token is saved, else browser) / api / browser

    @property
    def key(self) -> str:
        return f"{self.platform}:{self.profile}"


@dataclass
class Campaign:
    name: str
    folder: Path
    caption: str
    hashtags: list[str] = field(default_factory=list)
    title: str | None = None
    accounts: list[Account] = field(default_factory=list)
    delay_minutes: tuple[float, float] = (2.0, 5.0)  # between browser-mode accounts only; API accounts run in parallel
    headless: bool = False
    mode: str = "auto"  # default for accounts that don't set their own


def parse_account_key(key: str) -> tuple[str, str]:
    if ":" not in key:
        raise ConfigError(f"account must look like platform:profile (got '{key}')")
    platform, profile = key.split(":", 1)
    platform = normalise_platform(platform)
    profile = profile.strip()
    if not profile or any(c in profile for c in "/\\ "):
        raise ConfigError(f"profile name '{profile}' must be non-empty with no spaces or slashes")
    return platform, profile


def load_campaign(folder: Path) -> Campaign:
    path = folder / "campaign.json"
    if not path.exists():
        raise ConfigError(f"{path} not found")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not valid JSON: {exc}") from exc

    default_mode = data.get("mode", "auto")
    if default_mode not in MODES:
        raise ConfigError(f"{path}: mode must be one of {', '.join(MODES)}")
    accounts: list[Account] = []
    for i, raw in enumerate(data.get("accounts", [])):
        if not isinstance(raw, dict) or "platform" not in raw or "profile" not in raw:
            raise ConfigError(f"{path}: accounts[{i}] needs 'platform' and 'profile'")
        platform, profile = parse_account_key(f"{raw['platform']}:{raw['profile']}")
        acc = Account(
            platform=platform,
            profile=profile,
            page=raw.get("page"),
            page_id=str(raw["page_id"]) if raw.get("page_id") else None,
            visibility=raw.get("visibility", "public"),
            enabled=bool(raw.get("enabled", True)),
            mode=raw.get("mode", default_mode),
        )
        if acc.mode not in MODES:
            raise ConfigError(f"{path}: accounts[{i}] mode must be one of {', '.join(MODES)}")
        if acc.platform == "facebook" and acc.mode == "api":
            raise ConfigError(f"{path}: accounts[{i}]: Meta's API only supports Facebook Pages, not personal profiles "
                              "(use facebook_page, or mode browser)")
        if acc.platform == "facebook_page" and not acc.page:
            raise ConfigError(f"{path}: accounts[{i}] is facebook_page and needs a 'page' name")
        if acc.visibility not in ("public", "unlisted", "private"):
            raise ConfigError(f"{path}: accounts[{i}] visibility must be public, unlisted or private")
        accounts.append(acc)
    if not accounts:
        raise ConfigError(f"{path}: add at least one account")

    delay = data.get("delay_minutes", [2, 5])
    if not (isinstance(delay, list) and len(delay) == 2 and 0 <= delay[0] <= delay[1]):
        raise ConfigError(f"{path}: delay_minutes must be [min, max], e.g. [2, 5]")

    hashtags = [h.lstrip("#").strip() for h in data.get("hashtags", []) if h.strip()]
    return Campaign(
        name=data.get("name", folder.name),
        folder=folder,
        caption=data.get("caption", "").strip(),
        hashtags=hashtags,
        title=data.get("title"),
        accounts=accounts,
        delay_minutes=(float(delay[0]), float(delay[1])),
        headless=bool(data.get("headless", False)),
        mode=default_mode,
    )


def discover_campaigns(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "campaign.json").exists())
