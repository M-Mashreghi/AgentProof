"""Dynamic parameterized benchmark generator (Task 7.12).

Fresh, controlled task families reduce contamination risk: every task is
generated from a seeded parameter draw, its gold is *computed* (exact grader
state), and the set is audited before use.

* ``TaskFamily`` — ``sample_params(rng)``, ``render(params)`` (agent-visible
  instruction only), ``solve(params)`` (exact gold), an independent
  ``verify(params, answer)`` and a ``difficulty(params)`` level.
* ``generate_family`` — draws tasks deterministically from a seed, rejecting
  exact duplicates (same parameter hash) and near-duplicates (token Jaccard
  ≥ ``near_dup_threshold``) against the set *and* an ``existing`` corpus
  (e.g. public benchmark instructions); attempts are bounded.
* ``audit_generated`` — invariant-quality audit: gold reproducible, an
  independent verifier agrees, no gold literal leaks into the instruction,
  the most common answer is not a cheap guess (``max_answer_share``), and
  difficulty levels are spread.
* ``write_generated`` — writes separate agent-visible ``tasks.jsonl`` and
  grader-only ``gold.jsonl`` (custom-adapter compatible) plus a manifest with
  family/version/seed/params hashes.
"""

from __future__ import annotations

import json
import random
import re
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agentproof.domain.base import DomainModel, canonical_json, sha256_hex

TOKEN = re.compile(r"[a-z0-9]+")  # release-audit: allow-fake-secret


def tokens(text: str) -> set[str]:
    return set(TOKEN.findall(text.lower()))


def jaccard(a: str, b: str) -> float:
    ta, tb = tokens(a), tokens(b)
    return len(ta & tb) / len(ta | tb) if ta | tb else 1.0


class TaskFamily(ABC):
    family_id: str
    family_version: int

    @abstractmethod
    def sample_params(self, rng: random.Random) -> dict[str, Any]: ...

    @abstractmethod
    def render(self, params: dict[str, Any]) -> str: ...

    @abstractmethod
    def solve(self, params: dict[str, Any]) -> Any: ...

    @abstractmethod
    def verify(self, params: dict[str, Any], answer: Any) -> bool:
        """Independent check of an answer (different computation from ``solve``)."""

    @abstractmethod
    def difficulty(self, params: dict[str, Any]) -> int: ...


OPS = {"add": "plus", "sub": "minus", "mul": "times"}


class ArithmeticChainFamily(TaskFamily):
    """Start from a number and apply 2–5 named operations in order."""

    family_id = "arithmetic_chain"
    family_version = 1

    def sample_params(self, rng: random.Random) -> dict[str, Any]:
        steps = [[rng.choice(sorted(OPS)), rng.randint(2, 19)] for _ in range(rng.randint(2, 5))]
        return {"start": rng.randint(1, 99), "steps": steps}

    def render(self, params: dict[str, Any]) -> str:
        parts = ", then ".join(f"{OPS[op]} {n}" for op, n in params["steps"])
        return (
            f"Start with {params['start']}. Apply in order: {parts}. "
            'Reply with the final integer as {"value": <int>}.'
        )

    def solve(self, params: dict[str, Any]) -> Any:
        value = int(params["start"])
        for op, n in params["steps"]:
            value = value + n if op == "add" else value - n if op == "sub" else value * n
        return value

    def verify(self, params: dict[str, Any], answer: Any) -> bool:
        expr = str(params["start"])
        for op, n in params["steps"]:
            expr = f"({expr} {'+' if op == 'add' else '-' if op == 'sub' else '*'} {int(n)})"
        # Evaluate the parenthesised expression with a tiny shunting-free recursive parser.
        return bool(_eval(expr) == answer)

    def difficulty(self, params: dict[str, Any]) -> int:
        return len(params["steps"]) - 1  # 1..4


