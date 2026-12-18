from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from booking_core.settings import Settings, load_settings

SETTINGS_FILE = Path(__file__).parents[2] / "settings.yaml"
NY = ZoneInfo("America/New_York")


@pytest.fixture(scope="module")
def settings() -> Settings:
    return load_settings(SETTINGS_FILE)


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda d: d.update(diagnostic_fees=d.pop("diagnostic_fee")), "diagnostic_fees"),
        (lambda d: d["hours"].update(satt=d["hours"].pop("sat")), "satt"),
        (lambda d: d["visit_types"]["repair"].update(minuts=90), "minuts"),
        (lambda d: d["visit_types"].pop("tune_up"), "tune_up"),
        (lambda d: d["visit_types"]["repair"].update(staff="tech"), "staff"),
        (lambda d: d.update(timezone="america/new_york"), "unknown timezone"),
        (lambda d: d["service_zips"].append("1001"), "service_zips"),
        (lambda d: d["hours"].update(mon=["18:00", "08:00"]), "before"),
        (lambda d: d["emergency_slots"].update(sat=[["08:00", "10:00"]]), "outside working hours"),
        (lambda d: d["emergency_slots"].update(mon=[["16:30", "18:30"]]), "outside working hours"),
        (lambda d: d["emergency_slots"].update(sun=[["09:00", "11:00"]]), "closed"),
        (lambda d: d["emergency_slots"].update(mon=[["08:00", "09:00"]]), "shorter"),
        (lambda d: d.update(timezone="EST"), "unknown timezone"),
        (lambda d: d.update(timezone="Etc/GMT+5"), "unknown timezone"),
        (lambda d: d["visit_types"]["repair"].update(minutes=900), "longer than any working day"),
        (lambda d: d["staff"].update(advisor=d["staff"]["techs"][:1]), "listed twice"),
        (lambda d: d["staff"].update(techs=["<jobber-user-id-1>"]), "placeholder"),
        (lambda d: d["hazard_terms"].append("gas smell, smell gas"), "one term per line"),
        (lambda d: d["visit_types"].pop("reconfirm"), "reconfirm"),
        (lambda d: d["reactivation"].update(stale_quote_days=[180, 30]), "smaller number first"),
        (lambda d: d["reactivation"].update(past_client_months=[24, 10]), "smaller number first"),
        (lambda d: d["reactivation"].update(touch_days=[0, 10, 4]), "increasing"),
        (lambda d: d["reactivation"].update(daily_cap=0), "daily_cap"),
        (lambda d: d["voice_limits"].pop("moves_per_booking"), "moves_per_booking"),
        (lambda d: d["voice_limits"].update(moves_per_booking=0), "moves_per_booking"),
    ],
)
def test_a_bad_value_fails_at_load(tmp_path: Path, edit: Callable, message: str) -> None:
    data = yaml.safe_load(SETTINGS_FILE.read_text(encoding="utf-8"))
    edit(data)
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        load_settings(path)


def test_the_repo_keeps_the_core_hazard_terms(settings: Settings) -> None:
    # A dropped "-" merges two lines into one term that matches nothing.
    core = {"gas smell", "smell gas", "smells like gas", "gas leak"}
    core |= {"carbon monoxide", "co alarm", "co detector", "rotten egg"}
    core |= {"smell of gas", "smelling gas", "leaking gas"}
    core |= {"gas is leaking", "smelled gas", "smell natural gas", "smell of natural gas"}

    assert core <= set(settings.hazard_terms)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        # YAML 1.1 reads an unquoted 18:00 as the number 1080.
        ('mon: ["08:00", "18:00"]', 'mon: ["08:00", 18:00]', "HH:MM"),
        ("search_days: 7", "search_days: 7\nsearch_days: 70", "duplicate key"),
    ],
)
def test_a_yaml_trap_fails_at_load(tmp_path: Path, old: str, new: str, message: str) -> None:
    text = SETTINGS_FILE.read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "settings.yaml"
    path.write_text(text.replace(old, new), encoding="utf-8")

    with pytest.raises((ValueError, yaml.YAMLError), match=message):
        load_settings(path)


@pytest.mark.parametrize(
    ("hour", "minute", "quiet"),
    [(19, 59, False), (20, 0, True), (7, 59, True), (8, 0, False)],
)
def test_quiet_hours_boundaries_in_local_time(
    settings: Settings, hour: int, minute: int, quiet: bool
) -> None:
    local = datetime(2026, 12, 1, hour, minute, tzinfo=NY)

    assert settings.is_quiet(local) is quiet
    assert settings.is_quiet(local.astimezone(UTC)) is quiet


def test_quiet_hours_reject_a_time_without_a_zone(settings: Settings) -> None:
    with pytest.raises(ValueError, match="timezone"):
        settings.is_quiet(datetime(2026, 12, 1, 12, 0))


def test_working_window_keeps_local_hours_across_a_clock_change(settings: Settings) -> None:
    before = settings.working_window(date(2027, 3, 13))  # Saturday, EST
    after = settings.working_window(date(2027, 3, 15))  # Monday, EDT

    assert before == (datetime(2027, 3, 13, 9, tzinfo=NY), datetime(2027, 3, 13, 13, tzinfo=NY))
    assert after == (datetime(2027, 3, 15, 8, tzinfo=NY), datetime(2027, 3, 15, 18, tzinfo=NY))
    assert (before[0].utcoffset(), after[0].utcoffset()) == (
        timedelta(hours=-5),
        timedelta(hours=-4),
    )


def test_working_window_is_none_on_a_closed_day(settings: Settings) -> None:
    assert settings.working_window(date(2026, 11, 29)) is None  # Sunday


def test_local_now_is_in_the_company_timezone(settings: Settings) -> None:
    assert settings.local_now().tzinfo == NY


def test_summit_air_speaks_its_short_name(settings: Settings) -> None:
    assert settings.spoken_name == "Summit Air"
    assert settings.demo_number == ""


@pytest.mark.parametrize("number", ["2125550123", "+1 212 555 0123", "+1212555", "+0212555012"])
def test_a_demo_number_must_be_written_in_e164(tmp_path: Path, number: str) -> None:
    data = yaml.safe_load(SETTINGS_FILE.read_text(encoding="utf-8"))
    data["demo_number"] = number
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    with pytest.raises(ValueError, match="demo_number"):
        load_settings(path)


def test_a_demo_number_in_e164_loads(tmp_path: Path) -> None:
    data = yaml.safe_load(SETTINGS_FILE.read_text(encoding="utf-8"))
    data["demo_number"] = "+12125550123"
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    assert load_settings(path).demo_number == "+12125550123"


def test_the_check_command_passes_a_good_file_and_names_the_problem_in_a_bad_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from booking_core.settings import main

    assert main([str(SETTINGS_FILE)]) == 0
    assert "ok" in capsys.readouterr().out

    data = yaml.safe_load(SETTINGS_FILE.read_text(encoding="utf-8"))
    data["service_zips"].append("1001")
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(data), encoding="utf-8")

    assert main([str(bad)]) == 1
    assert "service_zips" in capsys.readouterr().err
    assert main([str(tmp_path / "missing.yaml")]) == 1
    assert main([]) == 2
