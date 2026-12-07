from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping

from livis_armor.contracts.errors import ValidationError, WebhookSignatureError
from livis_armor.contracts.models import EventEnvelope, JsonDict


def event_from_webhook(
    source: str,
    payload: JsonDict,
    headers: Mapping[str, str],
    *,
    occurred_at: str,
    raw_body: bytes,
    github_secret: str | None = None,
) -> EventEnvelope:
    normalized_headers = {key.lower(): value for key, value in headers.items()}
    if source == "github":
        return _github_event(
            payload,
            normalized_headers,
            occurred_at=occurred_at,
            raw_body=raw_body,
            secret=github_secret,
        )
    if {"source", "externalId", "type", "occurredAt", "subject"}.issubset(payload):
        return EventEnvelope.from_dict(payload)
    event_type = str(
        normalized_headers.get("x-livis-event-type")
        or payload.get("eventType")
        or payload.get("type")
        or "webhook.received"
    )
    external_id = str(
        normalized_headers.get("x-livis-event-id")
        or normalized_headers.get("x-event-id")
        or payload.get("externalId")
        or payload.get("id")
        or _payload_hash(source, payload)
    )
    subject = payload.get("subject")
    if not isinstance(subject, dict):
        subject = {"type": "webhook", "id": external_id}
    return EventEnvelope.from_dict(
        {
            "source": source,
            "externalId": external_id,
            "type": event_type,
            "occurredAt": occurred_at,
            "subject": subject,
            "actor": {"type": "system", "id": f"{source}-webhook"},
            "trust": "untrusted",
            "labels": ["webhook", source],
            "data": payload,
        }
    )


def _github_event(
    payload: JsonDict,
    headers: Mapping[str, str],
    *,
    occurred_at: str,
    raw_body: bytes,
    secret: str | None,
) -> EventEnvelope:
    if secret:
        supplied = headers.get("x-hub-signature-256", "")
        expected = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(supplied, expected):
            raise WebhookSignatureError("invalid GitHub webhook signature")
    delivery = headers.get("x-github-delivery")
    event_name = headers.get("x-github-event")
    if not delivery or not event_name:
        raise ValidationError("GitHub webhook requires delivery and event headers")
    action = str(payload.get("action", "received"))
    repository = payload.get("repository") if isinstance(payload.get("repository"), dict) else {}
    repo_name = str(repository.get("full_name", "unknown/repository"))
    number = payload.get("number")
    subject_type = "pull_request" if "pull_request" in payload else event_name
    subject_id = f"{repo_name}#{number}" if number is not None else repo_name
    sender = payload.get("sender") if isinstance(payload.get("sender"), dict) else {}
    return EventEnvelope.from_dict(
        {
            "source": "github",
            "externalId": delivery,
            "type": f"github.{event_name}.{action}",
            "occurredAt": occurred_at,
            "subject": {"type": subject_type, "id": subject_id},
            "actor": {"type": "user", "id": str(sender.get("login", "github"))},
            "trust": "untrusted",
            "labels": ["webhook", "github", event_name, action],
            "data": payload,
        }
    )


def _payload_hash(source: str, payload: JsonDict) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{source}:{canonical}".encode()).hexdigest()
