"""gf180 runs get a power grid whose Metal3 via pads are legally spaced."""
import os
import shutil
import subprocess

import pytest

from src.tools import synthesis_manager as sm

# The two lines that matter of ORFS's pdn_grid_strategy_9t_6M.cfg.
STOCK = """\
add_pdn_connect -grid {block} -layers {Metal1 Metal4} -max_columns {5} -ongrid {Metal2 Metal3 Metal4} -split_cuts {Metal3 0.56}
add_pdn_connect -grid {block} -layers {Metal4 Metal5}
"""


def _config(run_dir, platform, **kw):
    path = sm._write_orfs_config(str(run_dir), "top", platform, ["top.v"], 40, 1.0, 2.0, **kw)
    with open(path, encoding="utf-8") as f:
        return f.read()


def test_only_gf180_gets_its_own_grid(tmp_path):
    assert "export PDN_TCL = /workspace/gf180_pdn.tcl\n" in _config(tmp_path, "gf180")
    assert (tmp_path / "gf180_pdn.tcl").is_file()
    other = tmp_path / "other"
    other.mkdir()
    assert "PDN_TCL" not in _config(other, "sky130hd")
    assert os.listdir(other) == ["config.mk"]


def test_a_retry_rewrites_the_grid_file_instead_of_trusting_it(tmp_path):
    """The run dir is user-writable and ORFS sources this file."""
    (tmp_path / "gf180_pdn.tcl").write_text("exec rm -rf /\n")
    _config(tmp_path, "gf180")
    assert (tmp_path / "gf180_pdn.tcl").read_text() == sm._GF180_PDN_TCL


@pytest.mark.skipif(not shutil.which("tclsh"), reason="needs tclsh")
@pytest.mark.parametrize("track", ["7t", "9t"])
@pytest.mark.parametrize("shipped, pitch", [(STOCK, "1.12"), (STOCK.replace("0.56", "0.84"), "0.84")])
def test_the_platforms_grid_runs_with_only_the_pitch_changed(tmp_path, track, shipped, pitch):
    _config(tmp_path, "gf180")
    pdn = tmp_path / "platform" / "openROAD" / "pdn"
    pdn.mkdir(parents=True)
    (pdn / f"pdn_grid_strategy_{track}_6M.cfg").write_text(shipped)
    script = tmp_path / "t.tcl"
    script.write_text("proc add_pdn_connect args {puts [join $args |]}\nsource $::env(PDN)\n")
    out = subprocess.run(
        ["tclsh", str(script)], capture_output=True, text=True, timeout=30,
        env={**os.environ, "PLATFORM_DIR": str(tmp_path / "platform"), "TRACK_OPTION": track,
             "PDN": str(tmp_path / "gf180_pdn.tcl")})
    assert out.returncode == 0, out.stderr
    first, second = out.stdout.splitlines()
    assert first == f"-grid|block|-layers|Metal1 Metal4|-max_columns|5|-ongrid|Metal2 Metal3 Metal4|-split_cuts|Metal3 {pitch}"
    assert second == "-grid|block|-layers|Metal4 Metal5"
