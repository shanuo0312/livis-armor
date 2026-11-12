from livis_armor.contracts.models import EventEnvelope
from livis_armor.core.rules import RuleEngine


def event(external_id: str = "evt-1") -> EventEnvelope:
    return EventEnvelope.from_dict(
        {
            "source": "github",
            "externalId": external_id,
            "type": "pull_request.opened",
            "occurredAt": "2026-11-11T00:00:00.000Z",
            "subject": {"type": "pull_request", "id": "42"},
            "labels": ["review"],
            "data": {},
        }
    )


def test_rule_routing_is_deterministic_and_renders_keys() -> None:
    engine = RuleEngine.from_dict(
        {
            "rules": [
                {
                    "id": "review",
                    "version": 3,
                    "when": {"source": "github", "type": "pull_request.opened"},
                    "dispatch": {"runner": "codex", "workspace": "/tmp/pr-${subject.id}"},
                    "coalesce": {"key": "pr:${subject.id}", "window": "30m"},
                }
            ]
        }
    )

    first = engine.route(event())[0]
    second = engine.route(event("evt-2"))[0]

    assert first.dispatch.workspace == "/tmp/pr-42"
    assert first.coalesce_key == "pr:42"
    assert first.coalesce_window_seconds == 1800
    assert first.config_hash == second.config_hash
