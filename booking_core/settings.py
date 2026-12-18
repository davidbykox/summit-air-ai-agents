"""Loads and validates settings.yaml, so a typo fails the deploy, not a booking."""

import re
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta
from functools import cached_property
from pathlib import Path
from typing import Annotated, Literal, Self, get_args
from zoneinfo import ZoneInfo, available_timezones

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
VisitType = Literal["repair", "tune_up", "emergency", "estimate", "reconfirm"]


def parse_hhmm(value: object) -> time:
    # YAML reads an unquoted 14:00 as the number 840, so only text is accepted.
    if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}", value):
        raise ValueError(f'write times as quoted "HH:MM", got {value!r}')
    return time.fromisoformat(value)


def ordered(window: tuple[time, time]) -> tuple[time, time]:
    if window[0] >= window[1]:
        raise ValueError(f"start {window[0]:%H:%M} must be before end {window[1]:%H:%M}")
    return window


def known_timezone(name: str) -> str:
    # An exact match: Windows would also open "america/new_york", Linux would not.
    # EST and Etc/ zones never switch to summer time, which shifts every slot.
    regional = "/" in name and not name.startswith("Etc/")
    if not regional or name not in available_timezones():
        raise ValueError(f"unknown timezone {name!r}")
    return name


def one_term(term: str) -> str:
    if "," in term:
        raise ValueError(f"write one term per line, got {term!r}")
    return term


def ascending_pair(pair: tuple[int, int]) -> tuple[int, int]:
    if pair[0] >= pair[1]:
        raise ValueError(f"write the smaller number first, got {list(pair)}")
    return pair


def increasing(days: tuple[int, ...]) -> tuple[int, ...]:
    if list(days) != sorted(set(days)):
        raise ValueError(f"days must be increasing, got {list(days)}")
    return days


def weekday(day: date) -> Weekday:
    return get_args(Weekday)[day.weekday()]


def span(start: time, end: time) -> timedelta:
    return datetime.combine(date.min, end) - datetime.combine(date.min, start)


