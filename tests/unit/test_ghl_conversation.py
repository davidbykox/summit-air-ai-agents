import asyncio

import httpx
import pytest

from scripts.ghl import Ghl, GhlError


def ask(refusal: dict) -> str:
    """GHL's search lists nothing yet, then refuses to create a conversation."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/conversations/search":
            return httpx.Response(200, json={"conversations": []})
        return httpx.Response(400, json=refusal)

    async def run() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
            return await Ghl(http, "token", "loc").conversation("c1")

    return asyncio.run(run())


def test_a_conversation_the_search_does_not_list_yet_is_used() -> None:
    # The body GHL sent on Dec 7, 2026.
    refusal = {
        "statusCode": 400,
        "message": "Conversation already exists",
        "canonicalCode": "CONVERSATIONS_CONVERSATION_ALREADY_EXISTS",
        "conversationId": "v9",
    }
    assert ask(refusal) == "v9"


def test_any_other_refusal_still_fails() -> None:
    with pytest.raises(GhlError, match="400"):
        ask({"statusCode": 400, "message": "Bad Request", "conversationId": "v9"})
