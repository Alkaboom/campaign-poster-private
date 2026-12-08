"""Working out the caption, title and hashtags for one video."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from campaign_poster.config import Campaign

TAG_RE = re.compile(r"(?<![\w&])#([\w\u00C0-\uFFFF]+)")


@dataclass
class PostText:
    caption: str  # body text without the trailing hashtag list
    hashtags: list[str]
    title: str
    source: str  # which file/setting it came from

    def full(self) -> str:
        tags = " ".join(f"#{t}" for t in self.hashtags if f"#{t}".lower() not in self.caption.lower())
        return f"{self.caption}\n\n{tags}".strip() if tags else self.caption


def caption_file_for(video: Path) -> Path | None:
    """<video name>.txt wins, then caption.txt in the same folder."""
    own = video.with_suffix(".txt")
    if own.exists():
        return own
    shared = video.parent / "caption.txt"
    return shared if shared.exists() else None


def build_post_text(campaign: Campaign, video: Path) -> PostText:
    cap_file = caption_file_for(video)
    if cap_file:
        text = cap_file.read_text(encoding="utf-8").strip()
        source = cap_file.name
        found = TAG_RE.findall(text)
        hashtags = found or list(campaign.hashtags)
    else:
        text = campaign.caption
        source = "campaign.json"
        hashtags = list(campaign.hashtags)
    seen: set[str] = set()
    hashtags = [h for h in hashtags if not (h.lower() in seen or seen.add(h.lower()))]
    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    title = campaign.title or TAG_RE.sub("", first_line).strip() or video.stem
    return PostText(caption=text, hashtags=hashtags, title=title[:100], source=source)


def body_without_tags(text: str) -> str:
    return re.sub(r"[ \t]{2,}", " ", TAG_RE.sub("", text)).strip()
