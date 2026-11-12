from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from livis_armor.contracts.enums import RunStatus
from livis_armor.contracts.models import EventEnvelope
from livis_armor.core.application import ArmorApplication
from livis_armor.core.rules import RuleEngine
from livis_armor.ledger.sqlite import SQLiteStore
from livis_armor.plugins.runners import CommandRunner, RunnerRegistry

ROOT = Path(__file__).parents[1]


def app(tmp_path: Path) -> ArmorApplication:
    rules = RuleEngine.from_dict(
        {
            "rules": [
                {
                    "id": "local",
                    "version": 1,
                    "when": {"source": "local", "type": "task.requested"},
                    "dispatch": {"runner": "echo", "timeout": "10s"},
                    "budget": {"max_attempts": 1},
                }
            ]
        }
    )
    registry = RunnerRegistry(
        {"echo": CommandRunner((sys.executable, str(ROOT / "examples" / "echo_runner.py")))}
    )
    application = ArmorApplication(SQLiteStore(tmp_path / "armor.db"), rules, registry)
    application.initialize()
    return application


def envelope(external_id: str, text: str) -> EventEnvelope:
    return EventEnvelope.from_dict(
        {
            "source": "local",
            "externalId": external_id,
            "type": "task.requested",
            "occurredAt": "2026-11-11T00:00:00.000Z",
            "subject": {"type": "task", "id": external_id},
            "trust": "trusted",
            "data": {"text": text},
        }
    )


def test_event_deduplication_and_successful_run(tmp_path: Path) -> None:
    application = app(tmp_path)
    first = application.emit(envelope("same", "hello"))
    duplicate = application.emit(envelope("same", "hello"))

    assert not first.duplicate
    assert duplicate.duplicate
    assert duplicate.run_ids == ()

    result = asyncio.run(application.work_once())
    assert result is not None and result.status is RunStatus.SUCCEEDED
    assert application.store.get_run(first.run_ids[0]).status is RunStatus.SUCCEEDED
    sequences = [event.sequence for event in application.store.events(first.run_ids[0])]
    assert sequences == list(range(1, len(sequences) + 1))
    ledger = application.ledger()
    assert ledger["runCount"] == 1
    assert ledger["eventCount"] == 6
    assert ledger["items"][0]["run"]["runId"] == first.run_ids[0]
    assert ledger["items"][0]["events"][0]["event_type"] == "event.received"


def test_approval_suspends_and_resumes_without_a_live_process(tmp_path: Path) -> None:
    application = app(tmp_path)
    emitted = application.emit(envelope("approval", "needs approval"))

    waiting = asyncio.run(application.work_once())
    assert waiting is not None and waiting.status is RunStatus.WAITING_APPROVAL
    assert waiting.approval_id
    assert application.store.get_run(emitted.run_ids[0]).status is RunStatus.WAITING_APPROVAL

    application.approve(waiting.approval_id, "approved", comment="looks good")
    resumed = asyncio.run(application.work_once())
    assert resumed is not None and resumed.status is RunStatus.SUCCEEDED
    event_types = [event.event_type for event in application.store.events(emitted.run_ids[0])]
    assert "approval.requested" in event_types
    assert "approval.resolved" in event_types


def test_expired_worker_lease_is_recovered(tmp_path: Path) -> None:
    application = app(tmp_path)
    emitted = application.emit(envelope("lease", "recover me"))

    abandoned = application.store.claim_next("worker-a", lease_seconds=-1)
    recovered = application.store.claim_next("worker-b")

    assert abandoned is not None
    assert recovered is not None
    assert recovered.job_id == abandoned.job_id
    assert recovered.attempt == 2
    events = application.store.events(emitted.run_ids[0])
    assert any(event.payload.get("reason") == "lease_expired" for event in events)


def test_cancelling_waiting_run_expires_approval(tmp_path: Path) -> None:
    application = app(tmp_path)
    emitted = application.emit(envelope("cancel-approval", "needs approval"))
    waiting = asyncio.run(application.work_once())
    assert waiting is not None and waiting.approval_id

    application.store.cancel_run(emitted.run_ids[0], "operator cancelled")

    assert application.store.get_run(emitted.run_ids[0]).status is RunStatus.CANCELLED
    assert application.store.pending_approvals() == []
