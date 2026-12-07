"""The only module that talks to Jobber: OAuth tokens, throttling, paging and userErrors.

Sources, all on https://developer.getjobber.com/docs/ :
building_your_app/app_authorization, building_your_app/refresh_token_rotation,
using_jobbers_api/api_queries_and_mutations, using_jobbers_api/api_rate_limits."""

import asyncio
import base64
import hashlib
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import reduce
from urllib.parse import urlencode

import httpx

from booking_core.store import Store, Tokens

AUTHORIZE_URL = "https://api.getjobber.com/api/oauth/authorize"
TOKEN_URL = "https://api.getjobber.com/api/oauth/token"
GRAPHQL_URL = "https://api.getjobber.com/api/graphql"
TOKEN_LIFETIME = 3600
REFRESH_EARLY = 60  # seconds before expiry
ATTEMPTS = 4
LOW_BUDGET = 1000  # query cost points
# A line that starts a mutation, so no caller has to remember to say so.
IS_MUTATION = re.compile(r"^\s*mutation\b", re.MULTILINE)

log = logging.getLogger("summit.jobber")


class JobberError(Exception):
    """Jobber refused the request."""


class JobberUnavailable(JobberError):
    """No usable answer. A mutation may or may not have run."""


class JobberAuthError(JobberUnavailable):
    """No working token: someone has to log in again."""


class JobberUserError(JobberError):
    """A mutation was understood and rejected."""


@dataclass(frozen=True)
class App:
    client_id: str
    client_secret: str


