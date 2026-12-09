import json
from pathlib import Path

from campaign_poster.platforms.base import UploadJob
from campaign_poster.platforms.sau import build_upload_cmd, parse_sau_output


def job(platform, **kw):
    return UploadJob(platform=platform, profile="p1", video=Path("/v/a.mp4"), title="Title here",
                     body="Line one\nLine two", hashtags=["x", "y"], full_caption="Line one\nLine two\n\n#x #y", **kw)


def test_cmds(tmp_path):
    r = tmp_path / "r.json"
    ig = build_upload_cmd(job("instagram"), r)
    assert ig[:2] == ["instagram", "upload-video"] and "--result" in ig and ig[-1] == "--headed"
    assert ig[ig.index("--title") + 1] == "Line one" and ig[ig.index("--desc") + 1] == "Line two"
    assert ig[ig.index("--tags") + 1] == "x,y"
    fb = build_upload_cmd(job("facebook_page", page="My Page", headless=True), r)
    assert fb[0] == "facebook-page" and fb[fb.index("--page") + 1] == "My Page" and fb[-1] == "--headless"
    yt = build_upload_cmd(job("youtube", visibility="unlisted"), r)
    assert yt[yt.index("--title") + 1] == "Title here" and yt[yt.index("--visibility") + 1] == "unlisted"
    assert "--result" not in yt
    pf = build_upload_cmd(job("facebook"), r)
    assert pf[0] == "facebook" and "--page" not in pf


def test_parse_result_file(tmp_path):
    r = tmp_path / "r.json"
    r.write_text(json.dumps({"status": "published", "post_url": "https://www.instagram.com/reel/abc/"}))
    res = parse_sau_output(0, "noise", r)
    assert res.ok and res.url.endswith("/reel/abc/")


def test_parse_stdout_json_and_url(tmp_path):
    out = 'log line\n{\n  "status": "processing",\n  "page_id": "1"\n}\n'
    assert parse_sau_output(0, out, tmp_path / "missing.json").status == "processing"
    res = parse_sau_output(0, "YouTube video upload submitted https://youtu.be/AbC_12", None)
    assert res.status == "submitted" and res.url == "https://youtu.be/AbC_12"


def test_parse_failures(tmp_path):
    assert parse_sau_output(1, "boom\nTraceback\nError: x", None).status == "failed"
    r = tmp_path / "r.json"
    r.write_text(json.dumps({"status": "submission_unknown"}))
    res = parse_sau_output(0, "", r)
    assert res.status == "unknown" and not res.ok


def test_login_and_submitted_failures_are_classified():
    msg = "RuntimeError: YouTube cookie is missing or expired: x. Run `sau youtube login --account a`"
    assert parse_sau_output(1, msg, None).status == "needs_login"
    assert parse_sau_output(1, "fine\n发布完成（public）\nTraceback", None).status == "unknown"
    assert parse_sau_output(1, "random crash", None).status == "failed"


def test_youtube_is_never_headless_and_gets_studio_link():
    from campaign_poster.platforms import sau
    assert build_upload_cmd(job("youtube", headless=True), Path("/r.json"))[-1] == "--headed"
    assert build_upload_cmd(job("instagram", headless=True), Path("/r.json"))[-1] == "--headless"
    assert sau.YOUTUBE_STUDIO_URL.startswith("https://studio.youtube.com")
