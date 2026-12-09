"""Small, idempotent fixes applied to the pinned social-auto-upload copy by mac-setup.sh.

Why: sau's saved-login checks for YouTube and Facebook Page run in a *headless* browser.
Google does not treat that headless browser as signed in (it stays on the Studio sign-in page),
so a valid YouTube login looked expired - and the same check runs again before every upload,
which would have blocked real posts. Meta's check also looked at the page before it finished
loading. These patches make both checks use a normal visible window and wait for the page.

Also (Dec 2026):
- Instagram: sau found the "Create" button by asserting exactly 4 nav entries and clicking the 2nd.
  Instagram now renders 6, so every upload died at `to_have_count(4)`. We find Create by its icon
  label / text instead, pick "Post" if Create opens a small menu, and only use the position on the
  old 4-entry layout.
- YouTube: sau's CLI calls `app.set_publish_date(...)`, but YouTubeVideo has no such method (a bug
  from sau's refactor commit 64fd821), so every upload crashed. We only touch scheduling when a
  schedule was actually asked for.
Usage: python setup/patch_engine.py <path to engine/social-auto-upload>
"""
import sys
from pathlib import Path

YT_OLD = '''        browser = await playwright.chromium.launch(headless=True, channel="chrome")
        try:
            context = await browser.new_context(storage_state=account_file)
            context = await set_init_script(context)
            page = await context.new_page()
            await page.goto(STUDIO_URL, wait_until="domcontentloaded")
            await page.wait_for_timeout(3000)
            url = page.url
            if "accounts.google.com" in url or "/signin" in url.lower():
                return False
            return "/channel/" in url
'''
YT_NEW = '''        # CP-PATCH: visible window (headless Google sessions look signed out) + wait for the redirect
        browser = await playwright.chromium.launch(headless=False, channel="chrome")
        try:
            context = await browser.new_context(storage_state=account_file)
            context = await set_init_script(context)
            page = await context.new_page()
            await page.goto(STUDIO_URL, wait_until="domcontentloaded")
            for _ in range(20):
                await page.wait_for_timeout(1000)
                url = page.url
                if "accounts.google.com" in url or "/signin" in url.lower():
                    return False
                if "/channel/" in url:
                    return True
            return False
'''
FB_OLD1 = '''            playwright, account_file, proxy=proxy, headless=True
        )
        try:
            return not await _is_business_logged_out(page)
'''
FB_NEW1 = '''            playwright, account_file, proxy=proxy, headless=False
        )
        try:
            # CP-PATCH: visible window, and give the Business Suite page time to render its navigation
            for _ in range(15):
                await page.wait_for_timeout(1000)
                if not await _is_business_logged_out(page):
                    return True
                if "/loginpage" in page.url or "/login" in page.url:
                    return False
            return False
'''


