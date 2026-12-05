"""Report notes (src/reports/notes.py): the reference grammar, what a write
refuses and why, and path containment."""
import os

import pytest

from src.reports import notes as N
from src.utils.actor_context import actor_scope
from tests.support import report_seed as seed


@pytest.fixture()
def ws(tmp_path):
    w = str(tmp_path / "ws")
    os.makedirs(w)
    seed.seed_design(w)
    seed.seed_synth(w, inputs=["rtl/demo.v"],
                    auto_checks={"constraints": "pass", "timing": "pass", "signoff": "pass", "equiv": "skip"})
    seed.seed_sim(w, inputs=["rtl/demo.v", "tb/demo_tb.v"])
    return w


def _write(ws, body, kind="analysis", key="k", anchor=None, actor="agent"):
    with actor_scope(actor, "m" if actor == "agent" else None, "chat"):
        return N.write_note(ws, key, kind, body, anchor)


# ------------------------------------------------------------------ grammar --

def test_verilog_replication_is_literal_in_prose_and_in_a_fence():
    body = "Use {{8{a[7]}}, a} to sign-extend.\n\n```verilog\nassign y = {{8{a[7]}}, a};\n```\n"
    assert N.tokens(body) == []


def test_references_inside_code_spans_and_fences_are_skipped():
    body = ("live {{synth_0001:metric.area}} and `{{synth_0001:metric.cells}}` and\n"
            "```\n{{synth_0001:metric.power}}\n![[synth_0001:metrics]]\n```\n"
            "~~~\n![[rtl/demo.v]]\n~~~\n"
            "``a ` {{synth_0001:check.timing}} ``\n"
            "![[synth_0001:checks]]")
    assert [t["token"] for t in N.tokens(body)] == ["synth_0001:metric.area", "synth_0001:checks"]


def test_an_unclosed_backtick_is_literal_and_references_after_it_count():
    body = "a ` stray {{synth_0001:metric.area}}"
    assert [t["token"] for t in N.tokens(body)] == ["synth_0001:metric.area"]


def test_an_unclosed_fence_runs_to_the_end():
    assert N.tokens("```\n{{synth_0001:metric.area}}\n") == []


def test_token_kinds():
    toks = N.tokens("{{synth_0001.sta_0001:check.timing}} ![[lint-0a1b2c3d:findings]] ![[plots/a b.png]]")
    assert [(t["type"], t.get("rid"), t.get("item") or t.get("block") or t.get("path")) for t in toks] == [
        ("check", "synth_0001.sta_0001", "timing"),
        ("block", "lint-0a1b2c3d", "findings"),
        ("file", None, "plots/a b.png"),
    ]


def test_dotted_check_ids_resolve(ws):
    e = _write(ws, "rtl sim {{sim_0001:check.sim.rtl}}")
    assert [(ev.ref, ev.check) for ev in e.evidence] == [("sim_0001", "sim.rtl")]


# ------------------------------------------------------------------ refusals --

@pytest.mark.parametrize("body, needle", [
    ("x {{synth_9999:metric.area}}", "synth_9999:metric.area"),
    ("x {{synth_0001:metric.nope}}", "synth_0001:metric.nope"),
    ("x {{synth_0001:check.nope}}", "synth_0001:check.nope"),
    ("x ![[synth_9999:metrics]]", "synth_9999:metrics"),
    ("x ![[missing/file.png]]", "missing/file.png"),
])
def test_an_unresolvable_reference_refuses_the_write_naming_the_token(ws, body, needle):
    with pytest.raises(N.NoteError) as exc:
        _write(ws, body)
    assert needle in str(exc.value)
    assert not os.path.exists(os.path.join(ws, N.NOTES_FILE))


@pytest.mark.parametrize("kind", ["risk", "recommendation"])
def test_a_risk_or_recommendation_needs_evidence(ws, kind):
    with pytest.raises(N.NoteError, match="must cite evidence"):
        _write(ws, "this looks bad", kind=kind)
    assert _write(ws, "this looks bad", kind=kind, anchor="synth_0001").evidence
    assert _write(ws, "hold margin {{synth_0001:metric.worst_slack}}", kind=kind, key="k2").evidence


def test_a_summary_may_be_pure_prose(ws):
    e = _write(ws, "Built a toggler.", kind="summary", key="summary")
    assert e.evidence == []


@pytest.mark.parametrize("key, kind, body, needle", [
    ("bad key", "analysis", "x", "key"),
    ("", "analysis", "x", "key"),
    ("k", "verdict", "x", "kind"),
    ("k", "analysis", "   ", "empty"),
    ("k", "analysis", "x" * 4001, "4000"),
])
def test_shape_refusals(ws, key, kind, body, needle):
    with pytest.raises(N.NoteError, match=needle):
        _write(ws, body, kind=kind, key=key)


@pytest.mark.parametrize("anchor, needle", [
    ("synth_9999", "synth_9999"),
    ("synth_0001:check.nope", "no check"),
    ("rtl/nope.v:3", "does not exist"),
    ("../outside.v:3", "outside"),
    ("rtl/demo.v", "must be a record id"),
    ("rtl/demo.v:0", "start at 1"),
])
def test_an_anchor_is_validated_like_a_reference(ws, anchor, needle):
    with pytest.raises(N.NoteError, match=needle):
        _write(ws, "x", anchor=anchor)


def test_valid_anchors(ws):
    assert _write(ws, "x", anchor="synth_0001", key="a").anchor == "synth_0001"
    e = _write(ws, "x", anchor="sim_0001:check.sim.rtl", key="b")
    assert [(ev.ref, ev.check) for ev in e.evidence] == [("sim_0001", "sim.rtl")]
    e = _write(ws, "x", anchor="rtl/demo.v:1", key="c")
    assert [(ev.file, ev.line) for ev in e.evidence] == [("rtl/demo.v", 1)]
    assert e.evidence[0].sha256


# --------------------------------------------------------------- containment --

def test_embed_paths_are_contained(ws, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("s")
    os.symlink(str(outside), os.path.join(ws, "link.txt"))
    seed.write(os.path.join(ws, "attempt_events.jsonl"), "")
    seed.write(os.path.join(ws, N.NOTES_FILE), "")
    os.symlink(os.path.join(ws, "attempt_events.jsonl"), os.path.join(ws, "log-alias.txt"))
    for path, needle in (("../secret.txt", "outside"), (str(outside), "absolute"),
                         ("/etc/passwd", "absolute"), ("link.txt", "outside"),
                         ("attempt_events.jsonl", "platform file"), (N.NOTES_FILE, "platform file"),
                         ("log-alias.txt", "platform file"), ("rtl/../../x", "outside")):
        with pytest.raises(N.NoteError, match=needle):
            _write(ws, f"see ![[{path}]]")
    e = _write(ws, "see ![[rtl/demo.v]]")
    assert [ev.file for ev in e.evidence] == ["rtl/demo.v"]
