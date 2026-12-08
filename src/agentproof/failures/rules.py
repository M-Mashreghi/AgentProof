"""Rule-based failure diagnostics (Task 5.2).

Detects observable failure patterns in a trajectory and turns them into a
``FailureLabel`` (source ``rule``, version ``RULES_VERSION``). Rules only read
the recorded trajectory and outcome class; they never see gold answers.

Rules (each finding cites event ids):

* ``tool_error`` — tool results with transport/payload errors (``timeout``,
  ``http_500``, ``rate_limit``, ``malformed_json``) → ``tool_execution_error``;
  ``invalid_args`` → ``tool_argument_error``; ``unknown_tool`` →
  ``incorrect_tool_selection``;
* ``timeout`` — subset of tool errors with ``timeout`` (reported separately);
* ``repeated_failed_action`` — the same (tool, arguments) failing at least
  ``min_repeated_failures`` times → ``excessive_looping``;
* ``loop`` — the Task 3.9 ``loop``/``retry_loop`` flags → ``excessive_looping``,
  citing repeated tool calls;
* ``premature_finalization`` — the run ended with no final output, with an
  agent crash/contract error, or right after a failed tool result with no
  later successful tool result → ``premature_termination``.

The primary category is the first matching category in ``PRIORITY``; the rest
become contributing causes. Grader/environment/ambiguous outcomes get a
``grader_environment_failure``/``ambiguous_unknown`` label instead. If no rule
fires on an agent failure the label is ``ambiguous_unknown`` with status
``needs_review``. Successful runs return no label.
"""

from __future__ import annotations

from collections import defaultdict

from agentproof.domain.base import DomainModel
from agentproof.domain.failures import (
    CategoryEvidence,
    FailureCategory,
    FailureLabel,
    LabelSource,
    LabelSourceKind,
    ReviewStatus,
)
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.domain.run_identity import RunIdentity
from agentproof.domain.trajectory import EventType, RunTrajectory
from agentproof.reliability.diagnostics import DiagnosticThresholds, diagnose

RULES_ID = "rule_diagnostics"
RULES_VERSION = 1
EXECUTION_ERRORS = frozenset({"timeout", "http_500", "rate_limit", "malformed_json"})
CRASH_ERRORS = frozenset({"agent_crash", "agent_contract_violation"})
TOOL_ERROR_CATEGORY = {
    "invalid_args": FailureCategory.TOOL_ARGUMENT_ERROR,
    "unknown_tool": FailureCategory.INCORRECT_TOOL_SELECTION,
    **dict.fromkeys(EXECUTION_ERRORS, FailureCategory.TOOL_EXECUTION_ERROR),
}
PRIORITY: tuple[FailureCategory, ...] = (
    FailureCategory.EXCESSIVE_LOOPING,
    FailureCategory.PREMATURE_TERMINATION,
    FailureCategory.TOOL_ARGUMENT_ERROR,
    FailureCategory.INCORRECT_TOOL_SELECTION,
    FailureCategory.TOOL_EXECUTION_ERROR,
)


class RuleFinding(DomainModel):
    rule: str
    category: FailureCategory
    event_ids: tuple[int, ...]
    detail: str = ""


class RuleConfig(DomainModel):
    version: int = RULES_VERSION
    min_repeated_failures: int = 2
    thresholds: DiagnosticThresholds = DiagnosticThresholds()


