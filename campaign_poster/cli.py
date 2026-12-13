"""campaign-poster command line."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from campaign_poster import paths
from campaign_poster.api_auth import MissingCredentials, has_token
from campaign_poster.config import ConfigError, discover_campaigns, load_campaign, parse_account_key
from campaign_poster.platforms import API_PLATFORMS, get_adapter, get_api_adapter, resolve_mode
from campaign_poster.runner import post_video
from campaign_poster.watcher import watch


def _campaign_folder(name: str) -> Path:
    p = Path(name).expanduser()
    return p if p.is_dir() else paths.CAMPAIGNS_DIR / name


def find_account(platform: str, profile: str):
    """The account's settings from the first campaign that lists it (None if no campaign does)."""
    for folder in discover_campaigns(paths.CAMPAIGNS_DIR):
        try:
            for a in load_campaign(folder).accounts:
                if a.platform == platform and a.profile == profile:
                    return a
        except ConfigError:
            continue
    return None


def account_lane(args, platform: str, profile: str) -> str:
    if getattr(args, "api", False):
        return "api"
    if getattr(args, "browser", False):
        return "browser"
    acc = find_account(platform, profile)
    return resolve_mode(platform, profile, acc.mode if acc else "auto")


def cmd_login(args) -> int:
    platform, profile = parse_account_key(args.account)
    acc = find_account(platform, profile)
    use_api = args.api or (not args.browser and acc is not None and acc.mode == "api")
    if not use_api:
        return 0 if get_adapter(platform).login(profile) else 1
    if platform not in API_PLATFORMS:
        raise ConfigError(f"{platform} has no API login. Meta's API only supports Facebook Pages (facebook_page), "
                          "not personal profiles")
    try:
        ok = get_api_adapter(platform).login(profile, page=args.page, paste_token=args.paste_token)
    except MissingCredentials as exc:
        print(exc)
        return 2
    return 0 if ok else 1


def cmd_check(args) -> int:
    keys = [args.account] if args.account else sorted(
        {a.key for f in discover_campaigns(paths.CAMPAIGNS_DIR)
         for a in load_campaign(f).accounts if a.enabled or args.all})
    bad = 0
    for key in keys:
        platform, profile = parse_account_key(key)
        lane = account_lane(args, platform, profile)
        try:
            ok = (get_api_adapter(platform) if lane == "api" else get_adapter(platform)).check(profile)
        except Exception as exc:
            ok = False
            print(f"  ({type(exc).__name__}: {exc})")
        if lane == "api":
            token = "token saved" if has_token(platform, profile) else "no token"
            print(f"{key} [API, {token}]: {'logged in' if ok else 'NOT logged in - run: campaign-poster login ' + key + ' --api'}")
        else:
            print(f"{key} [Browser]: {'logged in' if ok else 'NOT logged in - run: campaign-poster login ' + key}")
        bad += not ok
    return 1 if bad else 0


def cmd_list(args) -> int:
    folders = discover_campaigns(paths.CAMPAIGNS_DIR)
    if not folders:
        print(f"No campaigns in {paths.CAMPAIGNS_DIR}. Run: campaign-poster init-examples")
    for f in folders:
        try:
            c = load_campaign(f)
            print(f"{f.name}: " + ", ".join(
                a.key + (" [API]" if resolve_mode(a.platform, a.profile, a.mode) == "api" else "") + ("" if a.enabled else " (off)")
                for a in c.accounts))
        except ConfigError as exc:
            print(f"{f.name}: ERROR {exc}")
    return 0


def cmd_post(args) -> int:
    campaign = load_campaign(_campaign_folder(args.campaign))
    video = Path(args.video).expanduser()
    if not video.is_absolute() and not video.exists():
        video = campaign.folder / video
    if not video.exists():
        print(f"Video not found: {video}")
        return 1
    only = set(args.only.split(",")) if args.only else None
    results = post_video(campaign, video, dry_run=args.dry_run, assume_yes=args.yes, only=only,
                         move=not args.no_move)
    return 0 if results and all(r["status"] in ("published", "processing", "submitted", "scheduled", "dry-run")
                                for r in results.values()) else 1


