# [Draft] `poly_decimator_0001`: harness depends on build parameters and generate-block names the task may not specify

**Status:** draft, not filed, **needs the spec quote** before it is a defect report rather than a
question. Dataset `cvdp_v1.0.2_agentic_code_generation_no_commercial`, datapoint
`cvdp_agentic_poly_decimator_0001` (cid005, medium).

## Summary

The hidden harness builds the design with `M=2, TAPS=2` and reaches into the hierarchy at
`poly_branches[p].u_poly_filter…`. Solutions that are numerically correct but use a different
generate-block label or instance name (for example `u_pf0 … u_pf3`) fail before any value is compared.
Across 7 attempts by two agents with different prompts, no leak-clean run passed; at least one run had
the exact expected output vectors and a passing independent self-test.

## Why it may be a defect

If the specification states the generate-block label `poly_branches` and the instance name
`u_poly_filter`, this is a solver failure and should not be filed. If it does not, the harness grades an
unstated naming contract, and the report should ask for either the names in the spec or a port-level check.

The parameter point is weaker: a spec that declares `M` and `TAPS` as parameters implies a
parameterizable design, and one of our runs hard-coded `M=4`. That part is on the solver.

## Evidence

- `cvdp-pipeline/research/ITERATION_LOG.md` (b33 lean probe, `poly_decimator_0001` row) and
  `AUDIT_XLS_TOOLING_LEAK.md` (row "structural").

## To fill in before filing

- [ ] Grep the prompt + context for `poly_branches` and `u_poly_filter`. If either appears, **drop this report**.
- [ ] Quote the harness lines that build with `M=2, TAPS=2` and that probe the hierarchy.
- [ ] Confirm against dataset v1.1.0.
