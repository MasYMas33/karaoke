"""Punto de entrada de la aplicación."""
from __future__ import annotations

import sys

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


def main() -> int:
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
