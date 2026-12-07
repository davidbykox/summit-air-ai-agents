"""One-time Jobber login: `make login`. Stores the tokens in the SQLite file.

`--export FILE` and `--import FILE` move the login to another machine's database."""

import argparse
import asyncio
import json
import os
import secrets
import time
import webbrowser
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from booking_core.jobber import App, JobberClient, authorize_url, exchange_code
from booking_core.store import Store, Tokens

PORT = 8765
REDIRECT_URI = f"http://localhost:{PORT}/callback"
WAIT_SECONDS = 600  # Jobber's codes live this long


def read_code(path: str, state: str) -> str:
    query = {key: values[0] for key, values in parse_qs(urlsplit(path).query).items()}
    if not secrets.compare_digest(query.get("state", "").encode(), state.encode()):
        raise ValueError("the callback's state does not match this login")
    if "code" not in query:
        raise ValueError(f"Jobber sent no code: {query.get('error', 'unknown reason')}")
    return query["code"]


def wait_for_code(state: str) -> str:
    codes: list[str] = []

    class Callback(BaseHTTPRequestHandler):
        timeout = 5  # a silent connection must not block the real callback

        def do_GET(self) -> None:
            try:
                if urlsplit(self.path).path != "/callback":
                    raise ValueError("not the callback")
                codes.append(read_code(self.path, state))
            except ValueError as error:
                self.send_error(400, str(error))
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Logged in. You can close this tab.")

        def log_message(self, *args: object) -> None:
            pass  # the request line holds the code

    deadline = time.monotonic() + WAIT_SECONDS
    with HTTPServer(("127.0.0.1", PORT), Callback) as server:
        server.timeout = 1
        while not codes and time.monotonic() < deadline:
            server.handle_request()
    if not codes:
        raise SystemExit("No approval arrived in time. Run it again.")
    return codes[0]


def export_tokens(store: Store, path: Path) -> None:
    """Moves, never copies: with rotation on, a second holder breaks the login."""
    if not (tokens := store.tokens()):
        raise SystemExit("No Jobber tokens here: run `make login` first.")
    # A new file only (never over one still to be imported), readable by its owner.
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(handle, "w", encoding="utf-8") as file:
        json.dump(asdict(tokens), file)
    store.delete_tokens()


def import_tokens(store: Store, path: Path) -> None:
    tokens = Tokens(**json.loads(path.read_text(encoding="utf-8")))
    if (held := store.tokens()) and held.expires_at > tokens.expires_at:
        raise SystemExit(f"{path} is older than the login already here: not imported.")
    store.save_tokens(tokens)
    path.unlink()


async def login(store: Store) -> None:
    app = App(os.environ["JOBBER_CLIENT_ID"], os.environ["JOBBER_CLIENT_SECRET"])
    version = os.environ["JOBBER_API_VERSION"]
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(64)

    url = authorize_url(app, REDIRECT_URI, state, verifier)
    print(f"Approve the app in the browser, on the developer TEST account:\n{url}")
    webbrowser.open(url)
    code = wait_for_code(state)

    async with httpx.AsyncClient(timeout=20) as http:
        tokens = await exchange_code(http, app, code, REDIRECT_URI, verifier, time.time())
        store.save_tokens(tokens)
        jobber = JobberClient(http, store, app, version)
        account = (await jobber.gql("query { account { id name } }"))["account"]
    print(f"Connected to Jobber account {account['name']!r} ({account['id']}).")
    print("If that is not the test account, log in to the right one and run this again.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--export", type=Path, metavar="FILE", help="move the tokens to FILE")
    choice.add_argument("--import", type=Path, metavar="FILE", dest="source")
    args = parser.parse_args()
    store = Store(os.getenv("DB_PATH") or "app.db")
    if args.export:
        export_tokens(store, args.export)
        print(f"Tokens moved to {args.export}. Import them on the server, then delete it.")
    elif args.source:
        import_tokens(store, args.source)
        print("Tokens imported and the file deleted.")
    else:
        asyncio.run(login(store))


if __name__ == "__main__":
    main()
