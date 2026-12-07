import asyncio
import base64
import hashlib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from booking_core.jobber import (
    GRAPHQL_URL,
    TOKEN_URL,
    App,
    JobberAuthError,
    JobberClient,
    JobberError,
    JobberUnavailable,
    JobberUserError,
    authorize_url,
    exchange_code,
)
from booking_core.store import Store, Tokens

APP = App("client-id", "client-secret")
NOW = 1_000_000
QUERY = "query { account { id name } }"
MUTATION = "mutation Create { clientCreate { client { id } userErrors { message path } } }"
Reply = httpx.Response | Exception


def data(payload: dict, available: int = 9000) -> httpx.Response:
    cost = {
        "requestedQueryCost": 10,
        "throttleStatus": {
            "maximumAvailable": 10000,
            "currentlyAvailable": available,
            "restoreRate": 500,
        },
    }
    return httpx.Response(200, json={"data": payload, "extensions": {"cost": cost}})


def throttled(requested: int) -> httpx.Response:
    status = {"maximumAvailable": 10000, "currentlyAvailable": 100, "restoreRate": 500}
    return httpx.Response(
        200,
        json={
            "errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}],
            "extensions": {"cost": {"requestedQueryCost": requested, "throttleStatus": status}},
        },
    )


def new_tokens(number: int) -> httpx.Response:
    body = {"access_token": f"access-{number}", "refresh_token": f"refresh-{number}"}
    return httpx.Response(200, json=body | {"expires_in": 3600})


class Jobber:
    """A fake Jobber: hands out the queued replies and remembers what was asked."""

    def __init__(self, store: Store, *replies: Reply, token_replies: tuple[Reply, ...] = ()) -> None:
        self.store = store
        self.replies = list(replies)
        self.token_replies = list(token_replies)
        self.api_requests: list[httpx.Request] = []
        self.token_requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self.client = JobberClient(
            httpx.AsyncClient(transport=httpx.MockTransport(self.handle)),
            store,
            APP,
            "2026-09-25",
            clock=lambda: NOW,
            sleep=self.sleep,
        )

    async def handle(self, request: httpx.Request) -> httpx.Response:
        is_token = str(request.url) == TOKEN_URL
        (self.token_requests if is_token else self.api_requests).append(request)
        await asyncio.sleep(0)  # lets concurrent calls interleave
        reply = (self.token_replies if is_token else self.replies).pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def run(self, document: str = QUERY) -> dict:
        return asyncio.run(self.client.gql(document))


@pytest.fixture
def store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "app.db")
    store.save_tokens(Tokens("access-0", "refresh-0", NOW + 3600))
    return store


def test_a_query_sends_the_token_and_version_and_returns_data(store: Store) -> None:
    jobber = Jobber(store, data({"account": {"id": "1"}}))

    assert jobber.run() == {"account": {"id": "1"}}
    request = jobber.api_requests[0]
    assert str(request.url) == GRAPHQL_URL
    assert request.headers["Authorization"] == "Bearer access-0"
    assert request.headers["X-JOBBER-GRAPHQL-VERSION"] == "2026-09-25"
    assert jobber.sleeps == []


def test_an_expiring_token_is_refreshed_and_saved_before_use(store: Store) -> None:
    store.save_tokens(Tokens("access-0", "refresh-0", NOW + 30))
    jobber = Jobber(store, data({}), token_replies=(new_tokens(1),))

    jobber.run()

    form = parse_qs(jobber.token_requests[0].content.decode())
    assert form == {
        "client_id": ["client-id"],
        "client_secret": ["client-secret"],
        "grant_type": ["refresh_token"],
        "refresh_token": ["refresh-0"],
    }
    assert store.tokens() == Tokens("access-1", "refresh-1", NOW + 3600)
    assert jobber.api_requests[0].headers["Authorization"] == "Bearer access-1"


def test_two_calls_at_once_refresh_only_once(store: Store) -> None:
    store.save_tokens(Tokens("access-0", "refresh-0", NOW))
    jobber = Jobber(store, data({}), data({}), token_replies=(new_tokens(1),))

    async def both() -> None:
        await asyncio.gather(jobber.client.gql(QUERY), jobber.client.gql(QUERY))

    asyncio.run(both())

    assert len(jobber.token_requests) == 1


