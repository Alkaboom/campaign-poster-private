"""Shared Meta Graph API helpers for Instagram Reels and Facebook Pages (no browser).

Login (`campaign-poster login instagram:<profile> --api` or `facebook_page:<profile> --api`): Facebook Login in your
browser (or paste a short-lived token from the Graph API Explorer with --paste-token), exchanged for a long-lived
token, then the Page token (which doesn't expire) is saved for the chosen Page and, for Instagram, its linked
Business/Creator account id. Meta's API only works with Facebook Pages, never personal profiles.
"""

from __future__ import annotations

import getpass
import json
import time
import urllib.parse
import webbrowser

from campaign_poster import api_auth, netio, paths
from campaign_poster.config import discover_campaigns, load_campaign

GRAPH = "https://graph.facebook.com"
DEFAULT_VERSION = "v23.0"
DEFAULT_REDIRECT = "http://localhost:8724/callback/"
SCOPES = ("pages_show_list", "pages_read_engagement", "pages_manage_posts", "business_management",
          "instagram_basic", "instagram_content_publish")
AUTH_CODES = {102, 190, 463, 467}  # expired / invalid / revoked session


class GraphError(Exception):
    def __init__(self, message: str, *, status: int = 0, code: int | None = None):
        super().__init__(message)
        self.status, self.code = status, code

    @property
    def auth(self) -> bool:
        return self.code in AUTH_CODES or self.status == 401

    @property
    def server_side(self) -> bool:
        return self.status >= 500


def version() -> str:
    return api_auth.load_credentials("meta").get("graph_version") or DEFAULT_VERSION


def url(path: str) -> str:
    return f"{GRAPH}/{version()}/{path.lstrip('/')}"


def call(method: str, path: str, token: str | None, *, params: dict | None = None, form: dict | None = None,
         timeout: float = 120) -> dict:
    """One Graph call. Returns the JSON body or raises GraphError (or netio.NetError if there was no answer)."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = netio.request(method, url(path), params=params, form=form, headers=headers, timeout=timeout)
    data = r.json()
    if r.ok and "error" not in data:
        return data
    e = data.get("error") if isinstance(data.get("error"), dict) else {}
    msg = e.get("error_user_msg") or e.get("message") or f"HTTP {r.status}"
    raise GraphError(api_auth.redact(f"{msg} (code {e.get('code', '?')})")[:300], status=r.status, code=e.get("code"))


def page_for_account(platform: str, profile: str) -> tuple[str | None, str | None]:
    """The Page name / id an account is set up with in any campaign.json (if any)."""
    for folder in discover_campaigns(paths.CAMPAIGNS_DIR):
        try:
            for a in load_campaign(folder).accounts:
                if a.platform == platform and a.profile == profile and (a.page or a.page_id):
                    return a.page, a.page_id
        except Exception:  # a broken campaign shouldn't stop a login
            continue
    return None, None


def browser_user_token(creds: dict, open_url=webbrowser.open) -> str:
    redirect = creds.get("redirect_uri") or DEFAULT_REDIRECT
    u = urllib.parse.urlparse(redirect)

    def auth_url(redirect_uri: str, state: str) -> str:
        return f"https://www.facebook.com/{version()}/dialog/oauth?" + urllib.parse.urlencode({
            "client_id": creds["app_id"], "redirect_uri": redirect_uri, "state": state,
            "scope": ",".join(SCOPES), "response_type": "code"})

    code, redirect_uri = api_auth.loopback_code(auth_url, port=u.port or 80, host_name=u.hostname or "localhost",
                                                path=u.path or "/", open_url=open_url)
    data = call("GET", "oauth/access_token", None, params={
        "client_id": creds["app_id"], "client_secret": creds["app_secret"], "redirect_uri": redirect_uri, "code": code})
    return data["access_token"]


def long_lived(creds: dict, user_token: str) -> str:
    data = call("GET", "oauth/access_token", None, params={
        "grant_type": "fb_exchange_token", "client_id": creds["app_id"], "client_secret": creds["app_secret"],
        "fb_exchange_token": user_token})
    api_auth.remember_secret(data.get("access_token"))
    return data["access_token"]


def list_pages(user_token: str) -> list[dict]:
    data = call("GET", "me/accounts", user_token, params={
        "fields": "id,name,access_token,instagram_business_account{id,username}", "limit": "100"})
    pages = data.get("data") or []
    for p in pages:
        api_auth.remember_secret(p.get("access_token"))
    return pages


def pick_page(pages: list[dict], name: str | None, page_id: str | None, need_ig: bool) -> dict:
    cands = [p for p in pages if not need_ig or p.get("instagram_business_account")]
    if page_id:
        cands = [p for p in cands if str(p.get("id")) == str(page_id)]
    elif name:
        cands = [p for p in cands if p.get("name", "").strip().lower() == name.strip().lower()]
    if len(cands) == 1:
        return cands[0]
    listing = ", ".join(f"{p.get('name')} (id {p.get('id')})" for p in pages) or "none"
    if not cands:
        what = "a Facebook Page with a linked Instagram Business/Creator account" if need_ig else "that Facebook Page"
        raise GraphError(f"couldn't find {what}. Pages this login can manage: {listing}")
    raise GraphError(f"this login manages several Pages; pick one with --page \"<Page name>\". Pages: {listing}")


def meta_login(platform: str, profile: str, *, page: str | None = None, open_url=webbrowser.open,
               paste_token: bool = False, input_fn=getpass.getpass) -> bool:
    creds = api_auth.require("meta", "app_id", "app_secret")
    want_name, want_id = page_for_account(platform, profile)
    want_name = page or want_name
    if page:
        want_id = None
    try:
        if paste_token:
            short = input_fn("Paste a short-lived user token from the Graph API Explorer (hidden): ").strip()
            api_auth.remember_secret(short)
        else:
            short = browser_user_token(creds, open_url=open_url)
        user_token = long_lived(creds, short)
        chosen = pick_page(list_pages(user_token), want_name, want_id, need_ig=platform == "instagram")
    except (GraphError, api_auth.NeedsLogin, netio.NetError) as exc:
        print(f"Meta login did not finish: {exc}")
        return False
    if platform == "instagram":
        ig = chosen["instagram_business_account"]
        api_auth.save_token("instagram", profile, {
            "access_token": chosen["access_token"], "ig_user_id": str(ig["id"]), "username": ig.get("username", ""),
            "page_id": str(chosen["id"]), "page_name": chosen.get("name", "")})
        print(f"Saved the Instagram API login for instagram:{profile} (@{ig.get('username', '?')}, via Page {chosen.get('name')})")
    else:
        api_auth.save_token("facebook_page", profile, {
            "access_token": chosen["access_token"], "page_id": str(chosen["id"]), "page_name": chosen.get("name", "")})
        print(f"Saved the Facebook Page API login for facebook_page:{profile} (Page: {chosen.get('name')})")
    return True


def wait_for(fetch, done, *, timeout_s: float, poll_s: float, sleep=time.sleep, clock=time.monotonic):
    """Poll fetch() until done(result) is truthy; returns the last result, or None on timeout."""
    deadline = clock() + timeout_s
    while True:
        res = fetch()
        if done(res):
            return res
        if clock() >= deadline:
            return None
        sleep(poll_s)


def describe(obj) -> str:
    return json.dumps(obj)[:200] if obj else ""
