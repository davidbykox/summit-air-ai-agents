import asyncio

from booking_core.clients import Client, Contact, Property
from booking_core.directory import JobberDirectory

CONTACT = Contact("Pat", "Lee", "+12125550100", "pat@example.com", "12 Elm St", "10001")


def home(number: int) -> dict:
    address = {"street": f"{number} Elm St", "postalCode": "10001"}
    return {"id": f"home-{number}", "address": address}


def node(client_id: str = "client-1", archived: bool = False, more: bool = False) -> dict:
    return {
        "id": client_id,
        "isArchived": archived,
        "firstName": "Pat",
        "phones": [{"number": "(212) 555-0100"}],
        "emails": [{"address": "pat@example.com"}],
        "clientProperties": {"nodes": [home(1)], "pageInfo": {"hasNextPage": more}},
    }


def found(*nodes: dict) -> dict:
    page = {"endCursor": None, "hasNextPage": False}
    return {"clients": {"nodes": list(nodes), "pageInfo": page}}


def parsed(client_id: str = "client-1", *numbers: int, archived: bool = False) -> Client:
    homes = tuple(Property(f"home-{n}", client_id, f"{n} Elm St", "10001") for n in numbers or (1,))
    emails = ("pat@example.com",)
    return Client(client_id, ("(212) 555-0100",), emails, homes, archived, "Pat")


def test_a_phone_is_searched_by_its_ten_digits(wire) -> None:
    # Jobber does not match "+1..." against a number staff typed as "(212) 555-0100".
    jobber = wire(found(node()))

    clients = asyncio.run(JobberDirectory(jobber.client).search("+12125550100"))

    assert clients == [parsed()]
    variables = jobber.sent[0]["variables"]
    assert (variables["term"], variables["fields"]) == ("2125550100", ["PHONES"])
    assert "first:" in jobber.sent[0]["query"]


def test_an_email_is_searched_in_emails_and_archived_clients_are_marked(wire) -> None:
    jobber = wire(found(node("old", archived=True)))

    clients = asyncio.run(JobberDirectory(jobber.client).search("pat@example.com"))

    assert clients == [parsed("old", archived=True)]
    assert jobber.sent[0]["variables"]["fields"] == ["EMAILS"]


def test_every_property_of_a_client_is_read(wire) -> None:
    page = {"nodes": [home(1), home(2)], "pageInfo": {"endCursor": "b", "hasNextPage": False}}
    jobber = wire(found(node(more=True)), {"client": {"clientProperties": page}})

    clients = asyncio.run(JobberDirectory(jobber.client).search("+12125550100"))

    assert clients == [parsed("client-1", 1, 2)]


def test_a_client_is_created_with_the_home_in_one_mutation(wire) -> None:
    jobber = wire({"clientCreate": {"client": node(), "userErrors": []}})

    client = asyncio.run(JobberDirectory(jobber.client).create(CONTACT))

    assert client == parsed()
    assert jobber.sent[0]["variables"]["input"] == {
        "firstName": "Pat",
        "lastName": "Lee",
        "phones": [{"number": "+12125550100", "primary": True}],
        "emails": [{"address": "pat@example.com", "primary": True}],
        "properties": [{"address": {"street1": "12 Elm St", "postalCode": "10001"}}],
    }


def test_a_property_is_added_to_a_client(wire) -> None:
    reply = {"propertyCreate": {"properties": [home(2)], "userErrors": []}}
    jobber = wire(reply)

    added = asyncio.run(JobberDirectory(jobber.client).add_property("client-1", "2 Elm St", "10001"))

    assert added == Property("home-2", "client-1", "2 Elm St", "10001")
    assert jobber.sent[0]["variables"]["clientId"] == "client-1"


def test_a_client_that_is_gone_is_none(wire) -> None:
    assert asyncio.run(JobberDirectory(wire({"client": None}).client).get("client-9")) is None
