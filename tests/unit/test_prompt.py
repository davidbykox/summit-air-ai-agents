import re

import pytest

from booking_core.settings import Settings, load_settings
from booking_core.tools import VOICE_TOOLS
from n8n_edition.bridge import CONTACT_FIELDS, CUSTOM_FIELDS
from prompt.build_prompt import CALL_ID, NOW, render
from server import SETTINGS_PATH

MONEY = re.compile(r"\$\s?\d[\d,.]*\d|\$\s?\d|\d+\s?(?:dollars|USD)", re.IGNORECASE)


@pytest.fixture
def settings() -> Settings:
    return load_settings(SETTINGS_PATH)


def test_the_only_price_is_the_diagnostic_fee_from_settings(settings: Settings) -> None:
    text = render(settings.model_copy(update={"diagnostic_fee": 123}))
    assert set(MONEY.findall(text)) == {"$123"}


def test_the_waiver_is_promised_only_when_settings_say_so(settings: Settings) -> None:
    assert "waived" in render(settings)
    assert "waived" not in render(settings.model_copy(update={"fee_waived_if_repair": False}))


def test_the_facts_come_from_settings(settings: Settings) -> None:
    text = render(settings)
    assert "Mon-Fri 8:00 AM to 6:00 PM; Sat 9:00 AM to 1:00 PM; Sun closed" in text
    assert ", ".join(settings.service_zips) in text
    assert settings.safety_message in text


def test_offered_times_go_in_one_sentence_because_email_drops_line_breaks(
    settings: Settings,
) -> None:
    for name in ("system.md.j2", "reactivation.md.j2"):
        assert "in one sentence" in render(settings, name)


def test_paragraphs_are_blank_line_separated_and_never_html(settings: Settings) -> None:
    for name in ("system.md.j2", "reactivation.md.j2"):
        answer = render(settings, name).split("YOUR ANSWER")[1].split("CONTACT")[0]
        assert "blank line between paragraphs" in answer
        assert "<" not in answer  # the workflow's email step keeps newlines (white-space: pre-line)


def test_the_answer_must_start_with_the_message_not_a_note_on_the_decision(
    settings: Settings,
) -> None:
    for name in ("system.md.j2", "reactivation.md.j2"):
        assert "Begin with the message itself" in render(settings, name)


def test_no_text_is_written_between_tool_calls_because_ghl_sends_all_of_it(
    settings: Settings,
) -> None:
    # Dec 4: an email opened with "no stage change is needed. I'll send the times now."
    for name in ("system.md.j2", "reactivation.md.j2"):
        answer = render(settings, name).split("YOUR ANSWER")[1].split("CONTACT")[0]
        assert "Write no text before or between tool calls" in answer
        assert "stage" in answer and "tag" in answer


def test_a_thank_you_after_booking_gets_a_one_line_closing_not_a_note(settings: Settings) -> None:
    for name in ("system.md.j2", "reactivation.md.j2"):
        assert "only says thanks" in render(settings, name)


def test_the_lead_agent_must_check_before_saying_there_is_no_booking(settings: Settings) -> None:
    text = render(settings)
    assert "call my_visits with the phone number" in text
    assert "never say there is no booking without calling it" in text


def test_ghl_fills_the_lead_id_so_it_is_left_as_typed(settings: Settings) -> None:
    text = render(settings)
    assert "{{contact.id}}" in text
    assert "{%" not in text


REACTIVATION = "reactivation.md.j2"
ITS_TOOLS = (
    "get_quote",
    "find_open_times",
    "book_visit",
    "book_estimate",
    "book_reconfirm_visit",
    "close_lost",
)


def test_the_reactivation_agent_states_only_the_two_prices_from_settings(
    settings: Settings,
) -> None:
    rules = settings.reactivation.model_copy(update={"tune_up_price": 456})
    changed = settings.model_copy(update={"diagnostic_fee": 123, "reactivation": rules})

    assert set(MONEY.findall(render(changed, REACTIVATION))) == {"$123", "$456"}


def test_the_reactivation_agent_is_told_of_its_six_tools_only(settings: Settings) -> None:
    text = render(settings, REACTIVATION)

    assert all(tool in text for tool in ITS_TOOLS)
    assert "find_or_create_client" not in text and "check_service_area" not in text


def test_the_reactivation_agent_gets_the_shared_safety_rules(settings: Settings) -> None:
    text = render(settings, REACTIVATION)

    assert settings.safety_message in text
    assert "call no booking tool" in text and "NO_REPLY" in text


def test_the_reactivation_facts_come_from_settings_and_the_contact(settings: Settings) -> None:
    rules = settings.reactivation.model_copy(
        update={"financing_text": "Pay over 12 months", "lost_reasons": ("price", "moved")}
    )

    text = render(settings.model_copy(update={"reactivation": rules}), REACTIVATION)

    assert "Pay over 12 months" in text and "price, moved" in text
    assert "{{contact.jobber_quote_id}}" in text and "{{contact.id}}" in text
    assert "{%" not in text


def reactivation_line(settings: Settings, start: str) -> str:
    lines = render(settings, REACTIVATION).splitlines()
    return next(line for line in lines if line.startswith(start))


def test_a_time_picked_in_a_later_message_is_dated_again(settings: Settings) -> None:
    # Each reply is a new run, and the earlier labels carry no year.
    step = reactivation_line(settings, "3. When the customer picks a time")

    assert "without preferred_start" in step


def test_a_follow_up_is_noted_without_silencing_the_reply(settings: Settings) -> None:
    rule = reactivation_line(settings, "- They need to check")

    assert "note on the contact" in rule and "Talking" in rule
    assert "needs-human" not in rule


