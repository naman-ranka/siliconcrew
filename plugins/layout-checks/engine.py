"""Run Magic and Netgen on a finished layout, and read what they really said.

Neither tool can be trusted by its exit code: Magic reports no errors for a
file it could not read, and Netgen exits 0 on a mismatch. So a verdict needs
all of: a GDS that is complete and places what the DEF places (gds.py), each
script's own end marker, the expected technology, and a result this module
recognises. Anything else is ``error``, which says nothing about the design.

Everything runs through the ToolEngine seam in containers, with the synthesis
run's directory mounted at /workspace. Only the check's own record directory is
written; the run's results are read.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import time
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.platform_engines.settings import get_settings
from src.platform_engines.tool_engine import DockerToolEngine, get_tool_engine, local_image_exists
from src.tools.layout_records import TIMEOUT_SEC

from .gds import GRID_NM, Layout, LayoutError, check_layout

IMAGE = "siliconcrew-layout-checks:latest"
PDK_ROOT = "/opt/pdk"
HERE = os.path.dirname(os.path.abspath(__file__))

# ORFS platform -> (Open PDKs name, the standard cell libraries it can use).
PROCESS = {
    "sky130hd": ("sky130A", ("sky130_fd_sc_hd",)),
    "gf180": ("gf180mcuC", ("gf180mcu_fd_sc_mcu7t5v0", "gf180mcu_fd_sc_mcu9t5v0")),
}

MAX_RULES = 50          # kept per record; the counts always cover everything
MAX_PLACES = 20
_MATCH_UM = 0.003       # finer than either process's 5 nm grid


class CheckError(RuntimeError):
    """The check could not be done. Says nothing about the layout."""


# ---------------------------------------------------------------- where to run

def unavailable() -> Optional[str]:
    """Why these checks cannot run on this server, or None."""
    s = get_settings()
    if s.hosted or s.orfs_engine != "local_docker":
        return ("Layout checks run in local Docker containers, which this server does not have. "
                "Run SiliconCrew on your own machine to use them.")
    if local_image_exists(IMAGE) is False:
        return (f"The image '{IMAGE}' is not built on this server. Build it with: "
                "python -m src.plugins build layout-checks")
    return None


def _engine():
    # SIM_ENGINE=native says the simulators are on PATH, nothing about Magic.
    engine = get_tool_engine()
    return DockerToolEngine() if getattr(engine, "mode", "") == "native" else engine


class _Session:
    """One check's containers: shared deadline, and a log per step."""

    def __init__(self, run_dir: str, record_dir: str):
        self.run_dir = os.path.abspath(run_dir)
        self.record_dir = record_dir
        self.deadline = time.time() + TIMEOUT_SEC

    def inside(self, path: str) -> str:
        return "/workspace/" + os.path.relpath(path, self.run_dir).replace(os.sep, "/")

    def script(self, name: str) -> str:
        """The script, copied into the record so the check can be repeated by hand."""
        dst = os.path.join(self.record_dir, name)
        shutil.copyfile(os.path.join(HERE, "scripts", name), dst)
        return self.inside(dst)

    def run(self, *, step: str, image: str, command: str, env: Dict[str, str], done: str) -> str:
        """Run one step, keep its log, and return its output once it said ``done``."""
        left = int(self.deadline - time.time())
        if left < 1:
            raise CheckError(f"Stopped at the {TIMEOUT_SEC // 60} minute limit, before {step}.")
        res = _engine().run(image=image, command=command, cwd=self.run_dir, env=env,
                            timeout=left, name_prefix="sc_layout")
        out, err = str(res.get("stdout") or ""), str(res.get("stderr") or "")
        with open(os.path.join(self.record_dir, f"{step}.log"), "w", encoding="utf-8") as f:
            f.write(out + (f"\n--- stderr ---\n{err}" if err.strip() else ""))
        if res.get("timed_out"):
            raise CheckError(f"Stopped at the {TIMEOUT_SEC // 60} minute limit, during {step}.")
        if done not in out.splitlines():
            tail = [ln.strip() for ln in (out + "\n" + err).splitlines() if ln.strip()][-3:]
            raise CheckError(f"The {step} step did not finish (see {step}.log): " + (" | ".join(tail) or "no output"))
        return out + ("\n" + err if err.strip() else "")


