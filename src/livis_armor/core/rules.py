from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self

from livis_armor.contracts.errors import ValidationError
from livis_armor.contracts.models import (
    Budget,
    DispatchSpec,
    EventEnvelope,
    JsonDict,
    PolicySpec,
    RunPlan,
)

_TEMPLATE = re.compile(r"\$\{([a-zA-Z0-9_.-]+)}")


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _get_path(data: JsonDict, path: str) -> Any:
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            raise ValidationError(f"template variable does not exist: {path}")
        current = current[part]
    return current


def render_template(value: str | None, context: JsonDict) -> str | None:
    if value is None:
        return None

    def replace(match: re.Match[str]) -> str:
        resolved = _get_path(context, match.group(1))
        if isinstance(resolved, (dict, list)):
            return json.dumps(resolved, ensure_ascii=False, sort_keys=True)
        return str(resolved)

    return _TEMPLATE.sub(replace, value)


@dataclass(frozen=True, slots=True)
class RuleCondition:
    source: str | None = None
    type: str | None = None
    labels_any: tuple[str, ...] = ()
    labels_all: tuple[str, ...] = ()
    subject_type: str | None = None

    def matches(self, event: EventEnvelope) -> bool:
        labels = set(event.labels)
        return not (
            (self.source is not None and event.source != self.source)
            or (self.type is not None and event.type != self.type)
            or (self.subject_type is not None and event.subject.type != self.subject_type)
            or (self.labels_any and not labels.intersection(self.labels_any))
            or (self.labels_all and not set(self.labels_all).issubset(labels))
        )


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    version: int
    when: RuleCondition
    dispatch: DispatchSpec
    policy: PolicySpec = field(default_factory=PolicySpec)
    budget: Budget = field(default_factory=Budget)
    enabled: bool = True
    coalesce_key: str | None = None
    coalesce_window_seconds: int = 0
    concurrency_key: str | None = None
    priority: int = 100
    raw: JsonDict = field(default_factory=dict, compare=False)

    @classmethod
    def from_dict(cls, data: JsonDict) -> Self:
        try:
            rule_id = str(data["id"])
            dispatch_data = dict(data["dispatch"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError("rule requires id and dispatch") from exc
        when_data = data.get("when", {})
        if not isinstance(when_data, dict):
            raise ValidationError("rule.when must be an object")
        labels_any = when_data.get("labels_any", [])
        labels_all = when_data.get("labels_all", [])
        if not isinstance(labels_any, list) or not isinstance(labels_all, list):
            raise ValidationError("rule labels must be arrays")
        coalesce = data.get("coalesce", {}) or {}
        concurrency = data.get("concurrency", {}) or {}
        budget_data = dict(data.get("budget", {}))
        policy_data = dict(data.get("policy", {}))
        for source_key, target_key in (
            ("max_hops", "max_hops"),
            ("max_cost_usd", "max_cost_usd"),
            ("max_tokens", "max_tokens"),
            ("max_attempts", "max_attempts"),
        ):
            if source_key in policy_data and target_key not in budget_data:
                budget_data[target_key] = policy_data[source_key]
        if "timeout" in dispatch_data:
            dispatch_data["timeout_seconds"] = _parse_duration(dispatch_data["timeout"])
        return cls(
            id=rule_id,
            version=int(data.get("version", 1)),
            enabled=bool(data.get("enabled", True)),
            when=RuleCondition(
                source=when_data.get("source"),
                type=when_data.get("type"),
                labels_any=tuple(str(item) for item in labels_any),
                labels_all=tuple(str(item) for item in labels_all),
                subject_type=when_data.get("subject_type"),
            ),
            dispatch=DispatchSpec.from_dict(dispatch_data),
            policy=PolicySpec.from_dict(policy_data),
            budget=Budget.from_dict(budget_data),
            coalesce_key=coalesce.get("key"),
            coalesce_window_seconds=_parse_duration(coalesce.get("window", 0)),
            concurrency_key=concurrency.get("key"),
            priority=int(data.get("priority", 100)),
            raw=dict(data),
        )

    def plan(self, event: EventEnvelope) -> RunPlan:
        context = event.to_dict()
        context["external_id"] = event.external_id
        context["occurred_at"] = event.occurred_at
        context["subject"] = {"type": event.subject.type, "id": event.subject.id}
        dispatch = DispatchSpec(
            runner=self.dispatch.runner,
            workspace=render_template(self.dispatch.workspace, context),
            skills=self.dispatch.skills,
            timeout_seconds=self.dispatch.timeout_seconds,
        )
        return RunPlan(
            rule_id=self.id,
            rule_version=self.version,
            dispatch=dispatch,
            policy=self.policy,
            budget=self.budget,
            coalesce_key=render_template(self.coalesce_key, context),
            coalesce_window_seconds=self.coalesce_window_seconds,
            concurrency_key=render_template(self.concurrency_key, context),
            priority=self.priority,
            config_hash=_canonical_hash(self.raw),
        )


class RuleEngine:
    def __init__(self, rules: list[Rule]) -> None:
        ids = [(rule.id, rule.version) for rule in rules]
        if len(ids) != len(set(ids)):
            raise ValidationError("rule id and version pairs must be unique")
        self._rules = tuple(sorted(rules, key=lambda rule: (rule.priority, rule.id, rule.version)))

    @classmethod
    def from_dict(cls, data: JsonDict) -> Self:
        rules = data.get("rules", [])
        if not isinstance(rules, list):
            raise ValidationError("rules must be an array")
        return cls([Rule.from_dict(item) for item in rules])

    @classmethod
    def from_json_file(cls, path: str | Path) -> Self:
        with Path(path).open(encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValidationError("configuration root must be an object")
        return cls.from_dict(data)

    def route(self, event: EventEnvelope) -> tuple[RunPlan, ...]:
        return tuple(
            rule.plan(event) for rule in self._rules if rule.enabled and rule.when.matches(event)
        )

    @property
    def rules(self) -> tuple[Rule, ...]:
        return self._rules


def _parse_duration(value: Any) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if value in (None, ""):
        return 0
    text = str(value).strip().lower()
    match = re.fullmatch(r"(\d+)(ms|s|m|h|d)?", text)
    if not match:
        raise ValidationError(f"invalid duration: {value}")
    amount = int(match.group(1))
    unit = match.group(2) or "s"
    factors = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}
    return int(amount * factors[unit])
