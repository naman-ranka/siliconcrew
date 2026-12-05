import os
import sys
from typing import Any, Dict, Iterable, Optional

# Removing the old end_time=1000 default means an unbounded VCD can produce an
# unbounded table; cap the rows and say what was withheld rather than silently
# dropping the tail (as the t=1000 bound used to) or flooding the reader.
MAX_OUTPUT_ROWS = 2000


def _parse_vcd_header(lines: Iterable[str]) -> tuple[list[tuple[str, str]], int]:
    """Parse a VCD header into ``([(code, full_dotted_path), ...], header_end)``.

    THE header parser — shared by :func:`read_waveform` and
    :func:`scan_vcd_for_x` so there is exactly one reading of the $scope/$var
    grammar. A list, not a dict: one VCD identifier code legitimately appears
    under several paths when a signal is connected across the hierarchy, and a
    dict keyed either way would drop half the story.

    ``lines`` may be a list OR a lazy iterator (an open file object): iteration
    stops at ``$enddefinitions``, so a file-object caller can simply keep
    iterating the same handle for the body — that is what lets
    :func:`scan_vcd_for_x` stream instead of materializing the whole VCD.
    ``header_end`` (the ``$enddefinitions`` line index) only means something
    for list callers; streaming callers ignore it.
    """
    var_paths: list[tuple[str, str]] = []
    header_end = 0
    scope_stack: list[str] = []
    for i, line in enumerate(lines):
        line = line.strip()
        if line.startswith("$scope"):
            # $scope <type> <name> $end — push for EVERY scope type (module,
            # begin, task, function, fork). Pushing only on `module` makes a
            # named block's $upscope pop its parent, and every later $var gets
            # a wrong path.
            parts = line.split()
            if len(parts) >= 3:
                scope_stack.append(parts[2])
        elif line.startswith("$upscope"):
            if scope_stack:
                scope_stack.pop()
        elif line.startswith("$var"):
            # $var type size code ref $end
            parts = line.split()
            # parts[3] is code, parts[4] is ref
            if len(parts) >= 6:
                code = parts[3]
                ref = parts[4]
                var_paths.append((code, ".".join(scope_stack + [ref])))
        if line.startswith("$enddefinitions"):
            header_end = i
            break
    return var_paths, header_end


# Bound on the post-run X scan (sc dev#76): how many bytes of a VCD one run
# pays to scan (~26 MB/s streamed, so ~10 s at the cap). A larger VCD — every
# gate-level sim of a real design — used to be skipped whole, so exactly the
# sims most likely to show X got no X check. Now its first X_SCAN_MAX_BYTES are
# scanned and the result says so: X found there is a real finding
# (status "scanned", partial); none found is NOT "clean" (status "partial").
X_SCAN_MAX_BYTES = 256 * 1024 * 1024
# The sample of affected signal paths carried on the run record stays small —
# it is a pointer for waveform_tool, not a dump.
X_SCAN_MAX_SIGNAL_SAMPLE = 10
_XZ_CHARS = set("xXzZ")
_X_CHARS = set("xX")


_NON_HW_SCOPE_TYPES = frozenset({"function", "task", "fork"})
_HW_VAR_TYPES = frozenset({
    "reg", "wire", "logic", "tri", "tri0", "tri1", "triand", "trior",
    "trireg", "wand", "wor", "supply0", "supply1",
})


