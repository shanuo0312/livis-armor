from __future__ import annotations

from livis_armor.contracts.enums import RunStatus
from livis_armor.contracts.errors import StateTransitionError

_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.RECEIVED: frozenset({RunStatus.COALESCING, RunStatus.PLANNED, RunStatus.CANCELLED}),
    RunStatus.COALESCING: frozenset({RunStatus.PLANNED, RunStatus.CANCELLED}),
    RunStatus.PLANNED: frozenset({RunStatus.QUEUED, RunStatus.CANCELLED, RunStatus.FUSED}),
    RunStatus.QUEUED: frozenset({RunStatus.CLAIMED, RunStatus.CANCELLED, RunStatus.FUSED}),
    RunStatus.CLAIMED: frozenset(
        {RunStatus.RUNNING, RunStatus.QUEUED, RunStatus.CANCELLED, RunStatus.FAILED}
    ),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.WAITING_APPROVAL,
            RunStatus.WAITING_INPUT,
            RunStatus.SCHEDULED,
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.FUSED,
            RunStatus.CANCELLED,
            RunStatus.QUEUED,
        }
    ),
    RunStatus.WAITING_APPROVAL: frozenset(
        {RunStatus.QUEUED, RunStatus.CANCELLED, RunStatus.FAILED}
    ),
    RunStatus.WAITING_INPUT: frozenset({RunStatus.QUEUED, RunStatus.CANCELLED, RunStatus.FAILED}),
    RunStatus.SCHEDULED: frozenset({RunStatus.QUEUED, RunStatus.CANCELLED}),
    RunStatus.SUCCEEDED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.FUSED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}


def can_transition(current: RunStatus, target: RunStatus) -> bool:
    return target in _TRANSITIONS[current]


def require_transition(current: RunStatus, target: RunStatus) -> None:
    if not can_transition(current, target):
        raise StateTransitionError(f"invalid run transition: {current.value} -> {target.value}")


def transition_event_name(target: RunStatus) -> str:
    names = {
        RunStatus.QUEUED: "run.queued",
        RunStatus.CLAIMED: "run.claimed",
        RunStatus.RUNNING: "run.started",
        RunStatus.WAITING_APPROVAL: "approval.requested",
        RunStatus.WAITING_INPUT: "input.requested",
        RunStatus.SCHEDULED: "run.scheduled",
        RunStatus.SUCCEEDED: "run.succeeded",
        RunStatus.FAILED: "run.failed",
        RunStatus.FUSED: "run.fused",
        RunStatus.CANCELLED: "run.cancelled",
        RunStatus.PLANNED: "run.planned",
    }
    return names.get(target, "run.status_changed")
