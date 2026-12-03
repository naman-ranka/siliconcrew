"""Platform lint rules: design hazards neither engine reports.

Each rule is a pure function over the linted source files that returns
diagnostics in run_linter's contract (``{file, line, severity, message,
code}``). They run after the engine, whichever engine ran, because the hazard
is in how the design will SIMULATE (sim is iverilog-only), not in what the lint
engine happens to flag.

Rule: UNPACKED_OUTPUT_TO_VARIABLE (issue #70)
---------------------------------------------
Icarus (measured on 12.0) does not drive a parent's *variable* (``logic`` /
``reg`` / ``bit``) unpacked array from a child's unpacked-array OUTPUT port::

    module dut(input logic clk, output logic [7:0] arr [0:3]); ... endmodule
    logic [7:0] a [0:3];      // reads x forever
    wire  [7:0] b [0:3];      // works
    dut u1(.clk(clk), .arr(a));

No compile or run warning: the child's internal values are right, the parent
reads x (z for a non-ANSI child). Named and positional connections and a
``wire`` output in the child all behave the same way. Two agents lost hours to
it independently, so lint names it: the connection, the port, and the fix
(declare the receiving array as ``wire``).

The rule is a lexical scan (comment-stripped, like the manifest's), not an
elaborator: it sees modules defined in the linted files, bare-identifier
connections, and one-statement declarations. That is exactly the shape of the
failure, and a missed exotic form costs only a missing warning, never a wrong
one.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.tools.manifest import _strip_comments

CODE_UNPACKED_OUTPUT = "UNPACKED_OUTPUT_TO_VARIABLE"

_IDENT = r"[A-Za-z_][A-Za-z0-9_$]*"
_MODULE_RE = re.compile(rf"\b(?:module|macromodule)\s+({_IDENT})")
_ENDMODULE_RE = re.compile(r"\bendmodule\b")
_DIRECTIONS = ("input", "output", "inout")
# Variable (not net) data types. A net (`wire`, `tri`, `wire logic`) receives
# the child's array correctly; a variable does not.
_VAR_TYPES = ("logic", "reg", "bit", "byte", "shortint", "int", "longint", "integer")
_NET_TYPES = ("wire", "tri", "wand", "wor", "tri0", "tri1", "uwire", "supply0", "supply1")
_KEYWORDS = frozenset(
    _DIRECTIONS + _VAR_TYPES + _NET_TYPES
    + ("module", "endmodule", "assign", "always", "always_ff", "always_comb", "always_latch",
       "initial", "begin", "end", "if", "else", "for", "generate", "endgenerate", "function",
       "task", "parameter", "localparam", "genvar", "case", "endcase", "var", "signed",
       "unsigned", "typedef", "struct", "enum", "return", "while", "repeat", "forever", "fork",
       "join", "posedge", "negedge", "or", "and", "not", "default", "import", "export")
)
# `name [..][..]` at the end of a declarator: the trailing bracket groups are
# its UNPACKED dimensions (packed ones come before the name).
_DECLARATOR_RE = re.compile(rf"({_IDENT})\s*((?:\[[^\]]*\]\s*)*)(?:=.*)?$", re.DOTALL)


@dataclass
class _Port:
    name: str
    direction: Optional[str]
    unpacked: bool


@dataclass
class _Module:
    name: str
    file: str
    text: str            # whole file, comment-stripped (offsets index into it)
    body_start: int      # offset just after the header's ';'
    body_end: int        # offset of `endmodule`
    ports: List[_Port] = field(default_factory=list)


def _match_paren(text: str, open_idx: int) -> int:
    """Index of the ')' closing the '(' at ``open_idx``, or -1."""
    depth = 0
    for i in range(open_idx, len(text)):
        c = text[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _split_top(text: str) -> List[Tuple[str, int]]:
    """Split on commas outside (), [], {} — returning (piece, start offset)."""
    pieces: List[Tuple[str, int]] = []
    depth = 0
    start = 0
    for i, c in enumerate(text):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            pieces.append((text[start:i], start))
            start = i + 1
    pieces.append((text[start:], start))
    return pieces


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _declarator(piece: str) -> Optional[Tuple[str, bool]]:
    m = _DECLARATOR_RE.search(piece.strip())
    if not m:
        return None
    return m.group(1), bool(m.group(2).strip())


def _parse_header_ports(header: str) -> List[_Port]:
    """ANSI or non-ANSI port list → ports in declaration order. Direction and
    type carry over to following bare names, as in Verilog."""
    ports: List[_Port] = []
    direction: Optional[str] = None
    for piece, _off in _split_top(header):
        p = piece.strip()
        if not p:
            continue
        first = p.split(None, 1)[0]
        if first in _DIRECTIONS:
            direction = first
        decl = _declarator(p)
        if not decl or decl[0] in _KEYWORDS:
            continue
        ports.append(_Port(decl[0], direction, decl[1]))
    return ports


def _statements(body: str) -> Iterable[Tuple[str, int]]:
    """Top-level ';'-terminated statements of a module body with offsets."""
    start = 0
    depth = 0
    for i, c in enumerate(body):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == ";" and depth == 0:
            yield body[start:i], start
            start = i + 1


def _parse_modules(rel: str, text: str) -> List[_Module]:
    mods: List[_Module] = []
    pos = 0
    while True:
        m = _MODULE_RE.search(text, pos)
        if not m:
            break
        name = m.group(1)
        end = _ENDMODULE_RE.search(text, m.end())
        end_idx = end.start() if end else len(text)
        semi = text.find(";", m.end())
        if semi == -1 or semi > end_idx:
            pos = m.end()
            continue
        header_src = text[m.end():semi]
        ports: List[_Port] = []
        # Skip a `#( ... )` parameter list, then take the port list.
        i = 0
        hs = header_src
        j = hs.find("#")
        p_open = hs.find("(")
        if j != -1 and (p_open == -1 or j < p_open):
            po = hs.find("(", j)
            pc = _match_paren(hs, po) if po != -1 else -1
            i = pc + 1 if pc != -1 else 0
        po = hs.find("(", i)
        if po != -1:
            pc = _match_paren(hs, po)
            if pc != -1:
                ports = _parse_header_ports(hs[po + 1:pc])
        mod = _Module(name, rel, text, semi + 1, end_idx, ports)
        # Non-ANSI: directions declared in the body.
        by_name = {p.name: p for p in ports}
        for stmt, _off in _statements(text[mod.body_start:mod.body_end]):
            s = stmt.strip()
            first = s.split(None, 1)[0] if s else ""
            if first not in _DIRECTIONS:
                continue
            for piece, _poff in _split_top(s[len(first):]):
                decl = _declarator(piece)
                if decl and decl[0] in by_name:
                    by_name[decl[0]].direction = first
                    by_name[decl[0]].unpacked = by_name[decl[0]].unpacked or decl[1]
        mods.append(mod)
        pos = end.end() if end else len(text)
    return mods


def _variable_arrays(mod: _Module) -> Dict[str, None]:
    """Names declared in ``mod``'s body as VARIABLE unpacked arrays."""
    return _declared(mod, _VAR_TYPES, arrays_only=True)


