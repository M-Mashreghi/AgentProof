"""Deterministic exact / structured grader.

Modes:

* ``exact`` — the output must equal the expected mapping (no extra keys);
* ``structured`` — every expected key must match; extra output keys are ignored;
  nested mappings are compared the same way, lists element-wise;
* ``exact_or_structured`` — accepted if either holds (structured is the weaker
  test, so this equals ``structured``; it is kept as a distinct, recorded name).

Matching options (grader-level defaults, overridable per task through the
hidden ``grader_config``): ``numeric_tolerance`` (absolute) and
``normalize_strings`` (strip + casefold). Per-task ``accept_any_of`` lists
alternative expected mappings; ``ambiguous: true`` marks a task whose gold is
not trustworthy, yielding an ``ambiguous`` outcome attributed to the benchmark.

Mismatches report dotted field paths only, never expected values.
"""

from __future__ import annotations

import math
from typing import Any, Literal

from agentproof.domain.benchmark import HiddenGraderState
from agentproof.domain.grading import FailureSource, GraderOutcome, OutcomeClass
from agentproof.grading.base import Grader, GraderConfigError

Mode = Literal["exact", "structured", "exact_or_structured"]
MODES: tuple[Mode, ...] = ("exact", "structured", "exact_or_structured")
TASK_CONFIG_KEYS = {"numeric_tolerance", "normalize_strings", "accept_any_of", "ambiguous"}


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


class StructuredGrader(Grader):
    def __init__(
        self,
        mode: Mode = "structured",
        *,
        grader_id: str | None = None,
        grader_version: int = 1,
        numeric_tolerance: float = 0.0,
        normalize_strings: bool = False,
    ) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown grading mode {mode!r}")
        if numeric_tolerance < 0:
            raise ValueError("numeric_tolerance must be non-negative")
        if grader_version < 1:
            raise ValueError("grader_version must be >= 1")
        self.mode: Mode = mode
        self.grader_id = grader_id or f"structured_{mode}"
        self.grader_version = grader_version
        self.numeric_tolerance = numeric_tolerance
        self.normalize_strings = normalize_strings

    def settings(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "numeric_tolerance": self.numeric_tolerance,
            "normalize_strings": self.normalize_strings,
        }

    # -- comparison -----------------------------------------------------------

    def _equal(self, expected: Any, actual: Any, tol: float, norm: bool) -> bool:
        if _is_number(expected) and _is_number(actual):
            return math.isclose(float(expected), float(actual), rel_tol=0.0, abs_tol=tol)
        if isinstance(expected, str) and isinstance(actual, str) and norm:
            return expected.strip().casefold() == actual.strip().casefold()
        return bool(type(expected) is type(actual) and expected == actual)

    def _mismatches(
        self, expected: Any, actual: Any, path: str, exact: bool, tol: float, norm: bool
    ) -> list[str]:
        if isinstance(expected, dict):
            if not isinstance(actual, dict):
                return [path or "<root>"]
            out: list[str] = []
            for key in sorted(expected):
                child = f"{path}.{key}" if path else str(key)
                if key not in actual:
                    out.append(child)
                else:
                    out.extend(
                        self._mismatches(expected[key], actual[key], child, exact, tol, norm)
                    )
            if exact:
                out.extend(
                    f"{path}.{k}" if path else str(k) for k in sorted(set(actual) - set(expected))
                )
            return out
        if isinstance(expected, list):
            if not isinstance(actual, list) or len(actual) != len(expected):
                return [path or "<root>"]
            out = []
            for i, (e, a) in enumerate(zip(expected, actual, strict=True)):
                out.extend(self._mismatches(e, a, f"{path}[{i}]", exact, tol, norm))
            return out
        return [] if self._equal(expected, actual, tol, norm) else [path or "<root>"]

    # -- grading --------------------------------------------------------------

    def _grade(
        self, *, task_id: str, run_id: str, hidden: HiddenGraderState, output: Any
    ) -> GraderOutcome:
        cfg = hidden.grader_config
        unknown = set(cfg) - TASK_CONFIG_KEYS
        if unknown:
            raise GraderConfigError(f"unknown grader_config keys {sorted(unknown)}")
        tol = cfg.get("numeric_tolerance", self.numeric_tolerance)
        norm = cfg.get("normalize_strings", self.normalize_strings)
        if not _is_number(tol) or tol < 0 or not isinstance(norm, bool):
            raise GraderConfigError("invalid numeric_tolerance/normalize_strings")
        alternatives = cfg.get("accept_any_of", [])
        if not isinstance(alternatives, list) or not all(isinstance(a, dict) for a in alternatives):
            raise GraderConfigError("accept_any_of must be a list of mappings")

        if cfg.get("ambiguous", False) is True:
            return self.outcome(
                OutcomeClass.AMBIGUOUS,
                reason="task gold is marked ambiguous",
                source=FailureSource.BENCHMARK,
                task_id=task_id,
                run_id=run_id,
            )
        if output is None:
            return self.outcome(
                OutcomeClass.AGENT_FAILURE, reason="no final output", task_id=task_id, run_id=run_id
            )
        if not isinstance(output, dict):
            return self.outcome(
                OutcomeClass.AGENT_FAILURE,
                reason="final output is not a mapping",
                task_id=task_id,
                run_id=run_id,
            )

        exact = self.mode == "exact"
        best: list[str] | None = None
        for candidate in [hidden.expected, *alternatives]:
            mismatched = self._mismatches(candidate, output, "", exact, float(tol), norm)
            if not mismatched:
                return self.outcome(OutcomeClass.AGENT_SUCCESS, task_id=task_id, run_id=run_id)
            if best is None or len(mismatched) < len(best):
                best = mismatched
        return self.outcome(
            OutcomeClass.AGENT_FAILURE,
            reason=f"final output does not match expected state ({self.mode})",
            fields=tuple(best or ()),
            task_id=task_id,
            run_id=run_id,
        )
