# Official API mode: free setup

API mode posts through each platform's official API instead of driving a browser. No windows, no popups, no
dropped captions, and every API account posts **at the same time** (browser accounts still go one by one).
It costs nothing; you create your own free developer app per platform, once.

| Platform | API | What you get | Needs the media bucket (R2)? |
|---|---|---|---|
| YouTube Shorts | YouTube Data API v3 | Posted with title, description, tags | No |
| Instagram Reels | Instagram Graph API | Posted with caption | Yes |
| Facebook Page | Graph API (Pages only, never personal profiles) | Posted with caption | Yes |
| TikTok | Content Posting API, inbox mode | Video lands in your TikTok app inbox; you paste the caption and tap Post | No |

All secrets go in `config/api_credentials.json` (git-ignored). Copy the example and fill in what you set up:

```
cp config/api_credentials.example.json config/api_credentials.json
chmod 600 config/api_credentials.json
```

You only need the sections for the platforms you use. Every field can also come from an environment variable
`CP_<SECTION>_<FIELD>` (e.g. `CP_YOUTUBE_CLIENT_SECRET`), which wins over the file.

Per-account logins are saved as `tokens/<platform>_<profile>.json` (git-ignored, chmod 600). Never share or commit them.

---

## 1. YouTube (about 10 minutes)

1. Open <https://console.cloud.google.com>, create a project (any name).
2. **APIs & Services → Library**: enable **YouTube Data API v3**.
3. **Google Auth Platform / OAuth consent screen**: user type **External**, fill in the app name and your email.
   Add the scopes `youtube.upload` and `youtube.readonly`, and add your own Google account as a test user.
4. Set the publishing status to **In production**. (In "Testing", Google expires the login every 7 days.)
   You don't need verification for your own channels; at login you'll click "Advanced → continue" past the
   "Google hasn't verified this app" screen.
5. **Credentials → Create credentials → OAuth client ID → Desktop app**. Copy the client ID and secret into the
   `youtube` section.
6. Log in each channel once: `bin/campaign-poster login youtube:<profile> --api` (pick the right channel in Google's
   account chooser).

Good to know:
- The default quota is 10,000 units a day per project and an upload costs about 1,600, so roughly 6 uploads a day
  across all your channels. Ask for more in the Cloud console (Quotas) if you need it.
- Google may lock uploads from an unaudited project to **private**. If a post comes back as "YouTube set it to
  private", fill in the free YouTube API Services audit form for the project; public uploads work after approval.

## 2. Meta: Instagram Reels and Facebook Pages (about 15 minutes)

Before you start: each Instagram account must be a **Professional (Business or Creator)** account linked to a
**Facebook Page** you manage. Meta's API cannot post to personal Facebook profiles at all.

1. Open <https://developers.facebook.com/apps>, **Create app**, choose the business / "manage content on your Page and
   Instagram" use case.
2. Add **Facebook Login** (or Facebook Login for Business). Under its settings, add
   `http://localhost:8724/callback/` to **Valid OAuth Redirect URIs**.
3. **App settings → Basic**: copy the App ID and App Secret into the `meta` section.
4. Leave the app in **Development mode**. It works for anyone with a role on the app (you, as admin), so no App
   Review is needed for your own accounts. To post for other people's accounts, add them as testers or go through
   App Review.
5. Log in once per account:
   ```
   bin/campaign-poster login instagram:<profile> --api --page "<Facebook Page name>"
   bin/campaign-poster login facebook_page:<profile> --api --page "<Facebook Page name>"
   ```
   If the browser login gives you trouble, use `--paste-token` instead: in the Graph API Explorer, pick your app,
   add the permissions `pages_show_list, pages_read_engagement, pages_manage_posts, business_management,
   instagram_basic, instagram_content_publish`, generate a user token and paste it at the hidden prompt.
   The tool swaps it for a long-lived token and saves the Page token, which doesn't expire.

Instagram and Facebook fetch the video from a URL, so they also need the media bucket below.
Meta caps how many posts one Instagram account can publish through the API per 24 hours.

## 3. Cloudflare R2 media bucket (about 5 minutes, free tier)

A temporary public home for the video while Meta downloads it. Each file is deleted as soon as Meta has it.

1. <https://dash.cloudflare.com> → **R2**. Turn it on (Cloudflare asks for a card even for the free tier; this
   tool stays far inside it: a few MB per post, deleted within minutes, and R2 has no download fees).
2. **Create bucket**, e.g. `campaign-poster-temp`. Keep it private.
3. **Manage R2 API tokens → Create API token**: permission **Object Read & Write**, limited to that bucket.
   Copy the **Access Key ID**, **Secret Access Key** and your **Account ID** into the `r2` section, plus the bucket name.
4. Optional safety net: on the bucket, add a lifecycle rule that deletes objects under `campaign-poster-tmp/` after 1 day.

The tool hands Meta a signed link that expires after an hour, so the bucket never has to be public. If you'd rather use a
public bucket URL (r2.dev or your own domain), set `public_base_url`. Any S3-compatible storage works too: set
`endpoint` (and `region`) instead of `account_id`.

## 4. TikTok inbox uploads (about 10 minutes)

1. <https://developers.tiktok.com> → **Manage apps → Connect an app**.
2. Add the products **Login Kit** and **Content Posting API**. Scopes: `user.info.basic` and `video.upload`.
3. Add a **Desktop** platform with the redirect URI `http://localhost:8723/callback/`. If you register a different
   loopback address, put it in `redirect_uri` under `tiktok`.
4. Copy the client key and client secret into the `tiktok` section. Keep `"post_mode": "inbox"`.
   While the app is unreviewed, use its **Sandbox** and add your TikTok accounts as target users.
5. Log in once per account: `bin/campaign-poster login tiktok:<profile> --api`.

After a post, TikTok sends a notification in the TikTok app: open it, paste the caption (it's in the dashboard result and
`logs/posts.log`), and tap Post. That one tap is TikTok's rule for apps that haven't passed its audit.

**Fully automatic TikTok later:** an audited app can use `"post_mode": "direct"` (adds the `video.publish` scope;
posts publicly with the caption). Or plug in a paid posting API: register it with
`campaign_poster.platforms.register_tiktok_provider("name", factory)` and set `"post_mode": "name"`. Nothing else changes.

---

## Choosing API or browser per account

Each account (or the whole campaign) has a `mode` in `campaign.json`:

- `"auto"` (default): API as soon as that account has an API login saved, browser otherwise. Existing setups keep working.
- `"api"`: always the API; if there's no API login yet, the account is skipped as "needs login".
- `"browser"`: always the old browser uploader.

```json
{
  "mode": "auto",
  "accounts": [
    {"platform": "youtube", "profile": "brand_yt"},
    {"platform": "instagram", "profile": "brand_ig", "mode": "api"},
    {"platform": "tiktok", "profile": "brand_tt", "mode": "browser"}
  ]
}
```

`bin/campaign-poster check` shows each account as `[API, token saved]` or `[Browser]`, and the dashboard shows an
API / Browser badge next to every account.

## Safety

- Logins are done by a person, once per account. Bots only run `post`, never `login`.
- Tokens and secrets are never printed or logged; they live only in `tokens/` and `config/api_credentials.json`.
- `unknown` results (the request went out but no clear answer came back) are never retried, so nothing posts twice.