def _magic(script: str, pdk: str) -> str:
    # In a scratch directory: Magic writes a file per cell where it runs.
    rc = f"{PDK_ROOT}/{pdk}/libs.tech/magic/{pdk}.magicrc"
    return ('cd "$(mktemp -d)" && magic -dnull -noconsole '
            f"-rcfile {shlex.quote(rc)} {shlex.quote(script)} </dev/null")


# ---------------------------------------------------------------------- inputs

def final_files(run_dir: str) -> Dict[str, str]:
    """The finished layout of a run: its GDS, DEF and database, from one place."""
    found = sorted(glob.glob(os.path.join(run_dir, "orfs_results", "**", "6_final.gds"), recursive=True))
    if not found:
        raise CheckError("This run has no finished layout (6_final.gds). The check needs a run that went through finish.")
    if len(found) > 1:
        raise CheckError("This run holds more than one finished layout, so which one to check is unclear.")
    base = os.path.dirname(found[0])
    files = {"gds": found[0], "def": os.path.join(base, "6_final.def"), "odb": os.path.join(base, "6_final.odb")}
    missing = [os.path.basename(p) for p in files.values() if not os.path.isfile(p)]
    if missing:
        raise CheckError(f"This run's results lack {', '.join(missing)}.")
    return files


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _load(files: Dict[str, str], top: str) -> Tuple[Layout, Counter]:
    try:
        return check_layout(files["gds"], files["def"], top)
    except LayoutError as exc:
        raise CheckError(f"Not checked, because the layout file does not hold up: {exc}.") from exc


def _library(cells: Counter, platform: str) -> str:
    """The one standard cell library this design is built from."""
    libs = PROCESS[platform][1]
    used = {name.partition("__")[0] for name in cells if name.partition("__")[0] in libs}
    others = sorted(n for n in cells if n.partition("__")[0] not in libs)
    if others:
        raise CheckError("LVS here covers standard cells only, and there is no transistor netlist for: "
                         + ", ".join(others[:5]) + (f" and {len(others) - 5} more" if len(others) > 5 else "") + ".")
    if len(used) != 1:
        raise CheckError("The design mixes standard cell libraries: " + ", ".join(sorted(used)) + ".")
    return used.pop()


_QUIET = re.compile(r"RLIMIT_NOFILE|Calma reading is not undoable|units rescaled by factor"
                    r"|off lambda grid"     # gds.py finds these itself, and says where
                    r"|Unknown cif layer: (mv)?ndiff_missing_pwell|No errors found", re.I)


def tool_warnings(log: str) -> List[str]:
    """Magic's own warnings about the file, minus the ones every run prints."""
    seen: Counter = Counter()
    for ln in log.splitlines():
        if re.search(r"\b(warning|error|unknown)\b", ln, re.I) and not ln.startswith("SC_") and not _QUIET.search(ln):
            seen[ln.strip()[:200]] += 1
    return [m + (f" (x{n})" if n > 1 else "") for m, n in seen.most_common(10)]


# ------------------------------------------------------------------------- DRC

def known_library_boxes(platform: str) -> Dict[str, Dict[str, List[Sequence[float]]]]:
    """``{rule: {cell: boxes}}``: what Magic reports on an untouched library cell
    checked on its own (known_drc.json)."""
    with open(os.path.join(HERE, "known_drc.json"), encoding="utf-8") as f:
        return json.load(f)["platforms"].get(platform, {})


