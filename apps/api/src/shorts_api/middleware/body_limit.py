"""Refuse an over-large request body before the framework parses or spools it.

Starlette reads a multipart body into temporary files before the route runs, so the per-type caps
of the upload routes cannot protect the temporary disk. nginx bounds the body in the shipped
topology; uploads get the same bounds here, for an API that is reached without it.
"""

from __future__ import annotations

import os
import re
from typing import Final

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MIB: Final = 1024 * 1024
# The longest script the schemas accept is 500,000 characters, 12 bytes each when JSON-escaped.
DEFAULT_GENERAL_LIMIT: Final = 8 * MIB
_DETAIL: Final = "Request body is too large"
# The file caps of routes/creator_assets.py plus 1 MiB of multipart framing, as in
# apps/studio-web/nginx.conf.template; tests keep both in step.
_UPLOAD_ROUTE: Final = re.compile(r"/api/creator/workspaces/[0-9]+/assets(?P<kind>/audio|/videos)?")
_UPLOAD_LIMITS: Final = {None: 26 * MIB, "/audio": 101 * MIB, "/videos": 501 * MIB}


def general_limit_from_env() -> int:
    """`API_MAX_BODY_BYTES`: the limit of every route that takes no file; 0 disables it."""
    raw = os.getenv("API_MAX_BODY_BYTES", "").strip()
    if not raw:
        return DEFAULT_GENERAL_LIMIT
    if not (raw.isascii() and raw.isdecimal()):
        raise ValueError(f"API_MAX_BODY_BYTES must be a non-negative integer number of bytes, got {raw!r}")
    return int(raw)


def body_limit_for(path: str, general_limit: int) -> int | None:
    match = _UPLOAD_ROUTE.fullmatch(path)
    if match is not None:
        return _UPLOAD_LIMITS[match["kind"]]
    return general_limit or None


def _declared_length(scope: Scope) -> int:
    """The largest well-formed Content-Length; anything else is left to the running count."""
    values = [value for name, value in scope["headers"] if name.lower() == b"content-length"]
    return max((int(value) for value in values if value.isdigit() and len(value) <= 20), default=0)


class BodyLimitMiddleware:
    """Installed innermost, so that a refusal passes through CORS, authentication and logging."""

    def __init__(self, app: ASGIApp, general_limit: int) -> None:
        self.app = app
        self.general_limit = general_limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit = body_limit_for(scope["path"], self.general_limit) if scope["type"] == "http" else None
        if limit is None:
            await self.app(scope, receive, send)
            return
        if _declared_length(scope) > limit:
            await JSONResponse({"detail": _DETAIL}, status_code=413)(scope, receive, send)
            return
        received = 0

        async def counted() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    # Raised inside the parser, before this chunk is spooled; the application's
                    # own HTTPException handler turns it into the 413 response.
                    raise HTTPException(status_code=413, detail=_DETAIL)
            return message

        await self.app(scope, counted, send)
