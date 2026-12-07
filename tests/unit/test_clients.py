import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from booking_core.clients import Client, Clients, Contact, Property, to_e164
from booking_core.jobber import JobberUnavailable
from booking_core.settings import load_settings
from booking_core.store import Store

SETTINGS = load_settings(Path(__file__).parents[2] / "settings.yaml")
ASKED = {
    "lead_id": "lead-A",
    "first_name": "Pat",
    "last_name": "Lee",
    "phone": "(212) 555-0100",
    "email": "Pat@Example.com",
    "street": "12 West Elm Street",
    "zip_text": "10001",
}


def existing(
    client_id: str = "client-1",
    phone: str = "212.555.0100",
    email: str = "pat@example.com",
    street: str = "12 W. Elm St",
) -> Client:
    home = Property(f"{client_id}-home", client_id, street, "10001")
    return Client(client_id, (phone,), (email,), (home,))


class FakeDirectory:
    """Jobber's clients in memory. Its search is as loose as a real one: it returns everyone."""

    def __init__(self, *clients: Client) -> None:
        self.clients = list(clients)
        self.created: list[Contact] = []
        self.added: list[tuple[str, str, str]] = []

    async def search(self, term: str) -> list[Client]:
        found = list(self.clients)
        await asyncio.sleep(0)  # lets concurrent calls interleave
        return found

    async def get(self, client_id: str) -> Client | None:
        return next((client for client in self.clients if client.id == client_id), None)

    async def create(self, contact: Contact) -> Client:
        await asyncio.sleep(0)
        self.created.append(contact)
        client = Client(f"new-{len(self.created)}", (contact.phone,), (contact.email or "",), ())
        self.clients.append(client)
        return client

    async def add_property(self, client_id: str, street: str, zip_code: str) -> Property:
        await asyncio.sleep(0)
        self.added.append((client_id, street, zip_code))
        added = Property(f"property-{len(self.added)}", client_id, street, zip_code)
        index = next(i for i, client in enumerate(self.clients) if client.id == client_id)
        old = self.clients[index]
        self.clients[index] = Client(old.id, old.phones, old.emails, (*old.properties, added))
        return added


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "app.db")


def ask(directory: FakeDirectory, store: Store, **changes: object) -> dict:
    clients = Clients(directory, store, SETTINGS)
    return asyncio.run(clients.find_or_create(**ASKED | changes))


@pytest.mark.parametrize(
    "raw", ["(212) 555-0100", "212.555.0100", "+12125550100", "1 212 555 0100", " 2125550100 "]
)
def test_phone_spellings_become_one_number(raw: str) -> None:
    assert to_e164(raw) == "+12125550100"


@pytest.mark.parametrize(
    "raw", ["", "555-0100", "212555010", "+1212555010", "212-555-0100 ext 2", "call me", "{{x}}"]
)
def test_something_that_is_not_a_phone_number_is_none(raw: str) -> None:
    assert to_e164(raw) is None


def test_a_returning_customer_is_matched_by_phone(store: Store) -> None:
    directory = FakeDirectory(existing(email="other@example.com"))

    reply = ask(directory, store)

    assert reply == {
        "ok": True,
        "client_id": "client-1",
        "property_id": "client-1-home",
        "is_new": False,
    }
    assert directory.created == directory.added == []


def test_a_returning_customer_is_matched_by_email_in_any_case(store: Store) -> None:
    directory = FakeDirectory(existing(phone="+19175550111"))

    assert ask(directory, store)["client_id"] == "client-1"
    assert directory.created == []


def test_a_phone_match_wins_over_an_email_match(store: Store) -> None:
    by_email = existing("client-email", phone="+19175550111")
    by_phone = existing("client-phone", email="other@example.com")

    assert ask(FakeDirectory(by_email, by_phone), store)["client_id"] == "client-phone"


def test_a_search_hit_that_matches_neither_exactly_is_not_the_customer(store: Store) -> None:
    near = existing(phone="212-555-0101", email="pat@example.com.au")
    directory = FakeDirectory(near)

    reply = ask(directory, store)

    assert (reply["client_id"], reply["is_new"]) == ("new-1", True)


def test_a_new_customer_gets_a_client_and_a_property(store: Store) -> None:
    directory = FakeDirectory()

    reply = ask(directory, store, email="  ")

    assert reply == {"ok": True, "client_id": "new-1", "property_id": "property-1", "is_new": True}
    assert directory.created == [
        Contact("Pat", "Lee", "+12125550100", None, "12 West Elm Street", "10001")
    ]


def test_a_new_address_adds_a_property_not_a_client(store: Store) -> None:
    directory = FakeDirectory(existing(street="99 Broadway"))

    reply = ask(directory, store)

    assert (reply["client_id"], reply["property_id"]) == ("client-1", "property-1")
    assert directory.created == []
    assert directory.added == [("client-1", "12 West Elm Street", "10001")]


