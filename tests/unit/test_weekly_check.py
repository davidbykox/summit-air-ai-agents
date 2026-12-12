import json
from datetime import date, timedelta

import httpx
import pytest

from scripts.weekly_check import Setup, load_setup, pick_case, run

SERVER = "https://demo.fly.test"
SETUP = Setup(SERVER, "mcp-secret", "retell-key", "agent_1", "+15550100", ("tc_a", "tc_b", "tc_c"))
ENGINE = {"type": "retell-llm", "llm_id": "llm_1", "version": 3}


def world(**overrides) -> tuple[httpx.Client, list[httpx.Request]]:
    """A healthy server and Retell; overrides map a path to a response."""
    sent: list[httpx.Request] = []
    polls = iter([{"status": "in_progress"}, {"status": "complete"}])
    replies = {
        "/healthz": httpx.Response(200, text="ok"),
        "/healthz/deep": httpx.Response(200, text="ok"),
        "/calendar.json": httpx.Response(200, json={"visits": []}),
        "/get-agent/agent_1": httpx.Response(200, json={"response_engine": ENGINE}),
        "/get-phone-number/+15550100": httpx.Response(
            200,
            json={
                "inbound_agents": [{"agent_id": "agent_1", "weight": 1}],
                "inbound_webhook_url": f"{SERVER}/retell/inbound/token",
            },
        ),
        "/create-batch-test": httpx.Response(201, json={"test_case_batch_job_id": "job_1"}),
    } | overrides

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        path = request.url.path
        if path == "/get-batch-test/job_1" and path not in replies:
            counts = {"pass_count": 1, "fail_count": 0, "error_count": 0, "total_count": 1}
            return httpx.Response(200, json=next(polls) | counts)
        return replies.get(path, httpx.Response(404))

    return httpx.Client(transport=httpx.MockTransport(handler)), sent


def test_all_healthy_passes_and_runs_one_case() -> None:
    http, sent = world()

    failures = run(SETUP, http, date(2026, 12, 14), sleep=lambda _: None)

    assert failures == []
    start = next(r for r in sent if r.url.path == "/create-batch-test")
    body = json.loads(start.content)
    assert body["test_case_definition_ids"] == [pick_case(SETUP.test_case_ids, date(2026, 12, 14))]
    assert body["response_engine"] == ENGINE


def test_deep_health_uses_the_mcp_token_and_retell_uses_its_key() -> None:
    http, sent = world()

    run(SETUP, http, date(2026, 12, 14), sleep=lambda _: None)

    deep = next(r for r in sent if r.url.path == "/healthz/deep")
    assert deep.headers["Authorization"] == "Bearer mcp-secret"
    agent = next(r for r in sent if r.url.path == "/get-agent/agent_1")
    assert agent.headers["Authorization"] == "Bearer retell-key"


@pytest.mark.parametrize(
    ("path", "response", "failed"),
    [
        ("/healthz", httpx.Response(502), "server is up"),
        ("/healthz/deep", httpx.Response(503, text="jobber: JobberAuthError"), "Jobber login works"),
        ("/calendar.json", httpx.Response(200, text="<html>"), "public calendar feed loads"),
    ],
)
def test_a_broken_server_part_fails_its_check(path, response, failed) -> None:
    http, _ = world(**{path: response})

    assert run(SETUP, http, date(2026, 12, 14), sleep=lambda _: None) == [failed]


def test_a_number_moved_to_another_agent_fails() -> None:
    number = {"inbound_agents": [{"agent_id": "other"}], "inbound_webhook_url": f"{SERVER}/retell/inbound/t"}
    http, _ = world(**{"/get-phone-number/+15550100": httpx.Response(200, json=number)})

    assert run(SETUP, http, date(2026, 12, 14), sleep=lambda _: None) == [
        "phone number answers with the agent"
    ]


def test_a_missing_limits_webhook_fails() -> None:
    number = {"inbound_agents": [{"agent_id": "agent_1"}], "inbound_webhook_url": None}
    http, _ = world(**{"/get-phone-number/+15550100": httpx.Response(200, json=number)})

    assert run(SETUP, http, date(2026, 12, 14), sleep=lambda _: None) == [
        "call limits webhook points at the server"
    ]


def test_a_failed_simulation_fails() -> None:
    batch = {"status": "complete", "pass_count": 0, "fail_count": 1, "error_count": 0, "total_count": 1}
    http, _ = world(**{"/get-batch-test/job_1": httpx.Response(200, json=batch)})

    assert run(SETUP, http, date(2026, 12, 14), sleep=lambda _: None) == ["Retell simulation"]


def test_a_simulation_that_never_finishes_fails() -> None:
    http, _ = world(**{"/get-batch-test/job_1": httpx.Response(200, json={"status": "in_progress"})})

    assert run(SETUP, http, date(2026, 12, 14), sleep=lambda _: None) == ["Retell simulation"]


def test_no_agent_skips_the_paid_simulation() -> None:
    http, sent = world(**{"/get-agent/agent_1": httpx.Response(404)})

    failures = run(SETUP, http, date(2026, 12, 14), sleep=lambda _: None)

    assert "Retell agent exists" in failures and "Retell simulation" in failures
    assert not any(r.url.path == "/create-batch-test" for r in sent)


def test_a_server_that_does_not_answer_is_a_failure_not_a_crash() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "demo.fly.test":
            raise httpx.ConnectError("down")
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(handler))

    failures = run(SETUP, http, date(2026, 12, 14), sleep=lambda _: None)

    assert failures[:3] == ["server is up", "Jobber login works", "public calendar feed loads"]


def test_cases_rotate_one_per_week() -> None:
    weeks = [date(2026, 12, 7), date(2026, 12, 14), date(2026, 12, 21), date(2026, 12, 28)]

    picked = [pick_case(SETUP.test_case_ids, day) for day in weeks]

    assert sorted(set(picked[:3])) == ["tc_a", "tc_b", "tc_c"]
    assert picked[3] == picked[0]
    # Same week, same case: a rerun on Thursday repeats Monday's.
    assert pick_case(SETUP.test_case_ids, date(2026, 12, 17)) == picked[1]


def test_the_turn_carries_on_across_new_year() -> None:
    mondays = [date(2026, 12, 21) + timedelta(weeks=n) for n in range(6)]

    picked = [pick_case(SETUP.test_case_ids, day) for day in mondays]

    assert all(a != b for a, b in zip(picked, picked[1:]))


def test_setup_reads_the_case_list_and_defaults_the_server() -> None:
    env = {
        "MCP_CLIENT_SECRET": "s",
        "RETELL_API_KEY": "k",
        "RETELL_AGENT_ID": "a",
        "RETELL_PHONE_NUMBER": "+1",
        "RETELL_TEST_CASE_IDS": " tc_a, ,tc_b ",
    }

    setup = load_setup(env)

    assert setup.test_case_ids == ("tc_a", "tc_b")
    assert setup.server_url == "https://summit-booking.fly.dev"