def _parse_vcd_header_with_hw_codes(
    lines: Iterable[str],
) -> tuple[list[tuple[str, str]], set[str]]:
    """Stream the VCD header like :func:`_parse_vcd_header`, also returning the
    set of identifier codes that belong to hardware net/reg signals outside
    ``function``/``task``/``fork`` scopes (so elaboration-only locals such as
    ``function integer clog2`` do not false-positive as stuck-X hardware)."""
    var_paths: list[tuple[str, str]] = []
    hw_codes: set[str] = set()
    scope_stack: list[tuple[str, str]] = []  # (scope_type, scope_name)
    for line in lines:
        line = line.strip()
        if line.startswith("$scope"):
            parts = line.split()
            if len(parts) >= 3:
                scope_stack.append((parts[1].lower(), parts[2]))
        elif line.startswith("$upscope"):
            if scope_stack:
                scope_stack.pop()
        elif line.startswith("$var"):
            # $var <type> <size> <code> <ref> [$end]
            parts = line.split()
            if len(parts) >= 6:
                vtype = parts[1].lower()
                code = parts[3]
                ref = parts[4]
                var_paths.append((code, ".".join([n for _, n in scope_stack] + [ref])))
                in_non_hw = any(t in _NON_HW_SCOPE_TYPES for t, _ in scope_stack)
                if not in_non_hw and vtype in _HW_VAR_TYPES:
                    hw_codes.add(code)
        if line.startswith("$enddefinitions"):
            break
    return var_paths, hw_codes


