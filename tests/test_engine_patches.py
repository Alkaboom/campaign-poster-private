"""setup/patch_engine.py: patches apply once, are idempotent, and fail loudly on unknown engine code.

The browser test runs the *patched* sau Instagram code against fake Instagram pages. It needs a pristine
social-auto-upload checkout at commit ea11309: set CP_SAU_SRC=/path/to/social-auto-upload to run it.
"""

import asyncio
import importlib.util
import os
import shutil
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("patch_engine", KIT / "setup" / "patch_engine.py")
pe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pe)


def fake_engine(root: Path) -> Path:
    files: dict[str, str] = {}
    for _name, rel, old, _new in pe.PATCHES:
        files[rel] = files.get(rel, "# head\n") + old + "# tail\n"
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def test_patches_apply_once_and_are_idempotent(tmp_path):
    eng = fake_engine(tmp_path)
    first = pe.apply_all(eng)
    assert set(first.values()) == {"patched"} and len(first) == len(pe.PATCHES)
    second = pe.apply_all(eng)
    assert set(second.values()) == {"already patched"}
    yt = (eng / "sau_commands/youtube.py").read_text()
    assert "if request.schedule:" in yt and yt.count("set_publish_date(request.schedule)") == 1
    ig = (eng / "uploader/meta_uploader/insgraph_uploader/main.py").read_text()
    assert "to_have_count(4)" not in ig and "_cp_open_create(page, navigation_popups)" in ig


def test_patch_fails_loudly_on_unknown_code(tmp_path):
    f = tmp_path / "x.py"
    f.write_text("something else\n")
    with pytest.raises(SystemExit, match="PATCH FAILED"):
        pe.patch(f, "old code\n", "# CP-PATCH new\n")


SAU_SRC = os.environ.get("CP_SAU_SRC")

NAV6 = """
<a class="_a6hd" href="#"><span aria-selected="false"><svg aria-label="Search"></svg></span><span>Search</span></a>
<a class="_a6hd" href="#"><span aria-selected="false"><svg aria-label="Notifications"></svg></span><span>Notifications</span></a>
<a class="_a6hd" href="#" onclick="%s"><span aria-selected="false"><svg aria-label="New post"><title>New post</title></svg></span><span>Create</span></a>
<a class="_a6hd" href="#"><span aria-selected="false"><svg aria-label="Threads"></svg></span><span>Threads</span></a>
<a class="_a6hd" href="#"><span aria-selected="false"><svg aria-label="Settings"></svg></span><span>More</span></a>
<a class="_a6hd" href="#"><span aria-selected="false"><svg aria-label="Also from Meta"></svg></span><span>Also from Meta</span></a>
"""
SCRIPT = """<script>
function create(){document.body.insertAdjacentHTML('beforeend',
  `<div role="dialog"><input type="file" accept="image/jpeg,video/mp4" onchange="upload()"></div>`);}
function menu(){document.body.insertAdjacentHTML('beforeend',
  `<div id="m"><a href="#" role="link" onclick="document.getElementById('m').remove();create()"><svg aria-label="Post"></svg><span>Post</span></a>
   <a href="#" role="link" onclick="throw Error('wrong')"><span>Live video</span></a></div>`);}
function upload(){setTimeout(()=>{document.querySelector('[role=dialog]').insertAdjacentHTML('beforeend',
  '<div class="_ac76"><div role="button">Next</div></div>');},200);}
</script>"""


@pytest.mark.skipif(not SAU_SRC, reason="set CP_SAU_SRC to a social-auto-upload checkout at ea11309")
def test_patched_instagram_finds_create_in_new_layouts(tmp_path):
    eng = tmp_path / "sau"
    shutil.copytree(SAU_SRC, eng, ignore=shutil.ignore_patterns(".git", ".venv"))
    pe.apply_all(eng)
    sys.path.insert(0, str(eng))
    try:
        mod_spec = importlib.util.spec_from_file_location(
            "cp_ig_patched", eng / "uploader/meta_uploader/insgraph_uploader/main.py")
        ig = importlib.util.module_from_spec(mod_spec)
        mod_spec.loader.exec_module(ig)
    finally:
        sys.path.remove(str(eng))
    from patchright.async_api import async_playwright

    async def scenario():
        async with async_playwright() as p:
            try:
                browser = await p.chromium.launch(headless=True)
            except Exception as exc:  # no browser installed here
                pytest.skip(f"no chromium: {exc}")
            page = await browser.new_page()
            video = tmp_path / "v.mp4"
            video.touch()
            app = ig.InstagramUploader("unused", title="caption", video_file=video)
            layouts = {
                "six entries, Create opens the dialog": NAV6 % "create()",
                "six entries, Create opens a Post/Live menu": NAV6 % "menu()",
                "old four unlabeled entries": "".join(
                    f'<a class="_a6hd" href="#" {"onclick=create()" if i == 1 else ""}>'
                    '<span aria-selected="false">Navigation</span></a>' for i in range(4)),
            }
            for name, nav in layouts.items():
                await page.set_content(f"<body>{nav}{SCRIPT}</body>")
                await app._upload_files(page)
                assert await page.get_by_role("dialog").count() == 1, name
            await browser.close()

    asyncio.run(scenario())
