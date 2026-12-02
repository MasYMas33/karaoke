"""Punto de entrada de la aplicación."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication

from . import __version__, config, error_reports
from .engine_setup import engine_installed
from .jobs import JobQueue
from .library import Library
from .ui.main_window import MainWindow

STYLE = """
QWidget { font-size: 10.5pt; }
QMainWindow, QStackedWidget > QWidget { background: #1e1f22; }

/* Menú lateral */
QFrame#sidebar { background: #141518; border-right: 1px solid #2a2c30; }
QLabel#logo { font-size: 17pt; font-weight: 700; color: #e85fb6; padding-left: 6px; }
QLabel#sectionLabel { color: #7d828a; font-size: 8.5pt; font-weight: 600; letter-spacing: 1px; padding: 6px 8px 2px 8px; }
QPushButton#navButton { text-align: left; padding: 9px 12px; border: 1px solid transparent; border-radius: 8px;
    background: transparent; font-size: 11.5pt; font-weight: 600; color: #c9ccd1; }
QPushButton#navButton:hover { background: #24262a; }
QPushButton#navButton:checked { background: #2e2231; color: #ff7ac8; }
QPushButton#sideLink { text-align: left; padding: 7px 12px; border: 1px solid transparent; border-radius: 8px;
    background: transparent; color: #c9ccd1; }
QPushButton#sideLink:hover { background: #24262a; color: white; }
QLabel#muted { color: #8b9098; }

/* Ventana de Ajustes (0.15) */
QDialog#settingsWindow { background: #1e1f22; }
QListWidget#settingsNav { background: #141518; border: none; border-right: 1px solid #2a2c30;
    padding: 12px 8px; outline: none; }
QListWidget#settingsNav::item { padding: 8px 12px; border-radius: 8px; color: #c9ccd1; }
QListWidget#settingsNav::item:disabled { color: #7d828a; padding: 14px 8px 2px 8px; }
QListWidget#settingsNav::item:hover:enabled { background: #24262a; }
QListWidget#settingsNav::item:selected { background: #2e2231; color: #ff7ac8; }
QFrame#settingsLine { color: #2a2c30; }
QPushButton#micButton:checked { background: #1f7a4d; color: white; border: none; }

