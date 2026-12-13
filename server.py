"""The MCP server: reads its secrets from the environment and wires the tools."""

import asyncio
import logging
import os
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route

from booking_core.auth import LOG_PATH, OPEN_PATHS, Credentials, RequireAuth
from booking_core.booking import Bookings
from booking_core.clients import Clients
from booking_core.directory import JobberDirectory
from booking_core.jobber import App, JobberClient, JobberError
from booking_core.log_page import HEADERS, render_log
from booking_core.quotes import JobberQuotes, QuoteDesk
from booking_core.roster import DEFAULT_SLUG, load_roster
from booking_core.routing import RoutedTools
from booking_core.schedule import JobberSchedule
from booking_core.settings import Settings, load_settings  # noqa: F401  (scripts import it from here)
from booking_core.slots import MIN_KEY_BYTES
from booking_core.store import Store
from booking_core.tools import BookingServer, Tools
from n8n_edition import bridge
from n8n_edition.actions import Actions
from reactivation.release import hourly, run_once, summary
from scripts.demo_state import demo_start
from scripts.ghl import Ghl
from voice_line.clear import clear_old_calls
from voice_line.feed import FEED_PATH, build_feed
from voice_line.limits import CALL_MAP_HOURS, STAMP, allow_call, good_call_id

SETTINGS_PATH = Path(__file__).parent / "settings.yaml"
# One yaml per extra demo client: docs/new-demo.md.
CLIENTS_DIR = Path(__file__).parent / "clients"
PAGES_ORIGIN = "https://davidbykox.github.io"
# Written by `make reset`; absent outside a demo.
DEMO_STATE_PATH = SETTINGS_PATH.with_name("settings.local.yaml")
MIN_SECRET_CHARS = 32
MIN_INBOUND_TOKEN_CHARS = 20
INBOUND_PATH = "/retell/inbound/"
JOBBER_TIMEOUT = 30
DEEP_HEALTH_PATH = "/healthz/deep"
# The smallest read that proves the saved Jobber login still works.
DEEP_HEALTH_QUERY = "query { users(first: 1) { nodes { id } } }"


@dataclass(frozen=True)
class Config:
    public_host: str | None
    credentials: Credentials
    slot_key: bytes = field(repr=False)
    jobber: App = field(repr=False)
    jobber_api_version: str
    db_path: str
    demo_state_path: Path = DEMO_STATE_PATH
    clients_dir: Path = CLIENTS_DIR
    # GHL token and location, set only when this server runs the hourly release.
    release_ghl: tuple[str, str] | None = field(default=None, repr=False)
    # The public phone line: six booking tools, no email, nothing that messages customers.
    voice_line: bool = False
    # The same pair, set only when this server answers n8n.
    bridge_ghl: tuple[str, str] | None = field(default=None, repr=False)
    # The secret in the address Retell calls for each inbound call; empty = no call limits.
    inbound_token: str = field(default="", repr=False)


def required(env: Mapping[str, str], name: str) -> str:
    if value := env.get(name, "").strip():
        return value
    raise ValueError(f"{name} is not set: see .env.example")


