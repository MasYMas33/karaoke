"""Mezclador: volumen, silencio y solo de cada pista, volumen general, medidores y mezclas guardadas.

El mismo mezclador aparece en la ventana principal y, en pequeño, en la pantalla de karaoke.
Los dos leen y escriben en el mismo reproductor; cuando uno cambia, el otro se pone al día.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import config
from .. import transform
from ..player import ROUTE_LABELS, MultitrackPlayer


def _meter(height: int) -> QProgressBar:
    m = QProgressBar()
    m.setObjectName("meter")
    m.setOrientation(Qt.Vertical)
    m.setRange(0, 100)
    m.setTextVisible(False)
    m.setFixedWidth(6)
    m.setMinimumHeight(height)
    m.setValue(0)
    return m


def _level_to_meter(level: float) -> int:
    """Pico (0..1) a escala de 0..100 parecida a decibelios (−48 dB … 0 dB)."""
    if level <= 0.0004:
        return 0
    import math

    db = 20 * math.log10(min(1.0, level))
    return int(max(0, min(100, (db + 48) / 48 * 100)))


class StemStrip(QWidget):
    """Canal del mezclador: volumen, medidor, silencio y solo."""

    changed = Signal()

    def __init__(self, name: str, player: MultitrackPlayer, compact: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("strip")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.name = name
        self.player = player
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        self.title = QLabel(config.STEM_LABELS.get(name, name.capitalize()))
        self.title.setAlignment(Qt.AlignCenter)
        self.title.setObjectName("stemTitle")
        self.value = QLabel("100 %")
        self.value.setAlignment(Qt.AlignCenter)
        self.value.setObjectName("muted")

        self.slider = QSlider(Qt.Vertical)
        self.slider.setRange(0, 150)
        self.slider.setValue(100)
        self.slider.setMinimumHeight(80 if compact else 140)
        self.slider.setToolTip(f"Volumen de {self.title.text()} (doble clic: 100 %)")
        self.slider.setAccessibleName(f"Volumen de {self.title.text()}")
        self.slider.valueChanged.connect(self._gain_changed)
        self.meter = _meter(80 if compact else 140)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addStretch(1)
        row.addWidget(self.slider)
        row.addWidget(self.meter)
        row.addStretch(1)

        self.mute = QPushButton("M" if compact else "Silenciar")
        self.mute.setObjectName("muteButton")
        self.mute.setCheckable(True)
        self.mute.setToolTip("Silenciar esta pista")
        self.mute.setAccessibleName(f"Silenciar {self.title.text()}")
        self.mute.toggled.connect(self._mute_toggled)
        self.solo = QPushButton("S" if compact else "Solo")
        self.solo.setObjectName("soloButton")
        self.solo.setCheckable(True)
        self.solo.setToolTip("Oír solo esta pista (y las demás que estén en solo)")
        self.solo.setAccessibleName(f"Solo {self.title.text()}")
        self.solo.toggled.connect(self._solo_toggled)

        # Por dónde sale (solo cuando hay cascos): sala, cascos o las dos
        self.route = QComboBox()
        for key, label in (("both", "Ambas"), ("pa", "Sala"), ("iem", "Cascos")):
            self.route.addItem(label, key)
        self.route.setAccessibleName(f"Salida de {self.title.text()}")
        self.route.setToolTip("Por dónde sale esta pista: " + ", ".join(ROUTE_LABELS.values()).lower())
        self.route.currentIndexChanged.connect(self._route_changed)
        self.route.setVisible(False)

        layout.addWidget(self.title)
        layout.addLayout(row, 1)
        layout.addWidget(self.value)
        if not compact:
            layout.addWidget(self.route)
        if compact:
            buttons = QHBoxLayout()
            buttons.setSpacing(2)
            buttons.addWidget(self.mute)
            buttons.addWidget(self.solo)
            layout.addLayout(buttons)
        else:
            layout.addWidget(self.mute)
            layout.addWidget(self.solo)

    def mouseDoubleClickEvent(self, event):
        self.slider.setValue(100)

    def set_gain(self, gain: float) -> None:
        self.slider.setValue(int(round(gain * 100)))

    def gain(self) -> float:
        return self.slider.value() / 100.0

    def sync_from_player(self) -> None:
        for w, value in ((self.slider, int(round(self.player.gains.get(self.name, 1.0) * 100))),
                         (self.mute, self.player.mutes.get(self.name, False)),
                         (self.solo, self.player.solos.get(self.name, False))):
            w.blockSignals(True)
            w.setValue(value) if isinstance(w, QSlider) else w.setChecked(value)
            w.blockSignals(False)
        self.value.setText(f"{self.slider.value()} %")

    def update_meter(self) -> None:
        self.meter.setValue(_level_to_meter(self.player.levels.get(self.name, 0.0)))

    def sync_route(self, show: bool) -> None:
        self.route.blockSignals(True)
        self.route.setCurrentIndex(max(0, self.route.findData(self.player.routes.get(self.name, "both"))))
        self.route.blockSignals(False)
        self.route.setVisible(show)

    def _route_changed(self) -> None:
        self.player.set_route(self.name, self.route.currentData())
        self.changed.emit()

    def _gain_changed(self, value: int) -> None:
        self.value.setText(f"{value} %")
        self.player.set_gain(self.name, value / 100.0)
        self.changed.emit()

    def _mute_toggled(self, on: bool) -> None:
        self.player.set_mute(self.name, on)
        self.changed.emit()

    def _solo_toggled(self, on: bool) -> None:
        self.player.set_solo(self.name, on)
        self.changed.emit()


class MasterStrip(QWidget):
    """Volumen general de la mezcla."""

    changed = Signal()

    def __init__(self, player: MultitrackPlayer, compact: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("masterStrip")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.player = player
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        title = QLabel("Música")
        title.setAlignment(Qt.AlignCenter)
        title.setObjectName("stemTitle")
        self.slider = QSlider(Qt.Vertical)
        self.slider.setRange(0, 150)
        self.slider.setValue(int(round(player.master * 100)))
        self.slider.setAccessibleName("Volumen de la música")
        self.slider.setMinimumHeight(80 if compact else 140)
        self.slider.setToolTip("Volumen de la música: todas las pistas, sin los micros (doble clic: 100 %)\n"
                               "En el karaoke: ↑ / ↓ o Mayús + rueda del ratón")
        self.slider.valueChanged.connect(self._changed)
        self.meter = _meter(80 if compact else 140)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addStretch(1)
        row.addWidget(self.slider)
        row.addWidget(self.meter)
        row.addStretch(1)
        self.value = QLabel(f"{self.slider.value()} %")
        self.value.setAlignment(Qt.AlignCenter)
        self.value.setObjectName("muted")
        layout.addWidget(title)
        layout.addLayout(row, 1)
        layout.addWidget(self.value)
        layout.addSpacing(34 if compact else 78)  # alinear con los botones de las otras pistas

    def mouseDoubleClickEvent(self, event):
        self.slider.setValue(100)

    def _changed(self, value: int) -> None:
        self.value.setText(f"{value} %")
        self.player.set_master(value / 100.0)
        self.changed.emit()

    def sync_from_player(self) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(self.player.master * 100)))
        self.slider.blockSignals(False)
        self.value.setText(f"{self.slider.value()} %")

    def update_meter(self) -> None:
        self.meter.setValue(_level_to_meter(self.player.master_level))


class ToneBar(QWidget):
    """Tono (semitonos) y velocidad de la canción, con botones − / +."""

    tone_requested = Signal(float, int)   # velocidad, semitonos

    def __init__(self, compact: bool = False, parent=None):
        super().__init__(parent)
        self.tempo = 1.0
        self.semitones = 0
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)

        def small(text, tip, slot):
            b = QPushButton(text)
            b.setObjectName("stepButton")
            b.setFixedWidth(34)
            b.setStyleSheet("padding: 4px 0px; font-weight: 700;")
            b.setToolTip(tip)
            b.setAccessibleName(tip.split(" (")[0])
            b.clicked.connect(slot)
            return b

        lab = QLabel("Tono:")
        lab.setObjectName("muted")
        self.key_label = QLabel("0")
        self.key_label.setMinimumWidth(56)
        self.key_label.setAlignment(Qt.AlignCenter)
        self.key_label.setToolTip("Semitonos que se sube o se baja la canción (la velocidad no cambia)")
        row.addWidget(lab)
        row.addWidget(small("−", "Bajar medio tono (Ctrl+↓ en la pantalla de karaoke)", lambda: self.step(0, -1)))
        row.addWidget(self.key_label)
        row.addWidget(small("+", "Subir medio tono (Ctrl+↑ en la pantalla de karaoke)", lambda: self.step(0, +1)))
        row.addSpacing(10)
        lab2 = QLabel("Velocidad:")
        lab2.setObjectName("muted")
        self.tempo_label = QLabel("100 %")
        self.tempo_label.setMinimumWidth(56)
        self.tempo_label.setAlignment(Qt.AlignCenter)
        self.tempo_label.setToolTip("Velocidad de la canción (el tono no cambia)")
        row.addWidget(lab2)
        row.addWidget(small("−", "Más despacio (Ctrl+← en la pantalla de karaoke)", lambda: self.step(-1, 0)))
        row.addWidget(self.tempo_label)
        row.addWidget(small("+", "Más deprisa (Ctrl+→ en la pantalla de karaoke)", lambda: self.step(+1, 0)))
        row.addSpacing(6)
        self.btn_reset = QPushButton("Original")
        self.btn_reset.setToolTip("Volver al tono y la velocidad originales")
        self.btn_reset.clicked.connect(lambda: self.tone_requested.emit(1.0, 0))
        row.addWidget(self.btn_reset)
        self.status = QLabel("")
        self.status.setObjectName("muted")
        row.addSpacing(6)
        row.addWidget(self.status, 1)

    def step(self, tempo_steps: int, key_steps: int) -> None:
        tempo = transform.clamp_tempo(self.tempo + tempo_steps * transform.TEMPO_STEP)
        semis = transform.clamp_semitones(self.semitones + key_steps)
        self.tone_requested.emit(tempo, semis)

    def show_state(self, tempo: float, semitones: int, status: str = "") -> None:
        self.tempo, self.semitones = float(tempo), int(semitones)
        self.key_label.setText(f"{semitones:+d}" if semitones else "0")
        self.tempo_label.setText(f"{int(round(tempo * 100))} %")
        self.btn_reset.setEnabled(not transform.is_neutral(tempo, semitones))
        self.status.setText(status)


class MixerPanel(QWidget):
    """Todas las pistas, el volumen general y las mezclas (de serie y guardadas)."""

    changed = Signal()

    def __init__(self, player: MultitrackPlayer, settings: config.Settings, compact: bool = False, parent=None):
        super().__init__(parent)
        self.player = player
        self.settings = settings
        self.compact = compact
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(8)

        top = QHBoxLayout()
        lab = QLabel("Mezcla:")
        lab.setObjectName("muted")
        self.presets = QComboBox()
        self.presets.setMinimumWidth(200)
        self.presets.setAccessibleName("Mezcla")
        self.presets.setToolTip("Aplica una mezcla de volúmenes a todas las pistas")
        self.presets.activated.connect(self._preset_chosen)
        top.addWidget(lab)
        top.addWidget(self.presets)
        if not compact:
            self.btn_save = QPushButton("Guardar mezcla…")
            self.btn_save.setToolTip("Guarda los volúmenes actuales con un nombre para usarlos en otras canciones")
            self.btn_save.clicked.connect(self.save_preset)
            self.btn_delete = QPushButton("Borrar mezcla")
            self.btn_delete.clicked.connect(self.delete_preset)
            self.btn_reset = QPushButton("Quitar silencios y solos")
            self.btn_reset.clicked.connect(self.clear_mutes)
            top.addWidget(self.btn_save)
            top.addWidget(self.btn_delete)
            top.addStretch(1)
            top.addWidget(self.btn_reset)
        else:
            top.addStretch(1)
        outer.addLayout(top)

        strips_row = QHBoxLayout()
        strips_row.setSpacing(4 if compact else 10)
        strips_row.addStretch(1)
        self.strips: dict[str, StemStrip] = {}
        for name in config.STEM_NAMES:
            strip = StemStrip(name, player, compact)
            strip.changed.connect(self._strip_changed)
            self.strips[name] = strip
            strips_row.addWidget(strip)
        self.master = MasterStrip(player, compact)
        self.master.changed.connect(self._strip_changed)
        strips_row.addSpacing(12)
        strips_row.addWidget(self.master)
        strips_row.addStretch(1)
        outer.addLayout(strips_row, 1)
        self.tone = ToneBar(compact)
        outer.addWidget(self.tone)
        if not compact:
            iem_row = QHBoxLayout()
            self.iem_label = QLabel("Volumen de los cascos")
            self.iem_label.setObjectName("muted")
            self.iem_slider = QSlider(Qt.Horizontal)
            self.iem_slider.setRange(0, 150)
            self.iem_slider.setMaximumWidth(220)
            self.iem_slider.setAccessibleName("Volumen de los cascos")
            self.iem_slider.setValue(int(round(player.iem_volume * 100)))
            self.iem_slider.setToolTip("Volumen de la mezcla de los cascos (IEM), aparte del de la sala")
            self.iem_slider.valueChanged.connect(self._iem_changed)
            iem_row.addWidget(self.iem_label)
            iem_row.addWidget(self.iem_slider)
            iem_row.addStretch(1)
            outer.addLayout(iem_row)
            self.iem_label.hide()
            self.iem_slider.hide()
            tip = QLabel("Consejo: deja la voz guía entre el 10 y el 20 % para cantar encima sin perderte. "
                         "Doble clic en una pista la deja al 100 %.")
            tip.setObjectName("muted")
            tip.setWordWrap(True)
            outer.addWidget(tip)
        self.fill_presets()

    # ---- mezclas ---------------------------------------------------------
    def all_presets(self) -> dict[str, dict]:
        out = dict(config.MIX_PRESETS)
        out.update(self.settings.mix_presets or {})
        return out

    def fill_presets(self) -> None:
        self.presets.blockSignals(True)
        self.presets.clear()
        self.presets.addItem("Elige una mezcla…", "")
        for name in config.MIX_PRESETS:
            self.presets.addItem(name, name)
        own = self.settings.mix_presets or {}
        if own:
            self.presets.insertSeparator(self.presets.count())
            for name in own:
                self.presets.addItem(f"★ {name}", name)
        self.presets.setCurrentIndex(0)
        self.presets.blockSignals(False)
        if not self.compact:
            self.btn_delete.setEnabled(bool(own))

    def _preset_chosen(self, index: int) -> None:
        name = self.presets.itemData(index)
        if name:
            self.apply_preset(name)
        self.presets.setCurrentIndex(0)

    def apply_preset(self, name: str) -> None:
        gains = self.all_presets().get(name)
        if gains is None:
            return
        for stem, strip in self.strips.items():
            self.player.set_gain(stem, float(gains.get(stem, 1.0)))
            self.player.set_mute(stem, False)
            self.player.set_solo(stem, False)
        self.sync_from_player()
        self.changed.emit()

    def current_gains(self) -> dict[str, float]:
        return {n: s.gain() for n, s in self.strips.items()}

    def save_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "Guardar mezcla", "Nombre de la mezcla:")
        name = name.strip()
        if not ok or not name:
            return
        presets = dict(self.settings.mix_presets or {})
        presets[name] = {k: round(v, 2) for k, v in self.current_gains().items()}
        self.settings.mix_presets = presets
        self.settings.save()
        self.fill_presets()

    def delete_preset(self) -> None:
        own = list((self.settings.mix_presets or {}).keys())
        if not own:
            return
        name, ok = QInputDialog.getItem(self, "Borrar mezcla", "¿Qué mezcla quieres borrar?", own, 0, False)
        if ok and name:
            if QMessageBox.question(self, "Borrar mezcla", f"¿Borrar la mezcla «{name}»?") != QMessageBox.Yes:
                return
            presets = dict(self.settings.mix_presets)
            presets.pop(name, None)
            self.settings.mix_presets = presets
            self.settings.save()
            self.fill_presets()

    def clear_mutes(self) -> None:
        for stem in self.strips:
            self.player.set_mute(stem, False)
            self.player.set_solo(stem, False)
        self.sync_from_player()
        self.changed.emit()

    # ---- estado ----------------------------------------------------------
    def set_available(self, names) -> None:
        names = set(names)
        for name, strip in self.strips.items():
            strip.setVisible(name in names)

    def sync_from_player(self) -> None:
        for strip in self.strips.values():
            strip.sync_from_player()
        self.master.sync_from_player()
        self.sync_routes()

    def sync_routes(self) -> None:
        """Las rutas (sala/cascos) solo se ven cuando hay cascos configurados."""
        show = bool(self.player.iem_label) and not self.compact
        for strip in self.strips.values():
            strip.sync_route(show)
        if not self.compact:
            self.iem_label.setVisible(show)
            self.iem_slider.setVisible(show)

    def _iem_changed(self, value: int) -> None:
        self.player.iem_volume = value / 100.0
        self.settings.iem_volume = round(value / 100.0, 2)
        self.changed.emit()

    def update_meters(self) -> None:
        for strip in self.strips.values():
            if strip.isVisible():
                strip.update_meter()
        self.master.update_meter()

    def _strip_changed(self) -> None:
        self.settings.routes = dict(self.settings.routes or {}, **{
            n: r for n, r in self.player.routes.items() if n != "mic"})
        self.changed.emit()
