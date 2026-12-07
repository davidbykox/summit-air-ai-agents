"""The /log page: what the AI did and why."""

from collections.abc import Mapping, Sequence
from html import escape

COLUMNS = {
    "at": "Time (UTC)",
    "tool": "Tool",
    "lead_id": "Lead",
    "ok": "OK",
    "error": "Error",
    "decision": "Decision",
    "args_redacted": "Arguments",
    "ms": "ms",
}
# No script or outside resource may run, even if some text slipped past escaping.
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
}
STYLE = (
    "body{font:16px/1.4 system-ui,sans-serif;margin:24px;color:#222}"
    "table{border-collapse:collapse;width:100%}"
    "th{position:sticky;top:0;background:#1f3a5f;color:#fff}"
    "td,th{border:1px solid #d0d5dd;padding:8px 10px;text-align:left;vertical-align:top;"
    "overflow-wrap:anywhere}"
    "tr:nth-child(even) td{background:#f5f7fa}"
    "tr.fail td{background:#fde8e8}"
    "td:nth-child(1){white-space:nowrap}"
    "td:nth-child(2){font-weight:600}"
    "td:nth-child(7){font:13px ui-monospace,Consolas,monospace;max-width:28em}"
)


def cell(value: object) -> str:
    # Escaped: much of this text came from a stranger's message.
    return escape("" if value is None else str(value))


def render_log(rows: Sequence[Mapping[str, object]]) -> str:
    head = "".join(f"<th>{title}</th>" for title in COLUMNS.values())
    body = "".join(
        f'<tr class="{"" if row["ok"] else "fail"}">'
        + "".join(f"<td>{cell(row[column])}</td>" for column in COLUMNS)
        + "</tr>"
        for row in rows
    )
    if not rows:
        body = f'<tr><td colspan="{len(COLUMNS)}">No tool calls yet</td></tr>'
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Audit log</title>'
        f"<style>{STYLE}</style><h1>Last {len(rows)} tool calls</h1>"
        f"<table><tr>{head}</tr>{body}</table></html>"
    )
