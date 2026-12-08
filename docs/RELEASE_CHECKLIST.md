# Public Release Checklist

- [ ] Choose/confirm repository software license.
- [ ] Confirm benchmark/data licenses and redistribution rules.
- [ ] Remove credentials, private traces, and hidden answers.
- [ ] Run `python scripts/validate_project.py`.
- [ ] Run `ruff check .`.
- [ ] Run `python -m pytest`.
- [ ] Run API-free fixture evaluation.
- [ ] Pin benchmark, harness, environment, model, scaffold, tool, and grader versions.
- [ ] Version pricing tables used for cost claims.
- [ ] Separate grader/environment errors from agent failures.
- [ ] Report task/run counts and uncertainty.
- [ ] Keep safety separately visible.
- [ ] Report recovery gains with cost/latency overhead.
- [ ] Keep negative/null findings and limitations.
## V2 release-gate checks

- [ ] Golden regression set is versioned and reviewed.
- [ ] Baseline and candidate use compatible task/environment/grader versions.
- [ ] Release-gate policy is versioned.
- [ ] Unknown metrics do not silently pass blocking rules.
- [ ] MCP negative tests target only owned/local test servers.
- [ ] OTLP trace payloads are redacted before public artifacts.
- [ ] Incident-derived cases are privacy-reviewed and minimized.
- [ ] PR report distinguishes candidate regression from evaluation infrastructure failure.


## Release audit (Task 8.12)

Run `agentproof release-audit` from the repository root. It scans tracked files
only (`git ls-files`) and exits `4` on any blocking finding:

| Check | Blocks on |
|---|---|
| `secrets` | credential shapes (`dashboard.redact.SECRET_PATTERNS`); intentionally fake test values must carry `release-audit: allow-fake-secret` on the same line |
| `hidden_answers` | gold keys in agent-visible task sources; committed files of gated datasets (`requirements.external_dataset`, e.g. GAIA) |
| `private_data` | tracked files under `private_benchmarks/`, `private_traces/`, `data/runs/`, `data/demo/`, or `.env*` (except `.env.example`) |
| `private_traces` | trace JSON under `examples/` that is not named or declared as a synthetic fixture |
| `license` | no repository `LICENSE` file (warns when `pyproject.toml` names none) |
| `screenshots` | images not listed in `docs/SCREENSHOTS.md` with provenance |
| `release_hygiene` | `pyproject.toml` version differs from `agentproof.__version__` |

`measured_claims` only warns: a percentage in README/doc prose outside code
blocks must say `measured:` with a report path, or be marked illustrative /
threshold. The audit never chooses a license; the repository owner does.

## Safe tag / release procedure

1. Work from a clean, up-to-date `main` (`git status` clean, `git pull --ff-only`).
2. CI on that exact commit is green (tests, validation, reproduction).
3. `agentproof release-audit` passes (no blocking findings) and every warning is reviewed.
4. Bump the version in `pyproject.toml` and `src/agentproof/__init__.py` together in a
   dedicated commit.
5. Create an **annotated** tag: `git tag -a vX.Y.Z -m "AgentProof vX.Y.Z"`, then
   `git push origin vX.Y.Z`.
6. Never move, delete-and-recreate, or force-push a published tag; fix forward with a new
   patch version.
7. Release notes cite measured results only from committed `reports/` artifacts, state
   task/run counts and uncertainty, and attach no private traces, gated benchmark data,
   or credentials.