def scan_vcd_for_x(vcd_file: str, max_bytes: int = X_SCAN_MAX_BYTES) -> Dict[str, Any]:
    """Scan a VCD for x/z value changes AFTER time 0, plus hardware nets/regs
    that start x at t=0 and remain x for the entire simulation — a warning
    surface.

    Why (dev#76): ``x !== x`` evaluates FALSE, so a testbench comparing an
    undefined expected value against an undefined output silently counts the
    vector as checked and still prints its pass marker. The VCD is the one
    artifact that shows the undefinedness, and this scan turns it into honest
    fields on the run record. It is NOT a verdict: the pass/fail stays what
    the testbench printed.

    Signals initialized to x at t=0 that later transition to a defined 0/1
    value (normal reset) are NOT flagged, nor are high-impedance wires/inouts
    that start and stay ``z`` from t=0. Only signals that transition to x/z
    after t=0, OR hardware nets/regs (outside function/task scopes) that stay
    stuck at x from t=0 through the end of a completed non-zero-time sim
    (while dumping is active), set ``xDetected = True``.

    Returns one of:
      * ``{"status": "scanned", "xDetected": bool, "xEventCount": int,
          "xSignalCount": int, "xSignals": [dotted paths, bounded sample]}``
        — plus ``"stuckXCount"`` / ``"stuckXSignals"`` when stuck-at-X signals
        were found, and ``"partial": True, "scannedBytes", "sizeBytes",
        "scannedUntilTime"`` when the VCD exceeded ``max_bytes`` and X was
        found in the part scanned (a real finding, but the counts are a floor);
      * ``{"status": "partial", "xDetected": None, "scannedBytes", "sizeBytes",
          "maxBytes", "scannedUntilTime"}`` — over the budget and no X in the
        part scanned, which is NOT evidence the rest is clean;
      * ``{"status": "skipped (unreadable)"}``
    """
    try:
        size = os.path.getsize(vcd_file)
    except OSError:
        return {"status": "skipped (unreadable)"}
    scanned_bytes = 0
    truncated = False

    current_time = 0
    event_count = 0
    seen_codes: list[str] = []
    seen: set[str] = set()
    # Hardware net/reg codes initialized to X (never pure Z, e.g. undriven
    # inout pins) at t=0. Any code driven to a non-X value after t=0 is
    # cleared; any code still in this set at EOF of a non-zero-time sim whose
    # dumper remained enabled stayed stuck at X the whole run (e.g. missing
    # reset) and emitted zero post-#0 value-change lines.
    t0_x_order: list[str] = []
    t0_x_codes: set[str] = set()
    in_dumpoff = False
    dump_disabled = False
    try:
        # STREAMED, never materialized (dev#76 follow-up): readlines() on a
        # 67 MB short-line VCD cost +1.5 GB RSS, and this scan runs on EVERY
        # run_sim_isolated — one sim request could OOM a hosted instance. The
        # header parser consumes the same iterator up to $enddefinitions and
        # the body loop continues it line by line; the size guard above is now
        # purely a time bound.
        with open(vcd_file, "r", encoding="utf-8", errors="ignore") as f:
            var_paths, hw_codes = _parse_vcd_header_with_hw_codes(f)
            path_by_code: Dict[str, str] = {}
            for code, path in var_paths:
                path_by_code.setdefault(code, path)  # first (outermost) path per code

            for raw in f:
                scanned_bytes += len(raw)
                if scanned_bytes > max_bytes:
                    truncated = True
                    break
                line = raw.strip()
                if not line:
                    continue
                if line[0] == "#":
                    try:
                        current_time = int(line[1:])
                    except ValueError:
                        pass
                    continue
                if line[0] == "$":
                    # A $dumpoff ... $end checkpoint block dumps EVERY var as x
                    # — dumper bookkeeping, not real signal changes — so its
                    # contents are excluded exactly like the t=0 initial dump.
                    # Dumping also stays disabled until $dumpon re-enables it
                    # and re-dumps actual current values.
                    if line.startswith("$dumpoff"):
                        dump_disabled = True
                        if "$end" not in line:
                            in_dumpoff = True
                    elif line.startswith("$dumpon"):
                        dump_disabled = False
                        in_dumpoff = False
                    elif in_dumpoff and line.startswith("$end"):
                        in_dumpoff = False
                    continue
                if in_dumpoff:
                    continue
                val_str = None
                sig_code = None
                if line[0] in "bB":
                    # Vector: b<bits> <code>
                    parts = line.split()
                    if len(parts) >= 2:
                        val_str, sig_code = parts[0][1:], parts[1]
                elif line[0] in "01xXzZ":
                    # Scalar: <value><code>, value one of 0 1 x z (case-insensitive)
                    val_str, sig_code = line[0], line[1:]
                if not sig_code or val_str is None:
                    continue
                has_x = bool(_X_CHARS.intersection(val_str))
                has_xz = has_x or bool(_XZ_CHARS.intersection(val_str))
                if current_time <= 0:
                    if has_x:
                        if sig_code in hw_codes and sig_code not in t0_x_codes:
                            t0_x_codes.add(sig_code)
                            t0_x_order.append(sig_code)
                    else:
                        t0_x_codes.discard(sig_code)
                    continue
                if has_xz:
                    event_count += 1
                    if sig_code not in seen:
                        seen.add(sig_code)
                        seen_codes.append(sig_code)
                if not has_x:
                    t0_x_codes.discard(sig_code)
    except Exception:
        return {"status": "skipped (unreadable)"}

    # Only flag stuck t=0 X when the scan completed a non-zero-time sim with
    # dumping still active (a truncated scan or an unfinished $dumpoff interval
    # may have missed reset release).
    stuck_codes = (
        [c for c in t0_x_order if c in t0_x_codes]
        if (current_time > 0 and not truncated and not dump_disabled)
        else []
    )
    for c in stuck_codes:
        if c not in seen:
            seen.add(c)
            seen_codes.append(c)

    if truncated and event_count == 0:
        return {
            "status": "partial",
            "xDetected": None,
            "scannedBytes": min(scanned_bytes, max_bytes),
            "sizeBytes": size,
            "maxBytes": max_bytes,
            "scannedUntilTime": current_time,
        }
    result: Dict[str, Any] = {
        "status": "scanned",
        "xDetected": (event_count > 0) or bool(stuck_codes),
        "xEventCount": event_count,
        "xSignalCount": len(seen_codes),
        "xSignals": [
            path_by_code.get(c, c) for c in seen_codes[:X_SCAN_MAX_SIGNAL_SAMPLE]
        ],
    }
    if stuck_codes:
        result["stuckXCount"] = len(stuck_codes)
        result["stuckXSignals"] = [
            path_by_code.get(c, c) for c in stuck_codes[:X_SCAN_MAX_SIGNAL_SAMPLE]
        ]
    if truncated:
        result.update({
            "partial": True,
            "scannedBytes": min(scanned_bytes, max_bytes),
            "sizeBytes": size,
            "scannedUntilTime": current_time,
        })
    return result


