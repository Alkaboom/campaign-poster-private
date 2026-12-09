import json

import pytest

from campaign_poster.captions import body_without_tags, build_post_text
from campaign_poster.config import ConfigError, load_campaign, parse_account_key
from tests.conftest import make_campaign


def test_load_campaign(kit):
    c = load_campaign(make_campaign(kit, "cantina"))
    assert [a.key for a in c.accounts] == ["tiktok:tt1", "instagram:ig1", "facebook_page:meta1", "youtube:yt1"]
    assert c.hashtags == ["one", "two"]
    assert c.headless is False


@pytest.mark.parametrize("bad", [
    [{"platform": "facebook_page", "profile": "m"}],          # page missing
    [{"platform": "snapchat", "profile": "s"}],               # unsupported
    [{"platform": "tiktok", "profile": "has space"}],         # bad profile
    [],                                                       # no accounts
])
def test_bad_accounts(kit, bad):
    folder = make_campaign(kit, "x", accounts=None)
    data = json.loads((folder / "campaign.json").read_text())
    data["accounts"] = bad
    (folder / "campaign.json").write_text(json.dumps(data))
    with pytest.raises(ConfigError):
        load_campaign(folder)


def test_aliases():
    assert parse_account_key("ig:abc") == ("instagram", "abc")
    assert parse_account_key("FB_PAGE:abc") == ("facebook_page", "abc")


def test_caption_default_and_overrides(kit):
    folder = make_campaign(kit, "c")
    c = load_campaign(folder)
    v = folder / "take1.mp4"
    v.write_bytes(b"x")
    t = build_post_text(c, v)
    assert t.source == "campaign.json" and t.full().endswith("#one #two") and t.title == "Hello world"

    (folder / "caption.txt").write_text("Shared caption #alpha")
    t = build_post_text(c, v)
    assert t.source == "caption.txt" and t.hashtags == ["alpha"]
    assert t.full() == "Shared caption #alpha"  # tag already in text, not repeated

    (folder / "take1.txt").write_text("Own caption")
    t = build_post_text(c, v)
    assert t.source == "take1.txt" and t.hashtags == ["one", "two"]
    assert body_without_tags("Hi #a there #b") == "Hi there"


def test_check_skips_disabled_accounts(kit, monkeypatch, capsys):
    from campaign_poster import cli  # noqa: F401
    make_campaign(kit, "c", accounts=[{"platform": "tiktok", "profile": "on1"},
                                               {"platform": "tiktok", "profile": "off1", "enabled": False}])
    seen = []

    class A:
        def check(self, profile):
            seen.append(profile)
            return False
    monkeypatch.setattr(cli, "get_adapter", lambda p: A())
    cli.main(["check"])
    assert seen == ["on1"]
    seen.clear()
    cli.main(["check", "--all"])
    assert seen == ["off1", "on1"]


def test_page_id_is_kept(kit):
    folder = make_campaign(kit, "fb", accounts=[{"platform": "facebook_page", "profile": "m", "page": "P", "page_id": 61591538717706}])
    assert load_campaign(folder).accounts[0].page_id == "61591538717706"


def test_missing_tags_detects_swallowed_hashtag():
    from campaign_poster.platforms.tiktok import missing_tags
    assert missing_tags("Dad prank #shorts #cantina", ["shorts", "cantina"]) == []
    assert missing_tags("Dad prank #shorts ", ["shorts", "cantina"]) == ["cantina"]
    assert missing_tags("x #Cantina_extra", ["cantina"]) == ["cantina"]  # a longer tag is not the tag
