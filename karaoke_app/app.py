"""Punto de entrada de la aplicación."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication

from . import config
from .engine_setup import engine_installed
from .jobs import JobQueue
from .library import Library
from .ui.main_window import MainWindow

STYLE = """
QWidget { font-size: 10.5pt; }
QLabel#songTitle { font-size: 16pt; font-weight: 600; }
QLabel#stemTitle { font-weight: 600; }
QLabel#lyricsPreview { background: #111214; border: 1px solid #333; border-radius: 6px; padding: 12px; font-size: 14pt; }
QLabel#hint { color: #9aa0a6; font-size: 12pt; }
QPushButton { padding: 6px 12px; }
QPushButton:checked { background: #b3261e; color: white; }
QToolBar { spacing: 6px; padding: 4px; }
"""


def dark_palette() -> QPalette:
    p = QPalette()
    base, alt, text, accent = QColor(30, 31, 34), QColor(43, 45, 49), QColor(230, 230, 230), QColor(200, 70, 160)
    p.setColor(QPalette.Window, base)
    p.setColor(QPalette.WindowText, text)
    p.setColor(QPalette.Base, QColor(24, 25, 27))
    p.setColor(QPalette.AlternateBase, alt)
    p.setColor(QPalette.ToolTipBase, alt)
    p.setColor(QPalette.ToolTipText, text)
    p.setColor(QPalette.Text, text)
    p.setColor(QPalette.Button, alt)
    p.setColor(QPalette.ButtonText, text)
    p.setColor(QPalette.Highlight, accent)
    p.setColor(QPalette.HighlightedText, QColor(255, 255, 255))
    p.setColor(QPalette.PlaceholderText, QColor(150, 150, 150))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor(120, 120, 120))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(120, 120, 120))
    p.setColor(QPalette.Disabled, QPalette.WindowText, QColor(120, 120, 120))
    return p


def setup_console_log() -> Path:
    """Con pythonw.exe (app instalada) no hay consola y sys.stdout/sys.stderr son None.

    Cualquier librería que escriba en ellos (barras de progreso de descargas, avisos…) rompe
    con "'NoneType' object has no attribute 'write'". Los mandamos a un archivo de registro,
    que además sirve para diagnosticar errores.
    """
    log_dir = config.DATA_DIR / "registro"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "karaoke.log"
    if sys.stdout is None or sys.stderr is None:
        if log_path.exists() and log_path.stat().st_size > 5_000_000:
            log_path.replace(log_dir / "karaoke.anterior.log")
        stream = open(log_path, "a", encoding="utf-8", buffering=1, errors="replace")
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream
    return log_path


def main() -> int:
    setup_console_log()
    config.activate_engine_path()
    app = QApplication(sys.argv)
    app.setApplicationName("Karaoke IA")
    app.setStyle("Fusion")
    app.setPalette(dark_palette())
    app.setStyleSheet(STYLE)
    for icon in (config.APP_ROOT / "karaoke.ico", config.APP_ROOT / "packaging" / "karaoke.ico"):
        if icon.exists():
            app.setWindowIcon(QIcon(str(icon)))
            break

    config.ensure_dirs()
    settings = config.Settings.load()
    library = Library()
    jobs = JobQueue(library, settings)
    if engine_installed():
        jobs.restore()  # retomar la cola que quedó pendiente al cerrar
    window = MainWindow(library, settings, jobs)
    window.show()
    if not engine_installed():
        QTimer.singleShot(400, window.offer_engine_install)
    elif config.INSTALLED:
        QTimer.singleShot(2000, window.check_updates)
    code = app.exec()
    library.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
