"""The frozen deterministic multi-run study used by the regression fixture."""

from pathlib import Path

from agentproof.domain import FaultCondition, FaultKind
from agentproof.evaluation.study import BASELINE, StudyCondition
from agentproof.reliability.observations import RunObservation
from tests.conftest import run_synthetic_study

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "multirun_v1.json"
CONDITIONS = (
    BASELINE,
    StudyCondition(
        name="http500_once",
        faults=(FaultCondition(kind=FaultKind.HTTP_500, target="any_tool", seed=0),),
    ),
)


def run_fixture_study(tmp: Path) -> list[RunObservation]:
    return run_synthetic_study(tmp, k=5, conditions=CONDITIONS, base_seed=2026, study_id="mr_v1")
