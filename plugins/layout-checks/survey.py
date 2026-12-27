"""Rebuild known_drc.json: what Magic says about each library cell on its own.

    python plugins/layout-checks/survey.py            # from the repo root, under a minute

Run it, and read the diff, when Magic, the process files or the ORFS image
change. Only contact-overlap rules are kept. They depend on nothing outside the
cell, so an error there is the library's in every layout. Well, tap and
minimum-area errors on a lone cell go away in a real row; if one shows up in a
design it is the design's.
"""
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE = "siliconcrew-layout-checks:latest"
ORFS_IMAGE = os.environ.get("ORFS_IMAGE", "openroad/orfs:latest")
OWN_RULES = re.compile(r"\((licon\.8a|CO\.3|CO\.4)\)$")
LIBRARIES = [  # ORFS platform, Open PDKs name, GDS files in the ORFS image
    ("sky130hd", "sky130A", "sky130hd/gds/*.gds"),
    ("gf180", "gf180mcuC", "gf180/gds/7t/*.gds"),
    ("gf180", "gf180mcuC", "gf180/gds/9t/*.gds"),
]


def survey(platform: str, pdk: str, files: str, scratch: str) -> list:
    subprocess.run(["docker", "run", "--rm", "-v", f"{scratch}:/out", ORFS_IMAGE, "bash", "-c",
                    f"cp /OpenROAD-flow-scripts/flow/platforms/{files} /out/"], check=True)
    log = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{scratch}:/gds:ro", "-v", f"{HERE}/scripts:/scripts:ro",
         "-e", "GDS=/gds/*.gds", "-w", "/tmp", IMAGE, "bash", "-c",
         f"magic -dnull -noconsole -rcfile /opt/pdk/{pdk}/libs.tech/magic/{pdk}.magicrc /scripts/survey.tcl </dev/null"],
        check=True, capture_output=True, text=True).stdout
    if "SC_SURVEY|done" not in log.splitlines():
        sys.exit(f"The {platform} survey ({files}) did not finish:\n{log[-2000:]}")
    return [ln.split("|")[2:] for ln in log.splitlines() if ln.startswith("SC_SURVEY|box|")]


def main() -> None:
    known: dict = {}
    for platform, pdk, files in LIBRARIES:
        with tempfile.TemporaryDirectory() as scratch:
            for cell, rule, box in survey(platform, pdk, files, scratch):
                if OWN_RULES.search(rule):
                    boxes = known.setdefault(platform, {}).setdefault(rule, {}).setdefault(cell, [])
                    corners = [float(v) for v in box.split()]
                    if corners not in boxes:
                        boxes.append(corners)
    # One cell per line, so a change reads as a diff.
    text = json.dumps({"platforms": known}, indent=1, sort_keys=True)
    text = re.sub(r"\[[\s\d.,\[\]]+\]", lambda m: re.sub(r"\s+", "", m.group()).replace(",", ", "), text)
    with open(os.path.join(HERE, "known_drc.json"), "w", encoding="utf-8") as f:
        f.write(text + "\n")


if __name__ == "__main__":
    main()
