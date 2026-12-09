import json
import shutil
import subprocess

import pytest

import campaign_poster.runner as runner
from campaign_poster.config import load_campaign
from campaign_poster.platforms.base import UploadResult
from campaign_poster.watcher import StableFileTracker, watch
from tests.conftest import make_campaign


def dummy_mp4(path):
    if shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=360x640:d=2",
                        "-pix_fmt", "yuv420p", str(path)], check=True)
    else:
        path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1000)
    return path


def test_stable_tracker(tmp_path):
    now = [0.0]
    t = StableFileTracker(settle_s=10, clock=lambda: now[0])
    f = tmp_path / "a.mp4"
    f.write_bytes(b"12")
    assert not t.ready(f)
    now[0] = 5
    assert not t.ready(f)
    with open(f, "ab") as fh:
        fh.write(b"3")  # still growing: timer restarts
    assert not t.ready(f)
    now[0] = 14
    assert not t.ready(f)
    now[0] = 16
    assert t.ready(f)


def test_watch_dry_run_end_to_end(kit, capsys):
    folder = make_campaign(kit, "brand-a")
    make_campaign(kit, "brand-b")
    v = dummy_mp4(folder / "take1.mp4")
    (folder / "notes.txt").write_text("not a video")
    # settle 0: first pass records the size, the next pass sees it unchanged and posts (dry run)
    calls = []
    sleeps = iter(range(3))

    def fake_sleep(_):
        calls.append(1)
        if next(sleeps) == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        watch(kit / "Campaigns", dry_run=True, interval_s=0, settle_s=0, sleep=fake_sleep)
    out = capsys.readouterr().out
    assert out.count("New video ready: brand-a/take1.mp4") == 1  # handled once, not repeated
    assert "[DRY RUN] Nothing will be posted" in out
    assert v.exists()  # dry run never moves
    log = (kit / "logs" / "posts.log").read_text()
    assert log.count("| dry-run |") == 4 and "tiktok:tt1" in log and "youtube:yt1" in log


class FakeAdapter:
    def __init__(self, platform, outcome):
        self.platform, self.outcome = platform, outcome

    def upload(self, job):
        if self.outcome == "crash":
            raise RuntimeError("selector changed")
        return UploadResult(self.outcome, f"https://example/{job.platform}/{job.profile}")


def test_real_path_moves_and_logs(kit, monkeypatch):
    folder = make_campaign(kit, "brand-a", delay_minutes=[1, 2])
    c = load_campaign(folder)
    outcomes = {"tiktok": "published", "instagram": "processing", "facebook_page": "published", "youtube": "submitted"}
    monkeypatch.setattr(runner, "get_adapter", lambda p: FakeAdapter(p, outcomes[p]))
    slept = []
    v = dummy_mp4(folder / "take1.mp4")
    (folder / "take1.txt").write_text("Custom caption #zzz")
    res = runner.post_video(c, v, assume_yes=True, sleep=slept.append)
    assert all(r["status"] != "failed" for r in res.values())
    assert len(slept) == 3 and all(60 <= s <= 120 for s in slept)
    posted = list((folder / "posted").iterdir())
    assert any(p.name.endswith("_take1.mp4") for p in posted) and any(p.name.endswith("_take1.txt") for p in posted)
    assert not v.exists()

    outcomes["instagram"] = "crash"
    v2 = dummy_mp4(folder / "take2.mp4")
    res = runner.post_video(c, v2, assume_yes=True, sleep=lambda s: None)
    assert res["instagram:ig1"]["status"] == "failed" and res["youtube:yt1"]["status"] == "submitted"
    failed = folder / "failed"
    result_json = next(failed.glob("*_take2.result.json"))
    assert json.loads(result_json.read_text())["tiktok:tt1"]["status"] == "published"


def test_decline_moves_to_skipped(kit, monkeypatch):
    folder = make_campaign(kit, "c")
    monkeypatch.setattr(runner, "confirm", lambda msg: False)
    monkeypatch.setattr(runner, "get_adapter", lambda p: pytest.fail("must not upload after a no"))
    v = dummy_mp4(folder / "a.mp4")
    assert runner.post_video(load_campaign(folder), v) == {}
    assert list((folder / "skipped").glob("*_a.mp4"))


def test_only_filter(kit, monkeypatch):
    folder = make_campaign(kit, "c")
    seen = []
    monkeypatch.setattr(runner, "get_adapter", lambda p: seen.append(p) or FakeAdapter(p, "published"))
    v = dummy_mp4(folder / "a.mp4")
    runner.post_video(load_campaign(folder), v, assume_yes=True, only={"youtube:yt1"}, move=False)
    assert seen == ["youtube"] and v.exists()


