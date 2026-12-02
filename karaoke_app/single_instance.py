"""0.19.2: una sola ventana de la app.

Si se abre la app otra vez (doble clic en el icono con la app ya abierta), la segunda avisa a la
primera, que se pone delante, y se cierra. Antes se abrían dos: dos colas de trabajo sobre la
misma GPU y la misma biblioteca, pisándose.
"""
from __future__ import annotations

import hashlib
import os

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


def server_name(library_dir) -> str:
    # Una por usuario y biblioteca (las pruebas usan otra biblioteca y no chocan con la app)
    key = f"{os.environ.get('USERNAME') or os.environ.get('USER') or ''}|{library_dir}"
    return "KaraokeIA-" + hashlib.blake2b(key.encode("utf-8"), digest_size=8).hexdigest()


def tell_running(name: str, timeout_ms: int = 800) -> bool:
    """True si ya hay otra ventana abierta (y se le ha pedido que se ponga delante)."""
    sock = QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(timeout_ms):
        return False
    sock.write(b"mostrar\n")
    sock.flush()
    sock.waitForBytesWritten(timeout_ms)
    sock.disconnectFromServer()
    return True


class InstanceServer(QObject):
    """Escucha a las ventanas que se abran después; `show_requested` pide ponerse delante."""

    show_requested = Signal()

    def __init__(self, name: str):
        super().__init__()
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        if not self.server.listen(name):
            # Quedó colgado de una vez que la app se cerró de golpe
            QLocalServer.removeServer(name)
            self.server.listen(name)
        self.server.newConnection.connect(self._on_connection)

    def _on_connection(self) -> None:
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            sock.readyRead.connect(lambda s=sock: (s.readAll(), self.show_requested.emit()))
            sock.disconnected.connect(sock.deleteLater)


def bring_to_front(window) -> None:
    from PySide6.QtCore import Qt

    if window.isMinimized():
        window.showNormal()
    window.show()
    window.setWindowState((window.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
    window.raise_()
    window.activateWindow()
