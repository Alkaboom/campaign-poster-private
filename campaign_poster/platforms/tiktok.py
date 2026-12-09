"""TikTok through TikTok Studio in a real browser window (patchright = stealthier Playwright).

Each TikTok account gets its own persistent browser profile in profiles/tiktok/<profile>/.
You log in yourself once with `campaign-poster login tiktok:<profile>`; nothing stores passwords.
Flow adapted from social-auto-upload's tk_uploader, with timeouts and failure screenshots added.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from campaign_poster import paths
from campaign_poster.platforms.base import Adapter, UploadJob, UploadResult

UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload?lang=en"
LOGIN_URL = "https://www.tiktok.com/login?lang=en"
CONTENT_URL_PART = "/tiktokstudio/content"
CHANNEL = os.environ.get("CP_BROWSER_CHANNEL", "")  # "chrome" uses installed Google Chrome
UPLOAD_WAIT_S = int(os.environ.get("CP_TIKTOK_UPLOAD_WAIT", "900"))
LOGIN_WAIT_S = int(os.environ.get("CP_LOGIN_WAIT", "600"))
SESSION_COOKIES = {"sessionid", "sessionid_ss", "sid_tt"}  # present only once you're signed in


def profile_dir(profile: str) -> Path:
    return paths.PROFILES_DIR / "tiktok" / profile


def launch(pw, profile: str, headless: bool):
    profile_dir(profile).mkdir(parents=True, exist_ok=True)
    kwargs = dict(
        user_data_dir=str(profile_dir(profile)),
        headless=headless,
        no_viewport=True,
        locale="en-GB",
        args=["--lang=en-GB"],
    )
    if CHANNEL:
        kwargs["channel"] = CHANNEL
    return pw.chromium.launch_persistent_context(**kwargs)


def screenshot(page, name: str) -> str | None:
    try:
        paths.SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        out = paths.SCREENSHOTS_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}.png"
        page.screenshot(path=str(out), full_page=True)
        return str(out)
    except Exception:
        return None


def _new_video_url(page, posted_at: float, wait_s: int = 90) -> str | None:
    """Link of the video we just posted. TikTok video ids carry their creation time (id >> 32),
    so ignore older videos at the top of the list (the old code returned the previous post's link)."""
    deadline = time.time() + wait_s
    reloaded = False
    while time.time() < deadline:
        try:
            hrefs = page.evaluate("() => [...document.querySelectorAll('a[href*=\"/video/\"]')].map(a => a.href)")
        except Exception:
            hrefs = []
        for href in hrefs:
            m = re.search(r"/video/(\d+)", href)
            if m and (int(m.group(1)) >> 32) >= posted_at - 300:
                return href.split("?")[0]
        if not reloaded and time.time() > deadline - wait_s / 2:
            reloaded = True
            try:
                page.reload(timeout=60000)
            except Exception:
                pass
        page.wait_for_timeout(5000)
    return None


def _is_logged_out(page) -> bool:
    return "/login" in page.url or page.locator('[data-e2e="top-login-button"]').count() > 0


def missing_tags(text: str, tags: list[str]) -> list[str]:
    """Hashtags that are not (as whole tags) in the caption text typed into the editor."""
    present = {m.lower() for m in re.findall(r"#([\w\u00C0-\uFFFF]+)", text or "")}
    return [t for t in tags if t.lstrip("#").lower() not in present]


POPUP_BUTTONS = ("Got it", "Not now", "OK", "Skip", "Dismiss", "Close", "Maybe later", "Later", "No thanks")
POPUP_RE = re.compile(r"^\s*(?:" + "|".join(re.escape(w) for w in POPUP_BUTTONS) + r")\s*$", re.I)
# Never click these, whatever they look like: they would cancel or throw away the upload.
POPUP_NEVER_RE = re.compile(r"cancel|discard|delete|remove|replace|exit|leave", re.I)


def dismiss_popups(page, base=None, passes: int = 3) -> int:
    """Close TikTok Studio tips/feature popups ("New editing features added / Got it" and friends).

    Clicks visible buttons whose whole label is one of POPUP_BUTTONS, in the page and in the uploader
    iframe, up to `passes` rounds (one popup can reveal the next). Returns how many it clicked.
    Never raises: a popup that can't be clicked is left for the Escape fallback.
    """
    clicked = 0
    roots = [page] if base is None or base is page else [base, page]
    for _ in range(passes):
        hit = False
        for root in roots:
            try:
                buttons = root.locator('button, [role="button"]').filter(has_text=POPUP_RE)
                for i in range(min(buttons.count(), 10)):
                    b = buttons.nth(i)
                    try:
                        label = (b.inner_text(timeout=1000) or "").strip()
                        if POPUP_NEVER_RE.search(label) or not b.is_visible():
                            continue
                        b.click(timeout=3000)
                        clicked += 1
                        hit = True
                        page.wait_for_timeout(400)
                        break  # the DOM changed; look again from the top
                    except Exception:
                        continue
            except Exception:
                continue
        if not hit:
            break
    return clicked


def click_through_popups(page, base, locator, timeout: int = 10000) -> None:
    """Click `locator`; if something covers it, dismiss popups, then press Escape, then force the click."""
    try:
        locator.click(timeout=timeout)
        return
    except Exception:
        pass
    dismiss_popups(page, base)
    try:
        locator.click(timeout=timeout)
        return
    except Exception:
        pass
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)
    dismiss_popups(page, base)
    try:
        locator.click(timeout=timeout)
    except Exception:
        locator.click(timeout=timeout, force=True)


