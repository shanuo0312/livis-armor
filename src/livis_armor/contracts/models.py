from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Self

from livis_armor.contracts.enums import ActionType, EffectRisk, RunStatus
from livis_armor.contracts.errors import ValidationError

JsonDict = dict[str, Any]


def _require_str(data: JsonDict, name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{name} must be a non-empty string")
    return value


def _dict(value: Any, name: str) -> JsonDict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValidationError(f"{name} must be an object")
    return dict(value)


@dataclass(frozen=True, slots=True)
class Subject:
    type: str
    id: str

    @classmethod
    def from_dict(cls, data: JsonDict) -> Self:
        return cls(type=_require_str(data, "type"), id=_require_str(data, "id"))


@dataclass(frozen=True, slots=True)
class Actor:
    type: str = "system"
    id: str = "system"

    @classmethod
    def from_dict(cls, data: JsonDict | None) -> Self:
        if not data:
            return cls()
        return cls(type=_require_str(data, "type"), id=_require_str(data, "id"))


@dataclass(frozen=True, slots=True)
class TraceContext:
    root_run_id: str | None = None
    parent_run_id: str | None = None
    remaining_hops: int = 8

    @classmethod
    def from_dict(cls, data: JsonDict | None) -> Self:
        data = data or {}
        remaining = data.get("remainingHops", data.get("remaining_hops", 8))
        if not isinstance(remaining, int) or remaining < 0:
            raise ValidationError("trace.remainingHops must be a non-negative integer")
        return cls(
            root_run_id=data.get("rootRunId", data.get("root_run_id")),
            parent_run_id=data.get("parentRunId", data.get("parent_run_id")),
            remaining_hops=remaining,
        )

    def to_dict(self) -> JsonDict:
        return {
            "rootRunId": self.root_run_id,
            "parentRunId": self.parent_run_id,
            "remainingHops": self.remaining_hops,
        }


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    source: str
    external_id: str
    type: str
    occurred_at: str
    subject: Subject
    actor: Actor = field(default_factory=Actor)
    trust: str = "untrusted"
    data: JsonDict = field(default_factory=dict)
    labels: tuple[str, ...] = ()
    trace: TraceContext = field(default_factory=TraceContext)
    schema_version: str = "armor.event/v1"

    @classmethod
    def from_dict(cls, data: JsonDict) -> Self:
        labels = data.get("labels", [])
        if not isinstance(labels, list) or not all(isinstance(item, str) for item in labels):
            raise ValidationError("labels must be an array of strings")
        trust = data.get("trust", "untrusted")
        if trust not in {"trusted", "untrusted", "system"}:
            raise ValidationError("trust must be trusted, untrusted, or system")
        return cls(
            schema_version=data.get("schemaVersion", data.get("schema_version", "armor.event/v1")),
            source=_require_str(data, "source"),
            external_id=_require_str(data, "externalId")
            if "externalId" in data
            else _require_str(data, "external_id"),
            type=_require_str(data, "type"),
            occurred_at=_require_str(data, "occurredAt")
            if "occurredAt" in data
            else _require_str(data, "occurred_at"),
            subject=Subject.from_dict(_dict(data.get("subject"), "subject")),
            actor=Actor.from_dict(data.get("actor")),
            trust=trust,
            data=_dict(data.get("data"), "data"),
            labels=tuple(labels),
            trace=TraceContext.from_dict(data.get("trace")),
        )

    def to_dict(self) -> JsonDict:
        return {
            "schemaVersion": self.schema_version,
            "source": self.source,
            "externalId": self.external_id,
            "type": self.type,
            "occurredAt": self.occurred_at,
            "subject": asdict(self.subject),
            "actor": asdict(self.actor),
            "trust": self.trust,
            "data": self.data,
            "labels": list(self.labels),
            "trace": self.trace.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class Budget:
    max_hops: int = 8
    max_cost_usd: float | None = None
    max_tokens: int | None = None
    timeout_seconds: int = 1800
    max_attempts: int = 3

    @classmethod
    def from_dict(cls, data: JsonDict | None) -> Self:
        data = data or {}
        return cls(
            max_hops=int(data.get("max_hops", data.get("maxHops", 8))),
            max_cost_usd=data.get("max_cost_usd", data.get("maxCostUsd")),
            max_tokens=data.get("max_tokens", data.get("maxTokens")),
            timeout_seconds=int(data.get("timeout_seconds", data.get("timeoutSeconds", 1800))),
            max_attempts=int(data.get("max_attempts", data.get("maxAttempts", 3))),
        )


@dataclass(frozen=True, slots=True)
class DispatchSpec:
    runner: str
    workspace: str | None = None
    skills: tuple[str, ...] = ()
    timeout_seconds: int = 1800

    @classmethod
    def from_dict(cls, data: JsonDict) -> Self:
        skills = data.get("skills", [])
        if not isinstance(skills, list) or not all(isinstance(item, str) for item in skills):
            raise ValidationError("dispatch.skills must be an array of strings")
        return cls(
            runner=_require_str(data, "runner"),
            workspace=data.get("workspace"),
            skills=tuple(skills),
            timeout_seconds=int(data.get("timeout_seconds", data.get("timeout", 1800))),
        )


@dataclass(frozen=True, slots=True)
class PolicySpec:
    allowed_tools: tuple[str, ...] = ()
    approval_required_for: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: JsonDict | None) -> Self:
        data = data or {}
        allowed = data.get("allowed_tools", [])
        approval = data.get("approval_required_for", [])
        if not isinstance(allowed, list) or not all(isinstance(item, str) for item in allowed):
            raise ValidationError("policy.allowed_tools must be an array of strings")
        if not isinstance(approval, list) or not all(isinstance(item, str) for item in approval):
            raise ValidationError("policy.approval_required_for must be an array of strings")
        return cls(tuple(allowed), tuple(approval))


@dataclass(frozen=True, slots=True)
class RunPlan:
    rule_id: str
    rule_version: int
    dispatch: DispatchSpec
    policy: PolicySpec = field(default_factory=PolicySpec)
    budget: Budget = field(default_factory=Budget)
    coalesce_key: str | None = None
    coalesce_window_seconds: int = 0
    concurrency_key: str | None = None
    priority: int = 100
    config_hash: str = ""

    def to_dict(self) -> JsonDict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: JsonDict) -> Self:
        dispatch = data.get("dispatch")
        if not isinstance(dispatch, dict):
            raise ValidationError("plan.dispatch must be an object")
        return cls(
            rule_id=_require_str(data, "rule_id"),
            rule_version=int(data.get("rule_version", 1)),
            dispatch=DispatchSpec.from_dict(dispatch),
            policy=PolicySpec.from_dict(data.get("policy")),
            budget=Budget.from_dict(data.get("budget")),
            coalesce_key=data.get("coalesce_key"),
            coalesce_window_seconds=int(data.get("coalesce_window_seconds", 0)),
            concurrency_key=data.get("concurrency_key"),
            priority=int(data.get("priority", 100)),
            config_hash=data.get("config_hash", ""),
        )