_NET_DECL_RE = re.compile(r"\b(?:" + "|".join(_NET_TYPES) + r")\b([^;]*);")


def _net_names(mod: _Module) -> set:
    """Every name declared as a net anywhere in ``mod``'s body, including
    inside generate blocks (whose statements don't start with the net word,
    so the statement splitter's head-word test misses them)."""
    body = mod.text[mod.body_start:mod.body_end]
    out = set()
    for m in _NET_DECL_RE.finditer(body):
        for piece, _poff in _split_top(m.group(1)):
            decl = _declarator(piece)
            if decl and decl[0] not in _KEYWORDS:
                out.add(decl[0])
    return out


def _declared(mod: _Module, types, arrays_only: bool) -> Dict[str, None]:
    """Names declared in ``mod``'s body with a head word in ``types``."""
    out: Dict[str, None] = {}
    body = mod.text[mod.body_start:mod.body_end]
    for stmt, _off in _statements(body):
        words = stmt.strip().split(None, 1)
        if not words:
            continue
        head = words[0]
        rest = words[1] if len(words) > 1 else ""
        if head == "var":
            head, _, rest = rest.partition(" ")
            head = head or "logic"
        if head not in types:
            continue
        for piece, _poff in _split_top(rest):
            decl = _declarator(piece)
            if decl and (decl[1] or not arrays_only) and decl[0] not in _KEYWORDS:
                out[decl[0]] = None
    return out


