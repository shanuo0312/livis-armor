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
