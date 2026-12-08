import json

from agentproof.dashboard.redact import find_secrets, scrub
from agentproof.dashboard.views.failures import failure_detail, failure_rows
from agentproof.domain import GraderOutcome, RunIdentity, TaskRef
from agentproof.domain.failures import FailureCategory
from agentproof.domain.grading import OutcomeClass
from agentproof.domain.trajectory import EventType
from agentproof.failures.review import ReviewerDecision, ReviewLedger
from agentproof.failures.rules import label_failure
from agentproof.trajectories import ManualClock, TrajectoryRecorder

IDENTITY = RunIdentity(
    task=TaskRef(benchmark_id="b", benchmark_version=1, task_id="t", task_version=1),
    environment_hash="a" * 64,
    agent_unit_hash="b" * 64,
    seed=1,
)
SECRET = "sk-" + "A1b2C3d4E5f6G7h8I9j0"  # release-audit: allow-fake-secret
LEAKY_REASON = f"mismatch; api_key={SECRET}"  # release-audit: allow-fake-secret


def outcome(cls, reason="wrong value"):
    return GraderOutcome.build(
        cls,
        task_id="t",
        run_id=IDENTITY.run_id,
        grader_id="g",
        grader_version=2,
        reason=reason,
        mismatched_fields=("value",) if cls is OutcomeClass.AGENT_FAILURE else (),
    )


def traj():
    rec = TrajectoryRecorder(IDENTITY.run_id, "t", "v1", ManualClock())
    rec.record(EventType.TOOL_CALL, tool_name="calc", tool_call_id="c0")
    rec.record(EventType.TOOL_RESULT, tool_name="calc", tool_call_id="c0", error_type="timeout")
    return rec.finish({"value": 1})


def test_agent_failure_shows_label_evidence_and_scrubbed_reason():
    detail = failure_detail(IDENTITY, traj(), outcome(OutcomeClass.AGENT_FAILURE, LEAKY_REASON))
    assert detail.attribution == "agent"
    assert detail.outcome["mismatched_fields"] == ["value"]
    assert SECRET not in json.dumps(detail.model_dump(mode="json"))
    assert detail.label is not None and detail.label["source"] == "rule"
    cited = {i for c in detail.label["categories"] for i in c["evidence_events"]}
    assert cited and all(e["evidence"] == (e["event_index"] in cited) for e in detail.events)
    assert detail.review == {"status": "no review ledger"}


def test_grader_and_environment_errors_are_not_labelled_as_agent_failures():
    for cls, who in (
        (OutcomeClass.GRADER_ERROR, "grader"),
        (OutcomeClass.ENVIRONMENT_ERROR, "environment"),
    ):
        detail = failure_detail(IDENTITY, traj(), outcome(cls, "infra"))
        assert detail.attribution == who and detail.label is None


def test_review_state_from_ledger():
    ledger = ReviewLedger()
    label = label_failure(IDENTITY, traj(), outcome(OutcomeClass.AGENT_FAILURE))
    item = ledger.open_failure_review(label)
    open_state = failure_detail(IDENTITY, traj(), outcome(OutcomeClass.AGENT_FAILURE), ledger)
    assert open_state.review["items"][0]["status"] == "open"
    for r in ("r1", "r2"):
        ledger.record(
            ReviewerDecision(
                item_id=item.item_id,
                reviewer_id=r,
                blinded=True,
                category=FailureCategory.TOOL_EXECUTION_ERROR,
                event_ids=(1,),
            )
        )
    ledger.adjudicate(item.item_id)
    done = failure_detail(IDENTITY, traj(), outcome(OutcomeClass.AGENT_FAILURE), ledger)
    (state,) = done.review["items"]
    assert state["status"] == "adjudicated" and state["verdict"] == "tool_execution_error"
    assert state["agreement"] == 1.0


def test_failure_rows_skip_successes():
    rows = failure_rows(
        [
            (IDENTITY, traj(), outcome(OutcomeClass.AGENT_FAILURE)),
            (
                IDENTITY,
                traj(),
                GraderOutcome.build(
                    OutcomeClass.AGENT_SUCCESS,
                    task_id="t",
                    run_id=IDENTITY.run_id,
                    grader_id="g",
                    grader_version=2,
                ),
            ),
        ]
    )
    assert len(rows) == 1 and rows[0]["primary_category"] is not None


def test_scrub_patterns():
    # release-audit markers: these are deliberately fake credential shapes.
    bearer = "Bearer abcdefghijklmnop123"  # release-audit: allow-fake-secret
    aws = "AKIA1234567890ABCDEF"  # release-audit: allow-fake-secret
    pwd = "password: hunter2"  # release-audit: allow-fake-secret
    text = f"{bearer} and {SECRET} and {aws} {pwd}"
    clean = scrub(text)
    assert not find_secrets(clean) and "hunter2" not in clean and SECRET not in clean
    assert scrub("plain reason") == "plain reason"
