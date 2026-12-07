import sys
from types import SimpleNamespace

from livis_armor.core.application import ArmorApplication
from livis_armor.core.rules import RuleEngine
from livis_armor.ledger.sqlite import SQLiteStore
from livis_armor.plugins.runners import RunnerRegistry
from livis_armor.ui.desktop import serve_desktop


def test_desktop_window_lifecycle(tmp_path, monkeypatch) -> None:
    calls = []
    fake_webview = SimpleNamespace(
        create_window=lambda *args, **kwargs: calls.append((args, kwargs)),
        start=lambda: calls.append(("start", {})),
    )
    monkeypatch.setitem(sys.modules, "webview", fake_webview)
    app = ArmorApplication(SQLiteStore(tmp_path / "armor.db"), RuleEngine([]), RunnerRegistry())
    app.initialize()

    serve_desktop(app, port=0, width=1200, height=800)

    assert calls[0][0][0] == "Livis Armor · Command Nexus"
    assert calls[0][0][1].startswith("http://127.0.0.1:")
    assert calls[0][1] == {"width": 1200, "height": 800}
    assert calls[1][0] == "start"
