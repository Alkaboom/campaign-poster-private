"""Watching ~/Campaigns/*/ for new finished videos.

Polling (every few seconds) is used instead of file-system events: it needs no extra
packages, works the same in launchd, and makes the "is the file finished?" check simple.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from campaign_poster import paths
from campaign_poster.config import ConfigError, discover_campaigns, load_campaign
from campaign_poster.runner import post_video


@dataclass
class _Seen:
    size: int
    mtime: float
    stable_since: float


class StableFileTracker:
    """A file is ready once its size and mtime have not changed for `settle_s` seconds."""

    def __init__(self, settle_s: float = 20.0, clock=time.time):
        self.settle_s = settle_s
        self.clock = clock
        self._seen: dict[Path, _Seen] = {}

    def ready(self, path: Path) -> bool:
        try:
            st = path.stat()
        except FileNotFoundError:
            self._seen.pop(path, None)
            return False
        now = self.clock()
        prev = self._seen.get(path)
        if prev is None or prev.size != st.st_size or prev.mtime != st.st_mtime or st.st_size == 0:
            self._seen[path] = _Seen(st.st_size, st.st_mtime, now)
            return False
        return now - prev.stable_since >= self.settle_s

    def forget(self, path: Path) -> None:
        self._seen.pop(path, None)


def candidate_videos(folder: Path) -> list[Path]:
    return sorted(
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in paths.VIDEO_EXTS and not p.name.startswith((".", "~"))
    )


def watch(root: Path, *, dry_run: bool = False, assume_yes: bool = False, interval_s: float = 5.0,
          settle_s: float = 20.0, once: bool = False, sleep=time.sleep) -> int:
    tracker = StableFileTracker(settle_s)
    handled: set[Path] = set()  # dry-run leaves files in place; don't repeat them
    bad_configs: set[Path] = set()
    print(f"Watching {root} (every {interval_s:.0f}s). Drop a finished video into a campaign folder.")
    if dry_run:
        print("DRY RUN: nothing will be posted or moved.")
    processed = 0
    while True:
        for folder in discover_campaigns(root):
            try:
                campaign = load_campaign(folder)
                bad_configs.discard(folder)
            except ConfigError as exc:
                if folder not in bad_configs:
                    print(f"Skipping {folder.name}: {exc}")
                    bad_configs.add(folder)
                continue
            for video in candidate_videos(folder):
                if video in handled or not tracker.ready(video):
                    continue
                print(f"\nNew video ready: {folder.name}/{video.name}")
                post_video(campaign, video, dry_run=dry_run, assume_yes=assume_yes, move=not dry_run)
                tracker.forget(video)
                if dry_run:
                    handled.add(video)
                processed += 1
        if once:
            return processed
        sleep(interval_s)
