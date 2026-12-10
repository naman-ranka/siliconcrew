"""GDS -> SVG for the layout viewer, shared by every viewer.

The workbench's REST route (``api.py`` ``/layout/...``) and the MCP App's
``ui_layout_svg`` tool render the SAME picture, so it is built in ONE place.
Moved verbatim out of ``api.py``. Never raises: every failure is a structured
``{"error": ..., "message": ...}`` payload the viewer shows as-is.
"""
from __future__ import annotations

import os


def render_layout_svg(gds_path: str, filename: str) -> dict:
    """Best-effort GDS -> SVG (blocking). Prefers a pre-rendered sidecar."""
    # 1) pre-rendered SVG sidecar
    # Never through a symlink: the caller checked the GDS is in the workspace,
    # not where a planted ``x.gds.svg`` link points.
    sidecar = gds_path + ".svg"
    if os.path.isfile(sidecar) and not os.path.islink(sidecar):
        with open(sidecar, "r", encoding="utf-8", errors="ignore") as f:
            return {"svg": f.read(), "cell_name": os.path.basename(filename), "cached": True}

    # 2) render with gdstk if available
    try:
        import gdstk  # type: ignore
    except Exception:
        return {"error": "unsupported", "message": "Layout rendering needs gdstk (Phase 2). No pre-rendered SVG found.", "cell_name": ""}

    import tempfile

    try:
        lib = gdstk.read_gds(gds_path)
        top = lib.top_level()
        if not top:
            return {"error": "render_failed", "message": "No top cell in GDS.", "cell_name": ""}
        # Render the largest top cell (the real design, not an empty wrapper).
        cell = max(top, key=lambda c: len(c.get_polygons()))
        polygon_count = len(cell.get_polygons())
        if polygon_count > 2_000_000:
            return {"error": "too_large", "message": "Layout too large to render inline.", "cell_name": cell.name}
        # gdstk's Cell only exposes write_svg(outfile, ...) (no in-memory svg()).
        # Render to a temp file, read it back, and return the markup inline.
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "layout.svg")
            cell.write_svg(out, scaling=10.0, background="#0b0e14")
            with open(out, "r", encoding="utf-8", errors="ignore") as f:
                svg = f.read()
        return {"svg": svg, "cell_name": cell.name, "polygon_count": polygon_count}
    except Exception as e:
        return {"error": "render_failed", "message": str(e), "cell_name": ""}

