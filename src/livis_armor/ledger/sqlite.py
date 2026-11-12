from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

from livis_armor.contracts.enums import ApprovalStatus, JobStatus, RunStatus
from livis_armor.contracts.errors import ConcurrencyError, ConflictError, NotFoundError
from livis_armor.contracts.models import (
    ClaimedJob,
    EventEnvelope,
    EventRecord,
    JsonDict,
    RunPlan,
    RunProjection,
)
from livis_armor.core.clock import Clock, IdGenerator, SystemClock, UUIDGenerator, isoformat
from livis_armor.core.state_machine import require_transition, transition_event_name

_SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS event_record (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    aggregate_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    causation_id TEXT,
    correlation_id TEXT,
    UNIQUE (aggregate_id, sequence)
);
CREATE INDEX IF NOT EXISTS idx_event_record_aggregate
    ON event_record (aggregate_id, sequence);
CREATE INDEX IF NOT EXISTS idx_event_record_occurred
    ON event_record (occurred_at);

CREATE TABLE IF NOT EXISTS event_inbox (
    internal_event_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    envelope_json TEXT NOT NULL,
    received_at TEXT NOT NULL,
    UNIQUE (source, external_id)
);

CREATE TABLE IF NOT EXISTS rule_version (
    rule_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (rule_id, version)
);

