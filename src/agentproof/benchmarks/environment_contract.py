"""Environment reset / snapshot contract checks.

``verify_environment_reset`` checks that an adapter's ``reset_environment``
really yields clean, independent environments:

* ``fresh_instance`` — every reset returns a new object;
* ``deterministic_reset`` — the same seed gives the same state hash (required
  when the adapter declares ``deterministic_reset``);
* ``exercise_changes_state`` — the supplied exercise is observable in state;
* ``no_shared_state`` — exercising one environment leaves another untouched;
* ``clean_after_use`` — a reset after use returns the clean state;
* ``snapshot_is_json`` / ``snapshot_has_no_gold`` — snapshots are canonical JSON
  without grader-only keys.

``environment_hash`` gives the optional pinned environment hash recorded in
run identities (requires ``environment_snapshot``).
"""

from __future__ import annotations

from collections.abc import Callable

from agentproof.benchmarks.base import BenchmarkAdapter, Capability, Environment
from agentproof.domain.base import DomainModel, Identifier, canonical_json
from agentproof.domain.benchmark import find_gold_keys

Exercise = Callable[[Environment], None]


class ResetCheck(DomainModel):
    name: Identifier
    passed: bool
    detail: str = ""


class ResetReport(DomainModel):
    adapter_id: Identifier
    task_id: Identifier
    seed: int
    clean_hash: str
    checks: tuple[ResetCheck, ...]

    @property
    def ok(self) -> bool:
        return all(c.passed for c in self.checks)

    def failures(self) -> list[str]:
        return [f"{c.name}: {c.detail}" for c in self.checks if not c.passed]


def environment_hash(adapter: BenchmarkAdapter, task_id: str, seed: int) -> str:
    adapter.require(Capability.ENVIRONMENT_SNAPSHOT)
    return adapter.reset_environment(task_id, seed).state_hash()


def default_exercise(env: Environment) -> None:
    """Call every tool once with empty arguments; errors are fine, the call is the point."""
    for spec in env.tool_specs():
        try:
            env.call_tool(spec.name, {})
        except ValueError:
            pass


def verify_environment_reset(
    adapter: BenchmarkAdapter,
    task_id: str,
    seed: int,
    exercise: Exercise | None = None,
) -> ResetReport:
    exercise = exercise or default_exercise
    checks: list[ResetCheck] = []

    def check(name: str, passed: bool, detail: str = "") -> None:
        checks.append(ResetCheck(name=name, passed=passed, detail="" if passed else detail))

    first = adapter.reset_environment(task_id, seed)
    second = adapter.reset_environment(task_id, seed)
    clean = first.state_hash()
    check("fresh_instance", first is not second, "reset returned the same environment object")

    same = clean == second.state_hash()
    deterministic = adapter.supports(Capability.DETERMINISTIC_RESET)
    check(
        "deterministic_reset",
        same or not deterministic,
        "same seed produced different state although deterministic_reset is declared",
    )

    snapshot = first.state_snapshot()
    try:
        canonical_json(snapshot)
        check("snapshot_is_json", True)
    except (TypeError, ValueError) as exc:
        check("snapshot_is_json", False, str(exc))
    leaked = find_gold_keys(snapshot)
    check("snapshot_has_no_gold", not leaked, f"grader-only keys in snapshot: {leaked}")

    second_before = second.state_hash()
    exercise(first)
    used = first.state_hash()
    has_tools = bool(first.tool_specs())
    check(
        "exercise_changes_state",
        used != clean or not has_tools,
        "tool calls are not visible in the environment state",
    )
    check(
        "no_shared_state",
        second.state_hash() == second_before,
        "using one environment changed another environment's state",
    )
    third = adapter.reset_environment(task_id, seed).state_hash()
    if deterministic:
        clean_again = third == clean
    else:  # without deterministic reset we can only require that usage did not carry over
        clean_again = third != used or not has_tools
    check("clean_after_use", clean_again, "reset after use did not return the clean state")
    return ResetReport(
        adapter_id=adapter.adapter_id,
        task_id=task_id,
        seed=seed,
        clean_hash=clean,
        checks=tuple(checks),
    )
