"""Descarga del motor de IA (PyTorch con CUDA) desde la propia app.

El instalador de la app trae Python y todo lo demás. PyTorch con CUDA ocupa unos 3 GB,
así que se descarga la primera vez que se abre la app, con barra de progreso.
"""
from __future__ import annotations

import importlib
import importlib.util
import re
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from . import config

TORCH_INDEX_URL = "https://download.pytorch.org/whl/cu128"
APPROX_SIZE = "unos 3 GB"
# 0.17.2: versión acotada. Sin límite, cada instalación nueva bajaba el PyTorch más reciente,
# que puede no funcionar con la versión de Demucs / audio-separator que lleva la app.
# 2.11 es la que funciona en el PC de pruebas (RTX 5060, CUDA 12.8). Ahora con versión exacta
# (la que tiene instalada el portátil de pruebas, 2.11.0+cu128), como el resto del instalador.
TORCH_SPEC = "torch==2.11.0"

_PROGRESS_RE = re.compile(r"^Progress (\d+) of (\d+)")
_DOWNLOADING_RE = re.compile(r"^\s*Downloading (\S+)")


def engine_installed() -> bool:
    config.activate_engine_path()
    importlib.invalidate_caches()
    return importlib.util.find_spec("torch") is not None


def python_for_pip() -> str:
    exe = Path(sys.executable)
    # Con pythonw.exe no se abre ventana de consola, y pip funciona igual con salida redirigida
    return str(exe)


def pip_args() -> list[str]:
    args = [
        "-m", "pip", "install",
        "--disable-pip-version-check",
        "--no-input",
        "--progress-bar", "raw",
        TORCH_SPEC,
        "--index-url", TORCH_INDEX_URL,
    ]
    if config.INSTALLED:
        # Fuera de la carpeta de la app: así sobrevive a las actualizaciones y no hay que
        # volver a descargar 3 GB cada vez que instalas una versión nueva.
        config.ENGINE_DIR.mkdir(parents=True, exist_ok=True)
        args += ["--target", str(config.ENGINE_DIR), "--upgrade"]
    return args


def fmt_gb(n: int) -> str:
    return f"{n / 1e9:.2f}".replace(".", ",") + " GB" if n >= 1e8 else f"{n / 1e6:.0f} MB"


class PipOutputParser:
    """Convierte la salida de pip en (fracción 0..1 o None, mensaje)."""

    def __init__(self):
        self.current_file = ""

    def feed(self, line: str) -> tuple[float | None, str] | None:
        line = line.rstrip()
        m = _PROGRESS_RE.match(line)
        if m:
            cur, total = int(m.group(1)), int(m.group(2))
            if total <= 0:
                return None, f"Descargando {self.current_file}…"
            name = self.current_file or "archivos"
            return cur / total, f"Descargando {name}: {fmt_gb(cur)} de {fmt_gb(total)}"
        m = _DOWNLOADING_RE.match(line)
        if m:
            url = m.group(1)
            self.current_file = url.rsplit("/", 1)[-1].split("-")[0]
            return None, f"Descargando {self.current_file}…"
        if line.startswith("Installing collected packages"):
            return None, "Instalando (puede tardar un par de minutos)…"
        if line.startswith("Successfully installed"):
            return 1.0, "Instalado"
        return None


class EngineInstallDialog(QDialog):
    """Explica qué se va a descargar y lo descarga con barra de progreso."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Descargar el motor de IA")
        self.setMinimumWidth(560)
        self.process: QProcess | None = None
        self.parser = PipOutputParser()
        self.succeeded = False

        layout = QVBoxLayout(self)
        self.text = QLabel(
            "<b>Falta descargar el motor de IA</b><br><br>"
            "Para separar las pistas con tu tarjeta NVIDIA, la app necesita PyTorch con CUDA "
            f"({APPROX_SIZE}). Se descarga una sola vez y se guarda dentro de la app; "
            "no se instala nada más en tu ordenador.<br><br>"
            "La primera vez que separes una canción también se descargan los modelos de separación "
            "(unos 2 GB), y la primera vez que sincronices una letra, el modelo de voz de ese idioma "
            "(de 0,4 a 1,3 GB). Todo esto se conserva al instalar versiones nuevas de la app."
        )
        self.text.setWordWrap(True)
        layout.addWidget(self.text)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.status.hide()
        self.bar.hide()
        layout.addWidget(self.status)
        layout.addWidget(self.bar)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(400)
        self.log.setMinimumHeight(140)
        self.log.hide()
        layout.addWidget(self.log)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.btn_later = QPushButton("Más tarde")
        self.btn_later.clicked.connect(self.reject)
        self.btn_start = QPushButton("Descargar ahora")
        self.btn_start.setDefault(True)
        self.btn_start.clicked.connect(lambda: self.start())
        buttons.addWidget(self.btn_later)
        buttons.addWidget(self.btn_start)
        layout.addLayout(buttons)

    # ---- proceso ---------------------------------------------------------
    def start(self, program: str | None = None, args: list[str] | None = None) -> None:
        self.btn_start.setEnabled(False)
        self.btn_start.setText("Descargando…")
        self.btn_later.setText("Cancelar")
        self.status.setText("Conectando…")
        self.status.show()
        self.bar.setRange(0, 0)  # indeterminada hasta saber el tamaño
        self.bar.show()

        self.process = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("PYTHONIOENCODING", "utf-8")
        self.process.setProcessEnvironment(env)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._read_output)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._error)
        self.process.start(program or python_for_pip(), args if args is not None else pip_args())

    def _read_output(self) -> None:
        data = bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace")
        for line in data.splitlines():
            result = self.parser.feed(line)
            if not _PROGRESS_RE.match(line) and line.strip():
                self.log.appendPlainText(line)
            if result is None:
                continue
            frac, msg = result
            self.status.setText(msg)
            if frac is None:
                self.bar.setRange(0, 0)
            else:
                self.bar.setRange(0, 1000)
                self.bar.setValue(int(frac * 1000))

    def _finished(self, code: int, _status) -> None:
        self._read_output()
        if code == 0 and engine_installed():
            self.succeeded = True
            self.status.setText("Listo. Ya puedes separar pistas.")
            self.bar.setRange(0, 1000)
            self.bar.setValue(1000)
            self.btn_start.hide()
            self.btn_later.setText("Cerrar")
            self.btn_later.clicked.disconnect()
            self.btn_later.clicked.connect(self.accept)
        else:
            self._failed("La descarga no se completó. Revisa tu conexión a internet y vuelve a intentarlo.")

    def _error(self, error) -> None:
        if error == QProcess.FailedToStart:
            self._failed("No se pudo iniciar la descarga.")

    def _failed(self, message: str) -> None:
        self.status.setText(message)
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.log.show()
        self.btn_start.setEnabled(True)
        self.btn_start.setText("Reintentar")
        self.btn_later.setText("Cerrar")

    def reject(self) -> None:
        if self.process and self.process.state() != QProcess.NotRunning:
            self.process.kill()
            self.process.waitForFinished(3000)
        super().reject()