def test_a_past_customer_can_have_an_advisor_visit(settings: Settings) -> None:
    rule = reactivation_line(settings, "- An advisor visit")

    assert "reconfirm" in rule and "book_estimate" in rule


def test_ghl_render_keeps_ghls_merge_fields(settings: Settings) -> None:
    assert "Lead ID: {{contact.id}}" in render(settings)
    assert "$json" not in render(settings)


@pytest.mark.parametrize("template", ["system.md.j2", "reactivation.md.j2"])
def test_n8n_render_has_no_ghl_fields(settings: Settings, template: str) -> None:
    text = render(settings, template, host="n8n")

    assert "{{contact." not in text and "{{ $json.contact.id }}" in text
    assert text.endswith("{{ $json.history }}\n")


@pytest.mark.parametrize("template", ["system.md.j2", "reactivation.md.j2"])
def test_every_field_the_n8n_prompt_reads_is_sent_to_it(settings: Settings, template: str) -> None:
    read = set(re.findall(r"\$json\.contact\.(\w+)", render(settings, template, host="n8n")))

    assert read <= {*CONTACT_FIELDS, *CUSTOM_FIELDS}


def test_the_n8n_prompt_names_the_action_tools(settings: Settings) -> None:
    lead = render(settings, host="n8n")
    reactivation = render(settings, "reactivation.md.j2", host="n8n")

    assert "add_tag" in lead and "set_stage" in lead and "add_note" not in lead
    assert "add_note" in reactivation and "set_reminder_month" in reactivation
    assert "add_tag" not in render(settings)


VOICE = "voice.md.j2"
OTHER_TOOLS = {
    "find_or_create_client",
    "my_visits",
    "get_quote",
    "book_reconfirm_visit",
    "close_lost",
    "add_tag",
    "set_stage",
    "add_note",
    "set_reminder_month",
}


def test_voice_states_only_the_fee_and_tune_up_price(settings: Settings) -> None:
    reactivation = settings.reactivation.model_copy(update={"tune_up_price": 45})
    changed = settings.model_copy(update={"diagnostic_fee": 123, "reactivation": reactivation})

    assert set(MONEY.findall(render(changed, VOICE))) == {"$123", "$45"}


def test_voice_names_only_its_own_tools(settings: Settings) -> None:
    text = render(settings, VOICE)

    assert {name for name in VOICE_TOOLS | OTHER_TOOLS if name in text} == VOICE_TOOLS


def test_voice_gas_ends_the_booking_for_the_call(settings: Settings) -> None:
    text = render(settings, VOICE)

    assert settings.voice_safety_message in text
    assert settings.safety_message not in text  # it promises an alert nobody sends
    assert "book nothing for the rest of the call" in text


def test_voice_never_promises_a_message_and_ends_with_the_demo_line(settings: Settings) -> None:
    text = render(settings, VOICE)

    assert "Never offer or promise a text, email or any message after the call." in text
    closing = "This demo was built by David. Want one for your business? Text him."
    assert closing in text
    assert "{{contact" not in text and "$json" not in text
    assert CALL_ID in text and NOW in text


def test_voice_confirms_the_address_before_booking_and_thanks_the_caller(settings: Settings) -> None:
    text = render(settings, VOICE)

    assert "repeat the street and ZIP back and wait for a yes" in text
    assert "Read back the day, the time, the street and the ZIP" in text
    assert "Thank you for calling Summit Air." in text


def test_voice_summary_is_written_for_the_public_board(settings: Settings) -> None:
    text = render(settings, VOICE)

    assert (
        "a one-sentence summary of the problem, under 15 words, that starts with the equipment "
        "and says only what is wrong: no names, numbers, addresses or phone numbers"
    ) in text


def test_voice_moves_a_visit_booked_from_this_number(settings: Settings) -> None:
    text = render(settings, VOICE)

    assert "booked in this call or in an earlier call from this phone number" in text
    assert "reschedule_visit" in text
    assert "never ask for or repeat a phone number to find it" in text


def test_a_client_prompt_has_the_clients_name_and_none_of_summit_airs(settings: Settings) -> None:
    client = settings.model_copy(
        update={"company": "Hudson Heating & Cooling", "spoken_name": "Hudson Heating"}
    )

    text = render(client, VOICE)

    assert "You answer the phone for Hudson Heating & Cooling." in text
    assert "Thank you for calling Hudson Heating. This demo was built by David." in text
    assert "Summit" not in text


def test_the_command_builds_a_clients_prompt_from_its_file(tmp_path, capsys) -> None:
    import yaml

    from prompt.build_prompt import main

    data = yaml.safe_load(SETTINGS_PATH.read_text(encoding="utf-8"))
    data |= {"company": "Hudson Heating & Cooling", "spoken_name": "Hudson Heating"}
    folder = tmp_path / "clients"
    folder.mkdir()
    (folder / "hudson-heating.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")

    assert main(["voice", "--client", "hudson-heating"], clients_dir=folder) == 0
    assert "Hudson Heating" in capsys.readouterr().out
    assert main(["voice", "--client", "nobody"], clients_dir=folder) == 1
    assert "nobody" in capsys.readouterr().err
    assert main(["voice"], clients_dir=folder) == 0
    assert "Summit Air" in capsys.readouterr().out


def test_voice_cancels_only_after_a_yes_and_knows_the_caller_without_a_number(
    settings: Settings,
) -> None:
    text = render(settings, VOICE)

    assert "cancel only after the caller says yes" in text
    assert "who_am_i" in text and "you must never ask for one" in text
    assert "CANNOT_CANCEL" in text
