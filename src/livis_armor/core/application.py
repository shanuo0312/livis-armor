from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from livis_armor.contracts.enums import ActionType, RunStatus
from livis_armor.contracts.errors import ArmorError
from livis_armor.contracts.models import EventEnvelope, JsonDict, RunProjection, TaskBundle
from livis_armor.core.clock import Clock, IdGenerator, SystemClock, UUIDGenerator, isoformat
from livis_armor.core.rules import RuleEngine
from livis_armor.ledger.sqlite import SQLiteStore
from livis_armor.plugins.runners import RunnerRegistry


@dataclass(frozen=True, slots=True)
class EmitResult:
    event_id: str
    duplicate: bool
    run_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WorkResult:
    run_id: str
    status: RunStatus
    summary: str
    approval_id: str | None = None


class ArmorApplication:
    """Application facade around the deterministic core and side-effecting runners."""

    def __init__(
        self,
        store: SQLiteStore,
        rules: RuleEngine,
        runners: RunnerRegistry | None = None,
        *,
        clock: Clock | None = None,
        ids: IdGenerator | None = None,
    ) -> None:
        self.store = store
        self.rules = rules
        self.runners = runners or RunnerRegistry()
        self.clock = clock or SystemClock()
        self.ids = ids or UUIDGenerator()

    def initialize(self) -> None:
        self.store.initialize()

    def emit(self, event: EventEnvelope) -> EmitResult:
        event_id, duplicate = self.store.ingest(event)
        if duplicate:
            return EmitResult(event_id=event_id, duplicate=True, run_ids=())
        run_ids: list[str] = []
        for plan in self.rules.route(event):
            if plan.coalesce_key and plan.coalesce_window_seconds > 0:
                since = isoformat(
                    self.clock.now() - timedelta(seconds=plan.coalesce_window_seconds)
                )
                existing = self.store.find_coalescible_run(plan.coalesce_key, since)
                if existing:
                    self.store.link_event(existing, event_id)
                    run_ids.append(existing)
                    continue
            run_ids.append(self.store.create_run(event_id, plan))
        return EmitResult(event_id=event_id, duplicate=False, run_ids=tuple(run_ids))

    def create_manual_run(
        self,
        text: str,
        *,
        runner: str,
        workspace: str | None = None,
        external_id: str | None = None,
    ) -> EmitResult:
        now = isoformat(self.clock.now())
        event = EventEnvelope.from_dict(
            {
                "source": "local",
                "externalId": external_id or self.ids.new("manual"),
                "type": "task.requested",
                "occurredAt": now,
                "subject": {"type": "task", "id": self.ids.new("task")},
                "actor": {"type": "user", "id": "local"},
                "trust": "trusted",
                "labels": ["manual"],
                "data": {"text": text, "runner": runner, "workspace": workspace},
            }
        )
        result = self.emit(event)
        if result.run_ids:
            return result
        from livis_armor.contracts.models import DispatchSpec, RunPlan

        event_id = result.event_id
        plan = RunPlan(
            rule_id="manual",
            rule_version=1,
            dispatch=DispatchSpec(runner=runner, workspace=workspace),
            config_hash="manual",
        )
        run_id = self.store.create_run(event_id, plan)
        return EmitResult(event_id=event_id, duplicate=False, run_ids=(run_id,))

    async def work_once(self, *, owner: str = "local-worker") -> WorkResult | None:
        job = self.store.claim_next(owner)
        if not job:
            return None
        self.store.start_job(job)
        if job.attempt > job.run.plan.budget.max_attempts:
            self.store.finish_job(
                job,
                RunStatus.FUSED,
                summary="Maximum attempts exceeded",
                payload={"reason": "max_attempts", "attempt": job.attempt},
            )
            return WorkResult(job.run.run_id, RunStatus.FUSED, "Maximum attempts exceeded")
        if job.run.remaining_hops <= 0:
            self.store.finish_job(
                job,
                RunStatus.FUSED,
                summary="Hop budget exhausted",
                payload={"reason": "hop_budget_exhausted"},
            )
            return WorkResult(job.run.run_id, RunStatus.FUSED, "Hop budget exhausted")
        event = self.store.get_envelope(job.run.source_event_id)
        bundle = TaskBundle(
            run_id=job.run.run_id,
            source_event_id=job.run.source_event_id,
            event=event,
            plan=job.run.plan,
            attempt=job.attempt,
            workspace=job.run.plan.dispatch.workspace,
            resume=job.payload if job.payload else None,
        )
        try:
            runner = self.runners.get(job.run.runner_name)
            result = await runner.run(bundle)
            return self._handle_runner_result(job, result.to_dict())
        except (ArmorError, KeyError, TypeError, ValueError) as exc:
            if job.attempt < job.run.plan.budget.max_attempts:
                self.store.retry_job(job, str(exc), delay_seconds=min(2**job.attempt, 30))
                return WorkResult(job.run.run_id, RunStatus.QUEUED, f"Retry queued: {exc}")
            self.store.finish_job(
                job,
                RunStatus.FAILED,
                summary=str(exc),
                payload={"errorType": type(exc).__name__},
            )
            return WorkResult(job.run.run_id, RunStatus.FAILED, str(exc))

    def _handle_runner_result(self, job: Any, result: JsonDict) -> WorkResult:
        status = str(result["status"])
        summary = str(result.get("summary", ""))
        actions = result.get("actions", [])
        approval = next(
            (
                action
                for action in actions
                if action.get("type") == ActionType.REQUEST_APPROVAL.value
            ),
            None,
        )
        if status == RunStatus.WAITING_APPROVAL.value or approval:
            if not approval:
                raise ArmorError("waiting_approval result requires a request_approval action")
            checkpoint = {
                "runner": job.run.runner_name,
                "result": result,
                "attempt": job.attempt,
                "savedAt": isoformat(self.clock.now()),
            }
            approval_id = self.store.create_approval(job, approval, checkpoint)
            return WorkResult(
                job.run.run_id,
                RunStatus.WAITING_APPROVAL,
                summary,
                approval_id=approval_id,
            )
        targets = {
            "completed": RunStatus.SUCCEEDED,
            "succeeded": RunStatus.SUCCEEDED,
            "failed": RunStatus.FAILED,
            "fused": RunStatus.FUSED,
            "cancelled": RunStatus.CANCELLED,
        }
        target = targets.get(status)
        if target is None:
            self.store.finish_job(
                job,
                RunStatus.FAILED,
                summary=f"Unsupported runner status: {status}",
                payload={"runnerResult": result},
            )
            return WorkResult(job.run.run_id, RunStatus.FAILED, f"Unsupported status: {status}")
        self.store.finish_job(
            job,
            target,
            summary=summary,
            payload={"runnerResult": result},
        )
        return WorkResult(job.run.run_id, target, summary)

    def approve(
        self,
        approval_id: str,
        decision: str,
        *,
        comment: str | None = None,
        expected_effect_hash: str | None = None,
    ) -> str:
        return self.store.resolve_approval(
            approval_id,
            decision,
            comment=comment,
            expected_effect_hash=expected_effect_hash,
        )

    def inspect(self, run_id: str) -> JsonDict:
        run = self.store.get_run(run_id)
        return {
            "run": _run_to_dict(run),
            "sourceEventIds": self.store.linked_event_ids(run_id),
            "events": [asdict(event) for event in self.store.events(run_id)],
        }

    def ledger(self, *, limit: int = 100) -> JsonDict:
        groups = []
        total = 0
        for run in self.store.list_runs(limit=limit):
            source_event_ids = self.store.linked_event_ids(run.run_id)
            events = [
                {**asdict(event), "stream": "source"}
                for source_event_id in source_event_ids
                for event in self.store.events(source_event_id)
            ]
            events.extend(
                {**asdict(event), "stream": "run"} for event in self.store.events(run.run_id)
            )
            events.sort(key=lambda event: (event["occurred_at"], event["stream"]))
            total += len(events)
            groups.append(
                {
                    "run": _run_to_dict(run),
                    "sourceEventIds": source_event_ids,
                    "events": events,
                }
            )
        return {"items": groups, "runCount": len(groups), "eventCount": total}

    def why(self, run_id: str) -> list[str]:
        run = self.store.get_run(run_id)
        lines = [
            f"Run {run.run_id}",
            f"Rule {run.rule_id} v{run.rule_version} ({run.plan.config_hash[:12]})",
            f"Runner {run.runner_name}",
            f"Status {run.status.value}",
        ]
        for event in self.store.events(run_id):
            lines.append(f"{event.occurred_at}  #{event.sequence}  {event.event_type}")
        return lines


def _run_to_dict(run: RunProjection) -> JsonDict:
    return {
        "runId": run.run_id,
        "sourceEventId": run.source_event_id,
        "ruleId": run.rule_id,
        "ruleVersion": run.rule_version,
        "status": run.status.value,
        "runner": run.runner_name,
        "summary": run.summary,
        "rootRunId": run.root_run_id,
        "parentRunId": run.parent_run_id,
        "depth": run.depth,
        "remainingHops": run.remaining_hops,
        "coalesceKey": run.coalesce_key,
        "concurrencyKey": run.concurrency_key,
        "checkpoint": run.checkpoint,
        "createdAt": run.created_at,
        "updatedAt": run.updated_at,
        "plan": run.plan.to_dict(),
    }


def load_configuration(path: str | Path) -> tuple[RuleEngine, RunnerRegistry, JsonDict]:
    with Path(path).open(encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("configuration root must be an object")
    return RuleEngine.from_dict(data), RunnerRegistry.from_config(data), data
