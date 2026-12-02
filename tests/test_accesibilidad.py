"""Accesibilidad: nombres para lectores de pantalla, foco visible y barra de posición con teclado."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent))
from test_ajustes_015 import _window  # noqa: E402
from test_core import libdir  # noqa: E402,F401

from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QLineEdit, QPushButton, QSlider  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def _unnamed(root, types):
    """Controles sin nombre para el lector de pantalla (o con solo un símbolo: −, +, M, S…).

    Vale el nombre accesible, el texto del botón o la etiqueta compañera (QFormLayout.addRow / setBuddy),
    que es lo que NVDA lee en Windows.
    """
    from PySide6.QtWidgets import QLabel

    buddies = {id(lab.buddy()): lab.text() for lab in root.findChildren(QLabel) if lab.buddy()}
    out = []
    for t in types:
        for w in root.findChildren(t):
            if isinstance(w.parent(), QComboBox) or w.parent().inherits("QAbstractSpinBox"):
                continue  # piezas internas del propio Qt
            name = w.accessibleName() or (w.text() if isinstance(w, QPushButton) else "") or buddies.get(id(w), "")
            if len(name.strip()) <= 2:
                out.append(f"{type(w).__name__} {w.objectName() or w.toolTip()[:40]!r} = {name!r}")
    return out


def test_controles_con_nombre(libdir, monkeypatch):
    w, settings, L = _window(libdir, monkeypatch, party_port=18841)
    win = w.open_settings()
    for root in (w, win):
        assert _unnamed(root, (QSlider, QComboBox, QPushButton, QLineEdit, QAbstractSpinBox)) == []
    names = {s.accessibleName() for s in w.findChildren(QSlider)}
    assert {"Posición de la canción", "Volumen de la voz guía", "Volumen de la música"} <= names
    assert any(b.accessibleName().startswith("Silenciar ") for b in w.findChildren(QPushButton))
    assert any(b.accessibleName() == "Subir medio tono" for b in w.findChildren(QPushButton))
    assert w.search.accessibleName() and w.view_filter.accessibleName()
    assert all(b.accessibleName() for b in w.view_filter.buttons.values())
    win.close()
    w.close()


def test_barra_de_posicion_con_teclado():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    from karaoke_app.ui.main_window import SeekSlider

    app = QApplication.instance() or QApplication([])  # noqa: F841
    s = SeekSlider()
    s.setRange(0, 1000)
    s.setPageStep(50)
    got = []
    s.seek_requested.connect(got.append)
    s.keyPressEvent(QKeyEvent(QKeyEvent.KeyPress, Qt.Key_PageUp, Qt.NoModifier))
    s.keyPressEvent(QKeyEvent(QKeyEvent.KeyPress, Qt.Key_End, Qt.NoModifier))
    s.keyPressEvent(QKeyEvent(QKeyEvent.KeyPress, Qt.Key_End, Qt.NoModifier))  # ya al final: no salta otra vez
    assert got == [50, 1000]


def test_foco_visible_en_la_hoja_de_estilos():
    from karaoke_app.app import STYLE

    for sel in ("QPushButton:focus", "QComboBox:focus", "QSlider::handle:horizontal:focus",
                "QCheckBox::indicator:focus"):
        assert sel in STYLE


def test_pagina_del_movil():
    html = (ROOT / "karaoke_app" / "party_page.html").read_text(encoding="utf-8")
    assert 'aria-controls="tabCola"' in html and 'role="tabpanel"' in html
    assert "ArrowRight" in html  # pestañas con flechas
    assert "queueKey" in html     # la cola no se rehace (ni quita el foco) si no ha cambiado
    assert "--accent: #c93589" in html  # blanco sobre rosa con contraste 4.8:1
