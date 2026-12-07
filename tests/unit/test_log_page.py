from booking_core.log_page import render_log

ROW = {
    "at": "2026-12-04T10:00:00",
    "tool": "book_visit",
    "lead_id": "lead-1",
    "ok": 1,
    "error": None,
    "decision": "booked",
    "args_redacted": "{}",
    "ms": 12,
}


def test_failed_calls_are_marked_so_they_stand_out() -> None:
    failed = {**ROW, "ok": 0, "error": "SAFETY_BLOCK"}

    html = render_log([ROW, failed])

    assert html.count('<tr class="fail">') == 1
    assert "<td>SAFETY_BLOCK</td>" in html


def test_an_empty_log_says_so() -> None:
    assert "No tool calls yet" in render_log([])
