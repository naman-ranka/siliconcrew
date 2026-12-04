import os
import sys
import shutil

import pytest

from src.plugins import plugin_module

run_sby = plugin_module("sby", "engine").run_sby   # the sby plugin's engine

# Runs the real `sby` binary end-to-end. Deselected from the fast PR job (marker);
# also skips cleanly on a bare run when SymbiYosys isn't installed. Runs for real
# in the nightly/local EDA lane.
pytestmark = [
    pytest.mark.requires_eda,
    pytest.mark.skipif(shutil.which("sby") is None, reason="sby (SymbiYosys) not installed"),
]

def test_run_sby_pass():
    # 1. Create a dummy design
    design_v = os.path.abspath("workspace/test_sby_pass.v")
    with open(design_v, "w") as f:
        f.write("""
module test_sby_pass (input clk, input a, output b);
    assign b = a;
    
    always @(posedge clk) begin
        assert(b == a);
    end
endmodule
""")

    # 2. Create .sby file
    sby_file = os.path.abspath("workspace/test_sby_pass.sby")
    with open(sby_file, "w") as f:
        f.write("""
[options]
mode prove

[engines]
abc pdr

[script]
read -formal test_sby_pass.v
prep -top test_sby_pass

[files]
test_sby_pass.v
""")

    # 3. Run the tool
    # We need to ensure run_docker_command mounts the workspace correctly.
    # The tool assumes the file is in the workspace.
    
    result = run_sby(
        sby_file=sby_file,
        cwd=os.path.dirname(sby_file),
        timeout=60
    )
    
    with open("test_sby_output.txt", "w") as f:
        f.write(str(result))
        
    print("Status:", result["status"])
    print("Stdout:", result["stdout"])
    
    assert result["status"] == "PASS", "SBY run failed or did not pass"

if __name__ == "__main__":
    test_run_sby_pass()
