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


def post_video(campaign: Campaign, video: Path, *, dry_run: bool = False, assume_yes: bool = False,
               only: set[str] | None = None, move: bool = True, sleep=time.sleep,
               on_progress=None, should_stop=None) -> dict:
    """Returns {account_key: {status, url, detail}}. Never posts without a yes.

    on_progress(key, phase, info) is called with phase "waiting" (info={"seconds": n}), "posting",
    or "done" (info=result dict). should_stop() -> True cancels before the next account.
    The UI passes assume_yes=True only after an explicit click on its own confirm button.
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
    for i, acc in enumerate(accounts):
        if should_stop and should_stop():
            stopped = True
            break
        if i > 0:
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
        notify(acc.key, "posting", {})
        job = UploadJob(
            platform=acc.platform, profile=acc.profile, video=video, title=text.title,
            body=body_without_tags(text.caption), hashtags=text.hashtags, full_caption=text.full(),
            headless=campaign.headless, page=acc.page, visibility=acc.visibility,
        )
        if dry_run:
            res = UploadResult("dry-run", None, "would upload here")
        else:
            try:
                res = get_adapter(acc.platform).upload(job)
            except Exception as exc:  # an adapter crash must not stop the other accounts
                res = UploadResult("failed", None, f"{type(exc).__name__}: {exc}"[:400])
        log_post(campaign.name, video, acc.key, res.status, res.url, res.detail, res.screenshot)
        results[acc.key] = {"status": res.status, "url": res.url, "detail": res.detail, "screenshot": res.screenshot}
        notify(acc.key, "done", results[acc.key])

    if stopped:
        print("Stopped before all accounts were done; the video was left where it is.")
        return results
    if move and not dry_run:
        bucket = "posted" if all(UploadResult(r["status"]).ok for r in results.values()) else "failed"
        dest = move_done(video, bucket, results)
        print(f"Moved to {dest}")
    return results
