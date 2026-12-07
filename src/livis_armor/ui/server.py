from __future__ import annotations

import json
import mimetypes
import os
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from livis_armor.contracts.errors import (
    ArmorError,
    NotFoundError,
    ValidationError,
    WebhookSignatureError,
)
from livis_armor.contracts.models import EventEnvelope
from livis_armor.core.application import ArmorApplication, _run_to_dict
from livis_armor.core.clock import isoformat
from livis_armor.integrations.webhooks import event_from_webhook

_STATIC = Path(__file__).with_name("static")


def make_handler(application: ArmorApplication) -> type[BaseHTTPRequestHandler]:
    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "LivisArmorUI/0.1"

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                if path == "/api/v1/health":
                    self._json({"status": "online", "service": "livis-armor", "version": "0.1.0"})
                elif path == "/api/v1/stats":
                    stats = application.store.stats()
                    stats["runners"] = list(application.runners.names)
                    self._json(stats)
                elif path == "/api/v1/runs":
                    self._json(
                        {"items": [_run_to_dict(run) for run in application.store.list_runs()]}
                    )
                elif path == "/api/v1/ledger":
                    self._json(application.ledger())
                elif path == "/api/v1/approvals":
                    self._json({"items": application.store.pending_approvals()})
                elif path.startswith("/api/v1/runs/"):
                    self._get_run_resource(path)
                else:
                    self._static(path)
            except NotFoundError as exc:
                self._error(HTTPStatus.NOT_FOUND, str(exc))
            except ArmorError as exc:
                self._error(HTTPStatus.CONFLICT, str(exc))
            except Exception as exc:  # pragma: no cover - defensive HTTP boundary
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                if path == "/api/v1/events":
                    body = self._body()
                    result = application.emit(EventEnvelope.from_dict(body))
                    self._json(_emit_result(result), HTTPStatus.ACCEPTED)
                elif path == "/api/v1/runs":
                    body = self._body()
                    result = application.create_manual_run(
                        str(body.get("text", "")),
                        runner=str(body.get("runner", "echo")),
                        workspace=body.get("workspace"),
                        external_id=body.get("externalId"),
                    )
                    self._json(_emit_result(result), HTTPStatus.ACCEPTED)
                elif path.startswith("/webhooks/v1/"):
                    source = path.removeprefix("/webhooks/v1/").strip("/")
                    if not source or "/" in source:
                        raise ValueError("invalid webhook source")
                    raw_body, body = self._raw_body()
                    event = event_from_webhook(
                        source,
                        body,
                        dict(self.headers.items()),
                        occurred_at=isoformat(application.clock.now()),
                        raw_body=raw_body,
                        github_secret=os.environ.get("LIVIS_GITHUB_WEBHOOK_SECRET"),
                    )
                    result = application.emit(event)
                    self._json(_emit_result(result), HTTPStatus.ACCEPTED)
                elif path.startswith("/api/v1/approvals/") and path.endswith("/decisions"):
                    approval_id = path.removeprefix("/api/v1/approvals/").removesuffix("/decisions")
                    body = self._body()
                    run_id = application.approve(
                        approval_id,
                        str(body.get("decision")),
                        comment=body.get("comment"),
                        expected_effect_hash=body.get("expectedEffectHash"),
                    )
                    self._json({"runId": run_id, "status": "queued"}, HTTPStatus.CREATED)
                elif path == "/api/v1/demo-events":
                    body = self._body()
                    result = application.create_manual_run(
                        str(
                            body.get(
                                "text", "Analyze current system health and summarize findings."
                            )
                        ),
                        runner=str(
                            body.get(
                                "runner",
                                application.runners.names[0]
                                if application.runners.names
                                else "echo",
                            )
                        ),
                    )
                    self._json(asdict(result), HTTPStatus.ACCEPTED)
                else:
                    self._error(HTTPStatus.NOT_FOUND, "resource not found")
            except WebhookSignatureError as exc:
                self._error(HTTPStatus.UNAUTHORIZED, str(exc))
            except ValidationError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
            except ArmorError as exc:
                self._error(HTTPStatus.CONFLICT, str(exc))
            except Exception as exc:  # pragma: no cover - defensive HTTP boundary
                self._error(HTTPStatus.BAD_REQUEST, str(exc))

        def _get_run_resource(self, path: str) -> None:
            remainder = path.removeprefix("/api/v1/runs/").strip("/")
            if remainder.endswith("/events"):
                run_id = remainder.removesuffix("/events").strip("/")
                self._json({"items": [asdict(item) for item in application.store.events(run_id)]})
                return
            self._json(application.inspect(remainder))

        def _static(self, path: str) -> None:
            relative = "index.html" if path in {"", "/"} else path.lstrip("/")
            candidate = (_STATIC / relative).resolve()
            if _STATIC.resolve() not in candidate.parents and candidate != _STATIC.resolve():
                self._error(HTTPStatus.FORBIDDEN, "invalid path")
                return
            if not candidate.exists() or not candidate.is_file():
                self._error(HTTPStatus.NOT_FOUND, "resource not found")
                return
            data = candidate.read_bytes()
            media_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
            self.send_response(HTTPStatus.OK)
            self.send_header(
                "Content-Type",
                f"{media_type}; charset=utf-8" if media_type.startswith("text/") else media_type,
            )
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict[str, Any]:
            return self._raw_body()[1]

        def _raw_body(self) -> tuple[bytes, dict[str, Any]]:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 1_000_000:
                raise ValueError("request body is too large")
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("request body must be an object")
            return raw, body

        def _json(self, value: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
            data = json.dumps(value, ensure_ascii=False, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _error(self, status: HTTPStatus, message: str) -> None:
            self._json({"code": int(status), "message": message}, status)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return DashboardHandler


def create_server(
    application: ArmorApplication, host: str = "127.0.0.1", port: int = 8787
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(application))


def serve_ui(application: ArmorApplication, host: str = "127.0.0.1", port: int = 8787) -> None:
    server = create_server(application, host, port)
    print(f"Livis Armor Console: http://{host}:{server.server_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _emit_result(result: Any) -> dict[str, Any]:
    return {
        "eventId": result.event_id,
        "duplicate": result.duplicate,
        "runIds": list(result.run_ids),
    }
