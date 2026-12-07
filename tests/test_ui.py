import hashlib
import hmac
import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

from livis_armor.core.application import ArmorApplication
from livis_armor.core.rules import RuleEngine
from livis_armor.ledger.sqlite import SQLiteStore
from livis_armor.plugins.runners import RunnerRegistry
from livis_armor.ui.server import make_handler


def test_dashboard_and_health_endpoint(tmp_path) -> None:
    app = ArmorApplication(SQLiteStore(tmp_path / "armor.db"), RuleEngine([]), RunnerRegistry())
    app.initialize()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        connection.request("GET", "/api/v1/health")
        health = connection.getresponse()
        assert health.status == 200
        assert b'"status": "online"' in health.read()

        connection.request("GET", "/api/v1/ledger")
        ledger = connection.getresponse()
        assert ledger.status == 200
        assert b'"items": []' in ledger.read()

        connection.request("GET", "/")
        page = connection.getresponse()
        assert page.status == 200
        assert b"ARMOR NEXUS" in page.read()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_http_api_and_generic_webhook(tmp_path) -> None:
    app = ArmorApplication(SQLiteStore(tmp_path / "armor.db"), RuleEngine([]), RunnerRegistry())
    app.initialize()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        event = {
            "source": "crm",
            "externalId": "ticket-1",
            "type": "ticket.created",
            "occurredAt": "2026-11-12T00:00:00.000Z",
            "subject": {"type": "ticket", "id": "1"},
            "data": {"title": "Customer needs help"},
        }
        connection.request(
            "POST",
            "/api/v1/events",
            body=json.dumps(event),
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        assert response.status == 202
        assert json.loads(response.read())["duplicate"] is False

        webhook = {"id": "incident-1", "eventType": "incident.opened", "severity": "high"}
        connection.request(
            "POST",
            "/webhooks/v1/monitoring",
            body=json.dumps(webhook),
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        assert response.status == 202
        result = json.loads(response.read())
        assert result["eventId"].startswith("evt_")

        connection.request(
            "POST",
            "/api/v1/runs",
            body=json.dumps({"text": "Run from HTTP", "runner": "echo"}),
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        assert response.status == 202
        assert len(json.loads(response.read())["runIds"]) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_github_webhook_signature(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LIVIS_GITHUB_WEBHOOK_SECRET", "test-secret")
    app = ArmorApplication(SQLiteStore(tmp_path / "armor.db"), RuleEngine([]), RunnerRegistry())
    app.initialize()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    payload = {
        "action": "opened",
        "number": 42,
        "repository": {"full_name": "acme/armor"},
        "pull_request": {"title": "Add API"},
        "sender": {"login": "octocat"},
    }
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "delivery-42",
        "X-Hub-Signature-256": signature,
    }
    try:
        connection = HTTPConnection("127.0.0.1", server.server_port, timeout=2)
        connection.request("POST", "/webhooks/v1/github", body=body, headers=headers)
        response = connection.getresponse()
        assert response.status == 202
        response.read()

        headers["X-Hub-Signature-256"] = "sha256=invalid"
        headers["X-GitHub-Delivery"] = "delivery-invalid"
        connection.request("POST", "/webhooks/v1/github", body=body, headers=headers)
        response = connection.getresponse()
        assert response.status == 401
        response.read()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