def test_a_401_refreshes_the_token_and_tries_again(store: Store) -> None:
    jobber = Jobber(store, httpx.Response(401), data({"ok": 1}), token_replies=(new_tokens(1),))

    assert jobber.run(MUTATION.replace("userErrors { message path }", "")) == {"ok": 1}
    assert jobber.api_requests[1].headers["Authorization"] == "Bearer access-1"


def test_a_second_401_gives_up(store: Store) -> None:
    jobber = Jobber(
        store, httpx.Response(401), httpx.Response(401), token_replies=(new_tokens(1),)
    )

    with pytest.raises(JobberAuthError):
        jobber.run()


def test_a_failed_refresh_raises_without_leaking_secrets(store: Store) -> None:
    store.save_tokens(Tokens("access-0", "refresh-0", NOW))
    jobber = Jobber(store, token_replies=(httpx.Response(400, json={"error": "invalid_grant"}),))

    with pytest.raises(JobberAuthError) as failed:
        jobber.run()

    assert "secret" not in str(failed.value)
    assert "refresh-0" not in str(failed.value)
    assert jobber.api_requests == []


def test_a_cancelled_call_still_saves_the_rotated_tokens(store: Store) -> None:
    store.save_tokens(Tokens("access-0", "refresh-0", NOW))
    jobber = Jobber(store, token_replies=(new_tokens(1),))

    async def cancel_mid_refresh() -> None:
        call = asyncio.create_task(jobber.client.gql(QUERY))
        while not jobber.token_requests:
            await asyncio.sleep(0)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        for _ in range(10):
            await asyncio.sleep(0)

    asyncio.run(cancel_mid_refresh())

    assert store.tokens().refresh_token == "refresh-1"


@pytest.mark.parametrize("lifetime", ["3600", None])
def test_an_odd_token_lifetime_does_not_lose_the_new_pair(
    store: Store, lifetime: str | None
) -> None:
    store.save_tokens(Tokens("access-0", "refresh-0", NOW))
    body = {"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": lifetime}
    jobber = Jobber(store, data({}), token_replies=(httpx.Response(200, json=body),))

    jobber.run()

    assert store.tokens() == Tokens("access-1", "refresh-1", NOW + 3600)


@pytest.mark.parametrize(
    "body",
    [[], {"data": None}, {"data": []}, {"errors": "boom"}, {"data": {}, "extensions": None}],
)
def test_a_misshapen_reply_never_crashes(store: Store, body: object) -> None:
    jobber = Jobber(store, httpx.Response(200, json=body))

    try:
        assert jobber.run(MUTATION) == {}
    except JobberError:
        pass


def test_without_tokens_it_says_to_log_in(tmp_path: Path) -> None:
    with pytest.raises(JobberAuthError, match="oauth_bootstrap"):
        Jobber(Store(tmp_path / "empty.db")).run()


@pytest.mark.parametrize("document", [QUERY, MUTATION])
@pytest.mark.parametrize("rejection", [httpx.Response(429), throttled(600)])
def test_a_throttled_request_waits_and_is_sent_again(
    store: Store, document: str, rejection: httpx.Response
) -> None:
    done = {"clientCreate": {"client": {"id": "1"}, "userErrors": []}}
    jobber = Jobber(store, rejection, data(done))

    assert jobber.run(document) == done
    assert len(jobber.sleeps) == 1
    assert jobber.sleeps[0] >= 1


def test_it_gives_up_after_four_throttled_tries(store: Store) -> None:
    jobber = Jobber(store, *[httpx.Response(429)] * 4)

    with pytest.raises(JobberUnavailable):
        jobber.run()

    assert len(jobber.api_requests) == 4
    assert len(jobber.sleeps) == 3


def test_a_query_that_can_never_fit_the_budget_fails_at_once(store: Store) -> None:
    jobber = Jobber(store, throttled(10001))

    with pytest.raises(JobberError, match="cost"):
        jobber.run()

    assert jobber.sleeps == []


def test_a_low_budget_delays_the_next_call(store: Store) -> None:
    jobber = Jobber(store, data({}, available=500), data({}))

    async def twice() -> None:
        await jobber.client.gql(QUERY)
        assert jobber.sleeps == []
        await jobber.client.gql(QUERY)

    asyncio.run(twice())

    assert jobber.sleeps == [1.0]  # (1000 - 500) points at 500 a second