/* Contenido */
QLabel#pageTitle { font-size: 20pt; font-weight: 700; }
QLabel#songTitle { font-size: 18pt; font-weight: 700; }
QLabel#stemTitle { font-weight: 600; }
QLabel#hint { color: #8b9098; font-size: 12pt; }
QLineEdit#search { padding: 8px 12px; border-radius: 18px; border: 1px solid #34373c; background: #17181b; }
QLineEdit#search:focus { border-color: #c846a0; }
QComboBox { padding: 6px 10px; border-radius: 6px; background: #2b2d31; border: 1px solid #3a3c41; }
QComboBox:hover { border-color: #55585e; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView { background: #2b2d31; selection-background-color: #5a2a4c; }
QPushButton { padding: 7px 14px; border-radius: 6px; background: #2b2d31; border: 1px solid #3a3c41; }
QPushButton:hover { background: #34363b; }
QPushButton:pressed { background: #3d3f45; }
QPushButton:disabled { color: #6b6f76; background: #232428; border-color: #2c2e32; }
QPushButton::menu-indicator { subcontrol-position: right center; right: 6px; }
QGroupBox { font-weight: 700; border: 1px solid #2f3136; border-radius: 8px; margin-top: 14px; padding: 10px 8px 6px 8px; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QCheckBox { spacing: 8px; }
QPushButton#primary { background: #bf3f99; color: white; font-weight: 600; border: none; }
QPushButton#primary:hover { background: #b8358f; }
QPushButton#primary:disabled { background: #4a3a45; color: #9a8f96; }
QPushButton:checked { background: #b3261e; color: white; }
QTableWidget#library { border: none; background: #1e1f22; alternate-background-color: #222327;
    selection-background-color: #5a2a4c; }
QTableWidget#library::item { padding: 0 8px; border: none; }
QHeaderView::section { background: #1e1f22; color: #8b9098; border: none; border-bottom: 1px solid #2f3136;
    padding: 6px 8px; font-weight: 600; }
QTabWidget::pane { border: 1px solid #2f3136; border-radius: 6px; top: -1px; }
QTabBar::tab { padding: 7px 18px; border: none; color: #9aa0a6; }
QTabBar::tab:selected { color: white; border-bottom: 2px solid #e85fb6; }
QLabel#lyricsPreview { background: #111214; border: 1px solid #2f3136; border-radius: 8px; padding: 16px; font-size: 15pt; }
QProgressBar { border: none; background: #2f3136; border-radius: 3px; }
QProgressBar::chunk { background: #e85fb6; border-radius: 3px; }

/* Cola (derecha) */
QFrame#queueBox { background: #18191c; border-left: 1px solid #2a2c30; }
QFrame#queueBox QListWidget { border: none; background: transparent; }
QFrame#queueBox QListWidget::item { padding: 6px 4px; border-bottom: 1px solid #25272b; }
QFrame#queueBox QListWidget::item:selected { background: #3a2536; color: white; }

QPushButton#segButton { border: 1px solid #3a3c41; background: #222327; color: #c9ccd1; padding: 7px 10px;
    font-weight: 600; }
QPushButton#segButton[pos="left"] { border-top-right-radius: 0; border-bottom-right-radius: 0; }
QPushButton#segButton[pos="right"] { border-top-left-radius: 0; border-bottom-left-radius: 0; border-left: none; }
QPushButton#segButton[pos="middle"] { border-radius: 0; border-left: none; }
QPushButton#segButton:checked { background: #bf3f99; color: white; border-color: #bf3f99; }
QLabel#infoTitle { font-size: 15pt; font-weight: 700; }
QLabel#infoBadge { border-radius: 9px; padding: 3px 10px; font-weight: 600; background: #2f3136; color: #c9ccd1; }
QLabel#infoBadge[state="ready"] { background: #1f3b2b; color: #5fd38d; }
QLabel#infoBadge[state="partial"] { background: #3b331f; color: #f0b35a; }
QLabel#infoDetails { padding-top: 4px; }
QFrame#queueBox QScrollArea, QFrame#queueBox QScrollArea > QWidget > QWidget { background: transparent; }
QLabel#queueTitle { font-size: 13pt; font-weight: 700; }
QProgressBar#totalBar { background: #2f3136; border-radius: 4px; }
QProgressBar#totalBar::chunk { background: #5fd38d; border-radius: 4px; }
QLabel#markCount { color: #ff7ac8; font-weight: 600; }
QTableWidget#library::indicator, QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid #6b6f76;
    border-radius: 4px; background: #17181b; }
QTableWidget#library::indicator:checked, QCheckBox::indicator:checked { background: #e85fb6; border-color: #e85fb6;
    image: none; }
QCheckBox::indicator:indeterminate { background: #7a3a66; border-color: #e85fb6; }
QLabel#eta { font-size: 10.5pt; }
QLabel#queueNow { background: #222327; border-radius: 8px; padding: 10px; }

/* 0.20: páginas con recuadros (Turnos, Preparación), barra de marcadas y menú del micro */
QFrame#card { background: #232428; border: 1px solid #34363b; border-radius: 10px; }
QFrame#errorCard { background: #26221c; border: 1px solid #5a4a2a; border-radius: 10px; }
QLabel#cardTitle { font-size: 11.5pt; font-weight: 700; }
QFrame#card QListWidget, QFrame#errorCard QListWidget, QListWidget#turnsList { border: none; background: transparent; }
QFrame#card QListWidget::item, QFrame#errorCard QListWidget::item { padding: 8px 6px; border-bottom: 1px solid #2f3136; }
QFrame#card QListWidget::item:selected, QFrame#errorCard QListWidget::item:selected { background: #3a2536; color: white; }
QFrame#card QScrollArea, QFrame#card QScrollArea > QWidget > QWidget { background: transparent; }
QFrame#markBar { background: #2e2231; border: 1px solid #5a2a4c; border-radius: 8px; }
QPushButton#flat, QPushButton#linkButton { background: transparent; border: 1px solid transparent; }
QPushButton#flat:hover { background: #2b2d31; }
QPushButton#linkButton { color: #ff7ac8; padding: 4px 2px; font-weight: 600; }
QPushButton#linkButton:hover { color: #ffd1ec; text-decoration: underline; }
QPushButton#prepCard { text-align: left; padding: 10px 12px; border-radius: 8px; background: #1d1e22;
    border: 1px solid #2f3136; color: #c9ccd1; font-size: 9.5pt; }
QPushButton#prepCard:hover { background: #24262a; }
QFrame#micQuick { background: #2b2d31; border: 1px solid #4a4c52; border-radius: 10px; }
QPushButton#micButton { border-top-right-radius: 0; border-bottom-right-radius: 0; }
QPushButton#micMenuButton { border-top-left-radius: 0; border-bottom-left-radius: 0; border-left: none;
    padding: 7px 9px; }
/* Los fondos de las zonas con barra de desplazamiento (Ajustes) siguen el tema oscuro */
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }

/* Reproductor (abajo) */
QFrame#playerBar { background: #111214; border-top: 1px solid #2a2c30; }
QLabel#npTitle { font-size: 11.5pt; font-weight: 700; }
QPushButton#playButton { background: #bf3f99; color: white; border: none; border-radius: 20px;
    min-width: 92px; min-height: 40px; font-weight: 700; }
QPushButton#playButton:hover { background: #b8358f; }
QPushButton#playButton:disabled { background: #3a3036; color: #8a7f86; }
QSlider::groove:horizontal { height: 4px; background: #3a3c41; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #e85fb6; border-radius: 2px; }
QSlider::handle:horizontal { background: white; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }

/* Mezclador */
QWidget#strip, QWidget#masterStrip { background: #232428; border-radius: 8px; }
QWidget#masterStrip { background: #2a2230; }
QProgressBar#meter { background: #151619; border-radius: 3px; }
QProgressBar#meter::chunk { border-radius: 3px; background: qlineargradient(x1:0, y1:1, x2:0, y2:0,
    stop:0 #3fbf74, stop:0.7 #e0c34a, stop:1 #e5484d); }
QSlider::groove:vertical { width: 4px; background: #3a3c41; border-radius: 2px; }
QSlider::add-page:vertical { background: #e85fb6; border-radius: 2px; }
QSlider::handle:vertical { background: white; height: 14px; width: 14px; margin: 0 -5px; border-radius: 7px; }
QPushButton#soloButton:checked { background: #c9a227; color: #1e1f22; }
QFrame#karaokeMixer { background: #141018; border-top: 1px solid #3a2536; }

/* Foco del teclado visible (accesibilidad, WCAG 2.4.7): con la hoja de estilos Qt deja de dibujar
   el recuadro de foco, así que se marca con un borde rosa que contrasta con el fondo */
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QPushButton#navButton:focus, QPushButton#sideLink:focus, QPushButton#segButton:focus,
QPushButton#linkButton:focus, QPushButton#flat:focus, QPushButton#prepCard:focus { border: 1px solid #ff7ac8; }
QPushButton#primary:focus, QPushButton#playButton:focus { border: 2px solid #ffd1ec; }
QSlider::handle:horizontal:focus, QSlider::handle:vertical:focus { background: #ff7ac8; border: 2px solid white; }
QCheckBox::indicator:focus { border: 2px solid #ff7ac8; }
QTableWidget#library:focus, QListWidget:focus { border: 1px solid #ff7ac8; }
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
        # 0.18.0: antes de escribir, mirar si la sesión anterior se cerró de golpe (se manda a Sentry)
        if log_path.exists():
            error_reports.check_log_for_crash(log_path)
        if log_path.exists() and log_path.stat().st_size > 5_000_000:
            log_path.replace(log_dir / "karaoke.anterior.log")
        stream = open(log_path, "a", encoding="utf-8", buffering=1, errors="replace")
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream
    # 0.17.2: si la app se cierra de golpe (fallo dentro de CUDA, PortAudio o Qt) queda en el
    # registro en qué hilo y en qué línea estaba, en vez de no dejar ningún rastro
    try:
        import faulthandler
        from datetime import datetime

        print(f"{error_reports.OPENED} {datetime.now():%Y-%m-%d %H:%M:%S} · v{__version__} ---", file=sys.stderr, flush=True)
        faulthandler.enable(sys.stderr, all_threads=True)
    except Exception:  # noqa: BLE001 - sin un archivo real (pruebas) no hace falta
        pass
    return log_path


def main() -> int:
    app = QApplication(sys.argv)
    # 0.19.2: si la app ya está abierta, se pone delante y esta se cierra (antes de tocar el
    # registro o la cola)
    from . import single_instance

    instance_name = single_instance.server_name(config.LIBRARY_DIR)
    if single_instance.tell_running(instance_name):
        return 0
    instance = single_instance.InstanceServer(instance_name)
    setup_console_log()
    config.activate_engine_path()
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
    error_reports.start(settings)  # informes de errores (Sentry), si están permitidos en Ajustes
    library = Library()
    jobs = JobQueue(library, settings)
    if engine_installed():
        jobs.restore()  # retomar la cola que quedó pendiente al cerrar
    window = MainWindow(library, settings, jobs)
    window.show()
    instance.show_requested.connect(lambda: single_instance.bring_to_front(window))
    if not engine_installed():
        QTimer.singleShot(400, window.offer_engine_install)
    elif config.INSTALLED:
        QTimer.singleShot(2000, window.check_updates)
    code = app.exec()
    library.close()
    error_reports.flush()
    # 0.18.0: marca de cierre normal; si falta, al abrir otra vez se sabe que se cerró de golpe
    print(f"{error_reports.CLOSED} ---", file=sys.stderr, flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