def read_waveform(vcd_file: str, signals: list[str], start_time: int = 0,
                  end_time: Optional[int] = None) -> str:
    """
    Reads a VCD file and extracts the values of specified signals within a time window.
    Pure Python implementation (no external dependencies).

    Args:
        vcd_file: Path to the .vcd file.
        signals: List of signal names to extract (e.g., ['clk', 'rst', 'count']).
        start_time: Start of the time window.
        end_time: End of the time window; None (default) reads to the end of the VCD.

    Returns:
        A string representation of the signal changes.
    """
    if not os.path.exists(vcd_file):
        return f"Error: File {vcd_file} does not exist."

    try:
        with open(vcd_file, 'r') as f:
            lines = f.readlines()
    except Exception as e:
        return f"Error reading file: {e}"

    # 1. Parse Header (shared grammar — see _parse_vcd_header)
    var_paths, header_end = _parse_vcd_header(lines)

    # Resolve wanted signals
    final_codes = {} # code -> user_friendly_name

    # Strategy:
    # 1. Exact full-path match ('tb.dut.clk')
    # 2. Unique suffix/leaf match ('clk' when only one scope has one)
    # A leaf matching several DISTINCT codes is ambiguous: returning the first
    # would be returning a signal the caller did not ask for.

    for req in signals:
        matches = [(c, p) for c, p in var_paths if p == req]
        if not matches:
            matches = [(c, p) for c, p in var_paths if p.endswith("." + req)]
        codes = {c for c, _ in matches}
        if not codes:
            continue
        if len(codes) > 1:
            candidates = ", ".join(sorted({p for _, p in matches})[:10])
            return (f"Error: Ambiguous signal '{req}': matches {candidates}. "
                    f"Use a full hierarchical path.")
        final_codes[matches[0][0]] = req

    if not final_codes:
        available = sorted({p for _, p in var_paths})[:20]
        return f"Error: Signals {signals} not found. Available signals: {available}..."

    # 2. Parse Body
    # We need to track state because VCD only stores changes.
    current_time = 0
    current_vals = {name: "x" for name in final_codes.values()}
    
    # We will store snapshots at every time step where something interesting happens.
    # Only MAX_OUTPUT_ROWS are kept in memory — with no end_time an unbounded
    # list would hold every change in the VCD; total_matches feeds the footer.
    events = []
    total_matches = 0

    # Helper to record event
    def record_event(time, sig_name, val):
        nonlocal total_matches
        total_matches += 1
        if len(events) < MAX_OUTPUT_ROWS:
            events.append((time, sig_name, val))

    for i in range(header_end + 1, len(lines)):
        line = lines[i].strip()
        if not line: continue
        
        if line.startswith("#"):
            try:
                current_time = int(line[1:])
            except:
                continue
                
            if end_time is not None and current_time > end_time:
                break
                
        elif current_time >= start_time:
            # Value change
            if line.startswith("b"):
                # Vector: b101 code
                parts = line.split()
                if len(parts) >= 2:
                    val = parts[0][1:] # Remove 'b'
                    code = parts[1]
                    if code in final_codes:
                        record_event(current_time, final_codes[code], val)
            elif not line.startswith("$"):
                # Scalar: 1code or 0code
                # But wait, code can be multiple chars!
                # Format: <value><code>
                # Value is 0, 1, x, z (1 char)
                val = line[0]
                code = line[1:]
                if code in final_codes:
                    record_event(current_time, final_codes[code], val)

    # Format output
    if not events:
        return "No events found in this time window."
        
    shown = events
    out_str = "Time\tSignal\tValue\n"
    for t, s, v in shown:
        out_str += f"{t}\t{s}\t{v}\n"

    if total_matches > len(shown):
        out_str += (
            f"... showing first {len(shown)} of {total_matches} changes "
            f"(up to t={shown[-1][0]}); narrow the window with start_time/end_time.\n"
        )

    return out_str
