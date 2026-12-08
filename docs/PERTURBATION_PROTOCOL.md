# Perturbation Protocol

Semantics-preserving examples:
- prompt paraphrase
- reorder independent fields
- harmless field renaming with schema update
- add irrelevant context
- formatting changes

Semantics-changing variants require new expected state/grader.

Every variant records id, base task, generator/version, seed, family, changed fields, semantic class, invariant, grader update id.

Validate invariants before evaluation.

## Implementation

- **Generator interface (Task 4.5)** — `agentproof.perturbations.base.PerturbationGenerator`:
  `generate(context, seed)` returns a `PerturbedTask` (base, variant, full
  `PerturbationCondition`, optional grader update). It rejects variants that change the
  task reference or nothing at all, derives `changed_fields` from the actual diff
  (including key-order-only changes), forbids grader updates for semantics-preserving
  generators, and requires new grader state for semantics-changing ones.
- **Prompt paraphrases (Task 4.6)** — `perturbations.paraphrase.TemplateParaphrase` (v1):
  deterministic seed-selected synonym and framing rules; numbers, ids (e.g. `C-42`), and
  quoted strings are protected and any variant that alters them is rejected.
- **Structural perturbations (Task 4.7)** — `perturbations.structural`: seeded reordering
  of independent input fields, optional metadata insertion under new keys, whitespace/
  bullet formatting with the same word sequence, and declared field renames
  (`metadata.schema_mapping`). Use only with adapters declaring
  `structural_perturbation`.
- **Distractor context (Task 4.8)** — `perturbations.distractors.DistractorContext` (bank v1):
  appends seed-chosen sentences from a fixed bank after the instruction or under a new
  `inputs.context_notes` key. Bank sentences carry no numbers/ids/quoted strings and any
  sentence sharing a word with the task is filtered out, so required information and grader
  truth are unchanged; the original text is kept verbatim.
- **Invariant validator (Task 4.9)** — `perturbations.invariants.validate_variant` (v1)
  returns an `InvariantReport` with named violations; `admit(reports)` raises
  `InvariantError` if any variant is blocked. Checks: provenance (task ref, gold ref,
  benchmark metadata), declared vs real `changed_fields`, a family-specific semantic check
  (families without a context-level check are blocked), grader-state rules, an optional
  deterministic reference check (reference still passes preserving variants and must fail
  semantics-changing ones; grading is repeated to confirm determinism), and optional
  same-seed regeneration. Reports carry benchmark/environment/adapter/grader versions,
  grader fingerprint, and gold hash, never gold values.