# --- Instagram: find "Create" by label/text instead of "exactly 4 nav entries, click the 2nd" ---
IG_NAV_OLD = '''        try:
            await expect(navigation_popups).to_have_count(4)
            await navigation_popups.nth(1).click()
        finally:
            await page.remove_locator_handler(notifications)
'''
IG_NAV_NEW = '''        try:
            # CP-PATCH: Instagram now shows 6 nav entries, not 4; find Create by label/text, not by count+position
            await _cp_open_create(page, navigation_popups)
        finally:
            await page.remove_locator_handler(notifications)
'''
IG_HELPER_OLD = '''

class InstagramUploader:
'''
IG_HELPER_NEW = r'''

# CP-PATCH: robust "Create" entry lookup (added by campaign-poster setup/patch_engine.py)
_CP_CREATE_WORDS = ("New post", "Create", "新帖子", "创建", "建立", "新貼文", "Créer", "Crear", "Criar",
                    "Erstellen", "Crea", "Nuovo post", "Nieuw bericht", "Oluştur", "إنشاء", "Создать")
_CP_POST_WORDS = ("Post", "帖子", "貼文", "Publication", "Publicación", "Publicação", "Beitrag", "Bericht", "Gönderi")


async def _cp_open_create(page: Page, navigation_popups: Locator, timeout_s: float = 30.0) -> None:
    import re as _re

    words = "|".join(_re.escape(w) for w in _CP_CREATE_WORDS)
    by_icon = page.locator(",".join(f'a[href="#"]:has(svg[aria-label="{w}"])' for w in _CP_CREATE_WORDS))
    by_role = page.get_by_role("link", name=_re.compile(rf"^\s*(?:{words})\s*$", _re.I))
    by_text = page.locator('a[href="#"]').filter(has_text=_re.compile(rf"^\s*(?:{words})\s*$", _re.I))
    # CP-PATCH 2 (9 Dec): professional accounts' sidebar lists Post / Live video / Ad directly, no Create entry
    post_direct = page.locator('a[href="#"]:has(svg[aria-label="Post"])')
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    target = None
    direct = False
    while target is None:
        for cand in (by_icon, by_role, by_text, post_direct):
            if await cand.count() and await cand.first.is_visible():
                target = cand.first
                direct = cand is post_direct
                break
        else:
            if await navigation_popups.count() == 4:  # the old layout sau was written for
                target = navigation_popups.nth(1)
            elif loop.time() > deadline:
                raise RuntimeError("Instagram: could not find the Create (New post) button")
            else:
                await page.wait_for_timeout(500)
    await target.click()
    if direct:
        return
    # Newer Instagram opens a small menu (Post / Live video / Ad) under Create: pick "Post" if it shows.
    post_words = "|".join(_re.escape(w) for w in _CP_POST_WORDS)
    post_icon = page.locator(",".join(f'a:has(svg[aria-label="{w}"])' for w in _CP_POST_WORDS))
    post_item = page.locator('a, [role="link"], [role="menuitem"]').filter(
        has_text=_re.compile(rf"^\s*(?:{post_words})\s*$", _re.I))
    for _ in range(10):
        if await page.get_by_role("dialog").locator(INSTAGRAM_MEDIA_INPUT).count():
            return
        for cand in (post_icon, post_item):
            if await cand.count() and await cand.first.is_visible():
                await cand.first.click()
                return
        await page.wait_for_timeout(300)


class InstagramUploader:
'''

# --- YouTube: the CLI calls a method YouTubeVideo does not have ---
YT_SCHED_OLD = '''    app.set_publish_date(request.schedule)
'''
YT_SCHED_NEW = '''    # CP-PATCH: YouTubeVideo has no set_publish_date (sau bug); only touch scheduling when one is asked for
    if request.schedule:
        if not hasattr(app, "set_publish_date"):
            raise RuntimeError("Scheduling is not supported by this YouTube uploader; post without --schedule")
        app.set_publish_date(request.schedule)
'''

PATCHES = [
    ("youtube login check", "uploader/youtube_uploader/main.py", YT_OLD, YT_NEW),
    ("youtube schedule", "sau_commands/youtube.py", YT_SCHED_OLD, YT_SCHED_NEW),
    ("facebook-page login check", "uploader/meta_uploader/facebook_page_uploader/main.py", FB_OLD1, FB_NEW1),
    ("instagram create helper", "uploader/meta_uploader/insgraph_uploader/main.py", IG_HELPER_OLD, IG_HELPER_NEW),
    ("instagram create button", "uploader/meta_uploader/insgraph_uploader/main.py", IG_NAV_OLD, IG_NAV_NEW),
]


def patch(path: Path, old: str, new: str) -> str:
    text = path.read_text(encoding="utf-8")
    if new in text:
        return "already patched"
    if old not in text:
        raise SystemExit(f"PATCH FAILED: expected code not found in {path} (engine version changed?)")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return "patched"


def apply_all(engine: Path) -> dict[str, str]:
    return {name: patch(engine / rel, old, new) for name, rel, old, new in PATCHES}


def main() -> None:
    for name, outcome in apply_all(Path(sys.argv[1])).items():
        print(f"{name}: {outcome}")


if __name__ == "__main__":
    main()