def load_config(env: Mapping[str, str]) -> Config:
    """Fails at startup rather than running open. Names variables, never their values."""
    client_id = required(env, "MCP_CLIENT_ID")
    if not client_id.isascii() or ":" in client_id:
        raise ValueError("MCP_CLIENT_ID must be ASCII without a colon")
    secret = required(env, "MCP_CLIENT_SECRET")
    if not secret.isascii() or len(secret) < MIN_SECRET_CHARS:
        raise ValueError(f"MCP_CLIENT_SECRET needs at least {MIN_SECRET_CHARS} ASCII characters")
    try:
        slot_key = bytes.fromhex(required(env, "SLOT_SIGNING_KEY"))
    except ValueError:
        slot_key = b""
    if len(slot_key) < MIN_KEY_BYTES:
        raise ValueError(f"SLOT_SIGNING_KEY needs {MIN_KEY_BYTES} random bytes written as hex")
    voice_line = env.get("VOICE_LINE") == "1"
    if voice_line and "1" in (env.get("RELEASE_HOURLY"), env.get("N8N_BRIDGE")):
        message = "VOICE_LINE cannot run with RELEASE_HOURLY or N8N_BRIDGE: both message customers"
        raise ValueError(message)

    inbound_token = env.get("VOICE_INBOUND_TOKEN", "").strip()
    if inbound_token and not (
        voice_line
        and len(inbound_token) >= MIN_INBOUND_TOKEN_CHARS
        and re.fullmatch(r"[A-Za-z0-9_-]+", inbound_token)
    ):
        raise ValueError(
            f"VOICE_INBOUND_TOKEN needs VOICE_LINE=1 and {MIN_INBOUND_TOKEN_CHARS}+ letters, digits, - or _"
        )

    def ghl_pair(flag: str) -> tuple[str, str] | None:
        if env.get(flag) != "1":
            return None
        return required(env, "GHL_API_TOKEN"), required(env, "GHL_LOCATION_ID")

    return Config(
        public_host=env.get("PUBLIC_HOST") or None,
        credentials=Credentials(client_id, secret),
        slot_key=slot_key,
        jobber=App(required(env, "JOBBER_CLIENT_ID"), required(env, "JOBBER_CLIENT_SECRET")),
        jobber_api_version=required(env, "JOBBER_API_VERSION"),
        db_path=env.get("DB_PATH") or "app.db",
        release_ghl=ghl_pair("RELEASE_HOURLY"),
        bridge_ghl=ghl_pair("N8N_BRIDGE"),
        voice_line=voice_line,
        inbound_token=inbound_token,
    )


