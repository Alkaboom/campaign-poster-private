from campaign_poster import cli, confirm
from tests.conftest import make_campaign


def test_confirm_declines_without_ui(monkeypatch):
    monkeypatch.setattr(confirm.shutil, "which", lambda _: None)
    monkeypatch.setattr(confirm.sys.stdin, "isatty", lambda: False)
    assert confirm.confirm("post?") is False


def test_cli_list_and_dry_run_post(kit, capsys):
    folder = make_campaign(kit, "brand-a")
    (folder / "v.mp4").write_bytes(b"x" * 100)
    assert cli.main(["list"]) == 0
    assert "brand-a: tiktok:tt1" in capsys.readouterr().out
    assert cli.main(["post", "brand-a", "v.mp4", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Facebook Page: meta1 (Page: My Page)" in out and (folder / "v.mp4").exists()


def test_cli_bad_account():
    assert cli.main(["login", "snapchat:x"]) == 2
