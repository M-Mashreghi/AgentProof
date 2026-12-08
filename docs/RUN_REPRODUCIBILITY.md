# Run Reproducibility

Evaluation unit:
benchmark + task + environment + model + scaffold + system prompt + tool schema + memory/retrieval + reasoning/effort + recovery policy.

Fresh runs must not inherit hidden memory, prior final answers, prior successful trajectories, or task-specific solution caches.

Hash task version, environment hash, agent config hash, seed, perturbation, fault, and recovery ids.

Run artifacts are immutable and hash-verified: `docs/RUN_ARTIFACTS.md`.

## CI and clean-clone reproduction (Task 8.11)

`.github/workflows/ci.yml` runs on every push and pull request (Python 3.11 and 3.12, read-only
permissions, no secrets or paid APIs): dependency check, `scripts/validate_project.py`,
compile and import smoke, ruff, mypy, the reliability tests, the full suite, the deterministic
fixture pipeline (`python -m agentproof.reproduce`), and a check that the working tree stays
clean.

`python -m agentproof.reproduce` (also runnable locally) imports every module, removes
`*_API_KEY` / `*_TOKEN` / `*_SECRET` variables from its environment, runs the synthetic demo
twice into separate temporary directories and requires identical artifacts (every run id and
per-file sha256), an identical report (paths normalized) and an identical drift registry, with
no integrity errors. It prints a JSON summary and exits non-zero on any mismatch.
