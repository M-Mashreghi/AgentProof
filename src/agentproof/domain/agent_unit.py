"""AgentEvaluationUnit: the canonical, hashed identity of the thing being evaluated.

Model, scaffold, system prompt, tool schema, memory, reasoning, and recovery
policy are separate fields, never collapsed into one free-form "agent" string,
so a comparison can say exactly which component changed (see
``AgentEvaluationUnit.diff``).
"""

from __future__ import annotations

from pydantic import model_validator

from agentproof.config.models import AgentConfig
from agentproof.domain.base import DomainModel, Identifier, PositiveInt, Sha256Hex, sha256_hex


class ModelComponent(DomainModel):
    provider: Identifier
    model_id: Identifier
    model_version: str | None = None
    # Providers may be nondeterministic even at temperature 0; this must be disclosed.
    provider_nondeterministic: bool = True


class ScaffoldComponent(DomainModel):
    name: Identifier
    version: PositiveInt


class SystemPromptComponent(DomainModel):
    prompt_id: Identifier
    version: PositiveInt
    content_sha256: Sha256Hex | None = None


class ToolSchemaComponent(DomainModel):
    tool_names: tuple[Identifier, ...] = ()
    schema_sha256: Sha256Hex | None = None


class MemoryComponent(DomainModel):
    cross_run_memory: bool = False
    retrieval: Identifier | None = None

    @model_validator(mode="after")
    def _independent(self) -> MemoryComponent:
        if self.cross_run_memory:
            raise ValueError("cross_run_memory must be false: repeated runs must be independent")
        return self


class ReasoningComponent(DomainModel):
    effort: Identifier | None = None
    max_reasoning_tokens: int | None = None
    temperature: float | None = None


class AgentEvaluationUnit(DomainModel):
    agent_id: Identifier
    agent_version: PositiveInt
    model: ModelComponent
    scaffold: ScaffoldComponent
    system_prompt: SystemPromptComponent | None = None
    tools: ToolSchemaComponent = ToolSchemaComponent()
    memory: MemoryComponent = MemoryComponent()
    reasoning: ReasoningComponent = ReasoningComponent()
    recovery_policy_id: Identifier = "none"
    confidence_channel: Identifier | None = None

    def unit_hash(self) -> str:
        """Canonical hash of every component; display-only fields do not exist here."""
        return sha256_hex(self)

    def component_hashes(self) -> dict[str, str]:
        data = self.model_dump(mode="json")
        return {name: sha256_hex(data[name]) for name in sorted(data)}

    def diff(self, other: AgentEvaluationUnit) -> list[str]:
        """Names of components that differ between two units."""
        mine, theirs = self.component_hashes(), other.component_hashes()
        return [name for name in mine if mine[name] != theirs[name]]

    @classmethod
    def from_agent_config(
        cls,
        config: AgentConfig,
        *,
        tool_names: tuple[str, ...] = (),
        tool_schema_sha256: str | None = None,
        system_prompt_sha256: str | None = None,
        recovery_policy_id: str = "none",
    ) -> AgentEvaluationUnit:
        prompt = None
        if config.system_prompt is not None:
            prompt = SystemPromptComponent(
                prompt_id=config.system_prompt.prompt_id,
                version=config.system_prompt.version,
                content_sha256=system_prompt_sha256,
            )
        reasoning = ReasoningComponent()
        if config.reasoning is not None:
            reasoning = ReasoningComponent(
                effort=config.reasoning.effort,
                max_reasoning_tokens=config.reasoning.max_reasoning_tokens,
            )
        return cls(
            agent_id=config.agent_id,
            agent_version=config.agent_version,
            model=ModelComponent(
                provider=config.model.provider,
                model_id=config.model.model_id,
                model_version=config.model.model_version,
                provider_nondeterministic=config.model.provider != "mock",
            ),
            scaffold=ScaffoldComponent(name=config.scaffold.name, version=config.scaffold.version),
            system_prompt=prompt,
            tools=ToolSchemaComponent(tool_names=tool_names, schema_sha256=tool_schema_sha256),
            memory=MemoryComponent(cross_run_memory=config.memory.cross_run_memory),
            reasoning=reasoning,
            recovery_policy_id=recovery_policy_id,
            confidence_channel=(
                config.confidence.channel.value if config.confidence is not None else None
            ),
        )