@dataclass(frozen=True, slots=True)
class EffectRequest:
    kind: str
    risk: EffectRisk
    idempotency_key: str | None = None
    payload: JsonDict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: JsonDict) -> Self:
        try:
            risk = EffectRisk(data.get("risk", EffectRisk.NON_IDEMPOTENT_WRITE))
        except ValueError as exc:
            raise ValidationError(f"invalid effect risk: {data.get('risk')}") from exc
        return cls(
            kind=_require_str(data, "kind"),
            risk=risk,
            idempotency_key=data.get("idempotencyKey", data.get("idempotency_key")),
            payload=_dict(data.get("payload"), "effect.payload"),
        )


@dataclass(frozen=True, slots=True)
class ActionRequest:
    type: ActionType
    key: str
    title: str
    text: str | None = None
    options: tuple[str, ...] = ()
    effect: EffectRequest | None = None
    payload: JsonDict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: JsonDict) -> Self:
        try:
            action_type = ActionType(_require_str(data, "type"))
        except ValueError as exc:
            raise ValidationError(f"invalid action type: {data.get('type')}") from exc
        options = data.get("options", [])
        if not isinstance(options, list) or not all(isinstance(item, str) for item in options):
            raise ValidationError("action.options must be an array of strings")
        effect = data.get("effect")
        return cls(
            type=action_type,
            key=_require_str(data, "key"),
            title=_require_str(data, "title"),
            text=data.get("text"),
            options=tuple(options),
            effect=EffectRequest.from_dict(effect) if isinstance(effect, dict) else None,
            payload=_dict(data.get("payload"), "action.payload"),
        )

    def to_dict(self) -> JsonDict:
        result: JsonDict = {
            "type": self.type.value,
            "key": self.key,
            "title": self.title,
            "text": self.text,
            "options": list(self.options),
            "payload": self.payload,
        }
        if self.effect:
            result["effect"] = {
                "kind": self.effect.kind,
                "risk": self.effect.risk.value,
                "idempotencyKey": self.effect.idempotency_key,
                "payload": self.effect.payload,
            }
        return result