def parse_drc(log: str) -> Dict[str, Tuple[int, List[Tuple[float, ...]]]]:
    """``{rule: (count, distinct boxes in microns)}``. Magic can list one place
    twice, so the count is of distinct places."""
    out: Dict[str, Tuple[int, List[Tuple[float, ...]]]] = {}
    rule, raw, boxes = None, 0, []

    def close():
        if rule is not None:
            distinct = list(dict.fromkeys(boxes))
            out[rule] = (len(distinct) + max(0, raw - len(boxes)), distinct)

    for ln in log.splitlines():
        if ln.startswith("SC_DRC|rule|"):
            close()
            _, _, n, rule = ln.split("|", 3)
            raw, boxes = int(n), []
        elif ln.startswith("SC_DRC|box|"):
            boxes.append(tuple(float(v) for v in ln.split("|", 2)[2].split()))
    close()
    return out


def _facts(log: str, mark: str) -> Dict[str, str]:
    return dict(ln.split("|", 2)[1:] for ln in log.splitlines()
                if ln.startswith(mark + "|") and ln.count("|") == 2)


def split_library(rule: str, boxes: List[Tuple[float, ...]], layout: Layout,
                  known: Dict[str, Dict[str, List[Sequence[float]]]]) -> Tuple[List[Tuple[float, ...]], Counter]:
    """(boxes the design answers for, ``{cell: n}`` set aside). A box is set
    aside only when it lies where a placed copy of a known cell has that same
    error by itself; the same rule broken anywhere else still counts."""
    places: Dict[Tuple[int, int], List[Tuple[str, Tuple[float, ...]]]] = {}
    for cell, cell_boxes in known.get(rule, {}).items():
        for p in layout.placements.get(cell, ()):
            for b in cell_boxes:
                k = p.box(tuple(b))
                places.setdefault((int(k[0] // 1), int(k[1] // 1)), []).append((cell, k))
    mine, aside = [], Counter()
    for b in boxes:
        gx, gy = int(b[0] // 1), int(b[1] // 1)
        hit = next((cell for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                    for cell, k in places.get((gx + dx, gy + dy), ())
                    if b[0] >= k[0] - _MATCH_UM and b[1] >= k[1] - _MATCH_UM
                    and b[2] <= k[2] + _MATCH_UM and b[3] <= k[3] + _MATCH_UM), None)
        if hit:
            aside[hit] += 1
        else:
            mine.append(b)
    return mine, aside


def grade_drc(log: str, layout: Layout, cells: Counter, platform: str) -> Dict[str, Any]:
    facts = _facts(log, "SC_DRC")
    pdk = PROCESS[platform][0]
    if facts.get("tech") != pdk or facts.get("style") != "drc(full)":
        raise CheckError(f"Magic checked with '{facts.get('tech')}' {facts.get('style')}, not {pdk} drc(full).")
    known = known_library_boxes(platform)
    rules, library = [], []
    for rule, (count, boxes) in parse_drc(log).items():
        mine, aside = split_library(rule, boxes, layout, known)
        for cell, n in sorted(aside.items()):
            library.append({"rule": rule, "cell": cell, "count": n})
        left = count - sum(aside.values())
        if left:
            rules.append({"rule": rule, "count": left, "places_um": [list(b) for b in mine[:MAX_PLACES]]})
    # The library's own cells carry a few on marker layers that are not made.
    off = [xy for name, places in layout.off_grid.items() if name not in cells for xy in places]
    if off:
        rules.append({"rule": f"Shapes off the {GRID_NM} nm manufacturing grid", "count": len(off),
                      "places_um": [[x, y, x, y] for x, y in off[:MAX_PLACES]]})
    rules.sort(key=lambda r: -r["count"])
    violations = sum(r["count"] for r in rules)
    return {
        "status": "completed", "verdict": "fail" if violations else "pass",
        "violations": violations, "rules": rules[:MAX_RULES],
        "library_violations": sum(x["count"] for x in library), "library": library,
        "warnings": tool_warnings(log),
    }


def run_drc(run_dir: str, record_dir: str, platform: str, top: str) -> Dict[str, Any]:
    try:
        files = final_files(run_dir)
        layout, cells = _load(files, top)
        s = _Session(run_dir, record_dir)
        log = s.run(step="drc", image=IMAGE, command=_magic(s.script("drc.tcl"), PROCESS[platform][0]),
                    env={"GDS": s.inside(files["gds"]), "TOP": top}, done="SC_DRC|done")
        return {**grade_drc(log, layout, cells, platform), "gds_sha256": _sha256(files["gds"])}
    except CheckError as exc:
        return {"status": "error", "message": str(exc)}


# ------------------------------------------------------------------------- LVS

_GF_INSTANCE = re.compile(r"^(\s*gf180mcu_fd_sc_mcu\w+\s+(?:\\\S+\s|\S+)\s*\()(.*?)(\);)", re.M | re.S)


def tie_wells(netlist: str) -> Tuple[str, int]:
    """gf180 cells have well pins (VNW, VPW) that their LEF leaves out, so the
    flow's netlist never connects them, while the layout does through the tap
    cells. State the connection: each cell's wells go to its own supplies."""
    n = 0

    def tie(m: "re.Match[str]") -> str:
        nonlocal n
        head, pins, end = m.groups()
        vdd, vss = re.search(r"\.VDD\s*\(([^()]*)\)", pins), re.search(r"\.VSS\s*\(([^()]*)\)", pins)
        if ".VNW" in pins or ".VPW" in pins or not (vdd and vss):
            return m.group(0)
        n += 1
        return f"{head}.VNW({vdd.group(1)}), .VPW({vss.group(1)}), {pins}{end}"

    return _GF_INSTANCE.sub(tie, netlist), n


_DIODE = re.compile(r"^X(\S+ .*sky130_fd_pr__diode_\w+) perim=", re.M)


def fix_diodes(spice: str) -> Tuple[str, int]:
    """Magic writes the antenna diode as a subcircuit with ``perim=``, the sky130
    library as a diode with ``pj=``. Same device, two spellings; use the library's."""
    return _DIODE.subn(r"D\1 pj=", spice)


def _names(groups: Any, side: int) -> List[str]:
    """Net or device names on one side of Netgen's mismatch groups."""
    out: List[str] = []
    for g in groups or []:
        try:
            out += [str(item[0]) for item in g[side]]
        except (IndexError, TypeError):
            continue
    return list(dict.fromkeys(out))


def grade_lvs(log: str, comparison: Any, top: str) -> Dict[str, Any]:
    """Netgen's verdict. A match is one exact answer; "match uniquely" followed
    by property errors (a transistor of the wrong size) is a mismatch."""
    m = re.search(r"^Final result:\s*\n(.*?)^Logging to file", log, re.M | re.S)
    if not m or "LVS Done." not in log:
        raise CheckError("Netgen printed no final result (see lvs.log).")
    said = [ln.strip() for ln in m.group(1).splitlines() if ln.strip(" .")]
    last = comparison[-1] if isinstance(comparison, list) and comparison else {}
    if [str(n) for n in last.get("name") or []] != [top, top]:
        raise CheckError(f"Netgen did not compare the top cell '{top}' (see compare.rpt).")
    devices = [sum(int(d[1]) for d in side) for side in last.get("devices") or [[], []]]
    nets = [int(n) for n in last.get("nets") or [0, 0]]
    out: Dict[str, Any] = {"status": "completed", "devices": devices, "nets": nets, "netgen_said": said}
    pins = [[a, b] for a, b in zip(*(last.get("pins") or [[], []])) if str(a).lower() != str(b).lower()]
    clean = (said == ["Circuits match uniquely."] and min(devices) > 0 and devices[0] == devices[1]
             and nets[0] == nets[1] and not any(last.get(k) for k in ("badnets", "badelements", "properties")) and not pins)
    if clean:
        return {**out, "verdict": "pass"}
    why = []
    if devices[0] != devices[1]:
        why.append(f"{devices[0]} cells in the layout, {devices[1]} in the netlist")
    if nets[0] != nets[1]:
        why.append(f"{nets[0]} nets in the layout, {nets[1]} in the netlist"
                   + (" (a short joins nets)" if nets[0] < nets[1] else " (an open splits a net)"))
    if last.get("properties"):
        why.append(f"{len(last['properties'])} transistors differ in size")
    if pins:
        why.append(f"{len(pins)} pins do not correspond")
    if not why:
        why.append("the connections differ" if last.get("badnets") or last.get("badelements") else " ".join(said))
    out.update(
        verdict="fail", reason="; ".join(why),
        layout_nets=_names(last.get("badnets"), 0)[:MAX_PLACES], netlist_nets=_names(last.get("badnets"), 1)[:MAX_PLACES],
        layout_devices=_names(last.get("badelements"), 0)[:MAX_PLACES],
        netlist_devices=_names(last.get("badelements"), 1)[:MAX_PLACES],
        sizes=(last.get("properties") or [])[:MAX_PLACES], pins=pins[:MAX_PLACES],
    )
    return out


def _edit(path: str, change, note: str, notes: List[str]) -> None:
    with open(path, encoding="utf-8", errors="replace") as f:
        text, n = change(f.read())
    if n:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        notes.append(note.format(n=n))


def run_lvs(run_dir: str, record_dir: str, platform: str, top: str) -> Dict[str, Any]:
    try:
        files = final_files(run_dir)
        _, cells = _load(files, top)
        pdk, _ = PROCESS[platform]
        lib = _library(cells, platform)
        library = f"{PDK_ROOT}/{pdk}/libs.ref/{lib}/spice/{lib}.spice"
        s = _Session(run_dir, record_dir)
        netlist, layout = os.path.join(record_dir, "netlist.v"), os.path.join(record_dir, "layout.spice")

        s.run(step="netlist", image=get_settings().orfs_image,
              command="source /OpenROAD-flow-scripts/env.sh >/dev/null 2>&1; openroad -exit " + shlex.quote(s.script("netlist.tcl")),
              env={"ODB": s.inside(files["odb"]), "OUT": s.inside(netlist)}, done="SC_NETLIST|done")
        log = s.run(step="extract", image=IMAGE,
                    command=(f"awk 'tolower($1)==\".subckt\"{{print \"SC_EXT|cell|\" $2}}' {shlex.quote(library)}; "
                             + _magic(s.script("extract.tcl"), pdk)),
                    env={"GDS": s.inside(files["gds"]), "TOP": top, "OUT": s.inside(layout)}, done="SC_EXT|done")
        if _facts(log, "SC_EXT").get("tech") != pdk:
            raise CheckError(f"Magic extracted with '{_facts(log, 'SC_EXT').get('tech')}', not {pdk}.")
        known = {ln.split("|", 2)[2] for ln in log.splitlines() if ln.startswith("SC_EXT|cell|")}
        unknown = sorted(n for n in cells if n not in known)
        if unknown:
            raise CheckError("The library has no transistor netlist for: " + ", ".join(unknown[:5]) + ".")

        notes: List[str] = []
        if platform == "gf180":
            _edit(netlist, tie_wells, "tied the well pins of {n} cells to their own supplies in the netlist "
                  "(the flow's netlist leaves them out)", notes)
        else:
            _edit(layout, fix_diodes, "rewrote {n} antenna diode line(s) of the extracted layout in the library's spelling", notes)

        # Netgen writes its JSON beside the report under the same name, and
        # lvs.json is the record's own.
        report = os.path.join(record_dir, "compare.rpt")
        log = s.run(step="lvs", image=IMAGE,
                    command=f"netgen -batch source {shlex.quote(s.script('lvs.tcl'))} </dev/null",
                    env={"LAYOUT": s.inside(layout), "NETLIST": s.inside(netlist), "LIBRARY": library, "TOP": top,
                         "SETUP": f"{PDK_ROOT}/{pdk}/libs.tech/netgen/{pdk}_setup.tcl", "REPORT": s.inside(report)},
                    done="SC_LVS|done")
        try:
            with open(os.path.join(record_dir, "compare.json"), encoding="utf-8") as f:
                comparison = json.load(f)
        except (OSError, ValueError) as exc:
            raise CheckError(f"Netgen's comparison file could not be read: {exc}") from exc
        return {**grade_lvs(log, comparison, top), "normalised": notes, "gds_sha256": _sha256(files["gds"])}
    except CheckError as exc:
        return {"status": "error", "message": str(exc)}
