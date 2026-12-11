"""Unified activity feed — read side of the per-session tool event log.

``attempt_logger`` appends every tool call/result (agent WS, MCP, and — as of
Workbench v2 — user-initiated REST actions) to ``<workspace>/attempt_events.jsonl``
as separate ``tool_call`` / ``tool_result`` records. This module pairs those
records into single UI-facing events (camelCase, per data-model.md) so the
frontend's Activity feed can render one row per tool invocation with an honest
status: ``running`` (call without result yet), ``ok``, or ``error``.

Pure functions over already-read records; no FastAPI here. The endpoint lives
in ``src/api/actions.py`` and the snapshot embeds the most recent page.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.utils.attempt_logger import EVENTS_FILE, _read_events

# Sources recorded by attempt_logger → UI actor buckets. The agent's WS loop
# logs "api_ws"; MCP logs "mcp"; the REST action layer logs "ui"; a subagent
# child logs "subagent:<role>" (src/agents/subagents.py).
_SOURCE_MAP = {"api_ws": "agent", "agent": "agent", "ui": "user", "user": "user", "mcp": "mcp",
               # The orchestrator's own records (a run's completion event) are
               # nobody's tool call: crediting them to "agent" told a user who
               # never opened the agent that it had run their synthesis.
               "system": "system"}

# A child's tool calls used to fall through this map's default and land in the
# "agent" bucket, which made a subagent's work indistinguishable from its
# parent's: five children sweeping five knobs read as one agent that called
# start_synthesis five times, with no way to see which result belonged to which
# child. The role travels in the source string because that is where "who did
# this" already lives — the event schema needs no new column, and any older log
# reads exactly as it did before.
_SUBAGENT_SOURCE = "subagent"

_RESULT_SUMMARY_MAX = 500
# A tool without a run directory cites its report record in its reply.
_RECORD_PATS = (
    re.compile(r"\(record: ([A-Za-z0-9_][A-Za-z0-9_.\-]{0,79})\)"),
    re.compile(r'"record"\s*:\s*"([A-Za-z0-9_][A-Za-z0-9_.\-]{0,79})"'),
)


def _record_id_from_text(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    for pat in _RECORD_PATS:
        found = pat.findall(text)
        if found:
            return found[-1]
    return None


def _map_source(raw: Any) -> str:
    value = str(raw or "").lower()
    if value.split(":", 1)[0] == _SUBAGENT_SOURCE:
        return _SUBAGENT_SOURCE
    return _SOURCE_MAP.get(value, "agent")


def _subagent_role(raw: Any) -> Optional[str]:
    """``"pd-sweep"`` from ``"subagent:pd-sweep"``; None for every other actor.

    This is what lets the activity dock label a child row with the role that
    produced it, and group a fan-out's rows together.
    """
    value = str(raw or "")
    head, _, role = value.partition(":")
    if head.lower() != _SUBAGENT_SOURCE:
        return None
    return role or _SUBAGENT_SOURCE


def _iso_delta_ms(start: Optional[str], end: Optional[str]) -> Optional[int]:
    if not start or not end:
        return None
    try:
        t0 = datetime.fromisoformat(start)
        t1 = datetime.fromisoformat(end)
        return max(0, int((t1 - t0).total_seconds() * 1000))
    except (ValueError, TypeError):
        return None


# Tools that CREATE a run name their own run in the reply; a run_id argument
# on them names the INPUT run (a post-synthesis sim reads synth_0001's netlist,
# retry_pd retries synth_0002), so it must never label the row. Every other
# tool only CITES runs: its row belongs to a run only when an argument says so
# (a file listing that mentions sim_runs/sim_0001 is not that run's event).
_RUN_PRODUCERS = {"run_simulation": "sim", "start_synthesis": "synth", "retry_pd": "synth"}


def _produced_run_id(kind: str, result_text: str) -> Optional[str]:
    try:
        parsed = json.loads(result_text)
    except (ValueError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        for key in ("run_id", "id"):
            val = parsed.get(key)
            if isinstance(val, str) and val.startswith(kind + "_"):
                return val
    m = re.search(rf"\b{kind}_\d{{1,6}}\b", result_text)
    return m.group(0) if m else None


def _extract_run_id(tool: Any, args: Any, result_text: Optional[str]) -> Optional[str]:
    """The run this row is ABOUT: the run a producer created, else the run an argument names."""
    kind = _RUN_PRODUCERS.get(str(tool or ""))
    if kind:
        return _produced_run_id(kind, result_text) if result_text else None
    if isinstance(args, dict):
        for key in ("run_id", "runId", "source_run_id", "sourceRunId"):
            val = args.get(key)
            if isinstance(val, str) and val:
                return val
    return None


def build_activity_events(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Pair raw jsonl records into UI events, in file (chronological) order.

    Pairing: by ``tool_call_id`` when both sides carry one; otherwise a result
    closes the most recent unpaired call for the same tool name. A result with
    no matching call becomes a standalone completed event (the log may predate
    call-side logging); a call with no result stays ``running``.
    """
    events: List[Dict[str, Any]] = []
    by_call_id: Dict[str, Dict[str, Any]] = {}
    open_by_tool: Dict[str, List[Dict[str, Any]]] = {}
    # Deterministic-id orphan results (e.g. the synthesis completion event,
    # tool_call_id "completion:<run_id>") may be emitted by more than one
    # instance — duplicates collapse here at read time (plan round-2 #2).
    seen_orphan_ids: set = set()
    # Every record the log holds, by id -> the tool that left it. A record id
    # scraped from reply text is believed only if it names a real record of
    # the SAME tool: reply text is not a trusted channel (an agent can echo
    # any id).
    record_tools: Dict[str, str] = {
        str(r.get("record_id")): str(r.get("tool"))
        for r in records
        if r.get("event_type") == "tool_record" and r.get("record_id")
    }

    def _scraped(text: Optional[str], tool_name: str) -> Optional[str]:
        rid = _record_id_from_text(text)
        return rid if rid and record_tools.get(rid) == tool_name else None

    for i, rec in enumerate(records):
        etype = rec.get("event_type")
        tool = rec.get("tool")
        if not isinstance(tool, str) or not tool:
            continue
        ts = rec.get("ts")
        cid = rec.get("tool_call_id")
        args = rec.get("arguments") if isinstance(rec.get("arguments"), dict) else {}

        if etype == "tool_call":
            ev = {
                "id": str(cid) if cid else f"evt-{i}",
                "ts": ts,
                "source": _map_source(rec.get("source")),
                "role": _subagent_role(rec.get("source")),
                "tool": tool,
                "args": args,
                "status": "running",
                "resultSummary": "",
                "durationMs": None,
                "runId": _extract_run_id(tool, args, None),
                "recordId": None,
                "threadId": rec.get("thread_id"),
                "_callTs": ts,
            }
            events.append(ev)
            if cid:
                by_call_id[str(cid)] = ev
            else:
                open_by_tool.setdefault(tool, []).append(ev)
            continue

        if etype == "tool_record":
            # The record is written while its tool call is still open: name it
            # on that call, so the row can open the report even when the reply
            # text is cut before its "(record: ...)" line. By the call's own id
            # when the record carries one (authoritative); otherwise the newest
            # open call of that tool, a guess that the call's own reply text
            # overrides at result time.
            rid = rec.get("record_id")
            if isinstance(rid, str) and rid:
                if cid and str(cid) in by_call_id:
                    target = by_call_id[str(cid)]
                    target["recordId"] = rid
                    target["_recordById"] = True
                    continue
                for prev in reversed(events):
                    if (prev["tool"] == tool and prev["status"] == "running"
                            and not prev.get("recordId")):
                        prev["recordId"] = rid
                        break
            continue

        if etype != "tool_result":
            continue

        ev = None
        if cid and str(cid) in by_call_id:
            ev = by_call_id.pop(str(cid))
        elif open_by_tool.get(tool):
            ev = open_by_tool[tool].pop()
        if ev is None:
            if cid:
                if str(cid) in seen_orphan_ids:
                    continue  # duplicate deterministic-id event (cross-instance)
                seen_orphan_ids.add(str(cid))
            ev = {
                "id": str(cid) if cid else f"evt-{i}",
                "ts": ts,
                "source": _map_source(rec.get("source")),
                "role": _subagent_role(rec.get("source")),
                "tool": tool,
                "args": args,
                "status": "running",
                "resultSummary": "",
                "durationMs": None,
                "runId": _extract_run_id(tool, args, rec.get("result")),
                "recordId": None,
                "threadId": rec.get("thread_id"),
                "_callTs": None,
            }
            events.append(ev)

        status = str(rec.get("status", "success")).lower()
        result_text = rec.get("result") or ""
        ev["status"] = "error" if status in ("error", "fail", "failed") else "ok"
        ev["resultSummary"] = result_text[:_RESULT_SUMMARY_MAX]
        if not ev["args"] and args:
            ev["args"] = args
        ev["runId"] = _extract_run_id(tool, args or ev["args"], result_text) or ev["runId"]
        if not ev.get("_recordById"):
            # The call's own reply names its record: that beats pairing by order.
            ev["recordId"] = _scraped(result_text, tool) or ev.get("recordId")
        ev["durationMs"] = _iso_delta_ms(ev.get("_callTs"), ts)

    for ev in events:
        ev.pop("_callTs", None)
        ev.pop("_recordById", None)
    return events


def read_activity(
    workspace: str,
    limit: int = 100,
    before: Optional[str] = None,
) -> Dict[str, Any]:
    """Newest-first page of activity events for a workspace.

    ``before`` is the id of the last event of the previous page (opaque cursor);
    ``nextBefore`` is null when the log is exhausted. Missing/corrupt log lines
    never raise — _read_events already skips unparsable lines.
    """
    limit = max(1, min(int(limit), 500))
    records = _read_events(os.path.join(workspace, EVENTS_FILE))
    events = build_activity_events(records)
    events.reverse()  # newest first

    start = 0
    if before:
        for idx, ev in enumerate(events):
            if ev["id"] == before:
                start = idx + 1
                break
    page = events[start:start + limit]
    has_more = (start + len(page)) < len(events)
    next_before = page[-1]["id"] if (page and has_more) else None
    return {"events": page, "nextBefore": next_before}
