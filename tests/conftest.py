import importlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def kit(tmp_path, monkeypatch):
    """Point every path at a temp folder and reload modules that read them."""
    monkeypatch.setenv("CP_CAMPAIGNS_DIR", str(tmp_path / "Campaigns"))
    monkeypatch.setenv("CP_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("CP_PROFILES_DIR", str(tmp_path / "profiles"))
    monkeypatch.setenv("CP_TOKENS_DIR", str(tmp_path / "tokens"))
    monkeypatch.setenv("CP_API_CREDENTIALS", str(tmp_path / "config" / "api_credentials.json"))
    import os
    for var in [v for v in os.environ if v.startswith(("CP_YOUTUBE_", "CP_META_", "CP_R2_", "CP_TIKTOK_"))]:
        monkeypatch.delenv(var)
    import campaign_poster.paths as paths
    importlib.reload(paths)
    for name in ("campaign_poster.logbook", "campaign_poster.platforms.sau", "campaign_poster.platforms.tiktok"):
        if name in sys.modules:
            importlib.reload(sys.modules[name])
    (tmp_path / "Campaigns").mkdir()
    return tmp_path


def make_campaign(root: Path, name: str, accounts=None, **extra) -> Path:
    folder = root / "Campaigns" / name
    folder.mkdir(parents=True)
    data = {
        "name": name,
        "caption": "Hello world\nsecond line",
        "hashtags": ["one", "#two"],
        "delay_minutes": [0, 0],
        "accounts": accounts or [
            {"platform": "tiktok", "profile": "tt1"},
            {"platform": "instagram", "profile": "ig1"},
            {"platform": "facebook_page", "profile": "meta1", "page": "My Page"},
            {"platform": "youtube", "profile": "yt1"},
        ],
        **extra,
    }
    (folder / "campaign.json").write_text(json.dumps(data))
    return folder
