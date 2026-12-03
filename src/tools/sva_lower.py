"""Lower the common subset of SVA concurrent assertions to what open Yosys reads.

Open-source Yosys (``read -formal``, measured on 0.71) rejects every CLOCKED
concurrent assertion: ``assert property (@(posedge clk) a |-> b);`` is a
"syntax error, unexpected '@'", and so are ``property``/``sequence`` blocks,
``default clocking`` and ``assert ... else``. It does accept immediate
assertions inside clocked always blocks, ``$past(x, N)``, ``$rose``/``$fell``/
``$stable``/``$changed`` and ``$onehot*``/``$countones``. That gap was most of
the formal friction in the CVDP runs: agents write textbook SVA, the parser
refuses it, and the proof never starts.

This module rewrites the textbook subset into the accepted form, statement by
statement, with every line kept on its original line number so Yosys errors
still point at the agent's source:

    [label:] assert|assume|cover property ( [@(posedge|negedge clk)]
                                            [disable iff (expr)] P ) [else ...];

with P one of
    B                         a boolean
    S1 |-> S2,  S1 |=> S2     S1/S2 sequences of booleans joined by fixed ##N
    S                         (cover only) a fixed-delay sequence
    not B

plus ``property p; ... endproperty`` (no ports) used as ``assert property (p)``,
``default clocking @(...); endclocking``, ``default disable iff (expr);`` and
the procedural form ``always @(posedge clk) assert property (...)``.

Semantics. Every element of a fixed-delay sequence is a boolean at a known
cycle offset, so an implication is a set of immediate checks on ``$past``-
shifted terms, one per consequent element, each guarded by a cycle counter so
no check reads ``$past`` before the window exists. ``disable iff (d)`` becomes
"d was low at every cycle of the window" — the property is skipped whenever
the reset touched it, which never adds a failure the original would not have.

Anything else (``##[m:n]``, ``[*]``, ``[->]``, ``throughout``, ``until``,
``s_eventually``, local variables, ports on properties, ...) is left exactly as
written, and a note names the construct and the manual rewrite, so the Yosys
error the agent then sees is explained instead of bare.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

_KINDS = ("assert", "assume", "cover")
_UNSUPPORTED_TOKENS = [
    (re.compile(r"##\s*\["), "a ranged delay ##[m:n]"),
    (re.compile(r"\[\s*\*"), "consecutive repetition [*n]"),
    (re.compile(r"\[\s*->"), "goto repetition [->n]"),
    (re.compile(r"\[\s*="), "non-consecutive repetition [=n]"),
    (re.compile(r"\b(s_eventually|eventually)\b"), "eventually (liveness)"),
    (re.compile(r"\b(s_until|until|s_until_with|until_with)\b"), "until"),
    (re.compile(r"\bthroughout\b"), "throughout"),
    (re.compile(r"\bwithin\b"), "within"),
    (re.compile(r"\bintersect\b"), "intersect"),
    (re.compile(r"\b(nexttime|s_nexttime)\b"), "nexttime"),
    (re.compile(r"\bfirst_match\b"), "first_match"),
    (re.compile(r"\b(implies|iff)\b"), "implies/iff"),
    (re.compile(r"\b(s_always|always)\b"), "always (property operator)"),
    (re.compile(r"\b(and|or)\b"), "sequence and/or (use && / || on booleans)"),
    (re.compile(r"#-#|#=#"), "followed-by #-# / #=#"),
]

_HELP = (
    "Rewrite it by hand as an immediate assertion in a clocked block, e.g. "
    "`always @(posedge clk) if (f_past_valid && $past(req)) assert (ack);` "
    "with `reg f_past_valid = 0; always @(posedge clk) f_past_valid <= 1;`."
)


@dataclass
class _Clock:
    edge: str
    signal: str

    def event(self) -> str:
        return f"@({self.edge} {self.signal})"

    def key(self) -> str:
        return re.sub(r"\W", "_", f"{self.edge}_{self.signal}")


@dataclass
class LowerResult:
    text: str
    changed: bool
    notes: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# lexical helpers
# ---------------------------------------------------------------------------

def _blank_comments(text: str) -> str:
    """Comments and string literals replaced by spaces (newlines kept), so
    positions in the result index the original text one to one."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if text[k] != "\n":
                    out[k] = " "
            i = j
        elif c == '"':
            j = i + 1
            while j < n and text[j] != '"' and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            for k in range(i + 1, min(j, n)):
                out[k] = " "
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _match_paren(s: str, i: int) -> int:
    """Index of the ')' closing the '(' at ``s[i]``, or -1."""
    depth = 0
    for k in range(i, len(s)):
        if s[k] in "([{":
            depth += 1
        elif s[k] in ")]}":
            depth -= 1
            if depth == 0:
                return k
    return -1


