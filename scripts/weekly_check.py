"""The weekly health check for the public demo, run by .github/workflows/weekly-check.yml.

Free checks: the server answers, its Jobber login still works, the public calendar feed loads,
and Retell's agent and phone number are still wired to it. Then one Retell simulation, a
different saved test case each week, which costs a few cents and calls the real MCP server.

    uv run --env-file .env python -m scripts.weekly_check

Exits 1 if anything failed, so GitHub emails the repo owner."""

import os
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date

import httpx

SERVER_URL = "https://summit-booking.fly.dev"
RETELL_URL = "https://api.retellai.com"
INBOUND_PATH = "/retell/inbound/"
POLL_SECONDS = 15
POLL_LIMIT_SECONDS = 15 * 60


@dataclass(frozen=True)
class Setup:
    server_url: str
    mcp_secret: str
    retell_key: str
    agent_id: str
    phone_number: str
    test_case_ids: tuple[str, ...]


def load_setup(env: Mapping[str, str]) -> Setup:
    ids = tuple(part.strip() for part in env.get("RETELL_TEST_CASE_IDS", "").split(",") if part.strip())
    return Setup(
        server_url=(env.get("SERVER_URL") or SERVER_URL).rstrip("/"),
        mcp_secret=env["MCP_CLIENT_SECRET"],
        retell_key=env["RETELL_API_KEY"],
        agent_id=env["RETELL_AGENT_ID"],
        phone_number=env["RETELL_PHONE_NUMBER"],
        test_case_ids=ids,
    )


def pick_case(ids: tuple[str, ...], today: date) -> str:
    """One case a week, in turn, changing on Mondays. Counted from day 1 (a Monday), not by
    ISO week number, so the turn carries on across New Year."""
    if not ids:
        raise ValueError("RETELL_TEST_CASE_IDS is empty")
    return ids[(today.toordinal() - 1) // 7 % len(ids)]


class Check:
    def __init__(self) -> None:
        self.failures: list[str] = []

    def result(self, name: str, ok: bool, detail: str = "") -> bool:
        print(f"{'PASS' if ok else 'FAIL'}  {name}{f'  ({detail})' if detail else ''}")
        if not ok:
            self.failures.append(name)
        return ok


def run(
    setup: Setup,
    http: httpx.Client,
    today: date,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """The names of the checks that failed; empty means all passed."""
    check = Check()
    retell = {"Authorization": f"Bearer {setup.retell_key}"}

    def get(url: str, **kwargs) -> httpx.Response | None:
        try:
            return http.get(url, **kwargs)
        except httpx.HTTPError as error:
            print(f"      {url.split('?')[0]}: {type(error).__name__}")
            return None

    reply = get(f"{setup.server_url}/healthz")
    check.result("server is up", bool(reply and reply.status_code == 200 and reply.text == "ok"))

    reply = get(
        f"{setup.server_url}/healthz/deep",
        headers={"Authorization": f"Bearer {setup.mcp_secret}"},
    )
    check.result(
        "Jobber login works",
        bool(reply and reply.status_code == 200),
        reply.text[:60] if reply is not None and reply.status_code != 200 else "",
    )

    reply = get(f"{setup.server_url}/calendar.json")
    feed_ok = False
    if reply is not None and reply.status_code == 200:
        try:
            reply.json()
            feed_ok = True
        except ValueError:
            pass
    check.result("public calendar feed loads", feed_ok)

    agent: dict = {}
    reply = get(f"{RETELL_URL}/get-agent/{setup.agent_id}", headers=retell)
    if check.result("Retell agent exists", bool(reply and reply.status_code == 200)):
        agent = reply.json()

    reply = get(f"{RETELL_URL}/get-phone-number/{setup.phone_number}", headers=retell)
    number = reply.json() if reply is not None and reply.status_code == 200 else None
    check.result("Retell phone number exists", number is not None)
    if number is not None:
        answering = {entry.get("agent_id") for entry in number.get("inbound_agents") or []}
        check.result("phone number answers with the agent", setup.agent_id in answering)
        webhook = number.get("inbound_webhook_url") or ""
        check.result(
            "call limits webhook points at the server",
            webhook.startswith(setup.server_url + INBOUND_PATH),
        )

    engine = agent.get("response_engine")
    if not engine:
        check.result("Retell simulation", False, "no agent to test")
        return check.failures
    case = pick_case(setup.test_case_ids, today)
    try:
        started = http.post(
            f"{RETELL_URL}/create-batch-test",
            headers=retell,
            json={"test_case_definition_ids": [case], "response_engine": engine},
        )
    except httpx.HTTPError as error:
        check.result("Retell simulation", False, f"start: {type(error).__name__}")
        return check.failures
    if started.status_code not in (200, 201):
        check.result("Retell simulation", False, f"start: HTTP {started.status_code}")
        return check.failures
    job = started.json()["test_case_batch_job_id"]

    waited = 0
    while waited <= POLL_LIMIT_SECONDS:
        reply = get(f"{RETELL_URL}/get-batch-test/{job}", headers=retell)
        if reply is not None and reply.status_code == 200 and reply.json()["status"] == "complete":
            batch = reply.json()
            passed = batch["total_count"] > 0 and batch["pass_count"] == batch["total_count"]
            counts = f"case {case}: {batch['pass_count']} passed, {batch['fail_count']} failed, {batch['error_count']} errors"
            check.result("Retell simulation", passed, counts)
            return check.failures
        sleep(POLL_SECONDS)
        waited += POLL_SECONDS
    check.result("Retell simulation", False, f"case {case}: not finished in {POLL_LIMIT_SECONDS // 60} min")
    return check.failures


def main() -> int:
    setup = load_setup(os.environ)
    with httpx.Client(timeout=30) as http:
        failures = run(setup, http, date.today())
    if failures:
        print(f"\n{len(failures)} check(s) failed: {', '.join(failures)}")
        return 1
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
