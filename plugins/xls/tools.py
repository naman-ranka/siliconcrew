"""run_xls_flow — Google XLS (DSLX -> Verilog), as a SiliconCrew plugin tool.

Moved verbatim from src/tools/wrappers.py: same name, schema, @policy (hidden
by default from the agent and default MCP surfaces) and output. The plugin
owns the tool, its engine (engine.py, was src/tools/run_xls.py), its image
(Dockerfile, was Dockerfile.xls) and the xls-dslx-frontend skill, which now
appears and disappears with the plugin instead of being advertised on a
server that cannot run XLS.
"""
import json
from typing import Literal

from langchain_core.tools import tool

from src.tools.policy import HIDDEN_BY_DEFAULT, policy
from src.utils.workspace import get_workspace_path

from .engine import run_xls_flow as run_flow


@tool(parse_docstring=True)
@policy(category="hls", protected=True, mutates=True, async_job=False,
        surfaces=HIDDEN_BY_DEFAULT, requires_session=True)
def run_xls_flow(
    dslx_file: str = "",
    top_module: str = "",
    generator: Literal["combinational", "pipeline"] = "combinational",
    pipeline_stages: int = 0,
    clock_period_ps: int = 0,
    delay_model: Literal["sky130", "asap7", "unit", ""] = "sky130",
    module_name: str = None,
    keep_intermediates: bool = True,
    run_lint: bool = True,
    use_system_verilog: bool = False,
    stop_after: Literal["interpret", "ir", "opt", "codegen", "lint"] = "lint",
    from_ir: str = "",
) -> str:
    """
    Compiles DSLX to synthesizable Verilog end to end: interpreter and #[test]
    checks -> IR -> optimization -> codegen -> optional lint. Every stage's
    result comes back under `stage_results`, plus the artifacts, the generated
    module name, and an area / critical-path-delay estimate for the optimized IR
    (`benchmark`) — a fast way to compare two DSLX formulations without running
    synthesis.
    Suits algorithmic and datapath kernels — arithmetic, bit manipulation,
    encoders/decoders, fixed-point math, filters. Treat the result as compiler
    output: wrap it in a small adapter module rather than hand-editing it, then
    verify it through the normal linter_tool / run_simulation flow.
    Debugging one stage is two arguments, not four tools: `stop_after` ends the
    run early, and `from_ir` starts it partway.

    Args:
        dslx_file: DSLX source, e.g. 'saturating_add.x'. Required unless
            from_ir is given.
        top_module: Top-level DSLX function or proc. Required with dslx_file;
            it also names the IR file.
        generator: 'combinational' emits one cycle of pure logic; 'pipeline'
            inserts registers to meet a timing target.
        pipeline_stages: Pipeline depth. IGNORED unless generator='pipeline'.
        clock_period_ps: Target period in PICOseconds, not nanoseconds. IGNORED
            unless generator='pipeline'.
        delay_model: Timing model for scheduling AND for the area/delay
            estimate: 'sky130', 'asap7', 'unit', or '' for the tool default.
        module_name: Name for the generated module; defaults to top_module.
        keep_intermediates: Keep the .ir and .opt.ir artifacts for provenance.
        run_lint: Lint the generated Verilog before returning success.
        use_system_verilog: Emit SystemVerilog. Leave False — the Yosys
            synthesis path downstream expects Verilog.
        stop_after: Stage to stop after: 'interpret' (type-check and run the
            #[test] blocks only — the fastest way to find out whether DSLX is
            valid), 'ir', 'opt' (includes the area/delay estimate), 'codegen'
            or 'lint' (the default: the whole flow).
        from_ir: Enter the flow at an existing IR file instead of compiling
            DSLX. An '.opt.ir' — this flow's own optimized artifact — enters at
            codegen; any other IR is optimized first.
    """
    workspace = get_workspace_path()
    result = run_flow(
        dslx_file=dslx_file or None,
        top_module=top_module or None,
        generator=generator,
        pipeline_stages=pipeline_stages,
        clock_period_ps=clock_period_ps,
        delay_model=delay_model,
        module_name=module_name,
        keep_intermediates=keep_intermediates,
        run_lint=run_lint,
        use_system_verilog=use_system_verilog,
        stop_after=stop_after,
        from_ir=from_ir or None,
        cwd=workspace,
    )
    return json.dumps(result, indent=2)
