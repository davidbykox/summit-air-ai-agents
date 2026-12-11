"""Who may call the server. Default-deny: every path needs credentials unless named here.

GHL sends one static bearer token. /log takes Basic, so a browser can log in."""

import base64
import hmac
from dataclasses import dataclass, field

from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

OPEN_PATHS = frozenset({"/healthz"})
LOG_PATH = "/log"


@dataclass(frozen=True)
class Credentials:
    client_id: str
    secret: str = field(repr=False)


def matches(header: str, scheme: str, expected: str) -> bool:
    sent_scheme, _, sent = header.partition(" ")
    # Compared as bytes in constant time: a header may hold non-ASCII text.
    return sent_scheme.lower() == scheme and hmac.compare_digest(
        sent.encode("latin-1"), expected.encode("ascii")
    )


class RequireAuth:
    def __init__(
        self, app: ASGIApp, credentials: Credentials, open_paths: frozenset[str] = OPEN_PATHS
    ) -> None:
        self.app = app
        self.credentials = credentials
        self.open_paths = open_paths

    def allows(self, path: str, header: str) -> bool:
        if path in self.open_paths:
            return True
        if path != LOG_PATH:
            return matches(header, "bearer", self.credentials.secret)
        pair = f"{self.credentials.client_id}:{self.credentials.secret}"
        return matches(header, "basic", base64.b64encode(pair.encode()).decode())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return
        if self.allows(scope["path"], Headers(scope=scope).get("authorization", "")):
            await self.app(scope, receive, send)
            return
        challenge = 'Basic realm="summit-log"' if scope["path"] == LOG_PATH else "Bearer"
        response = PlainTextResponse(
            "Unauthorized", status_code=401, headers={"WWW-Authenticate": challenge}
        )
        await response(scope, receive, send)
