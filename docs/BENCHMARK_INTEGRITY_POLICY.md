# Benchmark Integrity Policy

Do not:
- expose hidden test answers;
- persist gold labels in agent-visible cache;
- retrieve public solutions during test;
- reuse successful test trajectories as memory;
- mutate graders silently;
- redistribute protected traces.

Cross-version comparisons must be labeled. Grader changes create a new evaluation version.

## Agent-visible input vs hidden grader state

Agent-visible task files must not contain canonical expected answers, gold labels,
or grader-only state.

For local fixtures, repository storage may contain separate gold files for
deterministic testing, but the agent adapter receives only the configured
`task_source`. The grader receives the separate `grader_source`.

This separation is enforced by the release validator for configured JSONL task
sources.

## Quality audit (Task 6.10)

Every reported study should include `grading.audit.audit_benchmark` output: infrastructure
errors, ambiguous outcomes, invalid tasks, reset failures, grader quality status, and
verified-subset status stay visible next to agent metrics.

## Access-tiered benchmarks (Task 7.8)

Gated or private benchmark tasks (e.g. ALE-style long-horizon tasks) load only when the
benchmark config sets `requirements.access_granted`, and their traces are never publishable:
`agentproof.benchmarks.ale.assert_publishable` raises `PublicationError` for any non-public
tier, and the run's `grading_details.publishable` flag records the tier for exporters.

## Generated task families (Task 7.12)

Generated benchmarks are pinned by family id, family version and seed; their gold is computed,
independently verified and audited before files are written, and near-duplicates of existing
public corpora are rejected to limit contamination. Gold stays in a separate grader-only file.

## Release audit (Task 8.12)

`agentproof release-audit` blocks a public release when gold keys appear in
agent-visible task sources, gated dataset files (e.g. GAIA) are committed, private
trace/benchmark paths are tracked, or credential shapes are present. Fake test
credentials must be explicitly marked `release-audit: allow-fake-secret`.