LocalTime = Annotated[time, BeforeValidator(parse_hhmm)]
Window = Annotated[tuple[LocalTime, LocalTime], AfterValidator(ordered)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
HazardTerm = Annotated[Text, AfterValidator(one_term)]
Zip = Annotated[str, StringConstraints(pattern=r"^\d{5}$")]
# "" = no number of its own; otherwise the E.164 number Retell reports in to_number.
E164 = Annotated[str, StringConstraints(pattern=r"^(\+[1-9]\d{7,14})?$")]
Positive = Annotated[int, Field(gt=0)]
Days = Annotated[int, Field(ge=0)]
Range = Annotated[tuple[Positive, Positive], AfterValidator(ascending_pair)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class VisitTypeRules(Strict):
    minutes: Positive
    staff: Literal["techs", "advisor"]
    jobber: Literal["job", "assessment"]


class Staff(Strict):
    techs: Annotated[tuple[Text, ...], Field(min_length=1)]
    advisor: Annotated[tuple[Text, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def check_each_id_once(self) -> Self:
        ids = Counter(self.techs + self.advisor)
        if repeated := [staff_id for staff_id, count in ids.items() if count > 1]:
            raise ValueError(f"staff id {repeated[0]!r} is listed twice")
        # A template's "<...>" id would deploy fine and then fail every booking in Jobber.
        if placeholder := next((staff_id for staff_id in ids if staff_id.startswith("<")), None):
            raise ValueError(f"staff id {placeholder!r} is a placeholder: use a Jobber user id")
        return self


class Reactivation(Strict):
    """Campaign limits and the only prices and offers its messages may mention."""

    stale_quote_days: Range  # a quote sent this long ago, and not approved
    past_client_months: Range  # last completed visit this long ago
    recontact_cooldown_days: Positive
    daily_cap: Positive  # new contacts a day
    credit_window_days: Positive  # how long after queueing another quote's approval counts
    release_after: LocalTime
    touch_days: Annotated[tuple[Days, ...], Field(min_length=1), AfterValidator(increasing)]
    tune_up_price: Positive
    financing_text: Text
    lost_reasons: Annotated[tuple[Text, ...], Field(min_length=1)]


class VoiceLimits(Strict):
    calls_per_number_per_day: Positive
    calls_per_day: Positive
    moves_per_booking: Positive


class VoiceBoard(Strict):
    show_details: bool  # false hides every issue line on the public board
    detail_chars: Positive
    blocked_words: tuple[Text, ...]  # matched like hazard terms: whole words, common endings
    capitalised_ok: tuple[Text, ...]  # the only capitalised words allowed mid-sentence


class Settings(Strict):
    company: Text
    spoken_name: Text  # how the agent says the name aloud, such as "Summit Air"
    demo_number: E164 = ""  # the phone number of this client's demo line
    timezone: Annotated[str, AfterValidator(known_timezone)]
    service_zips: Annotated[tuple[Zip, ...], Field(min_length=1)]
    hours: dict[Weekday, Window]  # missing day = closed
    slot_grid_minutes: Positive
    search_days: Positive
    min_lead_minutes: Annotated[int, Field(ge=0)]
    visit_types: dict[VisitType, VisitTypeRules]
    staff: Staff
    emergency_slots: dict[Weekday, tuple[Window, ...]]  # missing day = none
    diagnostic_fee: Positive
    fee_waived_if_repair: bool
    quiet_hours: tuple[LocalTime, LocalTime]  # may run past midnight
    hazard_terms: Annotated[tuple[HazardTerm, ...], Field(min_length=1)]
    safety_message: Text
    voice_safety_message: Text  # the phone line sends no staff alert, so it promises none
    # GHL custom field id holding the web form's message; "" = there is no form.
    form_message_field: str = ""
    slot_token_ttl_minutes: Positive
    reactivation: Reactivation
    voice_limits: VoiceLimits
    voice_board: VoiceBoard

    @model_validator(mode="after")
    def check_rules_agree(self) -> Self:
        if missing := set(get_args(VisitType)) - self.visit_types.keys():
            raise ValueError(f"visit_types is missing {', '.join(sorted(missing))}")
        longest_day = max((span(*window) for window in self.hours.values()), default=timedelta())
        for visit_type, rules in self.visit_types.items():
            if timedelta(minutes=rules.minutes) > longest_day:
                raise ValueError(f"visit_types.{visit_type} is longer than any working day")
        emergency = timedelta(minutes=self.visit_types["emergency"].minutes)
        for day, blocks in self.emergency_slots.items():
            if day not in self.hours:
                raise ValueError(f"emergency_slots.{day}: the company is closed that day")
            opens, closes = self.hours[day]
            for start, end in blocks:
                name = f"emergency_slots.{day} {start:%H:%M}-{end:%H:%M}"
                if start < opens or end > closes:
                    raise ValueError(f"{name} is outside working hours")
                if span(start, end) < emergency:
                    raise ValueError(f"{name} is shorter than an emergency visit")
        return self

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def local_now(self) -> datetime:
        return datetime.now(self.tz)

    def is_quiet(self, moment: datetime) -> bool:
        if moment.utcoffset() is None:
            raise ValueError("is_quiet needs a datetime with a timezone")
        now = moment.astimezone(self.tz).time()
        start, end = self.quiet_hours
        if start <= end:
            return start <= now < end
        return now >= start or now < end

    def working_window(self, day: date) -> tuple[datetime, datetime] | None:
        window = self.hours.get(weekday(day))
        return None if window is None else self.on_day(day, window)

    def emergency_windows(self, day: date) -> list[tuple[datetime, datetime]]:
        return [self.on_day(day, block) for block in self.emergency_slots.get(weekday(day), ())]

    def on_day(self, day: date, window: tuple[time, time]) -> tuple[datetime, datetime]:
        start, end = (datetime.combine(day, edge, tzinfo=self.tz) for edge in window)
        return start, end


class UniqueKeyLoader(yaml.SafeLoader):
    """PyYAML keeps the last of two equal keys without a word; fail instead."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        keys = Counter(key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode))
        if repeated := [key for key, count in keys.items() if count > 1]:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {repeated[0]!r}", node.start_mark
            )
        return super().construct_mapping(node, deep)


def load_settings(path: Path) -> Settings:
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
    return Settings.model_validate(data)


def main(argv: list[str]) -> int:
    """`python -m booking_core.settings clients/<slug>.yaml`: 0 = valid, 1 = not, 2 = misused."""
    if len(argv) != 1:
        print("usage: python -m booking_core.settings <file.yaml>", file=sys.stderr)
        return 2
    try:
        load_settings(Path(argv[0]))
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"{argv[0]}: {error}", file=sys.stderr)
        return 1
    print(f"{argv[0]}: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