async def healthz(request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


def transport_security(public_host: str | None) -> TransportSecuritySettings | None:
    """None keeps the SDK default, which accepts localhost only."""
    if not public_host:
        return None
    hosts = [public_host, "localhost", "127.0.0.1"]
    return TransportSecuritySettings(allowed_hosts=hosts + [f"{host}:*" for host in hosts])


def create_app(config: Config, http: httpx.AsyncClient | None = None) -> Starlette:
    """One per process: the booking and client locks live here."""
    roster = load_roster(SETTINGS_PATH, config.clients_dir)
    settings = roster.by_slug[DEFAULT_SLUG]
    store = Store(config.db_path)
    http = http or httpx.AsyncClient(timeout=JOBBER_TIMEOUT)
    jobber = JobberClient(http, store, config.jobber, config.jobber_api_version)
    directory = JobberDirectory(jobber)

    def tools_for(client: Settings) -> Tools:
        quotes = JobberQuotes(jobber, client)
        return Tools(
            Clients(directory, store, client),
            Bookings(
                JobberSchedule(jobber, client),
                store,
                client,
                config.slot_key,
                search_from=lambda: demo_start(config.demo_state_path, client),
                quotes=quotes,
            ),
            QuoteDesk(quotes, store, client, directory),
            store,
            client,
        )

    tools = tools_for(settings)
    # The phone line answers every client; the other editions answer Summit Air only.
    phone_tools = (
        RoutedTools({slug: tools_for(own) for slug, own in roster.by_slug.items()}, store)
        if config.voice_line
        else tools
    )
    feed_routes: list[Route] = []
    inbound_path = INBOUND_PATH + config.inbound_token
    if config.voice_line:

        async def calendar(request: Request) -> JSONResponse:
            return JSONResponse(
                build_feed(store, settings, datetime.now(UTC)),
                headers={
                    "Access-Control-Allow-Origin": PAGES_ORIGIN,
                    "Cache-Control": "no-store",
                },
            )

        feed_routes.append(Route(FEED_PATH, calendar))
        if config.inbound_token:

            async def inbound(request: Request) -> JSONResponse:
                try:
                    body = await request.json()
                    # Retell nests the call under "call_inbound"; a flat body is read too.
                    call = body.get("call_inbound", body)
                    number, call_id = call["from_number"], good_call_id(call.get("call_id"))
                    dialled = call.get("to_number")
                except (ValueError, KeyError, TypeError, AttributeError):
                    number, call_id, dialled = None, None, None  # a body we can't read is let through
                if not isinstance(number, str):
                    number = None
                client_slug = roster.slug_for_number(dialled if isinstance(dialled, str) else None)
                client_limits = roster.by_slug[client_slug].voice_limits
                allowed = allow_call(
                    store,
                    config.slot_key,
                    number,
                    datetime.now(UTC),
                    client_limits,
                    call_id,
                )
                if allowed and call_id:
                    now = datetime.now(UTC)
                    store.remember_call_client(
                        call_id,
                        client_slug,
                        now.strftime(STAMP),
                        (now - timedelta(hours=CALL_MAP_HOURS)).strftime(STAMP),
                    )
                logging.getLogger(__name__).info("inbound call %s", "let in" if allowed else "rejected")
                return JSONResponse({"call_inbound": {} if allowed else {"reject": True}})

            feed_routes.append(Route(inbound_path, inbound, methods=["POST"]))
    n8n_routes, n8n_tools = [], ()
    if config.bridge_ghl:
        ghl_for_n8n = Ghl(http, *config.bridge_ghl)
        n8n_routes = bridge.routes(ghl_for_n8n, store, settings)
        n8n_tools = Actions(ghl_for_n8n, store).all()
    mcp = BookingServer(phone_tools, n8n_tools, voice=config.voice_line)
    mcp_app = mcp.streamable_http_app(
        stateless_http=True, transport_security=transport_security(config.public_host)
    )

    async def deep_health(request: Request) -> PlainTextResponse:
        """Behind the token: a Jobber read, so a dead refresh token shows up here first."""
        try:
            await jobber.gql(DEEP_HEALTH_QUERY)
        except JobberError as error:
            # The class only: an error message could hold account details.
            return PlainTextResponse(f"jobber: {type(error).__name__}", status_code=503)
        return PlainTextResponse("ok")

    async def audit_page(request: Request) -> HTMLResponse:
        return HTMLResponse(render_log(store.audit_rows()), headers=HEADERS)

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async with http, mcp.session_manager.run():
            loops: list[asyncio.Task[None]] = []
            if config.release_ghl:
                # In this process, so only one holds Jobber's rotating refresh token.
                ghl = Ghl(http, *config.release_ghl)

                async def run() -> str:
                    return summary(*await run_once(jobber, ghl, store, settings))

                loops.append(asyncio.create_task(hourly(run)))
            if config.voice_line:

                async def clear() -> str:
                    return await clear_old_calls(jobber, store, datetime.now(UTC))

                loops.append(asyncio.create_task(hourly(clear, name="clear calls")))
            try:
                yield
            finally:
                for loop in loops:
                    loop.cancel()
                    with suppress(asyncio.CancelledError):
                        await loop
                if loops:
                    # A token refresh outlives the cancel: let it save before http closes.
                    async with jobber.token_lock:
                        pass

    return Starlette(
        routes=[
            Route("/healthz", healthz),
            Route(DEEP_HEALTH_PATH, deep_health),
            *feed_routes,
            Route(LOG_PATH, audit_page),
            *n8n_routes,
            Mount("/", app=mcp_app),  # "/" must stay last
        ],
        middleware=[
            Middleware(
                RequireAuth,
                credentials=config.credentials,
                open_paths=OPEN_PATHS
                | ({FEED_PATH} if config.voice_line else set())
                | ({inbound_path} if config.inbound_token else set()),
            )
        ],
        lifespan=lifespan,
    )


def app_from_env() -> Starlette:
    """For `uvicorn server:app_from_env --factory`."""
    logging.basicConfig(level=logging.INFO)
    return create_app(load_config(os.environ))
