"""GAIA adapter skeleton (Task 7.1).

GAIA is a gated dataset: AgentProof never downloads, bundles, or publishes it.
Users export the pinned split locally and convert it with
``split_gaia_records`` into two separate files:

* agent-visible ``task_source`` records: ``task_id``, ``instruction`` (the GAIA
  question), ``level``, optional ``file_name`` (attachment name);
* grader-only ``grader_source`` records: ``task_id``, ``task_version`` and
  ``expected: {"answer": ...}``. ``Final answer`` and ``Annotator Metadata``
  never reach the agent; any public record containing them is rejected.

The config must pin ``benchmark_version`` (the dataset revision the user
exported) and requirement ``pin_dataset_version``. Grading uses
``GaiaAnswerGrader`` — GAIA-style quasi-exact matching of the agent's
``{"answer": ...}`` output: numbers compared after removing ``$``, ``%`` and
thousands separators; comma/semicolon lists compared element-wise; strings
compared after lower-casing and removing whitespace and punctuation.

Attachments are served read-only through a ``read_attachment`` tool from a
local directory; the environment is fresh per run. The bundled
``examples/gaia_fixture`` files are synthetic GAIA-*style* stand-ins for tests,
not GAIA data.
"""

from __future__ import annotations

import re
import string
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from agentproof.benchmarks.base import (
    AdapterError,
    Capability,
    Environment,
    ToolSpec,
    register_adapter,
)
from agentproof.benchmarks.file_tasks import FileTaskAdapter
from agentproof.config.models import BenchmarkConfig
from agentproof.domain.benchmark import HiddenGraderState, HiddenStateLeakError
from agentproof.domain.grading import GraderOutcome, OutcomeClass
from agentproof.grading.base import Grader

GAIA_HIDDEN_FIELDS = frozenset({"Final answer", "final_answer", "Annotator Metadata"})
ATTACHMENT_TOOL = ToolSpec(
    name="read_attachment",
    description="Read the task's attached file (read-only).",
    input_schema={"file_name": "string"},
)


def _normalize_number(text: str) -> float | None:
    cleaned = text.replace("$", "").replace("%", "").replace(",", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


def _normalize_string(text: str) -> str:
    text = text.lower()
    return "".join(ch for ch in text if ch not in string.whitespace + string.punctuation)


def _split_list(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"[,;]", text)]


def gaia_match(prediction: Any, truth: str) -> bool:
    pred = "" if prediction is None else str(prediction)
    if _normalize_number(truth) is not None:
        p = _normalize_number(pred)
        return p is not None and p == _normalize_number(truth)
    if any(sep in truth for sep in (",", ";")):
        t_items, p_items = _split_list(truth), _split_list(pred)
        if len(t_items) != len(p_items):
            return False
        return all(gaia_match(p, t) for p, t in zip(p_items, t_items, strict=True))
    return _normalize_string(pred) == _normalize_string(truth)


class GaiaAnswerGrader(Grader):
    grader_id = "gaia_quasi_exact"
    grader_version = 1

    def _grade(
        self, *, task_id: str, run_id: str, hidden: HiddenGraderState, output: Any
    ) -> GraderOutcome:
        truth = hidden.expected.get("answer")
        if not isinstance(truth, str | int | float):
            return self.outcome(
                OutcomeClass.GRADER_ERROR,
                task_id=task_id,
                run_id=run_id,
                reason="gold answer missing or not scalar",
            )
        if not isinstance(output, Mapping) or "answer" not in output:
            return self.outcome(
                OutcomeClass.AGENT_FAILURE,
                task_id=task_id,
                run_id=run_id,
                reason="no answer field",
                fields=("answer",),
            )
        if gaia_match(output["answer"], str(truth)):
            return self.outcome(OutcomeClass.AGENT_SUCCESS, task_id=task_id, run_id=run_id)
        return self.outcome(
            OutcomeClass.AGENT_FAILURE,
            task_id=task_id,
            run_id=run_id,
            reason="answer mismatch",
            fields=("answer",),
        )


def split_gaia_records(
    rows: Iterable[Mapping[str, Any]], task_version: int = 1
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split raw GAIA metadata rows into public and grader-only records (local use only)."""
    public, gold = [], []
    for row in rows:
        tid = str(row["task_id"])
        record: dict[str, Any] = {
            "task_id": tid,
            "task_version": task_version,
            "instruction": row["Question"],
            "level": int(row["Level"]),
        }
        if row.get("file_name"):
            record["file_name"] = row["file_name"]
        public.append(record)
        gold.append(
            {
                "task_id": tid,
                "task_version": task_version,
                "expected": {"answer": row["Final answer"]},
            }
        )
    return public, gold


class AttachmentEnvironment(Environment):
    def __init__(self, attachments: Path | None, allowed: str | None) -> None:
        self.attachments = attachments
        self.allowed = allowed
        self.calls = 0

    def tool_specs(self) -> tuple[ToolSpec, ...]:
        return (ATTACHMENT_TOOL,) if self.allowed else ()

    def call_tool(self, name: str, args: Mapping[str, Any]) -> Any:
        self.calls += 1
        if name != ATTACHMENT_TOOL.name or not self.allowed or self.attachments is None:
            raise ValueError(f"tool {name!r} is not available")
        if args.get("file_name") != self.allowed:
            raise ValueError("only the task's own attachment can be read")
        path = (self.attachments / self.allowed).resolve()
        if not path.is_relative_to(self.attachments.resolve()) or not path.is_file():
            raise ValueError("attachment not found")
        return {"file_name": self.allowed, "content": path.read_text(encoding="utf-8")}

    def state_snapshot(self) -> dict[str, Any]:
        return {"attachment": self.allowed, "calls": self.calls}


@register_adapter("gaia")
class GaiaAdapter(FileTaskAdapter):
    adapter_id = "gaia"
    adapter_version = 1
    supported_capabilities = frozenset(
        {
            Capability.DETERMINISTIC_RESET,
            Capability.EXACT_GRADER,
            Capability.PROMPT_PERTURBATION,
            Capability.TRAJECTORY_CAPTURE,
            Capability.COST_CAPTURE,
        }
    )

    def __init__(
        self,
        config: BenchmarkConfig,
        root: str | Path = ".",
        attachments_dir: str | Path | None = None,
    ) -> None:
        if config.benchmark_version is None or not config.requirements.get("pin_dataset_version"):
            raise AdapterError("GAIA requires a pinned benchmark_version and pin_dataset_version")
        if config.task_source is None or config.grader_source is None:
            raise AdapterError("GAIA needs separate task_source and grader_source files")
        self.grader = GaiaAnswerGrader()
        root_path = Path(root)
        self._load_tasks(
            root_path,
            config.benchmark_id,
            config.benchmark_version,
            config.task_source,
            config.grader_source,
        )
        for tid, (ctx, split) in list(self._public.items()):
            leaked = sorted(GAIA_HIDDEN_FIELDS & set(ctx.metadata))
            if leaked:
                raise HiddenStateLeakError(f"GAIA task {tid!r} exposes hidden fields {leaked}")
            tools = ("read_attachment",) if ctx.metadata.get("file_name") else ()
            self._public[tid] = (ctx.model_copy(update={"tool_names": tools}), split)
        self.attachments = Path(attachments_dir) if attachments_dir else None

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        ctx = self._context(task_id)
        file_name = ctx.metadata.get("file_name")
        return AttachmentEnvironment(self.attachments, str(file_name) if file_name else None)
