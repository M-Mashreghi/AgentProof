# Multi-Run Protocol

Run each task K times.

Report:
- pass@1
- pass@k capability
- all-k / repeated-success reliability
- outcome consistency
- resource variance
- trajectory diagnostics

Development defaults: K=3 smoke, K=5 reliability development, larger K when budget allows.

High pass@k can coexist with poor all-k reliability.

## Study builder (Task 3.1)

`agentproof.evaluation.study.RepeatedRunStudy` expands tasks × conditions × K into
`RunRequest`s. Each repeat has its own `SeedPlan` seed (task + repeat index), and every
condition of a task shares the same K seeds, so conditions are matched on inputs and can
be compared pairwise. Requests carry ids, seeds, and conditions only — never outputs —
and `plan_hash()` fingerprints the plan for pre-registration.