def cmd_watch(args) -> int:
    from campaign_poster import pidfile
    if not args.once and not pidfile.claim():
        print(f"A watcher is already running (pid {pidfile.running_pid()}). Stop it first (dashboard button, or Ctrl+C there).")
        return 1
    try:
        watch(paths.CAMPAIGNS_DIR, dry_run=args.dry_run, assume_yes=args.yes, interval_s=args.interval,
              settle_s=args.settle, once=args.once)
    finally:
        if not args.once:
            pidfile.release()
    return 0


def cmd_ui(args) -> int:
    from campaign_poster.ui.server import serve
    return serve(args.port, open_browser=not args.no_open)


def cmd_init_examples(args) -> int:
    import shutil
    src = paths.KIT_DIR / "examples" / "Campaigns"
    paths.CAMPAIGNS_DIR.mkdir(parents=True, exist_ok=True)
    for folder in src.iterdir():
        dest = paths.CAMPAIGNS_DIR / folder.name
        if dest.exists():
            print(f"{dest} already exists, left as is")
            continue
        shutil.copytree(folder, dest)
        print(f"Created {dest}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="campaign-poster", description="Post one video to a campaign's accounts.")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("login", help="log in to one account yourself (browser session, or --api for an official-API token)")
    s.add_argument("account", help="platform:profile, e.g. tiktok:branda_tt")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--api", action="store_true", help="official API login (OAuth in your browser); saves tokens/<platform>_<profile>.json")
    g.add_argument("--browser", action="store_true", help="browser-session login (the default unless the account's mode is api)")
    s.add_argument("--page", help="Instagram / Facebook Page API login: the Facebook Page name to use")
    s.add_argument("--paste-token", action="store_true",
                   help="Meta API login: paste a short-lived token from the Graph API Explorer instead of the browser flow")
    s.set_defaults(func=cmd_login)

    s = sub.add_parser("check", help="check saved logins (all accounts in all campaigns if none given)")
    s.add_argument("account", nargs="?")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--api", action="store_true", help="check the API token even if the account would use the browser")
    g.add_argument("--browser", action="store_true", help="check the browser session even if an API token exists")
    s.add_argument("--all", action="store_true", help="also check accounts that are switched off (enabled: false)")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("list", help="list campaigns and their accounts")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("post", help="post one video now (asks first)")
    s.add_argument("campaign", help="campaign folder name (e.g. brand-a) or path")
    s.add_argument("video", help="video file (path, or name inside the campaign folder)")
    s.add_argument("--dry-run", action="store_true", help="show what would happen, post nothing")
    s.add_argument("--yes", action="store_true", help="skip the confirm dialog (not recommended)")
    s.add_argument("--only", help="comma list of platform:profile to (re)try, e.g. tiktok:branda_tt")
    s.add_argument("--no-move", action="store_true", help="leave the video where it is afterwards")
    s.set_defaults(func=cmd_post)

    s = sub.add_parser("watch", help="watch ~/Campaigns and post new videos (asks first)")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--yes", action="store_true", help="skip the confirm dialog (not recommended)")
    s.add_argument("--interval", type=float, default=5.0, help="seconds between folder checks")
    s.add_argument("--settle", type=float, default=20.0, help="seconds a file must stop changing")
    s.add_argument("--once", action="store_true", help="one pass then exit (for testing)")
    s.set_defaults(func=cmd_watch)

    s = sub.add_parser("ui", help="open the dashboard in your browser (http://127.0.0.1:4321)")
    s.add_argument("--port", type=int, default=4321)
    s.add_argument("--no-open", action="store_true", help="don't open the browser automatically")
    s.set_defaults(func=cmd_ui)

    s = sub.add_parser("init-examples", help="create ~/Campaigns/brand-a and ~/Campaigns/brand-b")
    s.set_defaults(func=cmd_init_examples)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"Config problem: {exc}")
        return 2
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
