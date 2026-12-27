"""A small GDSII reader: is this the finished layout of this design?

Magic answers "0 errors" for a truncated file, for a top cell that is not in
the file, and for a layout whose standard cells are empty boxes. Every one of
those must stop the check before it starts, so the stream is read here first
and compared with the DEF the same flow wrote. It also moves shapes that are
off the manufacturing grid onto it before checking them, so those are found
here. Only what that takes is decoded.
"""
from __future__ import annotations

import re
import struct
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Set, Tuple

# Record types (GDSII stream format).
_UNITS, _ENDLIB, _BGNSTR, _STRNAME = 0x03, 0x04, 0x05, 0x06
_BOUNDARY, _PATH, _SREF, _AREF, _BOX = 0x08, 0x09, 0x0A, 0x0B, 0x2D
_WIDTH, _XY, _ENDEL, _SNAME, _COLROW, _STRANS, _ANGLE = 0x0F, 0x10, 0x11, 0x12, 0x13, 0x1A, 0x1C

GRID_NM = 5     # the manufacturing grid of sky130 and of gf180

Box = Tuple[float, float, float, float]


class LayoutError(ValueError):
    """The file is not a complete layout of the design; the message says why."""


@dataclass(frozen=True)
class Placement:
    """Where a cell sits: mirror about x, then rotate, then move. Microns."""
    x: float
    y: float
    angle: int = 0
    mirrored: bool = False

    def box(self, b: Box) -> Box:
        cos, sin = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[self.angle]
        pts = []
        for px, py in ((b[0], b[1]), (b[2], b[3])):
            if self.mirrored:
                py = -py
            pts.append((self.x + px * cos - py * sin, self.y + px * sin + py * cos))
        (x1, y1), (x2, y2) = pts
        return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))


@dataclass
class Layout:
    has_shapes: Dict[str, bool] = field(default_factory=dict)   # structure -> own shapes?
    placements: Dict[str, List[Placement]] = field(default_factory=dict)  # in the top only
    # structure in use -> a corner (microns, in that structure) of each shape off the grid
    off_grid: Dict[str, List[Tuple[float, float]]] = field(default_factory=dict)


def _real8(data: bytes) -> float:
    """GDSII's excess-64 base-16 real."""
    raw = struct.unpack(">Q", data)[0]
    value = (raw & 0x00FFFFFFFFFFFFFF) / float(1 << 56) * 16.0 ** (((raw >> 56) & 0x7F) - 64)
    return -value if raw >> 63 else value


def _text(data: bytes) -> str:
    return data.rstrip(b"\0").decode("ascii", "replace")


def read_layout(path: str, top: str) -> Layout:
    """Read the stream and return what ``top`` places. Raises LayoutError when
    the file is cut short or does not define ``top``."""
    with open(path, "rb") as f:
        buf = f.read()
    out = Layout()
    uses: Dict[str, Set[str]] = {}
    pos, end, ended = 0, len(buf), False
    um, grid = 0.001, GRID_NM
    struct_name = ""
    kind = 0                    # element being read, 0 outside one
    width = 0
    sname, xy, cols, rows, angle, mirrored = "", (), 1, 1, 0, False
    while pos + 4 <= end:
        size, rec = struct.unpack_from(">HB", buf, pos)
        if size < 4 or pos + size > end:
            break
        data = buf[pos + 4:pos + size]
        pos += size
        if rec == _ENDLIB:
            ended = True
            break
        if rec == _UNITS:
            um = _real8(data[8:16]) * 1e6
            grid = max(1, round(GRID_NM / (um * 1000)))
        elif rec == _STRNAME:
            struct_name = _text(data)
            out.has_shapes.setdefault(struct_name, False)
        elif rec in (_BOUNDARY, _PATH, _BOX):
            out.has_shapes[struct_name] = True
            kind, width = rec, 0
        elif rec in (_SREF, _AREF):
            kind, width = rec, 0
            sname, xy, cols, rows, angle, mirrored = "", (), 1, 1, 0, False
        elif rec == _ENDEL:
            if kind in (_SREF, _AREF):
                uses.setdefault(struct_name, set()).add(sname)
            if kind in (_SREF, _AREF) and struct_name == top:
                if angle not in (0, 90, 180, 270):
                    raise LayoutError(f"{sname} is placed at {angle} degrees")
                x0, y0 = xy[0], xy[1]
                dx = dy = (0.0, 0.0)
                if kind == _AREF:
                    dx = ((xy[2] - x0) / cols, (xy[3] - y0) / cols)
                    dy = ((xy[4] - x0) / rows, (xy[5] - y0) / rows)
                places = out.placements.setdefault(sname, [])
                for c in range(cols):
                    for r in range(rows):
                        places.append(Placement((x0 + c * dx[0] + r * dy[0]) * um,
                                                (y0 + c * dx[1] + r * dy[1]) * um, angle, mirrored))
            kind = 0
        elif kind and rec == _WIDTH:
            width = struct.unpack(">i", data)[0]
        elif kind and rec == _XY:
            xy = struct.unpack(f">{len(data) // 4}i", data)
            if any(v % grid for v in xy) or width % (2 * grid):
                out.off_grid.setdefault(struct_name, []).append((xy[0] * um, xy[1] * um))
        elif kind in (_SREF, _AREF):
            if rec == _SNAME:
                sname = _text(data)
            elif rec == _STRANS:
                mirrored = bool(data[0] & 0x80)
            elif rec == _ANGLE:
                angle = round(_real8(data), 6) % 360
                angle = int(angle) if float(angle).is_integer() else angle
            elif rec == _COLROW:
                cols, rows = struct.unpack(">2h", data)
    if not ended:
        raise LayoutError("the GDS file is cut short (it has no end-of-library record)")
    if top not in out.has_shapes:
        raise LayoutError(f"the GDS file has no cell named '{top}'")
    # A cell the file carries but the design never places is not made.
    used, todo = set(), [top]
    while todo:
        name = todo.pop()
        if name not in used:
            used.add(name)
            todo.extend(uses.get(name, ()))
    out.off_grid = {name: places for name, places in out.off_grid.items() if name in used}
    return out


def def_cells(path: str) -> Counter:
    """How many of each cell the DEF places."""
    counts: Counter = Counter()
    inside, declared = False, 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not inside:
                m = re.match(r"\s*COMPONENTS\s+(\d+)\s*;", line)
                if m:
                    inside, declared = True, int(m.group(1))
            elif re.match(r"\s*END\s+COMPONENTS", line):
                break
            else:
                m = re.match(r"\s*-\s+\S+\s+(\S+)", line)
                if m:
                    counts[m.group(1)] += 1
    if not counts or sum(counts.values()) != declared:
        raise LayoutError("the DEF file's component list is missing or incomplete")
    return counts


def check_layout(gds_path: str, def_path: str, top: str) -> Tuple[Layout, Counter]:
    """The layout and its cell counts, once the two files agree. Raises
    LayoutError when the GDS is not this design's complete layout."""
    layout = read_layout(gds_path, top)
    cells = def_cells(def_path)
    for name, want in sorted(cells.items()):
        have = len(layout.placements.get(name, ()))
        if have != want:
            raise LayoutError(f"the GDS places {have} of {name}, the DEF places {want}")
        if not layout.has_shapes.get(name):
            raise LayoutError(f"cell {name} is empty in the GDS")
    return layout, cells