def _split_top(s: str, seps: Tuple[str, ...]) -> List[Tuple[str, str]]:
    """Split at depth-0 separators. Returns [(sep_before, chunk), ...]."""
    parts: List[Tuple[str, str]] = []
    depth, start, k, before = 0, 0, 0, ""
    while k < len(s):
        ch = s[k]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth == 0:
            hit = next((sep for sep in seps if s.startswith(sep, k)), None)
            if hit:
                parts.append((before, s[start:k]))
                before, start = hit, k + len(hit)
                k += len(hit)
                continue
        k += 1
    parts.append((before, s[start:]))
    return parts


def _strip_parens(e: str) -> str:
    e = e.strip()
    while e.startswith("(") and _match_paren(e, 0) == len(e) - 1:
        e = e[1:-1].strip()
    return e


_CLOCK_RE = re.compile(r"^\s*@\s*\(\s*(posedge|negedge)\s+([A-Za-z_][\w.]*)\s*\)")
_DISABLE_RE = re.compile(r"^\s*disable\s+iff\s*\(")


def _take_clock(body: str) -> Tuple[Optional[_Clock], str]:
    m = _CLOCK_RE.match(body)
    if not m:
        return None, body
    return _Clock(m.group(1), m.group(2)), body[m.end():]


def _take_disable(body: str) -> Tuple[Optional[str], str]:
    m = _DISABLE_RE.match(body)
    if not m:
        return None, body
    open_i = m.end() - 1
    close_i = _match_paren(body, open_i)
    if close_i < 0:
        return None, body
    return body[open_i + 1:close_i].strip(), body[close_i + 1:]


# ---------------------------------------------------------------------------
# sequences
# ---------------------------------------------------------------------------

class _Unsupported(Exception):
    pass


def _unsupported_in(expr: str) -> Optional[str]:
    for pat, what in _UNSUPPORTED_TOKENS:
        if pat.search(expr):
            return what
    return None


def _sequence(expr: str) -> List[Tuple[int, str]]:
    """A fixed-delay sequence as [(offset_from_start, boolean)], offsets
    non-decreasing. ``a ##1 b ##2 c`` -> [(0,a), (1,b), (3,c)]."""
    expr = _strip_parens(expr)
    what = _unsupported_in(expr)
    if what:
        raise _Unsupported(what)
    elems: List[Tuple[int, str]] = []
    offset = 0
    # Split on ##N at depth 0. A leading ##N (consequent "##2 b") is allowed.
    pieces = re.split(r"##\s*(\d+)", expr)
    # re.split ignores depth; guard: every ## must be at depth 0.
    depth = 0
    for k, ch in enumerate(expr):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth > 0 and expr.startswith("##", k):
            raise _Unsupported("a ## delay inside parentheses")
    first = pieces[0].strip()
    if first:
        elems.append((0, _strip_parens(first)))
    for i in range(1, len(pieces), 2):
        offset += int(pieces[i])
        b = pieces[i + 1].strip()
        if not b:
            raise _Unsupported("an empty sequence element")
        elems.append((offset, _strip_parens(b)))
    if not elems:
        raise _Unsupported("an empty sequence")
    if not first:
        # "##2 b" alone: the sequence starts 2 cycles after "now".
        pass
    return elems


_SAMPLED_FNS = {
    # LSB semantics, as the LRM gives $rose/$fell.
    "$rose": "((((({x}) & 1'b1) != 1'b0) && ((($past({x})) & 1'b1) == 1'b0)))",
    "$fell": "((((({x}) & 1'b1) == 1'b0) && ((($past({x})) & 1'b1) != 1'b0)))",
    "$stable": "((({x}) == $past({x})))",
    "$changed": "((({x}) != $past({x})))",
}


