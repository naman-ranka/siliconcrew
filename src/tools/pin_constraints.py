"""Pin (I/O placement) constraints for an ORFS run.

ORFS reads pin constraints from ``IO_CONSTRAINTS``: a Tcl file that
``floorplan.tcl`` *sources*. Sourcing a workspace file is running code, so the
file a user or agent writes is never handed to OpenROAD as-is. It is parsed
here against a closed grammar — only OpenROAD's pin-placement commands, only
their documented options, only literal arguments — and the run gets a copy
re-rendered from the parsed tokens. A line that does not parse refuses the
whole file, with its line number, before any work is queued.

Why the grammar is safe to source: Tcl substitutes only ``$var``, ``[cmd]`` and
backslashes, and splits commands only on newlines and ``;``. Bare words here
cannot contain any of those characters, and ``{...}`` groups (the one place a
bus range like ``data_in[7:0]`` may appear) are literal in Tcl — no
substitution happens inside braces — and may not contain braces, backslashes
or ``$`` themselves. So every line is exactly one call to one allowed command
with literal arguments.
"""
from __future__ import annotations

import hashlib
import re
from typing import Dict, List, Tuple

# Name of the staged copy inside a run dir (next to constraints.sdc). The run
# dir is mounted at /workspace in the ORFS container.
PIN_CONSTRAINTS_FILENAME = "io_constraints.tcl"
PIN_CONSTRAINTS_CONTAINER_PATH = f"/workspace/{PIN_CONSTRAINTS_FILENAME}"

MAX_BYTES = 64 * 1024
MAX_LINES = 2000

# Option value kinds.
_FLAG = "flag"
_NAMES = "names"        # pin/port names: bare word or {list}, bus ranges allowed in braces
_REGION = "region"      # edge:interval
_NUMBER = "number"
_PAIR = "pair"          # {x y}
_WORD = "word"          # layer name
_DIRECTION = "direction"

# The commands OpenROAD's pin placer (ppl) offers for constraints, with the
# options `help <cmd>` lists for each. place_pins itself is NOT here: ORFS runs
# it in its own io-placement step with PLACE_PINS_ARGS.
_COMMANDS: Dict[str, Dict[str, str]] = {
    "set_io_pin_constraint": {
        "-direction": _DIRECTION,
        "-pin_names": _NAMES,
        "-region": _REGION,
        "-mirrored_pins": _NAMES,
        "-group": _FLAG,
        "-order": _FLAG,
    },
    "exclude_io_pin_region": {"-region": _REGION},
    "place_pin": {
        "-pin_name": _NAMES,
        "-layer": _WORD,
        "-location": _PAIR,
        "-pin_size": _PAIR,
        "-force_to_die_boundary": _FLAG,
        "-placed_status": _FLAG,
    },
    "set_pin_length": {"-hor_length": _NUMBER, "-ver_length": _NUMBER},
    "set_pin_length_extension": {"-hor_extension": _NUMBER, "-ver_extension": _NUMBER},
    "set_pin_thick_multiplier": {"-hor_multiplier": _NUMBER, "-ver_multiplier": _NUMBER},
}
# exclude_io_pin_region may name several regions in one call.
_REPEATABLE = {("exclude_io_pin_region", "-region")}

_BARE_RE = re.compile(r"^[A-Za-z0-9_.:*/\-]+$")
_BRACED_BODY_RE = re.compile(r"^[A-Za-z0-9_.:*/\[\] \t\-]*$")
_NAME_RE = re.compile(r"^[A-Za-z_*][A-Za-z0-9_.*/\-]*(\[[0-9]+(:[0-9]+)?\]|\[\*\])?$")
_NUMBER_RE = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")
_REGION_RE = re.compile(r"^(left|right|top|bottom|up):(\*|[0-9]+(\.[0-9]+)?-[0-9]+(\.[0-9]+)?)$")
_WORD_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_DIRECTIONS = {"input", "output", "inout", "feedthru"}


class PinConstraintsError(ValueError):
    """The file does not parse against the pin-constraint grammar."""


def _split_words(line: str, lineno: int) -> List[Tuple[str, bool]]:
    """Split one line into (text, braced) words, Tcl-style but strict."""
    words: List[Tuple[str, bool]] = []
    i, n = 0, len(line)
    while i < n:
        if line[i] in " \t":
            i += 1
            continue
        if line[i] == "{":
            end = line.find("}", i + 1)
            if end < 0:
                raise PinConstraintsError(f"line {lineno}: unclosed '{{'.")
            body = line[i + 1:end]
            if not _BRACED_BODY_RE.match(body):
                raise PinConstraintsError(
                    f"line {lineno}: {{{body}}} may contain only names, numbers, bus ranges "
                    "like [7:0], '*', ':', '.', '-', '/' and spaces."
                )
            words.append((body, True))
            i = end + 1
            if i < n and line[i] not in " \t":
                raise PinConstraintsError(f"line {lineno}: text directly after '}}'.")
            continue
        j = i
        while j < n and line[j] not in " \t":
            j += 1
        word = line[i:j]
        if not _BARE_RE.match(word):
            shown = word if len(word) <= 40 else word[:37] + "..."
            hint = " Put bus names in braces, e.g. {data_in[7:0]}." if "[" in word else ""
            raise PinConstraintsError(
                f"line {lineno}: '{shown}' is not a plain word (no $, [ ], ;, quotes, "
                f"backslashes or '#' outside a full-line comment).{hint}"
            )
        words.append((word, False))
        i = j
    return words


