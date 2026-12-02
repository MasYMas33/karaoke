"""Actualizaciones: busca versiones nuevas en GitHub Releases y las instala encima.

El instalador nuevo se instala sobre el anterior (mismo identificador de Inno Setup), así que
no hay que desinstalar nada. La biblioteca, los ajustes, el motor de IA y los modelos viven
fuera de la carpeta de la app y se conservan.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from . import __version__, config

REPO = "MasYMas33/karaoke"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
USER_AGENT = "KaraokeIA-updater"


@dataclass
class Release:
    version: str
    notes: str
    installer_url: str
    installer_name: str
    size: int


def parse_version(text: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", text.split("+")[0].split("-")[0])
    return tuple(int(n) for n in nums[:3]) or (0,)


def is_newer(remote: str, local: str = __version__) -> bool:
    return parse_version(remote) > parse_version(local)


def release_from_json(data: dict) -> Release | None:
    for asset in data.get("assets", []):
        name = asset.get("name", "")
        if name.lower().endswith(".exe"):
            return Release(
                version=data.get("tag_name", "").lstrip("v"),
                notes=data.get("body") or "",
                installer_url=asset["browser_download_url"],
                installer_name=name,
                size=int(asset.get("size", 0)),
            )
    return None


def fetch_latest(timeout: float = 10) -> Release | None:
    req = urllib.request.Request(LATEST_URL, headers={"User-Agent": USER_AGENT,
                                                      "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return release_from_json(json.loads(resp.read().decode("utf-8")))


class UpdateChecker(QObject):
    """Consulta GitHub en segundo plano y avisa con una señal."""

    found = Signal(object)  # Release
    up_to_date = Signal()
    error = Signal(str)

    def check(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            release = fetch_latest()
        except Exception as exc:
            self.error.emit(str(exc))
            return
        if release and is_newer(release.version):
            self.found.emit(release)
        else:
            self.up_to_date.emit()


class _Downloader(QObject):
    progress = Signal(int, int)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, release: Release):
        super().__init__()
        self.release = release
        self.cancelled = False

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            dest = Path(tempfile.gettempdir()) / self.release.installer_name
            req = urllib.request.Request(self.release.installer_url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as resp, open(dest, "wb") as out:
                total = int(resp.headers.get("Content-Length") or self.release.size or 0)
                got = 0
                while True:
                    if self.cancelled:
                        return
                    chunk = resp.read(1 << 16)
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
                    self.progress.emit(got, total)
            if total and got != total:  # 0.17.2: no ejecutar un instalador a medias
                dest.unlink(missing_ok=True)
                self.failed.emit(f"La descarga se cortó ({got} de {total} bytes). Vuelve a intentarlo.")
                return
            self.done.emit(str(dest))
        except Exception as exc:
            self.failed.emit(str(exc))


class UpdateDialog(QDialog):
    def __init__(self, release: Release, parent=None):
        super().__init__(parent)
        self.release = release
        self.setWindowTitle("Actualización disponible")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        title = QLabel(f"<b>Hay una versión nueva: {release.version}</b> (tienes la {__version__})")
        layout.addWidget(title)
        info = QLabel("Se instala encima de la actual. Tu biblioteca, tus ajustes y el motor de IA "
                      "se conservan. La app se cerrará y volverá a abrirse sola.")
        info.setWordWrap(True)
        layout.addWidget(info)
        if release.notes.strip():
            notes = QTextBrowser()
            notes.setMarkdown(release.notes)
            notes.setMaximumHeight(180)
            layout.addWidget(notes)
        self.status = QLabel("")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.status.hide()
        self.bar.hide()
        layout.addWidget(self.status)
        layout.addWidget(self.bar)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_later = QPushButton("Más tarde")
        self.btn_later.clicked.connect(self.reject)
        self.btn_go = QPushButton("Actualizar ahora")
        self.btn_go.setDefault(True)
        self.btn_go.clicked.connect(self._start)
        row.addWidget(self.btn_later)
        row.addWidget(self.btn_go)
        layout.addLayout(row)
        self.downloader: _Downloader | None = None

    def _start(self) -> None:
        if not config.INSTALLED:
            self.status.setText("Estás usando la versión desde el código; descarga el instalador desde GitHub.")
            self.status.show()
            return
        self.btn_go.setEnabled(False)
        self.btn_go.setText("Descargando…")
        self.status.setText("Descargando la versión nueva…")
        self.status.show()
        self.bar.show()
        self.downloader = _Downloader(self.release)
        self.downloader.progress.connect(self._progress, Qt.QueuedConnection)
        self.downloader.done.connect(self._install, Qt.QueuedConnection)
        self.downloader.failed.connect(self._failed, Qt.QueuedConnection)
        self.downloader.start()

    def _progress(self, got: int, total: int) -> None:
        if total:
            self.bar.setValue(int(got / total * 1000))
            self.status.setText(f"Descargando… {got / 1e6:.0f} de {total / 1e6:.0f} MB")

    def _failed(self, message: str) -> None:
        self.status.setText(f"No se pudo descargar la actualización: {message}")
        self.btn_go.setEnabled(True)
        self.btn_go.setText("Reintentar")

    def _install(self, path: str) -> None:
        self.status.setText("Instalando… la app se cerrará y volverá a abrirse.")
        # /SILENT: sin preguntas. El instalador cierra la app, la actualiza y la vuelve a abrir.
        flags = 0x00000008 if os.name == "nt" else 0  # DETACHED_PROCESS
        subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                         creationflags=flags, close_fds=True)
        QApplication.instance().quit()

    def reject(self) -> None:
        if self.downloader:
            self.downloader.cancelled = True
        super().reject()