def _base(page):
    """TikTok Studio sometimes renders the uploader inside an iframe."""
    if page.locator('iframe[data-tt="Upload_index_iframe"]').count():
        return page.frame_locator('iframe[data-tt="Upload_index_iframe"]')
    return page


class TikTokAdapter(Adapter):
    platform = "tiktok"

    def login(self, profile: str) -> bool:
        """Open a window; the user logs in. No Enter key needed: we watch for the login cookie."""
        from patchright.sync_api import sync_playwright

        with sync_playwright() as pw:
            ctx = launch(pw, profile, headless=False)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(LOGIN_URL)
            print(f"\nA browser window opened for tiktok:{profile}.")
            print("Log in there yourself (solve any puzzle TikTok shows). I'll notice when you're in (waits up to 10 min).")
            logged_in = False
            deadline = time.time() + LOGIN_WAIT_S
            while time.time() < deadline:
                try:
                    names = {c["name"] for c in ctx.cookies("https://www.tiktok.com")}
                except Exception:  # window closed by the user
                    break
                if names & SESSION_COOKIES and "/login" not in page.url:
                    logged_in = True
                    break
                time.sleep(2)
            ok = False
            if logged_in:
                time.sleep(3)  # let the cookies settle on disk
                page.goto(UPLOAD_URL)
                page.wait_for_timeout(5000)
                ok = not _is_logged_out(page)
            try:
                ctx.close()
            except Exception:  # already closed
                pass
        print("Saved. You're logged in." if ok else "Did not see a finished login. Run the login command again.")
        return ok

    def has_session(self, profile: str) -> bool:
        return profile_dir(profile).exists()

    def check(self, profile: str) -> bool:
        from patchright.sync_api import sync_playwright

        if not profile_dir(profile).exists():
            return False
        with sync_playwright() as pw:
            ctx = launch(pw, profile, headless=True)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.goto(UPLOAD_URL, timeout=60000)
                page.wait_for_timeout(4000)
                return not _is_logged_out(page)
            finally:
                ctx.close()

    def upload(self, job: UploadJob) -> UploadResult:
        from patchright.sync_api import sync_playwright

        if not self.has_session(job.profile):
            return UploadResult("needs_login", None, f"not logged in: click Log in (or run `campaign-poster login tiktok:{job.profile}`)")
        with sync_playwright() as pw:
            ctx = launch(pw, job.profile, headless=job.headless)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            step = "open upload page"
            clicked_post = False
            try:
                page.goto(UPLOAD_URL, timeout=60000)
                page.wait_for_timeout(3000)
                if _is_logged_out(page):
                    shot = screenshot(page, f"tiktok_{job.profile}_logged_out")
                    msg = f"logged out: click Log in (or run `campaign-poster login tiktok:{job.profile}`)"
                    return UploadResult("needs_login", None, msg, shot)

                step = "choose file"
                page.wait_for_selector('iframe[data-tt="Upload_index_iframe"], input[type="file"]', state="attached", timeout=30000)
                base = _base(page)
                dismiss_popups(page, base)
                base.locator('input[type="file"]').first.set_input_files(str(job.video), timeout=30000)

                step = "write caption"
                editor = base.locator('div.public-DraftEditor-content, div[contenteditable="true"]').first
                editor.wait_for(state="visible", timeout=120000)
                page.wait_for_timeout(1500)  # the "new features" tips pop up just after the editor appears
                dismiss_popups(page, base)
                click_through_popups(page, base, editor)
                page.keyboard.press("Meta+A" if os.uname().sysname == "Darwin" else "Control+A")
                page.keyboard.press("Delete")
                page.keyboard.insert_text(job.body)
                for tag in job.hashtags:
                    page.keyboard.insert_text(" #" + tag)
                    page.wait_for_timeout(1000)  # let the hashtag suggestion box appear
                    page.keyboard.insert_text(" ")  # a space commits the typed tag and closes the suggestions
                    page.wait_for_timeout(400)
                page.wait_for_timeout(500)
                # Check what is really in the box: the suggestion popup has swallowed a tag before.
                for _ in range(2):
                    gone = missing_tags(editor.inner_text(timeout=5000), job.hashtags)
                    if not gone:
                        break
                    for tag in gone:
                        page.keyboard.press("End")
                        page.keyboard.insert_text(" #" + tag)
                        page.wait_for_timeout(1000)
                        page.keyboard.insert_text(" ")
                        page.wait_for_timeout(400)
                gone = missing_tags(editor.inner_text(timeout=5000), job.hashtags)
                if gone:  # nothing has been posted yet, so failing here is safe (and retryable)
                    raise RuntimeError("caption is missing hashtag(s) " + ", ".join("#" + g for g in gone))

                step = "wait for upload to finish"
                post_btn = base.locator('button[data-e2e="post_video_button"], div.button-group button:has-text("Post")').first
                deadline = time.time() + UPLOAD_WAIT_S
                while True:
                    if post_btn.count() and post_btn.is_enabled() and post_btn.get_attribute("data-disabled") != "true":
                        break
                    if time.time() > deadline:
                        raise TimeoutError("upload did not finish in time")
                    page.wait_for_timeout(2000)

                step = "click Post"
                dismiss_popups(page, base)
                posted_at = time.time()
                click_through_popups(page, base, post_btn, timeout=15000)
                clicked_post = True
                page.wait_for_timeout(2000)
                confirm = base.locator('button:has-text("Post now")')
                if confirm.count():
                    confirm.first.click()

                step = "wait for TikTok to confirm"
                page.wait_for_url(re.compile(r".*/tiktokstudio/content.*"), timeout=180000)
                url = _new_video_url(page, posted_at)
                return UploadResult("published", url, "" if url else "posted; link not shown yet, see TikTok Studio")
            except Exception as exc:  # any selector/timeout problem lands here
                shot = screenshot(page, f"tiktok_{job.profile}_failed")
                msg = f"step '{step}': {type(exc).__name__}: {str(exc)[:300]}"
                if clicked_post:  # it may have posted anyway: never auto-retry this one
                    return UploadResult("unknown", None, msg + " (Post was clicked: check TikTok Studio before retrying)", shot)
                return UploadResult("failed", None, msg, shot)
            finally:
                ctx.close()
