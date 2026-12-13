"""A tiny HTTP client on the standard library, used by the official-API adapters.

It never raises on an HTTP error status (you get a Response with that status), never follows redirects
(YouTube's resumable upload answers 308 on purpose), and never puts URLs or headers into error text,
because both can carry tokens or signed links. Tests replace `request` with a fake.
"""

from __future__ import annotations

import json as _json
import socket
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field


class NetError(Exception):
    """The request got no HTTP answer at all (DNS, refused, reset, timeout, TLS)."""


@dataclass
class Response:
    status: int
    headers: dict = field(default_factory=dict)  # lower-case header names
    body: bytes = b""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self) -> dict:
        try:
            value = _json.loads(self.body or b"{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {"data": value}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None  # surface 3xx (e.g. 308 Resume Incomplete) as a normal response


_opener = urllib.request.build_opener(_NoRedirect)


def with_params(url: str, params: dict | None) -> str:
    if not params:
        return url
    return url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)


def request(method: str, url: str, *, params: dict | None = None, headers: dict | None = None, data=None,
            json: dict | list | None = None, form: dict | None = None, timeout: float = 120.0) -> Response:
    hdrs = dict(headers or {})
    body = data
    if json is not None:
        body = _json.dumps(json).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json; charset=UTF-8")
    elif form is not None:
        body = urllib.parse.urlencode(form).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(with_params(url, params), data=body, headers=hdrs, method=method)
    try:
        with _opener.open(req, timeout=timeout) as resp:
            return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read())
    except urllib.error.HTTPError as exc:
        hdr = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        try:
            payload = exc.read() or b""
        except Exception:  # body already consumed / connection gone
            payload = b""
        return Response(exc.code, hdr, payload)
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as exc:
        reason = getattr(exc, "reason", None)
        raise NetError(f"{type(exc).__name__}" + (f" ({type(reason).__name__})" if reason is not None else "")) from None
