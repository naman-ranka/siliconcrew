# [Draft] Under-specified conventions graded as hard requirements (`queue_0001`, `csr_using_apb_interface_0001`)

**Status:** draft, not filed. Best sent as a **question or documentation request**, not a bug: the
evidence is that diligent solvers fail consistently, and we have not quoted the harness lines that
encode the choice.

## Summary

Two problems failed in every leak-clean attempt across agents (Codex and Claude), prompts, and dates
(0 for 3 each), while the agents' self-verification and their spec-derived tests passed. In both, the
solver had to pick one reading of a detail the specification leaves open, and the hidden harness grades
one particular reading:

- **`queue_0001`** (cid003, medium): behaviour on a simultaneous read and write while empty, with
  first-word-fall-through. Our solutions present fresh data on `q_o` while `empty_o` stays asserted;
  the harness appears to expect a different combination.
- **`csr_using_apb_interface_0001`** (cid003, medium): the bit order of the interrupt status register.
  The agent's choice was internally consistent and APB-protocol compliant (SETUP/ACCESS phasing,
  `PREADY`, reset values, `PSLVERR` on write-protect all exercised).

## Ask

For each, either state the convention in the specification, or confirm that the specification already
does and point to the sentence (in which case our solver misread it, and we would like to know).

## Evidence

- `cvdp-pipeline/research/ITERATION_LOG.md`: rows for `queue` and `csr` in the iteration-2 table, and the
  cross-agent ledger ("0-for-3 across agents").
- `CVDP_FINAL_RESULTS.md` §4, "Unstated-but-graded conventions".

## To fill in before filing

- [ ] Quote the spec paragraph for each convention and the harness assertion that encodes the choice.
- [ ] Drop any problem where the spec turns out to state the convention.
- [ ] Confirm against dataset v1.1.0.