@pytest.mark.parametrize("failure", [httpx.ReadTimeout("slow"), httpx.Response(503)])
def test_a_query_is_retried_after_a_timeout_or_server_error(store: Store, failure: Reply) -> None:
    jobber = Jobber(store, failure, data({"ok": 1}))

    assert jobber.run() == {"ok": 1}


@pytest.mark.parametrize(
    "failure",
    [httpx.ReadTimeout("slow"), httpx.Response(503), httpx.Response(200, text="<html>")],
)
@pytest.mark.parametrize("document", [MUTATION, "  # note\n  mutation { a }"])
def test_a_mutation_that_may_have_run_is_never_sent_twice(
    store: Store, failure: Reply, document: str
) -> None:
    jobber = Jobber(store, failure, data({}))

    with pytest.raises(JobberUnavailable):
        jobber.run(document)

    assert len(jobber.api_requests) == 1


def test_user_errors_raise_with_the_message_and_path(store: Store) -> None:
    problem = {"message": "Last name is required", "path": ["input", "lastName"]}
    jobber = Jobber(store, data({"clientCreate": {"client": None, "userErrors": [problem]}}))

    with pytest.raises(JobberUserError, match="input.lastName: Last name is required"):
        jobber.run(MUTATION)


@pytest.mark.parametrize(
    "body",
    [
        {"errors": [{"message": "Field 'nope' doesn't exist"}]},
        {"error": {"message": "This account is not active"}},
    ],
)
def test_an_error_body_raises(store: Store, body: dict) -> None:
    jobber = Jobber(store, httpx.Response(200, json=body))

    with pytest.raises(JobberError, match="exist|not active"):
        jobber.run()


def pages(*groups: tuple[list[int], str | None]) -> list[httpx.Response]:
    return [
        data(
            {
                "job": {
                    "visits": {
                        "nodes": nodes,
                        "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor},
                    }
                }
            }
        )
        for nodes, cursor in groups
    ]


def read_visits(jobber: Jobber) -> list:
    return asyncio.run(jobber.client.every_node("query { x }", {"limit": 2}, ("job", "visits")))


def test_every_page_of_a_collection_is_read(store: Store) -> None:
    jobber = Jobber(store, *pages(([1, 2], "c1"), ([3], None)))

    assert read_visits(jobber) == [1, 2, 3]
    assert b'"after":"c1"' in jobber.api_requests[1].content.replace(b" ", b"")


def test_a_cursor_that_never_moves_does_not_loop_forever(store: Store) -> None:
    jobber = Jobber(store, *pages(([1], "c1"), ([1], "c1")))

    with pytest.raises(JobberError, match="cursor"):
        read_visits(jobber)


def test_the_authorize_url_carries_a_state_and_pkce_challenge() -> None:
    url = urlsplit(authorize_url(APP, "http://localhost:8765/callback", "state-1", "v" * 43))

    digest = hashlib.sha256(b"v" * 43).digest()
    assert f"{url.scheme}://{url.netloc}{url.path}" == (
        "https://api.getjobber.com/api/oauth/authorize"
    )
    assert parse_qs(url.query) == {
        "response_type": ["code"],
        "client_id": ["client-id"],
        "redirect_uri": ["http://localhost:8765/callback"],
        "state": ["state-1"],
        "code_challenge": [base64.urlsafe_b64encode(digest).decode().rstrip("=")],
        "code_challenge_method": ["S256"],
    }


def test_a_code_is_exchanged_for_tokens(store: Store) -> None:
    jobber = Jobber(store, token_replies=(new_tokens(1),))

    tokens = asyncio.run(
        exchange_code(jobber.client.http, APP, "code-1", "http://localhost/cb", "verifier", NOW)
    )

    assert tokens == Tokens("access-1", "refresh-1", NOW + 3600)
    form = parse_qs(jobber.token_requests[0].content.decode())
    assert form["grant_type"] == ["authorization_code"]
    assert form["code_verifier"] == ["verifier"]
    assert form["redirect_uri"] == ["http://localhost/cb"]



def test_a_rejected_mutation_with_null_data_is_a_refusal_not_an_outage(store: Store) -> None:
    body = {"errors": [{"message": "recurrence should be informed"}], "data": None}
    jobber = Jobber(store, httpx.Response(200, json=body))

    with pytest.raises(JobberError, match="recurrence") as failed:
        jobber.run(MUTATION)

    assert not isinstance(failed.value, JobberUnavailable)