def _eval(expr: str) -> int:
    expr = expr.strip()
    if expr.startswith("(") and expr.endswith(")"):
        depth = 0
        for i, ch in enumerate(expr):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and i < len(expr) - 1:
                break
        else:
            expr = expr[1:-1].strip()
    depth = 0
    for i in range(len(expr) - 1, -1, -1):
        ch = expr[i]
        depth += ch == ")"
        depth -= ch == "("
        if depth == 0 and ch in "+-*" and i > 0:
            left, right = _eval(expr[:i]), _eval(expr[i + 1 :])
            return left + right if ch == "+" else left - right if ch == "-" else left * right
    return int(expr)


WAREHOUSES = ("north", "south", "east", "west", "central")
ITEMS = ("bolts", "gears", "valves", "springs", "cables", "pumps")


class InventoryLookupFamily(TaskFamily):
    """Multi-hop table lookup: total stock of one item across selected warehouses."""

    family_id = "inventory_lookup"
    family_version = 1

    def sample_params(self, rng: random.Random) -> dict[str, Any]:
        table = {w: {i: rng.randint(0, 500) for i in ITEMS} for w in WAREHOUSES}
        chosen = sorted(rng.sample(WAREHOUSES, rng.randint(1, 4)))
        return {"table": table, "item": rng.choice(ITEMS), "warehouses": chosen}

    def render(self, params: dict[str, Any]) -> str:
        rows = "; ".join(
            f"{w}: " + ", ".join(f"{i}={n}" for i, n in sorted(params["table"][w].items()))
            for w in WAREHOUSES
        )
        return (
            f"Inventory — {rows}. How many {params['item']} are stocked in total across "
            f'{", ".join(params["warehouses"])}? Reply as {{"value": <int>}}.'
        )

    def solve(self, params: dict[str, Any]) -> Any:
        return sum(params["table"][w][params["item"]] for w in params["warehouses"])

    def verify(self, params: dict[str, Any], answer: Any) -> bool:
        rendered = self.render(params)
        total = 0
        for w in params["warehouses"]:
            match = re.search(rf"{w}: [^;]*\b{params['item']}=(\d+)", rendered)
            if match is None:
                return False
            total += int(match.group(1))
        return bool(total == answer)

    def difficulty(self, params: dict[str, Any]) -> int:
        return len(params["warehouses"])


class GeneratedTask(DomainModel):
    task_id: str
    family_id: str
    family_version: int
    seed: int
    index: int
    params_hash: str
    params: dict[str, Any]
    instruction: str
    difficulty: int
    answer: Any


class GenerationReport(DomainModel):
    family_id: str
    family_version: int
    seed: int
    requested: int
    generated: int
    exact_duplicates_rejected: int
    near_duplicates_rejected: int
    attempts: int
    near_dup_threshold: float


class GeneratedSet(DomainModel):
    tasks: tuple[GeneratedTask, ...]
    report: GenerationReport


def generate_family(
    family: TaskFamily,
    n: int,
    *,
    seed: int,
    existing: Sequence[str] = (),
    near_dup_threshold: float = 0.9,
    max_attempts_factor: int = 20,
) -> GeneratedSet:
    rng = random.Random(f"{family.family_id}:{family.family_version}:{seed}")
    tasks: list[GeneratedTask] = []
    seen: set[str] = set()
    exact = near = attempts = 0
    while len(tasks) < n and attempts < n * max_attempts_factor:
        attempts += 1
        params = family.sample_params(rng)
        phash = sha256_hex(params)
        if phash in seen:
            exact += 1
            continue
        instruction = family.render(params)
        corpus = [t.instruction for t in tasks] + list(existing)
        if any(jaccard(instruction, other) >= near_dup_threshold for other in corpus):
            near += 1
            continue
        seen.add(phash)
        tasks.append(
            GeneratedTask(
                task_id=f"{family.family_id}_s{seed}_{len(tasks):04d}",
                family_id=family.family_id,
                family_version=family.family_version,
                seed=seed,
                index=len(tasks),
                params_hash=phash,
                params=params,
                instruction=instruction,
                difficulty=family.difficulty(params),
                answer=family.solve(params),
            )
        )
    if len(tasks) < n:
        raise ValueError(f"could only generate {len(tasks)}/{n} novel tasks in {attempts} draws")
    return GeneratedSet(
        tasks=tuple(tasks),
        report=GenerationReport(
            family_id=family.family_id,
            family_version=family.family_version,
            seed=seed,
            requested=n,
            generated=len(tasks),
            exact_duplicates_rejected=exact,
            near_duplicates_rejected=near,
            attempts=attempts,
            near_dup_threshold=near_dup_threshold,
        ),
    )