def find_patterns(trajectory: RunTrajectory, config: RuleConfig | None = None) -> list[RuleFinding]:
    cfg = config or RuleConfig()
    events = trajectory.events
    findings: list[RuleFinding] = []
    calls = {e.tool_call_id: e for e in events if e.event_type is EventType.TOOL_CALL}
    results = [e for e in events if e.event_type is EventType.TOOL_RESULT]

    by_category: dict[FailureCategory, list[int]] = defaultdict(list)
    timeouts: list[int] = []
    failures_by_action: dict[tuple[str | None, str | None], list[int]] = defaultdict(list)
    for r in results:
        if r.error_type is None:
            continue
        category = TOOL_ERROR_CATEGORY.get(r.error_type)
        if category is not None:
            by_category[category].append(r.event_index)
        if r.error_type == "timeout":
            timeouts.append(r.event_index)
        call = calls.get(r.tool_call_id)
        if call is not None:
            failures_by_action[(call.tool_name, call.args_hash)].append(call.event_index)
    for category, ids in by_category.items():
        findings.append(RuleFinding(rule="tool_error", category=category, event_ids=tuple(ids)))
    if timeouts:
        findings.append(
            RuleFinding(
                rule="timeout",
                category=FailureCategory.TOOL_EXECUTION_ERROR,
                event_ids=tuple(timeouts),
            )
        )

    repeated = sorted(
        i
        for ids in failures_by_action.values()
        if len(ids) >= cfg.min_repeated_failures
        for i in ids
    )
    if repeated:
        findings.append(
            RuleFinding(
                rule="repeated_failed_action",
                category=FailureCategory.EXCESSIVE_LOOPING,
                event_ids=tuple(repeated),
            )
        )

    diag = diagnose(trajectory, cfg.thresholds)
    if {"loop", "retry_loop"} & set(diag.flags):
        seen: set[tuple[str | None, str | None]] = set()
        dup = []
        for e in events:
            if e.event_type is EventType.TOOL_CALL:
                key = (e.tool_name, e.args_hash)
                if key in seen:
                    dup.append(e.event_index)
                seen.add(key)
        retry_ids = [e.event_index for e in events if e.event_type is EventType.RETRY]
        loop_ids = tuple(sorted(set(dup + retry_ids))) or tuple(
            c.event_index for c in calls.values()
        )
        if loop_ids:
            findings.append(
                RuleFinding(
                    rule="loop",
                    category=FailureCategory.EXCESSIVE_LOOPING,
                    event_ids=loop_ids,
                    detail=",".join(diag.flags),
                )
            )

    crash = [
        e.event_index
        for e in events
        if e.event_type is EventType.ERROR and e.error_type in CRASH_ERRORS
    ]
    last_result = results[-1] if results else None
    ended_after_error = last_result is not None and last_result.error_type is not None
    termination = [e.event_index for e in events if e.event_type is EventType.TERMINATION]
    if crash:
        findings.append(
            RuleFinding(
                rule="premature_finalization",
                category=FailureCategory.PREMATURE_TERMINATION,
                event_ids=tuple(crash + termination),
                detail="agent crash or contract violation",
            )
        )
    elif trajectory.final_output is None and termination:
        findings.append(
            RuleFinding(
                rule="premature_finalization",
                category=FailureCategory.PREMATURE_TERMINATION,
                event_ids=tuple(termination),
                detail="no final output",
            )
        )
    elif ended_after_error and last_result is not None:
        findings.append(
            RuleFinding(
                rule="premature_finalization",
                category=FailureCategory.PREMATURE_TERMINATION,
                event_ids=(last_result.event_index, *termination),
                detail="finalized right after a failed tool result",
            )
        )
    return findings


def _merge(findings: list[RuleFinding], category: FailureCategory) -> CategoryEvidence:
    ids = sorted({i for f in findings if f.category is category for i in f.event_ids})
    rules = sorted({f.rule for f in findings if f.category is category})
    return CategoryEvidence(category=category, event_ids=tuple(ids), rationale="+".join(rules))


def label_failure(
    identity: RunIdentity,
    trajectory: RunTrajectory,
    outcome: GraderOutcome,
    config: RuleConfig | None = None,
) -> FailureLabel | None:
    cfg = config or RuleConfig()
    if outcome.outcome is OutcomeClass.AGENT_SUCCESS:
        return None
    source = LabelSource(kind=LabelSourceKind.RULE, source_id=RULES_ID, version=cfg.version)

    def make(
        primary: CategoryEvidence,
        contributing: tuple[CategoryEvidence, ...] = (),
        status: ReviewStatus = ReviewStatus.AUTOMATIC,
    ) -> FailureLabel:
        return FailureLabel(
            run_id=identity.run_id,
            identity=identity,
            grader_id=outcome.grader_id,
            grader_version=outcome.grader_version,
            outcome=outcome.outcome,
            primary=primary,
            contributing=contributing,
            source=source,
            review_status=status,
        )

    if outcome.outcome is not OutcomeClass.AGENT_FAILURE:
        errors = tuple(e.event_index for e in trajectory.events if e.event_type is EventType.ERROR)
        if outcome.outcome is OutcomeClass.AMBIGUOUS or not errors:
            primary = CategoryEvidence(
                category=FailureCategory.AMBIGUOUS_UNKNOWN,
                event_ids=errors,
                rationale=outcome.outcome.value,
            )
            return make(primary, status=ReviewStatus.NEEDS_REVIEW)
        primary = CategoryEvidence(
            category=FailureCategory.GRADER_ENVIRONMENT_FAILURE,
            event_ids=errors,
            rationale=outcome.outcome.value,
        )
        return make(primary)

    findings = find_patterns(trajectory, cfg)
    found = [c for c in PRIORITY if any(f.category is c for f in findings)]
    if not found:
        primary = CategoryEvidence(
            category=FailureCategory.AMBIGUOUS_UNKNOWN, rationale="no rule matched"
        )
        return make(primary, status=ReviewStatus.NEEDS_REVIEW)
    return make(_merge(findings, found[0]), tuple(_merge(findings, c) for c in found[1:]))
