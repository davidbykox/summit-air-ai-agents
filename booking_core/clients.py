"""Find the lead's Jobber client, or create it, never twice."""

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from booking_core.area import normalize_zip
from booking_core.results import Outcome, audited, fail, ok
from booking_core.settings import Settings
from booking_core.slots import BadSlot, check_lead
from booking_core.store import Store

# Common spellings of the same street, so one home is not added twice.
SHORT_FORMS = {
    # Unit words are dropped: "#4", "Apt 4" and "Unit 4" are one door.
    "apartment": "",
    "apt": "",
    "unit": "",
    "suite": "",
    "ste": "",
    "street": "st",
    "avenue": "ave",
    "road": "rd",
    "boulevard": "blvd",
    "drive": "dr",
    "lane": "ln",
    "court": "ct",
    "place": "pl",
    "north": "n",
    "south": "s",
    "east": "e",
    "west": "w",
}
EXTENSION = re.compile(r"\s*(?:extension|ext\.?|x|#)\s*\d+\s*$", re.IGNORECASE)
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


@dataclass(frozen=True)
class Property:
    id: str
    client_id: str
    street: str
    zip_code: str


@dataclass(frozen=True)
class Client:
    id: str
    phones: Sequence[str]  # as stored in Jobber, any spelling
    emails: Sequence[str]
    properties: Sequence[Property]
    archived: bool = False
    first_name: str = ""


@dataclass(frozen=True)
class Contact:
    first_name: str
    last_name: str
    phone: str  # E.164
    email: str | None  # lowercase
    street: str
    zip_code: str


class Directory(Protocol):
    """Jobber's clients. Failures raise jobber.JobberError."""

    async def search(self, term: str) -> Sequence[Client]:
        """Loose matches for a phone or email: the caller checks them. May lag behind writes."""
        ...

    async def get(self, client_id: str) -> Client | None:
        """Current at once, unlike search."""
        ...

    async def create(self, contact: Contact) -> Client: ...

    async def add_property(self, client_id: str, street: str, zip_code: str) -> Property: ...


def to_e164(raw: str) -> str | None:
    """+1XXXXXXXXXX for a US number, other +numbers as given, else None."""
    text = raw.strip()
    if not re.fullmatch(r"\+?[0-9\s().-]+", text):
        return None
    digits = re.sub(r"[^0-9]", "", text)
    if not text.startswith("+") and len(digits) == 10:
        digits = "1" + digits
    if digits.startswith("1"):
        return f"+{digits}" if len(digits) == 11 else None
    return f"+{digits}" if text.startswith("+") and 8 <= len(digits) <= 15 else None


def street_key(street: str) -> str:
    words = (SHORT_FORMS.get(word, word) for word in re.findall(r"\w+", street.casefold()))
    return " ".join(filter(None, words))


def same_home(home: Property, contact: Contact) -> bool:
    return normalize_zip(home.zip_code) == contact.zip_code and street_key(
        home.street
    ) == street_key(contact.street)


class Clients:
    """One per server process: its lock is what stops duplicates."""

    def __init__(self, directory: Directory, store: Store, settings: Settings) -> None:
        self.directory = directory
        self.store = store
        self.settings = settings
        # One lock for everyone: two calls may share an email but not a phone.
        self.lock = asyncio.Lock()
        # Phone or email -> a client made here that Jobber's search may not show yet.
        self.created: dict[str, str] = {}

    async def find_or_create(
        self,
        lead_id: str,
        first_name: str,
        last_name: str,
        phone: str,
        email: str | None,
        street: str,
        zip_text: str,
    ) -> dict[str, object]:
        args = {
            "first_name": first_name,
            "last_name": last_name,
            "phone": phone,
            "email": email,
            "street": street,
            "zip": zip_text,
        }
        work = self.resolve(lead_id, first_name, last_name, phone, email, street, zip_text)
        return await audited(self.store, "find_or_create_client", lead_id, args, work)

    async def resolve(
        self,
        lead_id: str,
        first_name: str,
        last_name: str,
        phone: str,
        email: str | None,
        street: str,
        zip_text: str,
    ) -> Outcome:
        try:
            check_lead(lead_id)
        except BadSlot as error:
            return fail("BAD_INPUT", str(error))
        number = to_e164(phone)
        address = (email or "").strip().lower() or None
        zip_code = normalize_zip(zip_text)
        wrong = [
            name
            for name, good in (
                ("first_name", first_name.strip()),
                ("last_name", last_name.strip()),
                ("phone", number),
                ("email", address is None or EMAIL.fullmatch(address)),
                ("street", street.strip()),
                ("zip", zip_code),
            )
            if not good
        ]
        if wrong:
            return fail("BAD_INPUT", f"missing or unreadable: {', '.join(wrong)}", fields=wrong)
        if zip_code not in self.settings.service_zips:
            return fail("OUT_OF_AREA", f"ZIP {zip_code} is not served")
        contact = Contact(
            first_name.strip(), last_name.strip(), number, address, street.strip(), zip_code
        )

        async with self.lock:
            client, how = await self.find(contact)
            is_new = client is None
            if client is None:
                client, how = await self.directory.create(contact), "created client"
                for term in filter(None, (contact.phone, contact.email)):
                    self.created[term] = client.id
            home = next((home for home in client.properties if same_home(home, contact)), None)
            if home is None:
                home = await self.directory.add_property(
                    client.id, contact.street, contact.zip_code
                )
                how += ", added property"
        return ok(how, client_id=client.id, property_id=home.id, is_new=is_new)

    async def find(self, contact: Contact) -> tuple[Client | None, str]:
        matches, how = await self.matches(contact.phone, contact.email)
        if not matches:
            return None, "no match"
        # Of several: an active one first, then the one who already has this home.
        best = min(
            matches,
            key=lambda c: (c.archived, not any(same_home(h, contact) for h in c.properties)),
        )
        return best, how

    async def matches(self, phone: str, email: str | None) -> tuple[list[Client], str]:
        """Phone first, then email. A search hit counts only if one matches exactly."""
        how = "matched client by phone"
        found = [
            client
            for client in await self.candidates(phone)
            if any(to_e164(EXTENSION.sub("", number)) == phone for number in client.phones)
        ]
        if not found and email:
            how = "matched client by email"
            found = [
                client
                for client in await self.candidates(email)
                if any(address.strip().lower() == email for address in client.emails)
            ]
        return found, how

    async def candidates(self, term: str) -> Sequence[Client]:
        found = list(await self.directory.search(term))
        known = self.created.get(term)
        if known and all(client.id != known for client in found):
            if client := await self.directory.get(known):
                found.append(client)
        return found
