"""One log line per account per post, in logs/posts.log (readable) and logs/posts.jsonl (for scripts)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from campaign_poster import paths

_lock = threading.Lock()  # API accounts post in parallel threads


def log_post(campaign: str, video: Path, account: str, status: str, url: str | None, detail: str = "",
             screenshot: str | None = None) -> None:
    paths.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    now = time.strftime("%Y-%m-%d %H:%M:%S %Z")
    line = f"{now} | {campaign} | {video.name} | {account} | {status} | {url or '-'}"
    if detail:
        line += f" | {detail}"
    if screenshot:
        line += f" | screenshot: {screenshot}"
    rec = {"time": now, "campaign": campaign, "video": video.name, "account": account, "status": status,
           "url": url, "detail": detail, "screenshot": screenshot}
    with _lock:
        with open(paths.LOGS_DIR / "posts.log", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        with open(paths.LOGS_DIR / "posts.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(line)
