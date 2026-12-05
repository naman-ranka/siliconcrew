"""Records for tools that have no run directory.

Lint, formal, cocotb and plugin command tools leave nothing on disk but their
reply. Their result record rides on the one event log every actor already
writes (``attempt_events.jsonl``, invariant 3) as a ``tool_record`` event,
emitted by the code that computed the result — not parsed back out of prose.

The id is minted here and returned so the tool can put it in its reply: that
is the only way an agent (or an MCP client) can cite the record later.
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.reports.model import Result
from src.utils.attempt_logger import EVENTS_FILE, _append_jsonl, _read_events

RECORD_EVENT = "tool_record"


def new_record_id(kind: str) -> str:
    safe = "".join(ch if ch.isalnum() else "_" for ch in kind)[:24] or "run"
    return f"{safe}-{uuid.uuid4().hex[:8]}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# One record is one line of the shared event log, written in one append.
# Every reader re-reads the whole log, so a line stays far below 64 KB.
MAX_FINDING_MESSAGE = 500
MAX_OUTPUT_TAIL = 4000
MAX_RECORD_LINE = 48_000


def _bounded(result: Result) -> Dict[str, Any]:
    """``result`` as event payload, capped so its line stays well under 64 KB:
    finding messages at 500 chars, the output tail at 4000, then findings
    dropped from the end (``total`` keeps the true count) until it fits."""
    raw = result.model_dump(exclude_none=True)
    findings = raw.get("findings") or {}
    for item in findings.get("items") or []:
        msg = item.get("message") or ""
        if len(msg) > MAX_FINDING_MESSAGE:
            item["message"] = msg[: MAX_FINDING_MESSAGE - 1] + "…"
    tail = raw.get("output_tail")
    if isinstance(tail, str) and len(tail) > MAX_OUTPUT_TAIL:
        raw["output_tail"] = tail[-MAX_OUTPUT_TAIL:]
    items = findings.get("items") or []
    while items and len(json.dumps(raw, ensure_ascii=True)) > MAX_RECORD_LINE:
        del items[max(1, len(items) // 2):]  # halve until it fits
        if len(items) == 1 and len(json.dumps(raw, ensure_ascii=True)) > MAX_RECORD_LINE:
            items.clear()
    return raw


def emit_record(workspace: str, result: Result) -> Optional[str]:
    """Append ``result`` to the event log. Returns its id, or None when the
    workspace is gone. Recording must never break the tool that called it.

    The event carries the id of the tool call that is running (when the entry
    point bound one, ``actor_context.tool_call_scope``) so the activity feed
    pairs the record with its own call, not with whichever call is open."""
    try:
        if not workspace or not os.path.isdir(workspace):
            return None
        from src.utils.actor_context import current_tool_call_id

        event: Dict[str, Any] = {
            "ts": now_iso(),
            "event_type": RECORD_EVENT,
            "tool": result.tool,
            "record_id": result.id,
            "record": _bounded(result),
        }
        call_id = current_tool_call_id()
        if call_id:
            event["tool_call_id"] = call_id
        _append_jsonl(os.path.join(workspace, EVENTS_FILE), event)
        return result.id
    except Exception:
        return None


def read_records(workspace: str) -> List[Result]:
    """Every event-backed record in the workspace, oldest first. A line that
    no longer validates is skipped, never raised."""
    out: List[Result] = []
    try:
        events = _read_events(os.path.join(workspace, EVENTS_FILE))
    except Exception:
        return out
    for ev in events:
        if ev.get("event_type") != RECORD_EVENT:
            continue
        raw = ev.get("record")
        if not isinstance(raw, dict):
            continue
        try:
            out.append(Result.model_validate(raw))
        except Exception:
            continue
    return out


def record_line(record_id: Optional[str]) -> str:
    """The line a tool appends to its reply so the record can be cited."""
    return f"\n(record: {record_id})" if record_id else ""