@pytest.mark.parametrize(
    "stored", ["(212) 555-0100 ext. 4", "212-555-0100 x12", "212-555-0100 #3"]
)
def test_a_stored_extension_does_not_hide_the_customer(store: Store, stored: str) -> None:
    directory = FakeDirectory(existing(phone=stored, email="other@example.com"))

    assert ask(directory, store)["client_id"] == "client-1"
    assert directory.created == []


def test_of_two_matching_clients_the_one_with_this_home_is_chosen(store: Store) -> None:
    elsewhere = existing("client-1", street="99 Broadway")
    at_home = existing("client-2")
    directory = FakeDirectory(elsewhere, at_home)

    assert ask(directory, store)["property_id"] == "client-2-home"
    assert directory.added == []


@pytest.mark.parametrize("written", ["12 W Elm St #4", "12 W Elm St Unit 4", "12 W Elm St Ste 4"])
def test_ways_of_writing_a_unit_are_the_same_home(store: Store, written: str) -> None:
    directory = FakeDirectory(existing(street="12 West Elm Street Apt 4"))

    assert ask(directory, store, street=written)["property_id"] == "client-1-home"
    assert directory.added == []


def test_two_calls_at_once_create_one_client(store: Store) -> None:
    directory = FakeDirectory()
    clients = Clients(directory, store, SETTINGS)

    async def twice() -> list[dict]:
        other_phone = ASKED | {"phone": "917-555-0111"}  # same email, so the same person
        return await asyncio.gather(
            clients.find_or_create(**ASKED), clients.find_or_create(**other_phone)
        )

    first, second = asyncio.run(twice())

    assert len(directory.created) == len(directory.added) == 1
    assert first["client_id"] == second["client_id"]
    assert first["property_id"] == second["property_id"]


def test_an_active_client_wins_over_an_archived_one_with_the_home(store: Store) -> None:
    old = replace(existing("old"), archived=True)
    current = existing("current", street="9 Oak St")

    assert ask(FakeDirectory(old, current), store)["client_id"] == "current"


@pytest.mark.parametrize("changes", [{}, {"phone": "917-555-0111"}])
def test_a_new_client_is_matched_before_jobber_search_shows_it(
    store: Store, changes: dict
) -> None:
    class Lagging(FakeDirectory):
        async def search(self, term: str) -> list[Client]:
            return []  # Jobber indexes a new client some seconds after creating it

    directory = Lagging()
    clients = Clients(directory, store, SETTINGS)

    async def one_after_the_other() -> list[dict]:
        first = await clients.find_or_create(**ASKED)
        return [first, await clients.find_or_create(**ASKED | changes)]

    first, second = asyncio.run(one_after_the_other())

    assert len(directory.created) == len(directory.added) == 1
    assert (second["client_id"], second["is_new"]) == (first["client_id"], False)


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"lead_id": ""}, "BAD_INPUT"),
        ({"lead_id": "{{contact.id}}"}, "BAD_INPUT"),
        ({"first_name": " "}, "BAD_INPUT"),
        ({"last_name": ""}, "BAD_INPUT"),
        ({"phone": "555"}, "BAD_INPUT"),
        ({"email": "pat at example"}, "BAD_INPUT"),
        ({"street": ""}, "BAD_INPUT"),
        ({"zip_text": "abc"}, "BAD_INPUT"),
        ({"zip_text": "90210"}, "OUT_OF_AREA"),
    ],
)
def test_bad_or_out_of_area_input_touches_nothing(
    store: Store, changes: dict, error: str
) -> None:
    directory = FakeDirectory()

    reply = ask(directory, store, **changes)

    assert (reply["ok"], reply["error"]) == (False, error)
    assert directory.created == directory.added == []
    assert store.audit_rows()[0]["error"] == error


def test_a_jobber_failure_is_reported_and_logged_without_contact_details(store: Store) -> None:
    class Down(FakeDirectory):
        async def search(self, term: str) -> list[Client]:
            raise JobberUnavailable(f"no answer searching {term}")

    reply = ask(Down(), store)

    assert reply == {"ok": False, "error": "UPSTREAM_DOWN"}
    row = str(store.audit_rows()[0])
    assert "5550100" not in row
    assert "Elm Street" not in row


def test_the_audit_row_says_what_was_decided(store: Store) -> None:
    ask(FakeDirectory(existing()), store)

    row = store.audit_rows()[0]
    assert (row["tool"], row["lead_id"], row["ok"]) == ("find_or_create_client", "lead-A", 1)
    assert "matched" in row["decision"]
