"""The MCP server: reads its secrets from the environment and wires the tools."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse
from starlette.routing import Mount, Route

from booking_core.auth import LOG_PATH, Credentials, RequireAuth
from booking_core.booking import Bookings
from booking_core.clients import Clients
from booking_core.directory import JobberDirectory
from booking_core.jobber import App, JobberClient
from booking_core.log_page import HEADERS, render_log
from booking_core.quotes import JobberQuotes, QuoteDesk
from booking_core.schedule import JobberSchedule
from booking_core.settings import load_settings
from booking_core.slots import MIN_KEY_BYTES
from booking_core.store import Store
from booking_core.tools import BookingServer, Tools
from n8n_edition import bridge
from n8n_edition.actions import Actions
from reactivation.release import hourly, run_once, summary
from scripts.demo_state import demo_start
from scripts.ghl import Ghl

SETTINGS_PATH = Path(__file__).parent / "settings.yaml"
# Written by `make reset`; absent outside a demo.
DEMO_STATE_PATH = SETTINGS_PATH.with_name("settings.local.yaml")
MIN_SECRET_CHARS = 32
JOBBER_TIMEOUT = 30


@dataclass(frozen=True)
class Config:
    public_host: str | None
    credentials: Credentials
    slot_key: bytes = field(repr=False)
    jobber: App = field(repr=False)
    jobber_api_version: str
    db_path: str
    demo_state_path: Path = DEMO_STATE_PATH
    # GHL token and location, set only when this server runs the hourly release.
    release_ghl: tuple[str, str] | None = field(default=None, repr=False)
    # The same pair, set only when this server answers n8n.
    bridge_ghl: tuple[str, str] | None = field(default=None, repr=False)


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
    settings = load_settings(SETTINGS_PATH)
    store = Store(config.db_path)
    http = http or httpx.AsyncClient(timeout=JOBBER_TIMEOUT)
    jobber = JobberClient(http, store, config.jobber, config.jobber_api_version)
    quotes = JobberQuotes(jobber, settings)
    directory = JobberDirectory(jobber)
    tools = Tools(
        Clients(directory, store, settings),
        Bookings(
            JobberSchedule(jobber, settings),
            store,
            settings,
            config.slot_key,
            search_from=lambda: demo_start(config.demo_state_path, settings),
            quotes=quotes,
        ),
        QuoteDesk(quotes, store, settings, directory),
        store,
        settings,
    )
    n8n_routes, n8n_tools = [], ()
    if config.bridge_ghl:
        ghl_for_n8n = Ghl(http, *config.bridge_ghl)
        n8n_routes = bridge.routes(ghl_for_n8n, store, settings)
        n8n_tools = Actions(ghl_for_n8n, store).all()
    mcp = BookingServer(tools, n8n_tools)
    mcp_app = mcp.streamable_http_app(
        stateless_http=True, transport_security=transport_security(config.public_host)
    )

    async def audit_page(request: Request) -> HTMLResponse:
        return HTMLResponse(render_log(store.audit_rows()), headers=HEADERS)

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async with http, mcp.session_manager.run():
            release = None
            if config.release_ghl:
                # In this process, so only one holds Jobber's rotating refresh token.
                ghl = Ghl(http, *config.release_ghl)

                async def run() -> str:
                    return summary(*await run_once(jobber, ghl, store, settings))

                release = asyncio.create_task(hourly(run))
            try:
                yield
            finally:
                if release:
                    release.cancel()
                    with suppress(asyncio.CancelledError):
                        await release
                    # A token refresh outlives the cancel: let it save before http closes.
                    async with jobber.token_lock:
                        pass

    return Starlette(
        routes=[
            Route("/healthz", healthz),
            Route(LOG_PATH, audit_page),
            *n8n_routes,
            Mount("/", app=mcp_app),  # "/" must stay last
        ],
        middleware=[Middleware(RequireAuth, credentials=config.credentials)],
        lifespan=lifespan,
    )


def app_from_env() -> Starlette:
    """For `uvicorn server:app_from_env --factory`."""
    logging.basicConfig(level=logging.INFO)
    return create_app(load_config(os.environ))