class AuditCheck(DomainModel):
    name: str
    passed: bool
    detail: str = ""


class GeneratedAudit(DomainModel):
    family_id: str
    checks: tuple[AuditCheck, ...]
    difficulty_counts: dict[int, int]
    max_answer_share: float

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)


def audit_generated(
    family: TaskFamily,
    generated: GeneratedSet,
    *,
    max_answer_share: float = 0.2,
    min_difficulty_levels: int = 2,
) -> GeneratedAudit:
    tasks = generated.tasks
    reproducible = [t.task_id for t in tasks if family.solve(t.params) != t.answer]
    unverified = [t.task_id for t in tasks if not family.verify(t.params, t.answer)]
    leaks = [
        t.task_id
        for t in tasks
        if re.search(rf"(?<![\d.]){re.escape(str(t.answer))}(?![\d.])", t.instruction)
        and not _answer_is_input(t)
    ]
    answers = Counter(canonical_json(t.answer) for t in tasks)
    share = answers.most_common(1)[0][1] / len(tasks) if tasks else 0.0
    levels = Counter(t.difficulty for t in tasks)
    hashes = [t.params_hash for t in tasks]
    checks = (
        AuditCheck(
            name="gold_reproducible", passed=not reproducible, detail=",".join(reproducible)
        ),
        AuditCheck(
            name="independent_verifier_agrees", passed=not unverified, detail=",".join(unverified)
        ),
        AuditCheck(name="no_gold_in_instruction", passed=not leaks, detail=",".join(leaks)),
        AuditCheck(
            name="answer_not_guessable",
            passed=share <= max_answer_share,
            detail=f"top answer share {share:.3f}",
        ),
        AuditCheck(
            name="difficulty_spread",
            passed=len(levels) >= min_difficulty_levels,
            detail=f"{len(levels)} levels",
        ),
        AuditCheck(name="unique_params", passed=len(set(hashes)) == len(hashes)),
    )
    return GeneratedAudit(
        family_id=family.family_id,
        checks=checks,
        difficulty_counts=dict(sorted(levels.items())),
        max_answer_share=share,
    )


def _answer_is_input(task: GeneratedTask) -> bool:
    """An answer that equals a visible input number (e.g. one warehouse) is not a leak."""
    values: list[Any] = []

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        else:
            values.append(v)

    walk(task.params)
    return task.answer in values


def write_generated(generated: GeneratedSet, audit: GeneratedAudit, out_dir: Path) -> Path:
    """Write agent-visible tasks, grader-only gold and a manifest; refuse failed audits."""
    if not audit.passed:
        failed = [c.name for c in audit.checks if not c.passed]
        raise ValueError(f"generated set failed audit: {failed}")
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "tasks.jsonl").open("w", encoding="utf-8") as fh:
        for t in generated.tasks:
            fh.write(
                canonical_json(
                    {
                        "task_id": t.task_id,
                        "task_version": 1,
                        "instruction": t.instruction,
                        "family": t.family_id,
                        "family_version": t.family_version,
                        "difficulty": t.difficulty,
                        "params_hash": t.params_hash,
                    }
                )
                + "\n"
            )
    with (out_dir / "gold.jsonl").open("w", encoding="utf-8") as fh:
        for t in generated.tasks:
            fh.write(
                canonical_json(
                    {"task_id": t.task_id, "task_version": 1, "expected": {"value": t.answer}}
                )
                + "\n"
            )
    manifest = {
        "report": generated.report.model_dump(mode="json"),
        "audit": audit.model_dump(mode="json"),
        "task_ids": [t.task_id for t in generated.tasks],
        "params_hashes": [t.params_hash for t in generated.tasks],
    }
    path = out_dir / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path
