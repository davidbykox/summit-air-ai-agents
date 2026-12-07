"""The server tools each n8n agent may see: GHL's connector allowlists, plus the actions
GHL's agents have built in."""

SHARED = {"find_open_times", "book_visit", "book_estimate", "add_tag", "set_stage"}
AGENT_TOOLS: dict[str, frozenset[str]] = {
    "lead": frozenset(
        SHARED | {"check_service_area", "find_or_create_client", "my_visits"}
    ),
    "reactivation": frozenset(
        SHARED
        | {"get_quote", "book_reconfirm_visit", "close_lost", "add_note", "set_reminder_month"}
    ),
}
