from __future__ import annotations

from enum import StrEnum


class RunStatus(StrEnum):
    RECEIVED = "received"
    COALESCING = "coalescing"
    PLANNED = "planned"
    QUEUED = "queued"
    CLAIMED = "claimed"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_INPUT = "waiting_input"
    SCHEDULED = "scheduled"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    FUSED = "fused"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in {
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.FUSED,
            RunStatus.CANCELLED,
        }


class ActionType(StrEnum):
    REQUEST_APPROVAL = "request_approval"
    REQUEST_INPUT = "request_input"
    SCHEDULE_WAKE = "schedule_wake"
    EMIT_EVENT = "emit_event"
    NOTIFY = "notify"


class EffectRisk(StrEnum):
    READ_ONLY = "read_only"
    IDEMPOTENT_WRITE = "idempotent_write"
    NON_IDEMPOTENT_WRITE = "non_idempotent_write"
    DESTRUCTIVE = "destructive"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class JobStatus(StrEnum):
    QUEUED = "queued"
    CLAIMED = "claimed"
    RUNNING = "running"
    DONE = "done"
    CANCELLED = "cancelled"
