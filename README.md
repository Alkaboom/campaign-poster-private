# Campaign Poster

Free, on your own Mac. One folder per campaign. Drop a finished video in the folder.
It asks you "Post this?", then posts it to that campaign's accounts one by one
(TikTok, Instagram, Facebook Page, YouTube Shorts), with a few random minutes between accounts.

It works by driving a real browser window, as if you were clicking yourself.
No API keys, no developer apps, no paid plans. You log in to each account yourself,
once, in a window it opens. It never sees or stores your passwords.

## Streamlined posting (one command)

1. Put the video and a caption file with the same name side by side, e.g. `~/Desktop/xmas-tree-prank.mp4` + `~/Desktop/xmas-tree-prank.txt`. The .txt is the full caption (text + hashtags) used on TikTok, Instagram and Facebook, and as the YouTube description.
2. The YouTube title comes from `"title"` in `~/Campaigns/<campaign>/campaign.json` (keep `#shorts` in it).
3. Run:

```
bin/campaign-poster post cantina ~/Desktop/xmas-tree-prank.mp4 --yes --only tiktok:kanes_pranks,instagram:kanes_pranks,youtube:kanes_prank
```

`--yes` skips the confirm box; drop `--only` to post to every account in the campaign (Facebook needs `campaign-poster login facebook_page:kanes_pranks_fb` once first). Add `--dry-run` to preview. If a platform fails, check that account before retrying it alone with `--only`, so nothing is posted twice. After any engine reinstall run `python3 setup/patch_engine.py engine/social-auto-upload` (see FIXES_2026-12-09.md).

## The dashboard (easiest way to use it)

```
~/Projects/campaign-poster/bin/campaign-poster ui
```

or double-click **Campaign Poster** on your Desktop. Your browser opens http://127.0.0.1:4321
(only reachable from this Mac). Keep the Terminal window open while you use it.

On the page you can: see each campaign's accounts and whether they're logged in, click **Log in**
(a window opens on screen; you log in yourself), drag a video onto a campaign, edit the caption,
tick which accounts to use, press **Post** (you get a confirm box first), start/stop the folder watcher,
see recent posts with links, and edit a campaign's accounts and default caption.
Login status is remembered from the last check. Click **Re-check** when you want a fresh answer.
Dragged videos wait in `~/Campaigns/<campaign>/staging/` until you confirm.
There's a **dry run** switch to rehearse without posting.

## 1. Set up (once)

Open Terminal and run:

```
cd ~/Projects/campaign-poster
bash setup/mac-setup.sh
```

This installs what it needs (with Homebrew), downloads the uploader engine
(social-auto-upload) and a browser, and creates two example campaigns:
`~/Campaigns/cantina` and `~/Campaigns/pump-it`.

## 2. Tell each campaign which accounts to use

Open `~/Campaigns/cantina/campaign.json` in TextEdit:

```json
{
  "name": "cantina",
  "caption": "POV: you finally found the app that does it for you 👀\nLink in bio.",
  "hashtags": ["cantina", "ad", "ugc"],
  "title": "Cantina in 30 seconds",
  "delay_minutes": [2, 5],
  "headless": false,
  "accounts": [
    {"platform": "tiktok", "profile": "cantina_tt"},
    {"platform": "instagram", "profile": "cantina_ig"},
    {"platform": "facebook_page", "profile": "yami_meta", "page": "Cantina Clips"},
    {"platform": "youtube", "profile": "cantina_yt", "visibility": "public"}
  ]
}
```

- `profile` is just a nickname you pick for that login (no spaces). Each nickname is one saved login.
- Platforms: `tiktok`, `instagram`, `facebook_page`, `facebook` (your personal profile), `youtube`.
- Facebook: use `facebook_page` for a Page and put the Page's exact name in `page` (the uploader picks the Page by name; `page_id` is optional and only for your reference).
  One Facebook login (e.g. `yami_meta`) can post to several Pages, so you can reuse it in every campaign.
  `facebook` posts to your personal profile instead.
- Several accounts on one platform? Just add more lines, e.g. two `tiktok` lines with different profiles.
- `"enabled": false` on a line switches that account off without deleting it.
- `delay_minutes`: random wait between accounts, [min, max].
- `title` is only used for YouTube (max 100 characters). If you leave it out, the first line of the caption is used.
- `headless: false` means you see the browser while it posts. Keep it like that at first.

**Caption for one video:** put a text file next to the video with the same name
(`take3.txt` for `take3.mp4`), or a `caption.txt` in the folder (used by the next video, then moved away with it).
Hashtags you write in that file replace the campaign's default hashtags.
TikTok and Instagram need a caption, so don't leave it empty.

## 3. Log in to each account (once per account)

```
~/Projects/campaign-poster/bin/campaign-poster login tiktok:cantina_tt
~/Projects/campaign-poster/bin/campaign-poster login instagram:cantina_ig
~/Projects/campaign-poster/bin/campaign-poster login facebook_page:yami_meta
~/Projects/campaign-poster/bin/campaign-poster login youtube:cantina_yt
```

A browser window opens. Log in yourself, including any code or puzzle.
- TikTok: when you see your feed, go back to Terminal and press Enter.
- Others: the window closes by itself once it sees you are logged in.

