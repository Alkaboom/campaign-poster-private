"""Tracks the one running watcher, so the Terminal command and the dashboard never both run one."""

from __future__ import annotations

import os
import subprocess

from campaign_poster import paths


def pidfile():
    return paths.LOGS_DIR / "watcher.pid"


def _is_ours(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=False).stdout
    except (OSError, ValueError):
        return False
    return "campaign_poster" in cmd and "watch" in cmd


def running_pid() -> int | None:
    f = pidfile()
    try:
        pid = int(f.read_text().strip())
    except (OSError, ValueError):
        return None
    if _is_ours(pid):
        return pid
    f.unlink(missing_ok=True)
    return None


def claim() -> bool:
    """Write our pid; False if another watcher is already running."""
    if running_pid() not in (None, os.getpid()):
        return False
    paths.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    pidfile().write_text(str(os.getpid()))
    return True


def release() -> None:
    try:
        if pidfile().read_text().strip() == str(os.getpid()):
            pidfile().unlink()
    except (OSError, ValueError):
        pass
