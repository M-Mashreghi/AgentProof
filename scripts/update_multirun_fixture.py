"""Regenerate the frozen multi-run regression fixture.

Run only when a reliability change is intentional, and explain it in the commit:

    python scripts/update_multirun_fixture.py
"""

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from agentproof.reliability.regression_fixture import fixture_snapshot  # noqa: E402
from tests.regression.multirun_study import FIXTURE_PATH, run_fixture_study  # noqa: E402


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = fixture_snapshot(run_fixture_study(Path(tmp)))
    FIXTURE_PATH.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {FIXTURE_PATH.relative_to(ROOT)} ({snapshot['n_runs']} runs)")


if __name__ == "__main__":
    main()