def _instances(parent: _Module, children: Dict[str, _Module]):
    """Yield (child, connection_text, connection_offset) for each instance of a
    child module inside ``parent``'s body."""
    text = parent.text
    for name, child in children.items():
        for m in re.finditer(rf"\b{re.escape(name)}\b", text[parent.body_start:parent.body_end]):
            i = parent.body_start + m.end()
            n = len(text)
            while i < n and text[i].isspace():
                i += 1
            if i < n and text[i] == "#":
                po = text.find("(", i)
                pc = _match_paren(text, po) if po != -1 else -1
                if pc == -1:
                    continue
                i = pc + 1
                while i < n and text[i].isspace():
                    i += 1
            im = re.compile(rf"({_IDENT})\s*(\[[^\]]*\]\s*)?\(").match(text, i)
            if not im or im.group(1) in _KEYWORDS:
                continue
            po = im.end() - 1
            pc = _match_paren(text, po)
            if pc == -1 or pc > parent.body_end:
                continue
            yield child, text[po + 1:pc], po + 1


_NAMED_RE = re.compile(rf"^\s*\.\s*({_IDENT})\s*(?:\((.*)\))?\s*$", re.DOTALL)


def unpacked_output_to_variable(files: Dict[str, str]) -> List[Dict[str, Any]]:
    """Diagnostics for issue #70. ``files``: workspace-relative path → source."""
    modules: List[_Module] = []
    for rel, src in files.items():
        modules.extend(_parse_modules(rel, _strip_comments(src)))
    # A module defined more than once (`ifdef alternates, two files) is
    # ambiguous lexically: the active one may have no unpacked output. A wrong
    # "declare it a wire" is worse than a missed warning, so skip it.
    defined: Dict[str, int] = {}
    for m in modules:
        defined[m.name] = defined.get(m.name, 0) + 1
    children = {
        m.name: m for m in modules
        if defined[m.name] == 1 and any(p.direction == "output" and p.unpacked for p in m.ports)
    }
    if not children:
        return []

    diags: List[Dict[str, Any]] = []
    for parent in modules:
        variables = _variable_arrays(parent)
        # A name also declared as a net somewhere in the module (a generate
        # block shadowing it, say) can't be bound to one declaration without
        # tracking scopes; leave it alone rather than blame the wrong one.
        nets = _net_names(parent)
        variables = {n: None for n in variables if n not in nets}
        if not variables:
            continue
        for child, conn_text, conn_off in _instances(parent, children):
            pieces = _split_top(conn_text)
            wildcard = any(p.strip() == ".*" for p, _ in pieces)
            pairs: List[Tuple[_Port, str, int]] = []
            named_ports = {p.name: p for p in child.ports}
            for idx, (piece, off) in enumerate(pieces):
                if not piece.strip() or piece.strip() == ".*":
                    continue
                nm = _NAMED_RE.match(piece)
                if nm:
                    port = named_ports.get(nm.group(1))
                    expr = nm.group(2) if nm.group(2) is not None else nm.group(1)
                elif idx < len(child.ports):
                    port = child.ports[idx]
                    expr = piece
                else:
                    continue
                if port is not None:
                    lead = len(piece) - len(piece.lstrip())
                    pairs.append((port, expr.strip(), conn_off + off + lead))
            if wildcard:
                connected = {p.name for p, _e, _o in pairs}
                for port in child.ports:
                    if port.name not in connected:
                        pairs.append((port, port.name, conn_off))
            for port, expr, off in pairs:
                if not (port.direction == "output" and port.unpacked):
                    continue
                if expr in variables:
                    diags.append({
                        "file": parent.file,
                        "line": _line_of(parent.text, off),
                        "severity": "warning",
                        "code": CODE_UNPACKED_OUTPUT,
                        "message": (
                            f"'{expr}' is a variable unpacked array receiving output port "
                            f"'{port.name}' of {child.name}; Icarus simulation never drives it "
                            f"(it reads x) and reports nothing. Declare '{expr}' as a wire "
                            f"array, e.g. 'wire [..] {expr} [..];'."
                        ),
                    })
    return diags


def run_lint_rules(verilog_files: Iterable[str], cwd: Optional[str]) -> List[Dict[str, Any]]:
    """Read the linted files and run every platform rule. Never raises: a rule
    that cannot read or parse a file reports nothing for it."""
    files: Dict[str, str] = {}
    for f in verilog_files:
        path = f if os.path.isabs(f) or not cwd else os.path.join(cwd, f)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                src = fh.read()
        except OSError:
            continue
        rel = f
        if cwd and os.path.isabs(path):
            try:
                r = os.path.relpath(path, cwd)
                if not r.startswith(".."):
                    rel = r
            except ValueError:
                pass
        files[rel.replace(os.sep, "/")] = src
    try:
        return unpacked_output_to_variable(files)
    except Exception:
        return []
