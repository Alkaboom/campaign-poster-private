"""A fake for campaign_poster.netio.request: route by (method, url substring) to handler functions."""

from __future__ import annotations

import json
import threading
from urllib.parse import parse_qs, urlparse

from campaign_poster import netio


class Call:
    def __init__(self, method, url, params, headers, data, json_body, form):
        self.method, self.url, self.params, self.headers = method, url, params or {}, headers or {}
        self.json, self.form = json_body, form or {}
        if hasattr(data, "read"):
            data = data.read()
        self.data = data

    @property
    def query(self) -> dict:
        return {k: v[0] for k, v in parse_qs(urlparse(self.url).query).items()}


def resp(status=200, body=None, headers=None) -> netio.Response:
    raw = body if isinstance(body, bytes) else json.dumps(body if body is not None else {}).encode()
    return netio.Response(status, {k.lower(): v for k, v in (headers or {}).items()}, raw)


class FakeNet:
    def __init__(self):
        self.routes: list[tuple[str, str, object]] = []
        self.calls: list[Call] = []
        self.lock = threading.Lock()

    def on(self, method: str, fragment: str, handler):
        """handler: a Response, a list of Responses (served in order, last one repeats), an Exception, or a callable(call)."""
        if isinstance(handler, list):
            queue = list(handler)

            def serve(_call, q=queue):
                item = q.pop(0) if len(q) > 1 else q[0]
                if isinstance(item, Exception):
                    raise item
                return item
            self.routes.insert(0, (method, fragment, serve))
        else:
            self.routes.insert(0, (method, fragment, handler))
        return self

    def __call__(self, method, url, *, params=None, headers=None, data=None, json=None, form=None, timeout=0):
        call = Call(method, url, params, headers, data, json, form)
        with self.lock:
            self.calls.append(call)
        for m, frag, handler in self.routes:
            if m == method and frag in url:
                if isinstance(handler, Exception):
                    raise handler
                if isinstance(handler, netio.Response):
                    return handler
                return handler(call)
        raise AssertionError(f"unexpected request {method} {url}")

    def find(self, method: str, fragment: str) -> list[Call]:
        return [c for c in self.calls if c.method == method and fragment in c.url]
