"""The waveform viewer payload: one VCD parse, shared by every viewer.

The workbench's REST route (``api.py`` ``/waveform/...``) and the MCP App's
``ui_waveform_data`` tool both render the SAME payload, so it is built in ONE
place. Moved verbatim out of ``api.py``; only the error type changed
(``VcdParseError`` instead of an HTTP 500, so a non-HTTP caller can use it).
"""
from __future__ import annotations

import os


class VcdParseError(RuntimeError):
    """The VCD could not be parsed (or the parser is not installed)."""


# VCDVCD loads the ENTIRE dump into memory and we serialize per-signal
# transitions to JSON, so an oversized VCD stalls the request thread and blows
# up the response. Cap BEFORE parsing and return an honest "too large" signal
# (mirroring workspace_fs.read_smart_file's text cap) — the viewer offers the
# raw download instead. Sim-tool VCDs are KB-MB; the "open any workspace VCD"
# feature is what makes a hundreds-of-MB dump reachable.
VCD_PARSE_CAP = 25_000_000  # 25 MB


def parse_vcd_payload(vcd_path: str, filename: str, cap: int = VCD_PARSE_CAP) -> dict:
    """Parse a VCD into the viewer payload (blocking; run via asyncio.to_thread)."""
    try:
        size = os.path.getsize(vcd_path)
    except OSError:
        size = 0
    if size > cap:
        # Honest too-large payload: same key shape as the success path so the
        # viewer can branch on ``tooLarge`` without crashing on missing fields.
        return {
            "filename": filename,
            "tooLarge": True,
            "size": size,
            "endtime": None,
            "timescale": None,
            "unitSeconds": None,
            "signalCount": 0,
            "signals": [],
        }
    try:
        from vcdvcd import VCDVCD

        vcd = VCDVCD(vcd_path)
        signals = vcd.get_signals()
        endtime = vcd.endtime
        # Resolve the VCD time unit so the frontend can place a failure cursor
        # (which is given in ns) at the right x — VCDs dump in their own ticks
        # (ps when the TB declares `timescale 1ns/1ps`, otherwise raw).
        timescale = None
        unit_seconds = None
        _UNIT_S = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9, "ps": 1e-12, "fs": 1e-15}
        try:
            ts = getattr(vcd, "timescale", None)
            if isinstance(ts, dict):
                unit = str(ts.get("unit") or "").lower()
                mag = float(ts.get("magnitude") or 1)
                if unit in _UNIT_S:
                    unit_seconds = mag * _UNIT_S[unit]
                    timescale = f"{int(mag) if mag == int(mag) else mag}{unit}"
            elif ts:
                timescale = str(ts)
        except Exception:
            timescale = None
            unit_seconds = None

        # Parse signals, PRESERVING hierarchy (scope path), width, and x/z state
        # so the viewer can build a scope tree and show unknowns — not the old
        # leaf-only/collapsed view that lost the dut.* vs tb.* distinction.
        signal_data = []
        seen = set()
        for sig_name in signals[:128]:
            if sig_name in seen:
                continue
            seen.add(sig_name)
            try:
                sig = vcd[sig_name]
                tv = sig.tv
                width = int(getattr(sig, "size", 1) or 1)

                # full_name like "counter_tb.dut.count[7:0]" → scope/leaf/bus-range
                base = sig_name.rsplit("[", 1)[0]
                parts = base.split(".")
                leaf = parts[-1]
                scope = ".".join(parts[:-1]) if len(parts) > 1 else ""

                times, values, values_str, x_flags = [], [], [], []
                for t, v in tv:
                    times.append(t)
                    s = str(v).lower()
                    has_x = ("x" in s) or ("z" in s)
                    x_flags.append(has_x)
                    values_str.append(str(v))
                    try:
                        cleaned = s.replace("x", "0").replace("z", "0")
                        values.append(int(cleaned, 2) if cleaned else 0)
                    except ValueError:
                        values.append(0)

                signal_data.append({
                    "name": leaf,
                    "full_name": sig_name,
                    "scope": scope,
                    "width": width,
                    "isBus": width > 1,
                    "times": times,
                    "values": values,
                    "valuesStr": values_str,
                    "xFlags": x_flags,
                })
            except Exception:
                continue

        # Stable, hierarchy-aware ordering: by scope depth then name.
        signal_data.sort(key=lambda s: (s["scope"].count("."), s["scope"], s["name"]))

        return {
            "filename": filename,
            "tooLarge": False,
            "size": size,
            "endtime": endtime,
            "timescale": timescale,
            "unitSeconds": unit_seconds,  # seconds per VCD tick (None/1.0 = unknown)
            "signalCount": len(signal_data),
            "signals": signal_data,
        }

    except ImportError:
        raise VcdParseError("vcdvcd library not installed")
    except Exception as e:
        raise VcdParseError(str(e)) from e