def authorize_url(app: App, redirect_uri: str, state: str, verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    query = {
        "response_type": "code",
        "client_id": app.client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
        "code_challenge_method": "S256",
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


async def request_tokens(
    http: httpx.AsyncClient, app: App, grant: Mapping[str, str], now: float
) -> Tokens:
    """Never retried: with rotation on, a refresh token works only once."""
    form = {"client_id": app.client_id, "client_secret": app.client_secret, **grant}
    try:
        response = await http.post(TOKEN_URL, data=form)
        response.raise_for_status()
        body = response.json()
        tokens = Tokens(
            body["access_token"],
            body["refresh_token"],
            int(now) + int(body.get("expires_in") or TOKEN_LIFETIME),
        )
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        # Names the failure only: the form and the body hold secrets.
        status = getattr(getattr(error, "response", None), "status_code", type(error).__name__)
        raise JobberAuthError(f"Jobber token request failed: {status}") from None
    if warning := body.get("warning"):
        log.warning("Jobber token warning: %s", warning)
    return tokens


async def exchange_code(
    http: httpx.AsyncClient, app: App, code: str, redirect_uri: str, verifier: str, now: float
) -> Tokens:
    grant = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    }
    return await request_tokens(http, app, grant, now)


def seconds_to_restore(cost: Mapping, needed: float) -> float:
    status = cost["throttleStatus"]
    return max(0.0, (needed - status["currentlyAvailable"]) / status["restoreRate"])


def is_throttled(errors: list[dict]) -> bool:
    return any(error.get("extensions", {}).get("code") == "THROTTLED" for error in errors)


def read_body(response: httpx.Response) -> dict:
    """The reply, if it has the shape the code relies on."""
    try:
        body = response.json()
    except ValueError as error:
        raise JobberUnavailable("Jobber sent a reply that is not JSON") from error
    if isinstance(body, dict):
        errors = body.get("errors", [])
        data = body.get("data", {})
        if (
            isinstance(errors, list)
            and all(isinstance(error, dict) for error in errors)
            # Jobber sends "data": null beside the errors of a refused mutation.
            and (isinstance(data, dict) or (data is None and errors))
        ):
            return body
    raise JobberUnavailable("Jobber sent a reply of an unknown shape")


def check_user_errors(data: Mapping) -> None:
    for payload in data.values():
        if isinstance(payload, dict) and (problems := payload.get("userErrors")):
            raise JobberUserError(
                "; ".join(
                    f"{'.'.join(map(str, problem.get('path') or []))}: {problem['message']}"
                    for problem in problems
                )
            )


class JobberClient:
    def __init__(
        self,
        http: httpx.AsyncClient,
        store: Store,
        app: App,
        api_version: str,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.http = http
        self.store = store
        self.app = app
        self.api_version = api_version
        self.clock = clock
        self.sleep = sleep
        self.token_lock = asyncio.Lock()
        self.rejected_token: str | None = None
        self.budget_wait = 0.0

    async def access_token(self) -> str:
        # Shielded: a cancelled tool call must not drop a rotated refresh token.
        return await asyncio.shield(self.current_token())

    async def current_token(self) -> str:
        # Under one lock, and re-read inside it, so two calls never refresh at once.
        async with self.token_lock:
            tokens = self.store.tokens()
            if tokens is None:
                raise JobberAuthError("no Jobber tokens: run scripts/oauth_bootstrap.py")
            expiring = tokens.expires_at - REFRESH_EARLY <= self.clock()
            if expiring or tokens.access_token == self.rejected_token:
                grant = {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token}
                tokens = await request_tokens(self.http, self.app, grant, self.clock())
                self.store.save_tokens(tokens)  # before use: the old pair is now dead
            return tokens.access_token

    async def backoff(self, attempt: int, at_least: float = 0.0) -> None:
        await self.sleep(max(at_least, 2**attempt) + random.random())

    async def gql(self, document: str, variables: Mapping | None = None) -> dict:
        """The response data. Retries only what Jobber is known not to have run."""
        may_repeat = not IS_MUTATION.search(document)
        refreshed = False
        for attempt in range(ATTEMPTS):
            last = attempt == ATTEMPTS - 1
            token = await self.access_token()
            if self.budget_wait:
                wait, self.budget_wait = self.budget_wait, 0.0
                await self.sleep(wait)
            try:
                response = await self.http.post(
                    GRAPHQL_URL,
                    json={"query": document, "variables": dict(variables or {})},
                    headers={
                        "Authorization": f"Bearer {token}",
                        "X-JOBBER-GRAPHQL-VERSION": self.api_version,
                    },
                )
            except httpx.HTTPError as error:
                if not may_repeat or last:
                    raise JobberUnavailable(f"Jobber: {type(error).__name__}") from error
                await self.backoff(attempt)
                continue

            if response.status_code == 401:
                if refreshed:
                    raise JobberAuthError("Jobber rejected a fresh token")
                self.rejected_token, refreshed = token, True
                continue
            if response.status_code == 429:
                if not last:
                    await self.backoff(attempt)
                continue
            if response.status_code >= 500:
                if not may_repeat or last:
                    raise JobberUnavailable(f"Jobber: HTTP {response.status_code}")
                await self.backoff(attempt)
                continue
            if response.status_code != 200:
                raise JobberError(f"Jobber: HTTP {response.status_code}")

            body = read_body(response)
            cost = (body.get("extensions") or {}).get("cost")
            if errors := body.get("errors"):
                if not (cost and is_throttled(errors)):
                    raise JobberError("; ".join(error["message"] for error in errors))
                needed = cost["requestedQueryCost"]
                if needed > cost["throttleStatus"]["maximumAvailable"]:
                    raise JobberError(f"query cost {needed} is more than Jobber ever allows")
                if not last:
                    await self.backoff(attempt, seconds_to_restore(cost, needed))
                continue
            if "data" not in body:
                raise JobberError(body.get("error", {}).get("message", "Jobber sent no data"))
            if cost:
                self.budget_wait = seconds_to_restore(cost, LOW_BUDGET)
            check_user_errors(body["data"])
            return body["data"]
        raise JobberUnavailable("Jobber stayed busy")

    async def every_node(
        self, document: str, variables: Mapping, path: tuple[str, ...]
    ) -> list[dict]:
        """All pages of one collection. The query takes $after and selects nodes and pageInfo."""
        nodes: list[dict] = []
        cursor = None
        while True:
            data = await self.gql(document, {**variables, "after": cursor})
            connection = reduce(lambda part, key: part[key], path, data)
            nodes += connection["nodes"]
            page = connection["pageInfo"]
            if not page["hasNextPage"]:
                return nodes
            if page["endCursor"] == cursor:
                raise JobberError("Jobber repeated a page cursor")
            cursor = page["endCursor"]