def _expand_sampled(expr: str) -> str:
    """$rose/$fell/$stable/$changed spelled with $past. Yosys reads these
    functions at top level but not inside another $past ("Don't know how to
    detect sign and width for AST_FCALL"), which is exactly where a shifted
    sequence element puts them."""
    out, i = [], 0
    pat = re.compile(r"\$(rose|fell|stable|changed)\s*\(")
    while True:
        m = pat.search(expr, i)
        if not m:
            out.append(expr[i:])
            return "".join(out)
        close = _match_paren(expr, m.end() - 1)
        if close < 0:
            out.append(expr[i:])
            return "".join(out)
        arg = _expand_sampled(expr[m.end():close])
        # A clocking argument ("$rose(a, @(posedge clk))") is not ours to drop.
        if "@" in arg:
            raise _Unsupported("a sampled-value function with its own clocking argument")
        out.append(expr[i:m.start()])
        out.append(_SAMPLED_FNS["$" + m.group(1)].format(x=arg.strip()))
        i = close + 1


def _shift(expr: str, k: int) -> str:
    return f"({expr})" if k == 0 else f"$past(({_expand_sampled(expr)}), {k})"


# ---------------------------------------------------------------------------
# one property -> immediate checks
# ---------------------------------------------------------------------------

def _lower_property(kind: str, body: str, clock: _Clock, disable: Optional[str],
                    guard_name: str) -> Tuple[List[str], int]:
    """Return (statements, max_past_depth)."""
    body = body.strip()
    parts = _split_top(body, ("|->", "|=>"))
    if len(parts) > 2:
        raise _Unsupported("a chained implication")

    checks: List[Tuple[int, str, str]] = []  # (depth, condition, check)
    if len(parts) == 1:
        expr = _strip_parens(parts[0][1])
        neg = re.match(r"^not\b(.*)$", expr, re.S)
        if neg:
            inner = _strip_parens(neg.group(1))
            if _unsupported_in(inner) or "##" in inner:
                raise _Unsupported("not applied to a sequence")
            checks.append((0, "", f"!({inner})"))
        else:
            seq = _sequence(expr)
            if len(seq) == 1 and seq[0][0] == 0:
                checks.append((0, "", seq[0][1]))
            elif kind == "cover":
                end = seq[-1][0]
                term = " && ".join(_shift(b, end - o) for o, b in seq)
                checks.append((end, "", term))
            else:
                raise _Unsupported(
                    "a bare multi-cycle sequence in assert/assume (write it as an implication)")
    else:
        if kind == "cover":
            raise _Unsupported("cover of an implication (cover the sequence instead)")
        ante = _sequence(parts[0][1])
        cons = _sequence(parts[1][1])
        if ante[0][0] != 0:
            raise _Unsupported("an antecedent starting with ##")
        gap = 1 if parts[1][0] == "|=>" else 0
        a_end = ante[-1][0]
        for c_off, c_bool in cons:
            at = a_end + gap + c_off  # cycle of this check, from antecedent start
            cond = " && ".join(_shift(b, at - o) for o, b in ante)
            checks.append((at, cond, c_bool))

    stmts = []
    max_depth = 0
    for depth, cond, check in checks:
        max_depth = max(max_depth, depth)
        guard = []
        if depth:
            guard.append(f"{guard_name} >= {depth}")
        if disable:
            guard.extend(f"!{_shift(disable, k)}" for k in range(depth + 1))
        if cond:
            guard.append(cond)
        g = " && ".join(guard)
        stmt = f"{kind} ({check});"
        stmts.append(f"if ({g}) {stmt}" if g else stmt)
    return stmts, max_depth


# ---------------------------------------------------------------------------
# the file pass
# ---------------------------------------------------------------------------

_STMT_RE = re.compile(
    r"(?P<label>\b[A-Za-z_]\w*\s*:\s*)?\b(?P<kind>assert|assume|cover)\s+property\s*\("
)
_ALWAYS_PREFIX_RE = re.compile(
    r"\b(always|always_ff)\s*@\s*\(\s*(posedge|negedge)\s+([A-Za-z_][\w.]*)\s*\)\s*$"
)
_PROP_DECL_RE = re.compile(r"\bproperty\s+([A-Za-z_]\w*)\s*(\(|;)")
_DEFAULT_CLK_RE = re.compile(
    r"\bdefault\s+clocking\b[^@;]*@\s*\(\s*(posedge|negedge)\s+([A-Za-z_][\w.]*)\s*\)\s*;"
    r"(?P<inner>.*?)\bendclocking\b(\s*:\s*\w+)?", re.S)
