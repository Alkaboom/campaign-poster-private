"""Ask before posting: a macOS dialog if possible, otherwise a y/N question in Terminal."""

from __future__ import annotations

import shutil
import subprocess
import sys


def _applescript_quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def confirm(message: str, timeout_s: int = 900) -> bool:
    if shutil.which("osascript"):
        script = (
            f"display dialog {_applescript_quote(message[:1800])} with title \"Campaign Poster\" "
            f"buttons {{\"Don't post\", \"Post\"}} default button \"Don't post\" giving up after {timeout_s}"
        )
        try:
            out = subprocess.run(["osascript", "-e", script], check=False, capture_output=True, text=True, timeout=timeout_s + 30)
            return out.returncode == 0 and "button returned:Post" in out.stdout and "gave up:true" not in out.stdout
        except subprocess.TimeoutExpired:
            return False
    if sys.stdin.isatty():
        print("\n" + message)
        return input("Post it? [y/N] ").strip().lower() in ("y", "yes")
    print("No dialog or terminal available to confirm, so not posting.")
    return False
