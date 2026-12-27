"""Bind application commands to the current transaction without a loopback HTTP call."""

from urllib.parse import urlsplit

from fastapi import Request

from ..db import uid
from .contracts import Context


def command_request(ctx: Context, method: str, path: str) -> Request:
    base = urlsplit(ctx.base_url)
    return Request(
        {
            "type": "http",
            "app": ctx.app,
            "method": method,
            "scheme": base.scheme,
            "path": path,
            "query_string": b"",
            "headers": [
                (b"host", base.netloc.encode("ascii")),
                (b"idempotency-key", uid().encode("ascii")),
            ],
        }
    )