_DEFAULT_DIS_RE = re.compile(r"\bdefault\s+disable\s+iff\s*\(")
_MODULE_RE = re.compile(r"\b(module|endmodule)\b")
_IMM_ELSE_RE = re.compile(r"\b(assert|assume)\s*\(")


def _blank(text: str, a: int, b: int) -> str:
    """Spaces for text[a:b], newlines kept."""
    return re.sub(r"[^\n]", " ", text[a:b])


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def needs_lowering(text: str) -> bool:
    clean = _blank_comments(text)
    return bool(
        re.search(r"\b(assert|assume|cover)\s+property\s*\(\s*@", clean)
        or re.search(r"\b(assert|assume|cover)\s+property\s*\([^;]*(\|->|\|=>|##)", clean)
        or _PROP_DECL_RE.search(clean)
        or re.search(r"\bdefault\s+(clocking|disable)\b", clean)
        or re.search(r"\b(assert|assume)\s*\([^;]*\)\s*else\b", clean)
        or re.search(r"\b(assert|assume|cover)\s+property\s*\([^;]*\)\s*else\b", clean)
        or re.search(r"\balways\s*@[^;]*\b(assert|assume|cover)\s+property\s*\(", clean)
    )


def lower_sva(text: str, filename: str = "") -> LowerResult:
    """Rewrite the supported SVA subset in ``text``. Line count is preserved."""
    where = f"{filename}:" if filename else "line "
    notes: List[str] = []
    clean = _blank_comments(text)
    edits: List[Tuple[int, int, str]] = []  # (start, end, replacement)

    # Module spans, so defaults and helper declarations stay per module.
    spans: List[Tuple[int, int]] = []
    stack: List[int] = []
    for m in _MODULE_RE.finditer(clean):
        if m.group(1) == "module":
            stack.append(m.start())
        elif stack:
            spans.append((stack.pop(), m.end()))

    def module_of(pos: int) -> Tuple[int, int]:
        best = (0, len(text))
        for a, b in spans:
            if a <= pos < b and (b - a) < (best[1] - best[0]):
                best = (a, b)
        return best

    def overlaps(a: int, b: int) -> bool:
        return any(not (b <= s or a >= e) for s, e, _ in edits)

    # 1) default clocking / default disable iff, per module.
    default_clock: Dict[Tuple[int, int], _Clock] = {}
    default_dis: Dict[Tuple[int, int], str] = {}
    for m in _DEFAULT_CLK_RE.finditer(clean):
        if m.group("inner").strip():
            notes.append(f"{where}{_line_of(text, m.start())}: a default clocking block with "
                         "items in it is not lowered.")
            continue
        default_clock[module_of(m.start())] = _Clock(m.group(1), m.group(2))
        edits.append((m.start(), m.end(), _blank(text, m.start(), m.end())))
    for m in _DEFAULT_DIS_RE.finditer(clean):
        close = _match_paren(clean, m.end() - 1)
        semi = clean.find(";", close)
        if close < 0 or semi < 0:
            continue
        default_dis[module_of(m.start())] = clean[m.end():close].strip()
        edits.append((m.start(), semi + 1, _blank(text, m.start(), semi + 1)))

    # 2) property declarations without ports -> inlined at use.
    props: Dict[Tuple[Tuple[int, int], str], str] = {}
    for m in _PROP_DECL_RE.finditer(clean):
        start = m.start()
        # Not "assert property (" — that is a use, matched by _STMT_RE.
        before = clean[max(0, start - 12):start]
        if re.search(r"\b(assert|assume|cover)\s*$", before):
            continue
        end_m = re.compile(r"\bendproperty\b(\s*:\s*\w+)?").search(clean, m.end())
        if not end_m:
            continue
        if m.group(2) == "(":
            notes.append(f"{where}{_line_of(text, start)}: property '{m.group(1)}' has ports, "
                         "which this lowering does not inline. " + _HELP)
            continue
        body = clean[m.end():end_m.start()].strip().rstrip(";").strip()
        if ";" in body:
            notes.append(f"{where}{_line_of(text, start)}: property '{m.group(1)}' declares "
                         "local variables, which this lowering does not handle. " + _HELP)
            continue
        props[(module_of(start), m.group(1))] = body
        edits.append((start, end_m.end(), _blank(text, start, end_m.end())))

    for m in re.finditer(r"\bsequence\s+([A-Za-z_]\w*)", clean):
        notes.append(f"{where}{_line_of(text, m.start())}: named sequence '{m.group(1)}' is "
                     "not supported by open Yosys or by this lowering; write it inline in the "
                     "property with ##N delays.")

    # 3) the assertion statements.
    declared: set = set()
    for m in _STMT_RE.finditer(clean):
        kind = m.group("kind")
        open_i = m.end() - 1
        close_i = _match_paren(clean, open_i)
        if close_i < 0:
            continue
        # statement end: ';' directly, or an action block "else ...;" which is dropped.
        k = close_i + 1
        while k < len(clean) and clean[k].isspace():
            k += 1
        if clean.startswith(";", k):
            stmt_end = k + 1
        elif re.match(r"else\b", clean[k:]):
            semi = clean.find(";", k)
            if semi < 0:
                continue
            stmt_end = semi + 1
        else:
            continue
        start = m.start()
        line = _line_of(text, start)
        mod = module_of(start)

        # procedural form: "always @(posedge clk) assert property (...)"
        proc_clock = None
        pm = _ALWAYS_PREFIX_RE.search(clean[max(0, start - 200):start])
        if pm:
            proc_clock = _Clock(pm.group(2), pm.group(3))
            start = start - (len(clean[max(0, start - 200):start]) - pm.start())
        if overlaps(start, stmt_end):
            continue

        body = clean[open_i + 1:close_i]
        ident = body.strip()
        if re.fullmatch(r"[A-Za-z_]\w*", ident) and (mod, ident) in props:
            body = props[(mod, ident)]
        clock, body = _take_clock(body)
        clock = clock or proc_clock or default_clock.get(mod)
        disable, body = _take_disable(body)
        if disable is None:
            disable = default_dis.get(mod)

        if clock is None:
            if re.search(r"\|->|\|=>|##", body):
                notes.append(f"{where}{line}: {kind} property has no clock (no @(...), no "
                             "default clocking); not lowered.")
            # an unclocked boolean property is accepted by Yosys as written
            continue

        guard_name = f"_sc_sva_cycles_{clock.key()}"
        try:
            stmts, depth = _lower_property(kind, body, clock, disable, guard_name)
        except _Unsupported as exc:
            notes.append(f"{where}{line}: {kind} property uses {exc}, which open Yosys "
                         f"cannot read and this tool does not lower. {_HELP}")
            continue

        decl = ""
        if depth and (mod, clock.key()) not in declared:
            declared.add((mod, clock.key()))
            decl = (f"reg [7:0] {guard_name} = 8'd0; always {clock.event()} "
                    f"if ({guard_name} != 8'hff) {guard_name} <= {guard_name} + 8'd1; ")
        label = (m.group("label") or "").strip().rstrip(":").strip()
        tag = f"/* sc-sva {label + ' ' if label else ''}line {line} */ "
        code = tag + decl + f"always {clock.event()} begin " + " ".join(stmts) + " end"
        newlines = text.count("\n", start, stmt_end)
        edits.append((start, stmt_end, code + "\n" * newlines))

    # 4) immediate "assert (x) else ...;" — drop the action block.
    for m in _IMM_ELSE_RE.finditer(clean):
        open_i = m.end() - 1
        close_i = _match_paren(clean, open_i)
        if close_i < 0:
            continue
        rest = clean[close_i + 1:]
        em = re.match(r"\s*else\b", rest)
        if not em:
            continue
        semi = clean.find(";", close_i)
        a, b = close_i + 1, semi
        if semi < 0 or overlaps(a, b + 1):
            continue
        edits.append((a, b, _blank(text, a, b)))

    if not edits:
        return LowerResult(text, False, notes)
    out = text
    for a, b, rep in sorted(edits, key=lambda e: e[0], reverse=True):
        out = out[:a] + rep + out[b:]
    return LowerResult(out, out != text, notes)