def test_retry_from_failed_keeps_caption_and_folder(kit, monkeypatch):
    folder = make_campaign(kit, "c")
    c = load_campaign(folder)
    monkeypatch.setattr(runner, "get_adapter", lambda p: FakeAdapter(p, "crash" if p == "instagram" else "published"))
    v = dummy_mp4(folder / "a.mp4")
    (folder / "caption.txt").write_text("Shared #s1")
    runner.post_video(c, v, assume_yes=True, sleep=lambda s: None)
    failed_video = next((folder / "failed").glob("*_a.mp4"))
    assert runner.build_post_text(c, failed_video).hashtags == ["s1"]  # caption stayed paired
    monkeypatch.setattr(runner, "get_adapter", lambda p: FakeAdapter(p, "published"))
    runner.post_video(c, failed_video, assume_yes=True, only={"instagram:ig1"})
    assert list((folder / "posted").glob("*_a.mp4")) and not (folder / "failed" / "posted").exists()


class Scripted:
    """Adapter whose upload() returns/raises the next scripted outcome."""

    def __init__(self, *outcomes, session=True):
        self.outcomes, self.calls, self.session = list(outcomes), 0, session

    def has_session(self, profile):
        return self.session

    def upload(self, job):
        self.calls += 1
        o = self.outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        return UploadResult(o, f"https://example/{job.platform}" if o == "published" else None, "" if o == "published" else f"boom {o}")


def test_failed_is_retried_exactly_once_and_unknown_never(kit, monkeypatch):
    accounts = [{"platform": "tiktok", "profile": "a"}, {"platform": "instagram", "profile": "b"},
                {"platform": "youtube", "profile": "c"}]
    folder = make_campaign(kit, "c", accounts=accounts)
    ads = {"tiktok": Scripted("failed", "published"), "instagram": Scripted("unknown"),
           "youtube": Scripted("failed", RuntimeError("again"))}
    monkeypatch.setattr(runner, "get_adapter", lambda p: ads[p])
    slept = []
    res = runner.post_video(load_campaign(folder), dummy_mp4(folder / "v.mp4"), assume_yes=True, sleep=slept.append, move=False)
    assert res["tiktok:a"]["status"] == "published" and "retry" in res["tiktok:a"]["detail"]
    assert ads["tiktok"].calls == 2
    assert res["instagram:b"]["status"] == "unknown" and ads["instagram"].calls == 1  # may be live: never retried
    assert res["youtube:c"]["status"] == "failed" and ads["youtube"].calls == 2 and "first attempt" in res["youtube:c"]["detail"]
    assert runner.RETRY_WAIT_S in slept


def test_needs_login_is_skipped_without_delay_or_upload(kit, monkeypatch):
    accounts = [{"platform": "tiktok", "profile": "a"}, {"platform": "facebook_page", "profile": "m", "page": "P"},
                {"platform": "youtube", "profile": "c"}]
    folder = make_campaign(kit, "c", accounts=accounts, delay_minutes=[1, 1])
    ads = {"tiktok": Scripted("published"), "facebook_page": Scripted(session=False), "youtube": Scripted("published")}
    monkeypatch.setattr(runner, "get_adapter", lambda p: ads[p])
    slept = []
    v = dummy_mp4(folder / "v.mp4")
    res = runner.post_video(load_campaign(folder), v, assume_yes=True, sleep=slept.append)
    assert res["facebook_page:m"]["status"] == "needs_login" and "Log in" in res["facebook_page:m"]["detail"]
    assert ads["facebook_page"].calls == 0
    assert len(slept) == 1  # only one gap: tiktok -> youtube, none for the skipped account
    assert res["tiktok:a"]["status"] == "published" and res["youtube:c"]["status"] == "published"
    assert list((folder / "posted").glob("*_v.mp4"))  # a skipped login doesn't send the video to failed/


def test_all_logged_out_leaves_video_in_place(kit, monkeypatch):
    folder = make_campaign(kit, "c", accounts=[{"platform": "tiktok", "profile": "a"}])
    monkeypatch.setattr(runner, "get_adapter", lambda p: Scripted(session=False))
    v = dummy_mp4(folder / "v.mp4")
    res = runner.post_video(load_campaign(folder), v, assume_yes=True, sleep=lambda s: None)
    assert res["tiktok:a"]["status"] == "needs_login" and v.exists()
