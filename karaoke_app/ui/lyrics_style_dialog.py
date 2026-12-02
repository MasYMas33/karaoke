"""Aspecto de la letra (0.13): tipo de letra, colores, contorno, posición y tamaño, con vista previa."""
from __future__ import annotations

import time
from dataclasses import replace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
)

from .. import config
from ..karaoke_timeline import Timeline
from ..lyric_style import HALIGN, PRESETS, VPOS, LyricStyle
from ..lyrics import Line, Lyrics, Word
from .karaoke_screen import KaraokeCanvas

CUSTOM = "Personalizado"
PREVIEW_LOOP = 8.5  # segundos que dura la animación de la vista previa


def _demo_timeline() -> Timeline:
    def line(text: str, start: float, end: float) -> Line:
        words = text.split()
        step = (end - start) / len(words)
        return Line(text, [Word(w, start + i * step, start + (i + 1) * step) for i, w in enumerate(words)],
                    start, end)

    return Timeline(Lyrics([line("Así se verá la letra en la tele", 0.6, 4.0),
                            line("mientras cantas palabra a palabra", 4.3, 7.6)]))


class _ColorButton(QPushButton):
    def __init__(self, color: str, on_pick, name: str = "Color", parent=None):
        super().__init__(parent)
        self.color = color
        self._name = name
        self._on_pick = on_pick
        self.setFixedWidth(64)
        self.clicked.connect(self._pick)
        self.set_color(color)

    def set_color(self, color: str) -> None:
        self.color = color
        self.setStyleSheet(f"background: {color}; border: 1px solid #888; min-height: 20px;")
        self.setToolTip(color)
        self.setAccessibleName(f"{self._name}: {color}")

    def _pick(self) -> None:
        c = QColorDialog.getColor(QColor(self.color), self, "Elige un color")
        if c.isValid():
            self.set_color(c.name())
            self._on_pick()


