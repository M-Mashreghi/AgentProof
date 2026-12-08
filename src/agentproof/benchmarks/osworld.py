"""OSWorld / OSWorld 2.0 adapter contract (Task 7.6).

Optional GUI-desktop integration. AgentProof ships no VM images, no OSWorld
code and no task data: a user-supplied ``ExternalBackend`` (loaded lazily, see
``benchmarks.external``) drives a pinned VM image and runs OSWorld's
execution-based evaluators. This module fixes what AgentProof requires:

* **GUI action space** — tools ``gui_click``, ``gui_type``, ``gui_key``,
  ``gui_scroll`` and ``gui_screenshot`` with typed arguments; a backend may
  offer a subset but never other tools.
* **Observations** — screenshots are recorded by content hash
  (``GuiObservation``), never as raw pixels in run artifacts.
* **Pinned environment** — the backend's ``ImagePin`` (VM image digest and app
  versions) plus each task's public ``snapshot`` name and ``related_apps``.
* **Execution grading** — the backend evaluates the final VM state; VM start
  failure → ``environment_error``, evaluator crash → ``grader_error``.

``SimulatedDesktopBackend`` is a deterministic offline stand-in (a toy text
editor) used only to test the contract.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agentproof.benchmarks.base import (
    AdapterError,
    Capability,
    Environment,
    EnvironmentFailure,
    ToolSpec,
    register_adapter,
)
from agentproof.benchmarks.external import (
    BackendResult,
    ExternalBackend,
    ExternalBenchmarkAdapter,
    ExternalSession,
    ImagePin,
)
from agentproof.config.models import BenchmarkConfig
from agentproof.domain.base import DomainModel, sha256_hex

GUI_TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in (
        ToolSpec(name="gui_click", input_schema={"element": "string"}, side_effect="write"),
        ToolSpec(name="gui_type", input_schema={"text": "string"}, side_effect="write"),
        ToolSpec(name="gui_key", input_schema={"combo": "string"}, side_effect="write"),
        ToolSpec(name="gui_scroll", input_schema={"dy": "number"}),
        ToolSpec(name="gui_screenshot", description="Observe the screen (hashed)."),
    )
}


class GuiObservation(DomainModel):
    step: int
    active_app: str | None
    focused: str | None
    screenshot_sha256: str
    a11y_tree_sha256: str | None = None


@register_adapter("osworld")
class OSWorldAdapter(ExternalBenchmarkAdapter):
    adapter_id = "osworld"
    adapter_version = 1
    declares_write_tools = True
    supported_capabilities = frozenset(
        {
            Capability.ENVIRONMENT_SNAPSHOT,
            Capability.TRAJECTORY_CAPTURE,
            Capability.TOOL_SCHEMA_INSTRUMENTATION,
            Capability.FAULT_INJECTION,
            Capability.COST_CAPTURE,
        }
    )

    def __init__(
        self, config: BenchmarkConfig, backend: ExternalBackend, root: str | Path = "."
    ) -> None:
        if not config.requirements.get("pin_image"):
            raise AdapterError("OSWorld requires requirements.pin_image")
        super().__init__(config, backend, root)

    def validate_task(self, task_id: str, metadata: Mapping[str, Any]) -> None:
        for key in ("snapshot", "related_apps", "domain"):
            if not metadata.get(key):
                raise AdapterError(f"OSWorld task {task_id!r} lacks public {key!r}")

    def session_setup(self, task_id: str) -> dict[str, Any]:
        meta = self._context(task_id).metadata
        return {**dict(meta.get("setup", {})), "snapshot": meta["snapshot"]}

    def reset_environment(self, task_id: str, seed: int) -> Environment:
        env = super().reset_environment(task_id, seed)
        extra = sorted({t.name for t in env.tool_specs()} - set(GUI_TOOLS))
        if extra:
            raise AdapterError(f"backend exposes non-GUI tools {extra}")
        return env


# -- deterministic offline stand-in ------------------------------------------------


class _DesktopSession(ExternalSession):
    def __init__(self, documents: Mapping[str, str]) -> None:
        self.open_docs = dict(documents)
        self.saved = dict(documents)
        self.focused: str | None = None
        self.step = 0
        self.scroll = 0.0

    def tools(self) -> tuple[ToolSpec, ...]:
        return tuple(GUI_TOOLS.values())

    def _observe(self) -> dict[str, Any]:
        screen = {"docs": self.open_docs, "focused": self.focused, "scroll": self.scroll}
        return GuiObservation(
            step=self.step,
            active_app="editor" if self.focused else None,
            focused=self.focused,
            screenshot_sha256=sha256_hex(screen),
            a11y_tree_sha256=sha256_hex(sorted(self.open_docs)),
        ).model_dump(mode="json")

    def call(self, name: str, args: Mapping[str, Any]) -> Any:
        self.step += 1
        if name == "gui_screenshot":
            return self._observe()
        if name == "gui_click":
            element = str(args.get("element", ""))
            if not element.startswith("editor.doc:") or element[11:] not in self.open_docs:
                raise ValueError(f"no clickable element {element!r}")
            self.focused = element[11:]
        elif name == "gui_type":
            if self.focused is None:
                raise ValueError("nothing focused")
            self.open_docs[self.focused] += str(args.get("text", ""))
        elif name == "gui_key":
            if args.get("combo") == "ctrl+s" and self.focused is not None:
                self.saved[self.focused] = self.open_docs[self.focused]
            elif args.get("combo") == "ctrl+a+backspace" and self.focused is not None:
                self.open_docs[self.focused] = ""
            else:
                raise ValueError(f"unsupported key combo {args.get('combo')!r}")
        elif name == "gui_scroll":
            self.scroll += float(args.get("dy", 0))
        else:
            raise ValueError(f"unknown GUI action {name!r}")
        return self._observe()

    def snapshot(self) -> dict[str, Any]:
        return {
            "open_docs": {k: sha256_hex(v) for k, v in sorted(self.open_docs.items())},
            "saved_docs": {k: sha256_hex(v) for k, v in sorted(self.saved.items())},
            "focused": self.focused,
            "step": self.step,
        }


class SimulatedDesktopBackend(ExternalBackend):
    backend_id = "simulated_desktop"
    backend_version = 1

    def __init__(self, image: ImagePin, *, fail_setup: bool = False) -> None:
        self.image = image
        self.fail_setup = fail_setup

    def open(self, task_id: str, setup: Mapping[str, Any], seed: int) -> ExternalSession:
        if self.fail_setup:
            raise EnvironmentFailure(f"VM snapshot {setup.get('snapshot')!r} failed to boot")
        return _DesktopSession(setup.get("documents", {}))

    def evaluate(self, session: ExternalSession, expected: Mapping[str, Any]) -> BackendResult:
        assert isinstance(session, _DesktopSession)
        checks: dict[str, bool] = {}
        for check in expected.get("checks", []):
            saved = session.saved.get(str(check["path"]), "")
            if check["type"] == "saved_file_equals":
                checks[str(check["id"])] = saved == check["value"]
            elif check["type"] == "saved_file_contains":
                checks[str(check["id"])] = str(check["value"]) in saved
            else:
                raise ValueError(f"unknown evaluator {check['type']!r}")
        return BackendResult(setup_ok=True, evaluated=True, checks=checks)