@dataclass(frozen=True, slots=True)
class ActionEnvelope:
    run_id: str
    status: str
    summary: str
    actions: tuple[ActionRequest, ...] = ()
    artifacts: tuple[JsonDict, ...] = ()
    usage: JsonDict = field(default_factory=dict)
    protocol_version: str = "armor.runner/v1"

    @classmethod
    def from_dict(cls, data: JsonDict) -> Self:
        actions = data.get("actions", [])
        if not isinstance(actions, list):
            raise ValidationError("actions must be an array")
        artifacts = data.get("artifacts", [])
        if not isinstance(artifacts, list) or not all(isinstance(item, dict) for item in artifacts):
            raise ValidationError("artifacts must be an array of objects")
        return cls(
            protocol_version=data.get("protocolVersion", "armor.runner/v1"),
            run_id=_require_str(data, "runId") if "runId" in data else _require_str(data, "run_id"),
            status=_require_str(data, "status"),
            summary=str(data.get("summary", "")),
            actions=tuple(ActionRequest.from_dict(item) for item in actions),
            artifacts=tuple(dict(item) for item in artifacts),
            usage=_dict(data.get("usage"), "usage"),
        )

    def to_dict(self) -> JsonDict:
        return {
            "protocolVersion": self.protocol_version,
            "runId": self.run_id,
            "status": self.status,
            "summary": self.summary,
            "actions": [item.to_dict() for item in self.actions],
            "artifacts": list(self.artifacts),
            "usage": self.usage,
        }


@dataclass(frozen=True, slots=True)
class TaskBundle:
    run_id: str
    source_event_id: str
    event: EventEnvelope
    plan: RunPlan
    attempt: int
    workspace: str | None
    resume: JsonDict | None = None

    def to_dict(self) -> JsonDict:
        return {
            "protocolVersion": "armor.task/v1",
            "runId": self.run_id,
            "sourceEventId": self.source_event_id,
            "event": self.event.to_dict(),
            "plan": self.plan.to_dict(),
            "attempt": self.attempt,
            "workspace": self.workspace,
            "resume": self.resume,
        }


@dataclass(frozen=True, slots=True)
class EventRecord:
    event_id: str
    aggregate_id: str
    sequence: int
    event_type: str
    payload: JsonDict
    occurred_at: str
    causation_id: str | None = None
    correlation_id: str | None = None


@dataclass(frozen=True, slots=True)
class RunProjection:
    run_id: str
    source_event_id: str
    rule_id: str
    rule_version: int
    status: RunStatus
    runner_name: str
    plan: RunPlan
    summary: str | None
    root_run_id: str
    parent_run_id: str | None
    depth: int
    remaining_hops: int
    coalesce_key: str | None
    concurrency_key: str | None
    checkpoint: JsonDict | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    job_id: str
    run: RunProjection
    attempt: int
    lease_token: str
    payload: JsonDict
