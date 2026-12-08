from pathlib import Path

import pytest

from agentproof.domain import FaultKind
from agentproof.evaluation.study import BASELINE, StudyCondition
from agentproof.faults.transport import transport_fault
from tests.conftest import run_synthetic_study

FAULT = StudyCondition(
    name="http500", faults=(transport_fault(FaultKind.HTTP_500, target="calculator"),)
)


@pytest.fixture(scope="session")
def artifact_root(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("dash")
    run_synthetic_study(root, k=4, conditions=(BASELINE, FAULT), study_id="dash_study")
    return root
