"""Posting one video to every account in its campaign: API accounts in parallel, browser accounts one by one."""

from __future__ import annotations

import json
import random
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from campaign_poster.captions import body_without_tags, build_post_text, caption_file_for
from campaign_poster.config import Campaign
from campaign_poster.confirm import confirm
from campaign_poster.logbook import log_post
from campaign_poster.paths import DONE_DIRS
from campaign_poster.platforms import UploadJob, UploadResult, get_adapter, get_api_adapter, resolve_mode

RETRY_WAIT_S = 20  # pause before the one automatic retry of a failed account
API_MAX_WORKERS = 6  # API accounts posted at the same time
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
        lane = "API" if account_mode(a) == "api" else "browser"
        lines.append(f"  - {PLATFORM_LABEL[a.platform]}: {a.profile}{extra} [{lane}]")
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
    """Cheap, browser-free check: is there any saved login (or API token) for this account at all?"""
    adapter = adapter or get_adapter(acc.platform)
    has = getattr(adapter, "has_session", None)
    if has is not None and not has(acc.profile):
        if getattr(adapter, "mode", "browser") == "api":
            return f"no API login: run `campaign-poster login {acc.key} --api` (see docs/API_SETUP.md)"
        return f"not logged in: click Log in for {acc.key} in the dashboard (or run `campaign-poster login {acc.key}`)"
    return None


def account_mode(acc) -> str:
    """"api" or "browser" for this account right now (auto = API when a token is saved)."""
    return resolve_mode(acc.platform, acc.profile, getattr(acc, "mode", "auto"))


def adapter_for(acc, mode: str):
    return get_api_adapter(acc.platform) if mode == "api" else get_adapter(acc.platform)


def post_video(campaign: Campaign, video: Path, *, dry_run: bool = False, assume_yes: bool = False,
               only: set[str] | None = None, move: bool = True, sleep=time.sleep,
               on_progress=None, should_stop=None, skip: dict[str, str] | None = None) -> dict:
    """Returns {account_key: {status, url, detail, mode}}. Never posts without a yes.

    API-mode accounts are posted in parallel (up to API_MAX_WORKERS at once, no delay between them); browser-mode
    accounts go one after another with the campaign's random delay, at the same time as the API ones.
    on_progress(key, phase, info) is called with phase "waiting" (info={"seconds": n}), "posting", "retrying"
    or "done" (info=result dict); it may be called from worker threads. should_stop() -> True cancels before the next
    account starts. skip maps account keys to a reason; those accounts are reported as needs_login without waiting
    or opening a browser. Accounts with no saved login/token are skipped the same way. A `failed` account is retried
    once; `unknown` never is. The UI passes assume_yes=True only after an explicit click on its own button.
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
    lock = threading.Lock()

    def record(acc, res: UploadResult, mode: str) -> None:
        log_post(campaign.name, video, acc.key, res.status, res.url, res.detail, res.screenshot)
        row = {"status": res.status, "url": res.url, "detail": res.detail, "screenshot": res.screenshot, "mode": mode}
        with lock:
            results[acc.key] = row
        notify(acc.key, "done", row)

    def make_job(acc) -> UploadJob:
        return UploadJob(
            platform=acc.platform, profile=acc.profile, video=video, title=text.title,
            body=body_without_tags(text.caption), hashtags=text.hashtags, full_caption=text.full(),
            headless=campaign.headless, page=acc.page, visibility=acc.visibility,
        )

    # 1. sort accounts: skipped (no login) right away, the rest into API and browser lanes
    api_lane, browser_lane = [], []
    for acc in accounts:
        mode = account_mode(acc)
        adapter = None
        reason = (skip or {}).get(acc.key)
        if reason is None and not dry_run:
            try:
                adapter = adapter_for(acc, mode)
                reason = no_login_reason(acc, adapter)
            except Exception as exc:  # e.g. a bad API config: report it, carry on with the others
                record(acc, UploadResult("failed", None, f"{type(exc).__name__}: {exc}"[:400]), mode)
                continue
        if reason is not None:  # skipped cleanly: no delay, no browser, the rest carry on
            record(acc, UploadResult("needs_login", None, reason), mode)
            continue
        (api_lane if mode == "api" else browser_lane).append((acc, adapter))

    def run_one(acc, adapter, mode: str) -> None:
        notify(acc.key, "posting", {})
        if dry_run:
            res = UploadResult("dry-run", None, "would upload here" + (" via the official API" if mode == "api" else ""))
        else:
            res = upload_with_retry(adapter or adapter_for(acc, mode), make_job(acc), sleep=sleep,
                                    on_retry=lambda info, k=acc.key: notify(k, "retrying", info))
        record(acc, res, mode)

    def safe_run(acc, adapter, mode: str) -> None:
        try:
            run_one(acc, adapter, mode)
        except Exception as exc:  # never lose an account's result to a crash in a worker
            record(acc, UploadResult("failed", None, f"{type(exc).__name__}: {exc}"[:400]), mode)

    # 2. API lane: all at once, in the background
    stopped = False
    pool = ThreadPoolExecutor(max_workers=min(API_MAX_WORKERS, len(api_lane))) if api_lane else None
    try:
        for acc, adapter in api_lane:
            if should_stop and should_stop():
                stopped = True
                break
            pool.submit(safe_run, acc, adapter, "api")

        # 3. browser lane: one after another, with the human-looking delay between them
        ran = 0
        for acc, adapter in browser_lane:
            if stopped or (should_stop and should_stop()):
                stopped = True
                break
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
            safe_run(acc, adapter, "browser")
    finally:
        if pool:
            pool.shutdown(wait=True)

    results = {a.key: results[a.key] for a in accounts if a.key in results}  # campaign order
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
