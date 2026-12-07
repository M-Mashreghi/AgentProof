# Run Artifacts & Repository Validation

## Immutable run layout (Task 1.12) — `src/agentproof/runs/artifacts.py`

```text
reports/runs/<study_id>/<run_id>/
    <name>.json        # canonical JSON artifacts (identity, trajectory, grade, cost, ...)
    manifest.json      # sha256 per artifact, code commit, created_at, manifest hash
```

- `ArtifactRegistry.write_run` stages the run in a temporary directory, writes canonical
  JSON, makes files read-only, then renames atomically. A run id is written once;
  writing it again raises `ArtifactError`.
- `load`/`load_manifest` re-hash every file and reject modified, added, or missing files
  and hand-edited manifests. Reporting reads artifacts only through `load`.
- `verify_all` lists integrity problems across all recorded runs (including leftover
  staging directories).

## Repository validator

`python scripts/validate_project.py` (run in CI) performs file-level checks and, via
`agentproof.workflow.repository`, typed checks:

- every config in `configs/<kind>/` loads with the typed loader; research studies resolve
  their references;
- each enabled benchmark's task source and grader source align: unique task ids, one
  gold record per task with matching `task_version`, no orphan gold records;
- `docs/TASKS.md` and `docs/PROJECT_PHASES_AND_TASKS.md` agree on task status;
- recorded run artifacts under `reports/runs/` pass integrity checks.
