"""Where everything lives. All paths can be overridden with environment variables."""

from __future__ import annotations

import os
from pathlib import Path

KIT_DIR = Path(os.environ.get("CP_KIT_DIR", Path(__file__).resolve().parent.parent))
CAMPAIGNS_DIR = Path(os.environ.get("CP_CAMPAIGNS_DIR", Path.home() / "Campaigns")).expanduser()
ENGINE_DIR = Path(os.environ.get("CP_ENGINE_DIR", KIT_DIR / "engine" / "social-auto-upload"))
PROFILES_DIR = Path(os.environ.get("CP_PROFILES_DIR", KIT_DIR / "profiles"))
LOGS_DIR = Path(os.environ.get("CP_LOGS_DIR", KIT_DIR / "logs"))
SCREENSHOTS_DIR = LOGS_DIR / "screenshots"

VIDEO_EXTS = {".mp4", ".mov", ".m4v"}
DONE_DIRS = ("posted", "failed", "skipped")