class LyricsStyleDialog(QDialog):
    """`on_change(style)` se llama con cada cambio, para verlo ya en la pantalla de karaoke."""

    def __init__(self, settings: config.Settings, parent=None, on_change=None):
        super().__init__(parent)
        self.setWindowTitle("Aspecto de la letra")
        self.settings = settings
        self.on_change = on_change
        self.lstyle = LyricStyle.from_dict(settings.lyrics_style)
        self._loading = True
        layout = QVBoxLayout(self)

        self.preview = KaraokeCanvas(self)
        self.preview.setMinimumSize(560, 315)
        self.preview.has_song = True
        self.preview.title, self.preview.artist = "Vista previa", "Karaoke IA"
        self.preview.show_hints = False
        self.preview.timeline = _demo_timeline()
        self.preview.duration = PREVIEW_LOOP
        layout.addWidget(self.preview, 1)
        self._t0 = time.monotonic()
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._animate)
        self.timer.start()

        form = QFormLayout()
        layout.addLayout(form)
        self.preset = QComboBox()
        self.preset.addItem(CUSTOM)
        self.preset.addItems(list(PRESETS))
        self.preset.currentIndexChanged.connect(self._preset_chosen)
        form.addRow("Estilo", self.preset)

        self.font_box = QComboBox()
        self.font_box.addItem("La de la app (Segoe UI)", "")
        for fam in QFontDatabase.families():
            if not QFontDatabase.isPrivateFamily(fam):
                self.font_box.addItem(fam, fam)
        self.font_box.setMaxVisibleItems(20)
        self.font_box.setAccessibleName("Tipo de letra")
        self.bold = QCheckBox("Negrita")
        self.upper = QCheckBox("MAYÚSCULAS")
        font_row = QHBoxLayout()
        font_row.addWidget(self.font_box, 1)
        font_row.addWidget(self.bold)
        font_row.addWidget(self.upper)
        form.addRow("Tipo de letra", font_row)

        self.size_slider = QSlider(Qt.Horizontal)
        self.size_slider.setRange(60, 180)
        self.size_slider.setValue(int(round(float(settings.karaoke_text_size or 1.0) * 100)))
        self.size_slider.setAccessibleName("Tamaño de la letra")
        self.size_label = QLabel()
        size_row = QHBoxLayout()
        size_row.addWidget(self.size_slider, 1)
        size_row.addWidget(self.size_label)
        form.addRow("Tamaño", size_row)

        self.c_text = _ColorButton(self.lstyle.text, self._changed, "Color de la letra por cantar")
        self.c_sung = _ColorButton(self.lstyle.sung, self._changed, "Color de la letra ya cantada")
        colors = QHBoxLayout()
        colors.addWidget(QLabel("Por cantar"))
        colors.addWidget(self.c_text)
        colors.addSpacing(12)
        colors.addWidget(QLabel("Ya cantada"))
        colors.addWidget(self.c_sung)
        colors.addStretch(1)
        form.addRow("Colores", colors)

        self.outline = QSlider(Qt.Horizontal)
        self.outline.setRange(0, 20)
        self.outline.setAccessibleName("Grosor del contorno")
        self.outline.setToolTip("Un borde alrededor de cada letra: se lee mejor sobre vídeos claros")
        self.c_outline = _ColorButton(self.lstyle.outline_color, self._changed, "Color del contorno")
        self.shadow = QCheckBox("Sombra")
        out_row = QHBoxLayout()
        out_row.addWidget(self.outline, 1)
        out_row.addWidget(self.c_outline)
        out_row.addWidget(self.shadow)
        form.addRow("Contorno", out_row)

        self.vpos = QComboBox()
        for k, label in VPOS.items():
            self.vpos.addItem(label, k)
        self.halign = QComboBox()
        for k, label in HALIGN.items():
            self.halign.addItem(label, k)
        self.vpos.setAccessibleName("Posición vertical de la letra")
        self.halign.setAccessibleName("Alineación de la letra")
        pos_row = QHBoxLayout()
        pos_row.addWidget(self.vpos, 1)
        pos_row.addWidget(self.halign, 1)
        form.addRow("Posición", pos_row)

        self.guide = QSlider(Qt.Horizontal)
        self.guide.setRange(50, 200)
        self.guide.setAccessibleName("Tamaño de la guía de tono")
        self.guide_label = QLabel()
        guide_row = QHBoxLayout()
        guide_row.addWidget(self.guide, 1)
        guide_row.addWidget(self.guide_label)
        form.addRow("Alto de la guía de tono", guide_row)

        self._load(self.lstyle)
        self._select_preset()
        for w in (self.font_box, self.vpos, self.halign):
            w.currentIndexChanged.connect(self._changed)
        for w in (self.bold, self.upper, self.shadow):
            w.toggled.connect(self._changed)
        for w in (self.size_slider, self.outline, self.guide):
            w.valueChanged.connect(self._changed)

        buttons = QDialogButtonBox()
        buttons.addButton("Guardar", QDialogButtonBox.AcceptRole)
        buttons.addButton("Cancelar", QDialogButtonBox.RejectRole)
        reset = buttons.addButton("Volver al de serie", QDialogButtonBox.ResetRole)
        reset.clicked.connect(lambda: self.preset.setCurrentIndex(self.preset.findText("Clásico")))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._loading = False
        self._update_preview()

    # ---- formulario <-> estilo -------------------------------------------------
    def _load(self, st: LyricStyle) -> None:
        loading, self._loading = self._loading, True
        idx = self.font_box.findData(st.font)
        if idx < 0 and st.font:
            self.font_box.addItem(st.font, st.font)
            idx = self.font_box.count() - 1
        self.font_box.setCurrentIndex(max(0, idx))
        self.bold.setChecked(st.bold)
        self.upper.setChecked(st.uppercase)
        self.c_text.set_color(st.text)
        self.c_sung.set_color(st.sung)
        self.c_outline.set_color(st.outline_color)
        self.outline.setValue(int(round(st.outline * 100)))
        self.shadow.setChecked(st.shadow)
        self.vpos.setCurrentIndex(max(0, self.vpos.findData(st.vpos)))
        self.halign.setCurrentIndex(max(0, self.halign.findData(st.halign)))
        self.guide.setValue(int(round(st.guide_size * 100)))
        self._loading = loading

    def _read(self) -> LyricStyle:
        return LyricStyle(
            font=self.font_box.currentData() or "", bold=self.bold.isChecked(), uppercase=self.upper.isChecked(),
            text=self.c_text.color, sung=self.c_sung.color, outline=self.outline.value() / 100.0,
            outline_color=self.c_outline.color, shadow=self.shadow.isChecked(),
            vpos=self.vpos.currentData(), halign=self.halign.currentData(),
            guide_size=self.guide.value() / 100.0).clamped()

    def _select_preset(self) -> None:
        name = next((n for n, st in PRESETS.items() if st == self.lstyle), CUSTOM)
        self.preset.blockSignals(True)
        self.preset.setCurrentIndex(max(0, self.preset.findText(name)))
        self.preset.blockSignals(False)

    def _preset_chosen(self) -> None:
        name = self.preset.currentText()
        if name not in PRESETS:
            return
        self.lstyle = replace(PRESETS[name])
        self._load(self.lstyle)
        self._emit()

    def _changed(self, *_args) -> None:
        if self._loading:
            return
        self.lstyle = self._read()
        self._select_preset()
        self._emit()

    def _emit(self) -> None:
        self._update_preview()
        if self.on_change is not None:
            self.on_change(self.lstyle)

    def _update_preview(self) -> None:
        self.size_label.setText(f"{self.size_slider.value()} %")
        self.guide_label.setText(f"{self.guide.value()} %")
        self.preview.lyric_style = self.lstyle
        self.preview.text_scale = self.size_slider.value() / 100.0
        self.preview._paths.clear()
        self.preview.__dict__.pop("_text_cache", None)
        self.preview.update()

    def _animate(self) -> None:
        c = self.preview
        c.t = (time.monotonic() - self._t0) % PREVIEW_LOOP
        c.state = c.timeline.state(c.t)
        c.update()

    def apply(self) -> None:
        self.settings.lyrics_style = self.lstyle.as_dict()
        self.settings.karaoke_text_size = self.size_slider.value() / 100.0

    def done(self, r: int) -> None:
        self.timer.stop()
        super().done(r)
