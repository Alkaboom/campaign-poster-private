"""Posting one video to every account in its campaign, one after another."""

from __future__ import annotations

import json
import random
import shutil
import time
from pathlib import Path

from campaign_poster.captions import body_without_tags, build_post_text, caption_file_for
from campaign_poster.config import Campaign
from campaign_poster.confirm import confirm
from campaign_poster.logbook import log_post
from campaign_poster.paths import DONE_DIRS
from campaign_poster.platforms import UploadJob, UploadResult, get_adapter

RETRY_WAIT_S = 20  # pause before the one automatic retry of a failed account
PLATFORM_LABEL = {
    "tiktok": "TikTok", "instagram": "Instagram", "facebook_page": "Facebook Page",
    "facebook": "Facebook (personal)", "youtube": "YouTube Shorts",
}


def describe(campaign: Campaign, video: Path, only: set[str] | None = None) -> str:
    text = build_post_text(campaign, video)
    accounts = [a for a in campaign.accounts if a.enabled and (not only or a.key in only)]
    lines = [f"Campaign: {campaign.name}", f"Video: {video.name}", "", "Accounts:"]
    for a in accounts:
        extra = f" (Page: {a.page})" if a.page else ""
        lines.append(f"  - {PLATFORM_LABEL[a.platform]}: {a.profile}{extra}")
    lines += ["", f"Caption (from {text.source}):", text.full()]
    if any(a.platform == "youtube" for a in accounts):
        lines += ["", f"YouTube title: {text.title}"]
    return "\n".join(lines)


def move_done(video: Path, bucket: str, results: dict) -> Path:
    root = video.parent.parent if video.parent.name in (*DONE_DIRS, "staging") else video.parent
    dest_dir = root / bucket
    dest_dir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = dest_dir / f"{stamp}_{video.name}"
    cap = caption_file_for(video)
    shutil.move(str(video), dest)
    if cap and cap.exists():
        shutil.move(str(cap), dest_dir / f"{stamp}_{video.stem}.txt")  # stays paired for retries
    (dest_dir / f"{stamp}_{video.stem}.result.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
    return dest


def upload_with_retry(adapter, job: UploadJob, *, sleep=time.sleep, on_retry=None) -> UploadResult:
    """One upload, plus exactly one automatic retry if (and only if) it came back `failed`.

    `unknown` (it may already be live), `needs_login` (nothing was tried) and anything that worked are
    never retried, so a retry can't double-post.
    """
    def attempt() -> UploadResult:
        try:
            return adapter.upload(job)
        except Exception as exc:  # an adapter crash must not stop the other accounts
            return UploadResult("failed", None, f"{type(exc).__name__}: {exc}"[:400])

    res = attempt()
    if not res.retryable:
        return res
    first = res.detail
    if on_retry:
        on_retry({"detail": first})
    sleep(RETRY_WAIT_S)
    res = attempt()
    if not res.ok:
        res.detail = f"{res.detail} (first attempt: {first})"[:600]
    else:
        res.detail = f"worked on the automatic retry (first attempt: {first})"[:600]
    return res


def no_login_reason(acc, adapter=None) -> str | None:
    """Cheap, browser-free check: is there any saved login for this account at all?"""
    adapter = adapter or get_adapter(acc.platform)
    has = getattr(adapter, "has_session", None)
    if has is not None and not has(acc.profile):
        return f"not logged in: click Log in for {acc.key} in the dashboard (or run `campaign-poster login {acc.key}`)"
    return None


def post_video(campaign: Campaign, video: Path, *, dry_run: bool = False, assume_yes: bool = False,
               only: set[str] | None = None, move: bool = True, sleep=time.sleep,
               on_progress=None, should_stop=None, skip: dict[str, str] | None = None) -> dict:
    """Returns {account_key: {status, url, detail}}. Never posts without a yes.

    on_progress(key, phase, info) is called with phase "waiting" (info={"seconds": n}), "posting",
    or "done" (info=result dict). should_stop() -> True cancels before the next account.
    skip maps account keys to a reason; those accounts are reported as needs_login without waiting or opening a browser.
    Accounts with no saved login are skipped the same way. A `failed` account is retried once; `unknown` never is.
    The UI passes assume_yes=True only after an explicit click on its own button.
    """
    notify = on_progress or (lambda *_a, **_k: None)
    video = video.resolve()
    accounts = [a for a in campaign.accounts if a.enabled and (not only or a.key in only)]
    if not accounts:
        print("No matching enabled accounts.")
        return {}
    summary = describe(campaign, video, only)
    if dry_run:
        print("[DRY RUN] Nothing will be posted.\n" + summary)
    elif not assume_yes and not confirm(summary):
        print(f"Not posting {video.name}.")
        if move:
            move_done(video, "skipped", {"skipped": True})
        return {}

    text = build_post_text(campaign, video)
    results: dict[str, dict] = {}
    stopped = False
    ran = 0
    for acc in accounts:
        if should_stop and should_stop():
            stopped = True
            break
        adapter = None
        reason = (skip or {}).get(acc.key)
        if reason is None and not dry_run:
            adapter = get_adapter(acc.platform)
            reason = no_login_reason(acc, adapter)
        if reason is not None:  # skipped cleanly: no delay, no browser, the rest carry on
            res = UploadResult("needs_login", None, reason)
            log_post(campaign.name, video, acc.key, res.status, res.url, res.detail, res.screenshot)
            results[acc.key] = {"status": res.status, "url": None, "detail": res.detail, "screenshot": None}
            notify(acc.key, "done", results[acc.key])
            continue
        if ran > 0:
            wait = random.uniform(*campaign.delay_minutes) * 60
            notify(acc.key, "waiting", {"seconds": wait})
            if dry_run:
                print(f"[DRY RUN] would wait {wait / 60:.1f} min before {acc.key}")
            else:
                print(f"Waiting {wait / 60:.1f} min before {acc.key} ...")
                sleep(wait)
        if should_stop and should_stop():
            stopped = True
            break
        ran += 1
        notify(acc.key, "posting", {})
        job = UploadJob(
            platform=acc.platform, profile=acc.profile, video=video, title=text.title,
            body=body_without_tags(text.caption), hashtags=text.hashtags, full_caption=text.full(),
            headless=campaign.headless, page=acc.page, visibility=acc.visibility,
        )
        if dry_run:
            res = UploadResult("dry-run", None, "would upload here")
        else:
            res = upload_with_retry(adapter or get_adapter(acc.platform), job, sleep=sleep,
                                    on_retry=lambda info, k=acc.key: notify(k, "retrying", info))
        log_post(campaign.name, video, acc.key, res.status, res.url, res.detail, res.screenshot)
        results[acc.key] = {"status": res.status, "url": res.url, "detail": res.detail, "screenshot": res.screenshot}
        notify(acc.key, "done", results[acc.key])

    if stopped:
        print("Stopped before all accounts were done; the video was left where it is.")
        return results
    if move and not dry_run:
        statuses = [r["status"] for r in results.values()]
        if statuses and all(s == "needs_login" for s in statuses):
            print("Nothing was posted (no account is logged in); the video was left where it is.")
            return results
        # skipped (needs_login) accounts don't count against it; they're recorded in the .result.json
        bucket = "posted" if all(UploadResult(s).ok or s == "needs_login" for s in statuses) else "failed"
        dest = move_done(video, bucket, results)
        print(f"Moved to {dest}")
    return results