CREATE TABLE IF NOT EXISTS run_projection (
    run_id TEXT PRIMARY KEY,
    source_event_id TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    rule_version INTEGER NOT NULL,
    status TEXT NOT NULL,
    runner_name TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    summary TEXT,
    root_run_id TEXT NOT NULL,
    parent_run_id TEXT,
    depth INTEGER NOT NULL,
    remaining_hops INTEGER NOT NULL,
    coalesce_key TEXT,
    concurrency_key TEXT,
    checkpoint_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_run_projection_status
    ON run_projection (status, updated_at);
CREATE INDEX IF NOT EXISTS idx_run_projection_coalesce
    ON run_projection (coalesce_key, created_at);

CREATE TABLE IF NOT EXISTS run_event_link (
    run_id TEXT NOT NULL,
    source_event_id TEXT NOT NULL,
    linked_at TEXT NOT NULL,
    PRIMARY KEY (run_id, source_event_id)
);

CREATE TABLE IF NOT EXISTS task_queue (
    job_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    priority INTEGER NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    available_at TEXT NOT NULL,
    lease_token TEXT,
    lease_owner TEXT,
    lease_deadline TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_queue_poll
    ON task_queue (status, available_at, priority, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS uniq_task_queue_active_run
    ON task_queue (run_id)
    WHERE status IN ('queued', 'claimed', 'running');

CREATE TABLE IF NOT EXISTS checkpoint_record (
    checkpoint_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL,
    state_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_checkpoint_run
    ON checkpoint_record (run_id, event_sequence DESC);

CREATE TABLE IF NOT EXISTS approval_record (
    approval_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    action_key TEXT NOT NULL,
    status TEXT NOT NULL,
    effect_hash TEXT,
    request_json TEXT NOT NULL,
    decision_json TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    UNIQUE (run_id, action_key)
);
CREATE INDEX IF NOT EXISTS idx_approval_status
    ON approval_record (status, created_at);

CREATE TABLE IF NOT EXISTS effect_record (
    effect_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    risk TEXT NOT NULL,
    idempotency_key TEXT,
    status TEXT NOT NULL,
    request_json TEXT NOT NULL,
    result_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uniq_effect_idempotency
    ON effect_record (kind, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS outbox_message (
    message_id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    available_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifact_record (
    artifact_id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    media_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    uri TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class SQLiteStore:
    """SQLite event ledger and projections for local/single-node operation."""

    def __init__(
        self,
        path: str | Path,
        *,
        clock: Clock | None = None,
        ids: IdGenerator | None = None,
    ) -> None:
        self.path = Path(path)
        self.clock = clock or SystemClock()
        self.ids = ids or UUIDGenerator()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _loads(value: str | None) -> JsonDict | None:
        return json.loads(value) if value else None

    def _append(
        self,
        connection: sqlite3.Connection,
        aggregate_id: str,
        event_type: str,
        payload: JsonDict,
        *,
        occurred_at: str,
        causation_id: str | None = None,
        correlation_id: str | None = None,
    ) -> EventRecord:
        row = connection.execute(
            """
            SELECT COALESCE(MAX(sequence), 0) AS sequence
            FROM event_record WHERE aggregate_id = ?
            """,
            (aggregate_id,),
        ).fetchone()
        sequence = int(row["sequence"]) + 1
        event_id = self.ids.new("rec")
        connection.execute(
            """
            INSERT INTO event_record (
                event_id, aggregate_id, sequence, event_type, payload_json, occurred_at,
                causation_id, correlation_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                aggregate_id,
                sequence,
                event_type,
                self._json(payload),
                occurred_at,
                causation_id,
                correlation_id,
            ),
        )
        return EventRecord(
            event_id=event_id,
            aggregate_id=aggregate_id,
            sequence=sequence,
            event_type=event_type,
            payload=payload,
            occurred_at=occurred_at,
            causation_id=causation_id,
            correlation_id=correlation_id,
        )

    def ingest(self, envelope: EventEnvelope) -> tuple[str, bool]:
        now = isoformat(self.clock.now())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT internal_event_id FROM event_inbox WHERE source = ? AND external_id = ?",
                (envelope.source, envelope.external_id),
            ).fetchone()
            if existing:
                return str(existing["internal_event_id"]), True
            internal_id = self.ids.new("evt")
            connection.execute(
                """
                INSERT INTO event_inbox (
                    internal_event_id, source, external_id, envelope_json, received_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    internal_id,
                    envelope.source,
                    envelope.external_id,
                    self._json(envelope.to_dict()),
                    now,
                ),
            )
            self._append(
                connection,
                internal_id,
                "event.received",
                envelope.to_dict(),
                occurred_at=now,
                correlation_id=internal_id,
            )
            return internal_id, False

    def get_envelope(self, internal_event_id: str) -> EventEnvelope:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT envelope_json FROM event_inbox WHERE internal_event_id = ?",
                (internal_event_id,),
            ).fetchone()
        if not row:
            raise NotFoundError(f"event not found: {internal_event_id}")
        return EventEnvelope.from_dict(json.loads(row["envelope_json"]))

    def create_run(self, source_event_id: str, plan: RunPlan, *, run_id: str | None = None) -> str:
        envelope = self.get_envelope(source_event_id)
        now = isoformat(self.clock.now())
        run_id = run_id or self.ids.new("run")
        root_run_id = envelope.trace.root_run_id or run_id
        parent_run_id = envelope.trace.parent_run_id
        depth = 0 if not parent_run_id else plan.budget.max_hops - envelope.trace.remaining_hops + 1
        remaining_hops = min(envelope.trace.remaining_hops, plan.budget.max_hops)
        plan_json = self._json(plan.to_dict())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO run_projection (
                    run_id, source_event_id, rule_id, rule_version, status, runner_name,
                    plan_json, root_run_id, parent_run_id, depth, remaining_hops,
                    coalesce_key, concurrency_key, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    source_event_id,
                    plan.rule_id,
                    plan.rule_version,
                    RunStatus.PLANNED.value,
                    plan.dispatch.runner,
                    plan_json,
                    root_run_id,
                    parent_run_id,
                    depth,
                    remaining_hops,
                    plan.coalesce_key,
                    plan.concurrency_key,
                    now,
                    now,
                ),
            )
            connection.execute(
                "INSERT INTO run_event_link (run_id, source_event_id, linked_at) VALUES (?, ?, ?)",
                (run_id, source_event_id, now),
            )
            self._append(
                connection,
                run_id,
                "run.planned",
                {"sourceEventId": source_event_id, "plan": plan.to_dict()},
                occurred_at=now,
                causation_id=source_event_id,
                correlation_id=root_run_id,
            )
            self._enqueue_in_transaction(connection, run_id, {}, plan.priority, now)
            self._transition_in_transaction(
                connection,
                run_id,
                RunStatus.PLANNED,
                RunStatus.QUEUED,
                {"reason": "initial_dispatch"},
                now,
            )
        return run_id

    def find_coalescible_run(self, key: str, since: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT run_id FROM run_projection
                WHERE coalesce_key = ? AND created_at >= ?
                  AND status IN ('planned', 'queued', 'claimed')
                ORDER BY created_at DESC LIMIT 1
                """,
                (key, since),
            ).fetchone()
        return str(row["run_id"]) if row else None

    def link_event(self, run_id: str, source_event_id: str) -> None:
        now = isoformat(self.clock.now())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO run_event_link (run_id, source_event_id, linked_at)
                VALUES (?, ?, ?)
                """,
                (run_id, source_event_id, now),
            )
            if cursor.rowcount:
                self._append(
                    connection,
                    run_id,
                    "run.event_coalesced",
                    {"sourceEventId": source_event_id},
                    occurred_at=now,
                    causation_id=source_event_id,
                    correlation_id=run_id,
                )

    def _enqueue_in_transaction(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        payload: JsonDict,
        priority: int,
        now: str,
        *,
        available_at: str | None = None,
    ) -> str:
        job_id = self.ids.new("job")
        connection.execute(
            """
            INSERT INTO task_queue (
                job_id, run_id, status, payload_json, priority, available_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                run_id,
                JobStatus.QUEUED.value,
                self._json(payload),
                priority,
                available_at or now,
                now,
                now,
            ),
        )
        return job_id

    def _transition_in_transaction(
        self,
        connection: sqlite3.Connection,
        run_id: str,
        current: RunStatus,
        target: RunStatus,
        payload: JsonDict,
        now: str,
        *,
        summary: str | None = None,
        checkpoint: JsonDict | None = None,
    ) -> None:
        require_transition(current, target)
        cursor = connection.execute(
            """
            UPDATE run_projection
            SET status = ?, summary = COALESCE(?, summary),
                checkpoint_json = COALESCE(?, checkpoint_json), updated_at = ?
            WHERE run_id = ? AND status = ?
            """,
            (
                target.value,
                summary,
                self._json(checkpoint) if checkpoint is not None else None,
                now,
                run_id,
                current.value,
            ),
        )
        if cursor.rowcount != 1:
            raise ConcurrencyError(f"run status changed concurrently: {run_id}")
        self._append(
            connection,
            run_id,
            transition_event_name(target),
            {"from": current.value, "to": target.value, **payload},
            occurred_at=now,
            correlation_id=run_id,
        )

    def transition(
        self,
        run_id: str,
        target: RunStatus,
        payload: JsonDict | None = None,
        *,
        summary: str | None = None,
        checkpoint: JsonDict | None = None,
    ) -> None:
        now = isoformat(self.clock.now())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status FROM run_projection WHERE run_id = ?", (run_id,)
            ).fetchone()
            if not row:
                raise NotFoundError(f"run not found: {run_id}")
            self._transition_in_transaction(
                connection,
                run_id,
                RunStatus(row["status"]),
                target,
                payload or {},
                now,
                summary=summary,
                checkpoint=checkpoint,
            )

    def claim_next(self, owner: str, lease_seconds: int = 60) -> ClaimedJob | None:
        now_dt = self.clock.now()
        now = isoformat(now_dt)
        deadline = isoformat(now_dt + timedelta(seconds=lease_seconds))
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            expired = connection.execute(
                """
                SELECT tq.job_id, tq.run_id, rp.status
                FROM task_queue tq
                JOIN run_projection rp ON rp.run_id = tq.run_id
                WHERE tq.status IN ('claimed', 'running')
                  AND tq.lease_deadline IS NOT NULL AND tq.lease_deadline < ?
                """,
                (now,),
            ).fetchall()
            for stale in expired:
                connection.execute(
                    """
                    UPDATE task_queue
                    SET status = 'queued', lease_token = NULL, lease_owner = NULL,
                        lease_deadline = NULL, available_at = ?, updated_at = ?
                    WHERE job_id = ? AND status IN ('claimed', 'running')
                    """,
                    (now, now, stale["job_id"]),
                )
                self._transition_in_transaction(
                    connection,
                    str(stale["run_id"]),
                    RunStatus(stale["status"]),
                    RunStatus.QUEUED,
                    {"reason": "lease_expired", "jobId": stale["job_id"]},
                    now,
                )
            row = connection.execute(
                """
                SELECT tq.*
                FROM task_queue tq
                JOIN run_projection rp ON rp.run_id = tq.run_id
                WHERE tq.status = 'queued' AND tq.available_at <= ?
                  AND NOT EXISTS (
                      SELECT 1 FROM task_queue active
                      JOIN run_projection active_run ON active_run.run_id = active.run_id
                      WHERE active.status IN ('claimed', 'running')
                        AND active_run.concurrency_key IS NOT NULL
                        AND active_run.concurrency_key = rp.concurrency_key
                        AND active.run_id <> tq.run_id
                  )
                ORDER BY tq.priority ASC, tq.created_at ASC
                LIMIT 1
                """,
                (now,),
            ).fetchone()
            if not row:
                return None
            lease_token = self.ids.new("lease")
            attempt = int(row["attempt"]) + 1
            cursor = connection.execute(
                """
                UPDATE task_queue
                SET status = 'claimed', attempt = ?, lease_token = ?, lease_owner = ?,
                    lease_deadline = ?, updated_at = ?
                WHERE job_id = ? AND status = 'queued'
                """,
                (attempt, lease_token, owner, deadline, now, row["job_id"]),
            )
            if cursor.rowcount != 1:
                raise ConcurrencyError("job was claimed concurrently")
            run_row = connection.execute(
                "SELECT * FROM run_projection WHERE run_id = ?", (row["run_id"],)
            ).fetchone()
            self._transition_in_transaction(
                connection,
                row["run_id"],
                RunStatus.QUEUED,
                RunStatus.CLAIMED,
                {"jobId": row["job_id"], "owner": owner, "attempt": attempt},
                now,
            )
            projection = self._projection(run_row, status=RunStatus.CLAIMED, updated_at=now)
            return ClaimedJob(
                job_id=row["job_id"],
                run=projection,
                attempt=attempt,
                lease_token=lease_token,
                payload=json.loads(row["payload_json"]),
            )

    def start_job(self, job: ClaimedJob) -> None:
        now = isoformat(self.clock.now())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE task_queue SET status = 'running', updated_at = ?
                WHERE job_id = ? AND status = 'claimed' AND lease_token = ?
                """,
                (now, job.job_id, job.lease_token),
            )
            if cursor.rowcount != 1:
                raise ConcurrencyError("job lease is no longer valid")
            self._transition_in_transaction(
                connection,
                job.run.run_id,
                RunStatus.CLAIMED,
                RunStatus.RUNNING,
                {"jobId": job.job_id, "attempt": job.attempt},
                now,
            )

    def finish_job(
        self,
        job: ClaimedJob,
        target: RunStatus,
        *,
        summary: str,
        payload: JsonDict | None = None,
        checkpoint: JsonDict | None = None,
    ) -> None:
        now = isoformat(self.clock.now())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE task_queue SET status = 'done', updated_at = ?
                WHERE job_id = ? AND status = 'running' AND lease_token = ?
                """,
                (now, job.job_id, job.lease_token),
            )
            if cursor.rowcount != 1:
                raise ConcurrencyError("job lease is no longer valid")
            self._transition_in_transaction(
                connection,
                job.run.run_id,
                RunStatus.RUNNING,
                target,
                payload or {},
                now,
                summary=summary,
                checkpoint=checkpoint,
            )

    def retry_job(self, job: ClaimedJob, reason: str, delay_seconds: int = 0) -> None:
        now_dt = self.clock.now()
        now = isoformat(now_dt)
        available = isoformat(now_dt + timedelta(seconds=delay_seconds))
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "UPDATE task_queue SET status = 'done', updated_at = ? WHERE job_id = ?",
                (now, job.job_id),
            )
            self._enqueue_in_transaction(
                connection,
                job.run.run_id,
                {"retryOf": job.job_id},
                job.run.plan.priority,
                now,
                available_at=available,
            )
            self._transition_in_transaction(
                connection,
                job.run.run_id,
                RunStatus.RUNNING,
                RunStatus.QUEUED,
                {"reason": reason, "attempt": job.attempt},
                now,
            )

    def create_approval(self, job: ClaimedJob, request: JsonDict, checkpoint: JsonDict) -> str:
        now = isoformat(self.clock.now())
        approval_id = self.ids.new("approval")
        action_key = str(request["key"])
        effect = request.get("effect") or {}
        effect_hash = _content_hash(effect) if effect else None
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO approval_record (
                    approval_id, run_id, action_key, status, effect_hash, request_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id,
                    job.run.run_id,
                    action_key,
                    ApprovalStatus.PENDING.value,
                    effect_hash,
                    self._json(request),
                    now,
                ),
            )
            sequence = self._next_sequence(connection, job.run.run_id)
            connection.execute(
                """
                INSERT INTO checkpoint_record (
                    checkpoint_id, run_id, event_sequence, state_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (self.ids.new("checkpoint"), job.run.run_id, sequence, self._json(checkpoint), now),
            )
            connection.execute(
                "UPDATE task_queue SET status = 'done', updated_at = ? WHERE job_id = ?",
                (now, job.job_id),
            )
            self._transition_in_transaction(
                connection,
                job.run.run_id,
                RunStatus.RUNNING,
                RunStatus.WAITING_APPROVAL,
                {"approvalId": approval_id, "request": request, "effectHash": effect_hash},
                now,
                summary=str(checkpoint.get("result", {}).get("summary", "")) or None,
                checkpoint=checkpoint,
            )
            return approval_id

    def resolve_approval(
        self,
        approval_id: str,
        decision: str,
        *,
        comment: str | None = None,
        expected_effect_hash: str | None = None,
    ) -> str:
        if decision not in {ApprovalStatus.APPROVED.value, ApprovalStatus.REJECTED.value}:
            raise ConflictError("decision must be approved or rejected")
        now = isoformat(self.clock.now())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM approval_record WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            if not row:
                raise NotFoundError(f"approval not found: {approval_id}")
            if row["status"] != ApprovalStatus.PENDING.value:
                raise ConflictError(f"approval already resolved: {row['status']}")
            if expected_effect_hash and expected_effect_hash != row["effect_hash"]:
                raise ConflictError("effect changed after approval was requested")
            decision_payload = {"decision": decision, "comment": comment}
            connection.execute(
                """
                UPDATE approval_record
                SET status = ?, decision_json = ?, resolved_at = ?
                WHERE approval_id = ? AND status = 'pending'
                """,
                (decision, self._json(decision_payload), now, approval_id),
            )
            run_id = str(row["run_id"])
            run = connection.execute(
                "SELECT plan_json FROM run_projection WHERE run_id = ?", (run_id,)
            ).fetchone()
            plan = RunPlan.from_dict(json.loads(run["plan_json"]))
            self._enqueue_in_transaction(
                connection,
                run_id,
                {"approvalId": approval_id, "decision": decision_payload},
                plan.priority,
                now,
            )
            self._transition_in_transaction(
                connection,
                run_id,
                RunStatus.WAITING_APPROVAL,
                RunStatus.QUEUED,
                {"approvalId": approval_id, **decision_payload},
                now,
            )
            self._append(
                connection,
                run_id,
                "approval.resolved",
                {"approvalId": approval_id, **decision_payload},
                occurred_at=now,
                correlation_id=run_id,
            )
            return run_id

    def _next_sequence(self, connection: sqlite3.Connection, aggregate_id: str) -> int:
        row = connection.execute(
            """
            SELECT COALESCE(MAX(sequence), 0) + 1 AS sequence
            FROM event_record WHERE aggregate_id = ?
            """,
            (aggregate_id,),
        ).fetchone()
        return int(row["sequence"])

    def get_run(self, run_id: str) -> RunProjection:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM run_projection WHERE run_id = ?", (run_id,)
            ).fetchone()
        if not row:
            raise NotFoundError(f"run not found: {run_id}")
        return self._projection(row)

    def list_runs(
        self, *, status: RunStatus | None = None, limit: int = 100
    ) -> list[RunProjection]:
        query = "SELECT * FROM run_projection"
        args: list[Any] = []
        if status:
            query += " WHERE status = ?"
            args.append(status.value)
        query += " ORDER BY updated_at DESC LIMIT ?"
        args.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, args).fetchall()
        return [self._projection(row) for row in rows]

    def events(self, aggregate_id: str) -> list[EventRecord]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM event_record WHERE aggregate_id = ? ORDER BY sequence",
                (aggregate_id,),
            ).fetchall()
        return [
            EventRecord(
                event_id=row["event_id"],
                aggregate_id=row["aggregate_id"],
                sequence=int(row["sequence"]),
                event_type=row["event_type"],
                payload=json.loads(row["payload_json"]),
                occurred_at=row["occurred_at"],
                causation_id=row["causation_id"],
                correlation_id=row["correlation_id"],
            )
            for row in rows
        ]

    def linked_event_ids(self, run_id: str) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT source_event_id FROM run_event_link WHERE run_id = ? ORDER BY linked_at",
                (run_id,),
            ).fetchall()
        return [str(row["source_event_id"]) for row in rows]

    def pending_approvals(self, limit: int = 100) -> list[JsonDict]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT approval_id, run_id, action_key, status, effect_hash,
                       request_json, created_at
                FROM approval_record WHERE status = 'pending'
                ORDER BY created_at LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "approvalId": row["approval_id"],
                "runId": row["run_id"],
                "actionKey": row["action_key"],
                "status": row["status"],
                "effectHash": row["effect_hash"],
                "request": json.loads(row["request_json"]),
                "createdAt": row["created_at"],
            }
            for row in rows
        ]

    def stats(self) -> JsonDict:
        with self._connect() as connection:
            statuses = connection.execute(
                "SELECT status, COUNT(*) AS count FROM run_projection GROUP BY status"
            ).fetchall()
            event_count = connection.execute(
                "SELECT COUNT(*) AS count FROM event_record"
            ).fetchone()
            queued = connection.execute(
                "SELECT COUNT(*) AS count FROM task_queue WHERE status = 'queued'"
            ).fetchone()
            approvals = connection.execute(
                "SELECT COUNT(*) AS count FROM approval_record WHERE status = 'pending'"
            ).fetchone()
        return {
            "runsByStatus": {row["status"]: int(row["count"]) for row in statuses},
            "eventCount": int(event_count["count"]),
            "queuedJobs": int(queued["count"]),
            "pendingApprovals": int(approvals["count"]),
        }

    def cancel_run(self, run_id: str, reason: str = "requested") -> None:
        run = self.get_run(run_id)
        if run.status.terminal:
            raise ConflictError(f"run is already terminal: {run.status.value}")
        now = isoformat(self.clock.now())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                UPDATE task_queue SET status = 'cancelled', updated_at = ?
                WHERE run_id = ? AND status IN ('queued', 'claimed', 'running')
                """,
                (now, run_id),
            )
            connection.execute(
                """
                UPDATE approval_record SET status = 'expired', resolved_at = ?
                WHERE run_id = ? AND status = 'pending'
                """,
                (now, run_id),
            )
            self._transition_in_transaction(
                connection,
                run_id,
                run.status,
                RunStatus.CANCELLED,
                {"reason": reason},
                now,
            )

    def _projection(
        self,
        row: sqlite3.Row,
        *,
        status: RunStatus | None = None,
        updated_at: str | None = None,
    ) -> RunProjection:
        return RunProjection(
            run_id=row["run_id"],
            source_event_id=row["source_event_id"],
            rule_id=row["rule_id"],
            rule_version=int(row["rule_version"]),
            status=status or RunStatus(row["status"]),
            runner_name=row["runner_name"],
            plan=RunPlan.from_dict(json.loads(row["plan_json"])),
            summary=row["summary"],
            root_run_id=row["root_run_id"],
            parent_run_id=row["parent_run_id"],
            depth=int(row["depth"]),
            remaining_hops=int(row["remaining_hops"]),
            coalesce_key=row["coalesce_key"],
            concurrency_key=row["concurrency_key"],
            checkpoint=self._loads(row["checkpoint_json"]),
            created_at=row["created_at"],
            updated_at=updated_at or row["updated_at"],
        )


def _content_hash(value: Any) -> str:
    import hashlib

    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(encoded.encode()).hexdigest()