def _check_value(kind: str, value: str, braced: bool, where: str) -> str:
    """Validate one option value; return its canonical rendering."""
    if kind == _NAMES:
        names = value.split()
        if not names:
            raise PinConstraintsError(f"{where}: empty name list.")
        for name in names:
            if not _NAME_RE.match(name):
                raise PinConstraintsError(f"{where}: '{name}' is not a port name.")
        return "{" + " ".join(names) + "}" if (braced or len(names) > 1) else names[0]
    if braced and kind != _PAIR:
        value = value.strip()  # {left:*} reads the same as left:*
    if kind == _REGION:
        if not _REGION_RE.match(value):
            raise PinConstraintsError(
                f"{where}: region '{value}' must be edge:* or edge:begin-end, edge one of "
                "left, right, top, bottom, up."
            )
        return value
    if kind == _NUMBER:
        if not _NUMBER_RE.match(value):
            raise PinConstraintsError(f"{where}: '{value}' is not a number.")
        return value
    if kind == _WORD:
        if not _WORD_RE.match(value):
            raise PinConstraintsError(f"{where}: '{value}' is not a layer name.")
        return value
    if kind == _DIRECTION:
        if value not in _DIRECTIONS:
            raise PinConstraintsError(
                f"{where}: direction '{value}' must be one of {', '.join(sorted(_DIRECTIONS))}."
            )
        return value
    if kind == _PAIR:
        parts = value.split()
        if not braced or len(parts) != 2 or not all(_NUMBER_RE.match(p) for p in parts):
            raise PinConstraintsError(f"{where}: expected two numbers in braces, e.g. {{10 20}}.")
        return "{" + " ".join(parts) + "}"
    raise AssertionError(kind)  # pragma: no cover


def validate_pin_constraints(text: str) -> str:
    """Parse ``text`` and return the canonical Tcl a run sources.

    Raises :class:`PinConstraintsError` naming the first offending line.
    Comments and blank lines are dropped; every command is re-rendered from
    its parsed tokens, so the staged file holds nothing the parser did not
    accept.
    """
    if not isinstance(text, str):
        raise PinConstraintsError("pin constraints must be text.")
    if len(text.encode("utf-8", errors="replace")) > MAX_BYTES:
        raise PinConstraintsError(f"pin constraints file is larger than {MAX_BYTES // 1024} KB.")
    lines = text.splitlines()
    if len(lines) > MAX_LINES:
        raise PinConstraintsError(f"pin constraints file has more than {MAX_LINES} lines.")

    out: List[str] = []
    for lineno, raw in enumerate(lines, start=1):
        line = raw.strip()
        if line.startswith("#") and line.endswith("\\"):
            # Tcl would continue this comment onto the next line, so the
            # author's next command is commented out there; say so instead of
            # silently running it.
            raise PinConstraintsError(
                f"line {lineno}: a comment ending in a backslash continues onto the next line "
                "in Tcl. Remove the trailing backslash."
            )
        if not line or line.startswith("#"):
            continue
        if any(ord(c) < 32 and c != "\t" for c in line):
            raise PinConstraintsError(f"line {lineno}: control character.")
        words = _split_words(line, lineno)
        cmd, cmd_braced = words[0]
        if cmd_braced or cmd not in _COMMANDS:
            raise PinConstraintsError(
                f"line {lineno}: '{cmd}' is not an allowed command. Allowed: "
                f"{', '.join(sorted(_COMMANDS))}."
            )
        options = _COMMANDS[cmd]
        rendered = [cmd]
        seen: set = set()
        k = 1
        while k < len(words):
            opt, opt_braced = words[k]
            where = f"line {lineno} ({cmd} {opt})"
            if opt_braced or opt not in options:
                raise PinConstraintsError(
                    f"line {lineno}: {cmd} has no option '{opt}'. Options: {', '.join(options)}."
                )
            if opt in seen and (cmd, opt) not in _REPEATABLE:
                raise PinConstraintsError(f"{where}: given twice.")
            seen.add(opt)
            kind = options[opt]
            if kind == _FLAG:
                rendered.append(opt)
                k += 1
                continue
            if k + 1 >= len(words):
                raise PinConstraintsError(f"{where}: missing value.")
            value, braced = words[k + 1]
            rendered.extend([opt, _check_value(kind, value, braced, where)])
            k += 2
        if len(rendered) == 1:
            raise PinConstraintsError(f"line {lineno}: {cmd} with no options does nothing.")
        out.append(" ".join(rendered))

    if not out:
        raise PinConstraintsError("pin constraints file has no commands.")
    return "\n".join(out) + "\n"


def render_staged_file(canonical: str, source_rel: str) -> str:
    """The run's copy: a provenance header plus the canonical commands."""
    # source_rel came through the workspace resolver; still keep the header
    # comment to characters that cannot end a Tcl comment early.
    safe_src = re.sub(r"[^A-Za-z0-9_./+\-]", "_", source_rel)
    return (
        f"# Pin constraints staged by Silicon Crew from {safe_src}\n"
        "# (validated and re-rendered; see src/tools/pin_constraints.py)\n"
        + canonical
    )


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
