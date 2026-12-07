from __future__ import annotations

from threading import Thread

from livis_armor.contracts.errors import ArmorError
from livis_armor.core.application import ArmorApplication
from livis_armor.ui.server import create_server


def serve_desktop(
    application: ArmorApplication,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    width: int = 1440,
    height: int = 920,
) -> None:
    try:
        import webview
    except ImportError as exc:  # pragma: no cover - depends on optional GUI runtime
        raise ArmorError(
            "desktop support is not installed; run: pip install -e '.[desktop]'"
        ) from exc

    server = create_server(application, host=host, port=port)
    thread = Thread(target=server.serve_forever, name="livis-desktop-server", daemon=True)
    thread.start()
    url = f"http://{host}:{server.server_port}"
    try:
        webview.create_window("Livis Armor · Command Nexus", url, width=width, height=height)
        webview.start()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
