"""Small, idempotent fixes applied to the pinned social-auto-upload copy by mac-setup.sh.

Why: sau's saved-login checks for YouTube and Facebook Page run in a *headless* browser.
Google does not treat that headless browser as signed in (it stays on the Studio sign-in page),
so a valid YouTube login looked expired - and the same check runs again before every upload,
which would have blocked real posts. Meta's check also looked at the page before it finished
loading. These patches make both checks use a normal visible window and wait for the page.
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


def patch(path: Path, old: str, new: str) -> str:
    text = path.read_text(encoding="utf-8")
    if "CP-PATCH" in text and new in text:
        return "already patched"
    if old not in text:
        raise SystemExit(f"PATCH FAILED: expected code not found in {path} (engine version changed?)")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return "patched"


def main() -> None:
    engine = Path(sys.argv[1])
    print("youtube:", patch(engine / "uploader/youtube_uploader/main.py", YT_OLD, YT_NEW))
    print("facebook-page:", patch(engine / "uploader/meta_uploader/facebook_page_uploader/main.py", FB_OLD1, FB_NEW1))


main()
