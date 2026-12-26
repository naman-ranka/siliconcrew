"""synth_stat.txt of a design that keeps hierarchy: report the design, not a leaf."""
from src.tools import synthesis_manager as sm

# Trimmed from a real ORFS sky130hd run (expert_top4 with keep_hierarchy cells).
HIER = """\
=== et4_cg$expert_top4.slot[0].u_cg ===

        2    21.27        2    21.27 cells
        1    6.256        1    6.256   sky130_fd_sc_hd__and2_0

   Chip area for module '\\et4_cg$expert_top4.slot[0].u_cg': 21.270400

=== expert_top4 ===

      760 6.31E+03      161  3117.99 cells

   Chip area for module '\\expert_top4': 3117.990000

=== design hierarchy ===

      760 6.31E+03      161  3117.99 expert_top4
        2    21.27        2    21.27 et4_cg$expert_top4.slot[0].u_cg

      760 6.31E+03      161  3117.99 cells

   Chip area for top module '\\expert_top4': 6313.555200
     of which used for sequential elements: 3042.918400 (48.20%)
"""


def test_hierarchical_design_reports_the_design_total(tmp_path):
    p = tmp_path / "synth_stat.txt"
    p.write_text(HIER)
    assert sm._parse_synth_stat(str(p)) == {"area_um2": 6313.5552, "cell_count": 760}
