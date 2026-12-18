"""Jobber's clients and properties: the real `clients.Directory`.

Operations confirmed against the API schema, version 2026-09-25: see docs/apis.md."""

from booking_core.clients import Client, Contact, Property
from booking_core.jobber import JobberClient

CLIENT_FIELDS = """
  id isArchived firstName
  phones { number }
  emails { address }
  clientProperties(first: 10) {
    nodes { id address { street postalCode } }
    pageInfo { hasNextPage }
  }
"""
SEARCH = f"""
query Search($term: String!, $fields: [ClientSearchField!], $after: String) {{
  clients(searchTerm: $term, searchFields: $fields, first: 5, after: $after) {{
    nodes {{ {CLIENT_FIELDS} }}
    pageInfo {{ endCursor hasNextPage }}
  }}
}}"""
CLIENT = f"""
query Client($id: EncodedId!) {{
  client(id: $id) {{ {CLIENT_FIELDS} }}
}}"""
PROPERTIES = """
query Properties($id: EncodedId!, $after: String) {
  client(id: $id) {
    clientProperties(first: 50, after: $after) {
      nodes { id address { street postalCode } }
      pageInfo { endCursor hasNextPage }
    }
  }
}"""
CREATE = f"""
mutation Create($input: ClientCreateInput!) {{
  clientCreate(input: $input) {{
    client {{ {CLIENT_FIELDS} }}
    userErrors {{ message path }}
  }}
}}"""
ADD_PROPERTY = """
mutation AddProperty($clientId: EncodedId!, $input: PropertyCreateInput!) {
  propertyCreate(clientId: $clientId, input: $input) {
    properties { id address { street postalCode } }
    userErrors { message path }
  }
}"""


def to_property(node: dict, client_id: str) -> Property:
    address = node["address"]
    return Property(node["id"], client_id, address["street"] or "", address["postalCode"] or "")


def address_input(street: str, zip_code: str) -> dict:
    return {"address": {"street1": street, "postalCode": zip_code}}


class JobberDirectory:
    def __init__(self, jobber: JobberClient) -> None:
        self.jobber = jobber

    async def search(self, term: str) -> list[Client]:
        if "@" in term:
            field = "EMAILS"
        else:
            field = "PHONES"
            # Jobber does not match "+1..." against a number typed as "(212) 555-0100".
            term = term.removeprefix("+1")
        nodes = await self.jobber.every_node(
            SEARCH, {"term": term, "fields": [field]}, ("clients",)
        )
        return [await self.to_client(node) for node in nodes]

    async def get(self, client_id: str) -> Client | None:
        node = (await self.jobber.gql(CLIENT, {"id": client_id}))["client"]
        return await self.to_client(node) if node else None

    async def create(self, contact: Contact) -> Client:
        details = {
            "firstName": contact.first_name,
            "lastName": contact.last_name,
            "phones": [{"number": contact.phone, "primary": True}],
            "emails": [{"address": contact.email, "primary": True}] if contact.email else [],
            # In the same mutation, so a client is never left without the home.
            "properties": [address_input(contact.street, contact.zip_code)],
        }
        data = await self.jobber.gql(CREATE, {"input": details})
        return await self.to_client(data["clientCreate"]["client"])

    async def add_property(self, client_id: str, street: str, zip_code: str) -> Property:
        variables = {
            "clientId": client_id,
            "input": {"properties": [address_input(street, zip_code)]},
        }
        data = await self.jobber.gql(ADD_PROPERTY, variables)
        return to_property(data["propertyCreate"]["properties"][0], client_id)

    async def to_client(self, node: dict) -> Client:
        homes = node["clientProperties"]["nodes"]
        if node["clientProperties"]["pageInfo"]["hasNextPage"]:
            homes = await self.jobber.every_node(
                PROPERTIES, {"id": node["id"]}, ("client", "clientProperties")
            )
        return Client(
            node["id"],
            tuple(phone["number"] for phone in node["phones"]),
            tuple(email["address"] for email in node["emails"]),
            tuple(to_property(home, node["id"]) for home in homes),
            node["isArchived"],
            node.get("firstName") or "",
        )
