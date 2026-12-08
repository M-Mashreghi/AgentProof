import json
import random
from pathlib import Path

import pytest

from agentproof.benchmarks import RunSubmission, create_adapter
from agentproof.benchmarks.generator import (
    ArithmeticChainFamily,
    InventoryLookupFamily,
    audit_generated,
    generate_family,
    jaccard,
    write_generated,
)
from agentproof.config.models import BenchmarkConfig
from agentproof.domain import find_gold_keys
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import RunTrajectory


@pytest.mark.parametrize("family", [ArithmeticChainFamily(), InventoryLookupFamily()])
def test_generation_is_seeded_and_audited(family):
    a = generate_family(family, 40, seed=7)
    b = generate_family(family, 40, seed=7)
    c = generate_family(family, 40, seed=8)
    assert a == b and a.tasks != c.tasks
    audit = audit_generated(family, a)
    assert audit.passed, [x for x in audit.checks if not x.passed]
    assert len({t.params_hash for t in a.tasks}) == 40


def test_independent_verifier_and_exact_gold():
    fam = ArithmeticChainFamily()
    params = {"start": 10, "steps": [["add", 5], ["mul", 3], ["sub", 4]]}
    assert fam.solve(params) == 41 and fam.verify(params, 41) and not fam.verify(params, 40)
    inv = InventoryLookupFamily()
    p = inv.sample_params(random.Random(1))
    assert inv.verify(p, inv.solve(p)) and not inv.verify(p, inv.solve(p) + 1)


def test_near_duplicates_of_existing_corpus_are_rejected():
    fam = ArithmeticChainFamily()
    first = generate_family(fam, 5, seed=1)
    again = generate_family(
        fam, 5, seed=1, existing=[t.instruction for t in first.tasks], near_dup_threshold=0.99
    )
    assert again.report.near_duplicates_rejected >= 5
    assert not {t.instruction for t in again.tasks} & {t.instruction for t in first.tasks}
    assert jaccard("a b c", "a b c") == 1.0 and jaccard("a b", "c d") == 0.0


def test_audit_catches_broken_families():
    class Broken(ArithmeticChainFamily):
        family_id = "broken"

        def render(self, params):
            return super().render(params) + f" (answer: {self.solve(params)})"

    class Constant(ArithmeticChainFamily):
        family_id = "constant"

        def solve(self, params):
            return 1

        def verify(self, params, answer):
            return answer == 1

    fam = Broken()
    leaky = audit_generated(fam, generate_family(fam, 20, seed=0))
    assert not next(c for c in leaky.checks if c.name == "no_gold_in_instruction").passed
    const = Constant()
    guessable = audit_generated(const, generate_family(const, 20, seed=0))
    assert not next(c for c in guessable.checks if c.name == "answer_not_guessable").passed
    with pytest.raises(ValueError, match="failed audit"):
        write_generated(generate_family(const, 20, seed=0), guessable, Path("/nonexistent"))


def test_written_set_loads_in_custom_adapter_and_grades_exactly(tmp_path):
    fam = ArithmeticChainFamily()
    gen = generate_family(fam, 10, seed=3)
    manifest = write_generated(gen, audit_generated(fam, gen), tmp_path / "gen")
    tasks = [json.loads(x) for x in (tmp_path / "gen/tasks.jsonl").read_text().splitlines()]
    assert all(not find_gold_keys(t) for t in tasks)
    assert json.loads(manifest.read_text())["report"]["seed"] == 3
    config = BenchmarkConfig(
        benchmark_id="generated_arith",
        benchmark_version=1,
        adapter="jsonl",
        task_source="gen/tasks.jsonl",
        grader_source="gen/gold.jsonl",
    )
    adapter = create_adapter(config, root=tmp_path)
    task = gen.tasks[0]
    ref = adapter.load_task(task.task_id)
    traj = RunTrajectory(
        run_id="r",
        task_id=task.task_id,
        agent_version="v",
        started_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-01T00:00:00Z",
    )

    def grade(value):
        return adapter.grade(
            RunSubmission(
                run_id="r",
                task=ref,
                final_output={"value": value},
                trajectory=traj,
                final_environment_hash="0" * 64,
            )
        )

    assert grade(task.answer).outcome is OutcomeClass.AGENT_SUCCESS
    assert grade(task.answer + 1).outcome is OutcomeClass.AGENT_FAILURE