Check all logins at any time:

```
~/Projects/campaign-poster/bin/campaign-poster check
```

## 4. Start it

```
~/Projects/campaign-poster/bin/campaign-poster watch
```

Leave that Terminal window open. Now drop a finished video (.mp4, .mov or .m4v) into
`~/Campaigns/cantina/`. It waits until the file has stopped changing, shows a dialog with the
accounts and caption, and posts only if you click **Post**. Afterwards the video moves to:

- `posted/`: every account worked
- `failed/`: at least one account didn't (the `.result.json` next to it says which)
- `skipped/`: you clicked "Don't post"

Everything is logged in `~/Projects/campaign-poster/logs/posts.log`, one line per account with the post link when it can find one.
Failure screenshots (TikTok) go in `logs/screenshots/`. Full uploader logs are in `logs/runs/`.

## Other commands

| What | Command |
|---|---|
| Try it without posting | `bin/campaign-poster watch --dry-run` or `bin/campaign-poster post cantina take3.mp4 --dry-run` |
| Post one video now (asks first) | `bin/campaign-poster post cantina ~/Desktop/take3.mp4` |
| Retry only the accounts that failed | `bin/campaign-poster post cantina failed/2026..._take3.mp4 --only instagram:cantina_ig` |
| See campaigns and accounts | `bin/campaign-poster list` |
| Start automatically at login | see `setup/com.yami.campaign-poster.plist.example` |

## Good to know (risks)

- **This is browser automation.** Platforms don't like it. TikTok and Instagram can show a
  captcha, ask you to log in again, or (rarely) restrict an account. Keep the delays, don't post
  dozens of videos an hour, and watch the first few posts.
- **Websites change.** When TikTok, Instagram, Facebook or YouTube redesign a page, the uploader can break.
  You'll see `failed` with a screenshot. Updating the engine usually fixes it: change `SAU_COMMIT` in
  `setup/mac-setup.sh` to the newest commit and run setup again.
- **"unknown" result:** the Post button was clicked but success wasn't confirmed. Check the account
  before retrying, so you don't post twice.
- **Same video on several TikTok accounts** can be flagged as duplicate content. Changing the caption per
  account (with a `<video>.txt`) or spacing the posts out helps.
- **YouTube:** a vertical video under 3 minutes becomes a Short automatically. It is uploaded through
  YouTube Studio in the browser, so it is published `public` (no API "private only" limit).
- **Facebook Page posting** goes through Meta Business Suite. Your login must be an admin of that Page.
- **Snapchat** isn't supported.
- **Your Mac must be awake** and `watch` running for anything to happen.
- Saved logins live in `profiles/` (TikTok) and `engine/social-auto-upload/cookies/` (others).
  They work like being logged in on a browser, so don't share those folders. Delete a file there to log an account out.

## What's inside

- `campaign_poster/`: the watcher, caption logic, confirm dialog and logging
- `campaign_poster/platforms/tiktok.py`: TikTok Studio uploader (persistent browser profile per account)
- `campaign_poster/platforms/sau.py`: Instagram, Facebook and YouTube through
  [social-auto-upload](https://github.com/dreammis/social-auto-upload) (MIT), pinned to a tested commit
- `setup/mac-setup.sh`: installer; `tests/`: automated tests (`.venv/bin/python -m pytest`)

## Letting an AI bot post for you

Any AI assistant that can run commands on the Mac (Grok Bot, Claude Code, Codex and so on) can post with no dashboard and no clicks. This is the intended way to automate it:

```
bin/campaign-poster list                                  # campaigns, accounts, login state
bin/campaign-poster check                                 # which accounts still need a login
bin/campaign-poster post <campaign> <video.mp4> --dry-run # preview what would be posted
bin/campaign-poster post <campaign> <video.mp4> --yes     # post to every enabled, logged-in account
```

Put the caption in a `.txt` file with the same name as the video (`take3.mp4` and `take3.txt`). Otherwise the campaign's default caption is used.

Rules for bots:
- Only post after the owner has approved that exact video and caption.
- Never log in for the owner. Logins are done once by a person with `campaign-poster login <platform>:<profile>`, and accounts without a session are skipped (`needs_login`).
- Read `logs/posts.log` afterwards and report each account's status and link. Never re-post an account marked `unknown`; check it by hand first, so nothing gets posted twice.
- Never print or commit cookies, browser profiles or tokens.

Planned: a small local HTTP endpoint (`POST /api/post`) so bots without shell access can trigger a post too.

## Status (Dec 2026)

- Working: TikTok, Instagram and YouTube Shorts (posted live on 9 Dec 2026), several campaigns, several accounts per campaign, one-click "Post to all", one retry on failure, skipping accounts that need a login.
- Not working: Facebook Page (never logged in, so it's disabled in the cantina campaign).
- Untested: many accounts on one platform at once (e.g. 10 Instagram accounts). The code supports it, but posting the same video from many accounts on one IP risks duplicate-content or spam flags.
- Weak spot: it's browser automation built on [social-auto-upload](https://github.com/dreammis/social-auto-upload), so a site layout change can break an uploader until it's patched. The long-term fix is the official APIs (YouTube Data API, Instagram Graph API, TikTok Content Posting API after its app review).
