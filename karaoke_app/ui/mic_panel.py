"""Página «Micrófono»: activar el micro, elegir la entrada, efectos con presets y puntuación."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import config
from ..mic_fx import FX_PRESETS, FxParams, preset_params
from ..pitch import note_name
from ..player import MultitrackPlayer, input_devices
from ..scoring import DIFFICULTY_LABELS
from .mixer import _level_to_meter


class ParamSlider(QWidget):
    """Deslizador con nombre y valor, que trabaja en unidades reales (dB, ms, %)."""

    changed = Signal()

    def __init__(self, label: str, lo: float, hi: float, step: float, fmt, tip: str = "", parent=None):
        super().__init__(parent)
        self.lo, self.step, self.fmt = lo, step, fmt
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        self.name = QLabel(label)
        self.name.setMinimumWidth(84)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, int(round((hi - lo) / step)))
        self.value_label = QLabel("")
        self.value_label.setObjectName("muted")
        self.value_label.setMinimumWidth(62)
        self.value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        if tip:
            self.setToolTip(tip)
        h.addWidget(self.name)
        h.addWidget(self.slider, 1)
        h.addWidget(self.value_label)
        self.slider.valueChanged.connect(self._moved)

    def _moved(self, _v) -> None:
        self.value_label.setText(self.fmt(self.value()))
        self.changed.emit()

    def value(self) -> float:
        return self.lo + self.slider.value() * self.step

    def set_value(self, v: float) -> None:
        self.slider.blockSignals(True)
        self.slider.setValue(int(round((v - self.lo) / self.step)))
        self.slider.blockSignals(False)
        self.value_label.setText(self.fmt(self.value()))


def _db(v):
    return f"{v:+.0f} dB" if v else "0 dB"


def _pct(v):
    return f"{int(round(v * 100))} %"


# (campo, etiqueta, mínimo, máximo, paso, formato, ayuda)
EFFECTS = [
    ("gate_on", "Puerta de ruido", "Corta el micro cuando no cantas: quita ruido de fondo y respiraciones", [
        ("gate_db", "Umbral", -80, -20, 1, lambda v: f"{v:.0f} dB", "Por debajo de este nivel el micro se cierra"),
    ]),
    ("eq_on", "Ecualizador", "Graves, medios y agudos de la voz", [
        ("eq_low", "Graves", -12, 12, 0.5, _db, "200 Hz: cuerpo de la voz (bájalo si retumba)"),
        ("eq_mid", "Medios", -12, 12, 0.5, _db, "1,5 kHz: presencia"),
        ("eq_high", "Agudos", -12, 12, 0.5, _db, "6 kHz: brillo y claridad"),
    ]),
    ("comp_on", "Compresor", "Iguala el volumen: lo flojo se oye más y lo fuerte no satura", [
        ("comp_db", "Umbral", -40, 0, 1, lambda v: f"{v:.0f} dB", "A partir de aquí empieza a comprimir"),
        ("comp_ratio", "Proporción", 1, 10, 0.5, lambda v: f"{v:.1f}:1", "Cuánto comprime"),
    ]),
    ("echo_on", "Eco", "Repeticiones de la voz", [
        ("echo_ms", "Tiempo", 60, 800, 10, lambda v: f"{v:.0f} ms", "Separación entre repeticiones"),
        ("echo_feedback", "Repeticiones", 0, 0.85, 0.01, _pct, "Cuánto tardan en apagarse"),
        ("echo_mix", "Cantidad", 0, 0.6, 0.01, _pct, "Volumen del eco"),
    ]),
    ("reverb_on", "Reverb", "Sensación de sala", [
        ("reverb_size", "Tamaño", 0, 1, 0.01, _pct, "De habitación pequeña a catedral"),
        ("reverb_damp", "Apagado", 0, 1, 0.01, _pct, "Más alto, cola más oscura"),
        ("reverb_mix", "Cantidad", 0, 0.6, 0.01, _pct, "Volumen de la reverb"),
    ]),
]


class MicPanel(QWidget):
    """Controles del micrófono. Lee y escribe en el reproductor y en los ajustes."""

    mic_toggled = Signal(bool)
    settings_requested = Signal()

    def __init__(self, player: MultitrackPlayer, settings: config.Settings, parent=None):
        super().__init__(parent)
        self.player = player
        self.settings = settings
        self.params = FxParams.from_dict(settings.mic_fx or FX_PRESETS.get(settings.mic_preset, {}))
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(600)
        self._save_timer.timeout.connect(self.settings.save)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 20, 24, 12)
        outer.setSpacing(10)
        title = QLabel("Micrófono")
        title.setObjectName("songTitle")
        outer.addWidget(title)
        self.status = QLabel("")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)

        # ---- activar, entrada y nivel ---------------------------------------
        top = QFrame()
        top.setObjectName("strip")
        top.setAttribute(Qt.WA_StyledBackground, True)
        grid = QGridLayout(top)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(12)
        self.btn_on = QPushButton("Activar micrófono")
        self.btn_on.setObjectName("primary")
        self.btn_on.setCheckable(True)
        self.btn_on.setToolTip("Mezcla tu voz con la música y la analiza para la guía de tono (Ctrl+M en el karaoke)")
        self.btn_on.toggled.connect(self._toggle)
        self.monitor = QCheckBox("Oírme por los altavoces")
        self.monitor.setToolTip("Desmárcalo si ya te oyes por la mesa de mezclas o el amplificador:\n"
                                "el micro se seguirá analizando para la puntuación")
        self.monitor.setChecked(settings.mic_monitor)
        self.monitor.toggled.connect(self._monitor_changed)
        self.input = QComboBox()
        self.input.setMinimumWidth(260)
        self.input.currentIndexChanged.connect(self._input_changed)
        self.channel = QComboBox()
        self.channel.currentIndexChanged.connect(self._channel_changed)
        self.btn_audio = QPushButton("Ajustes de audio…")
        self.btn_audio.setToolTip("API (ASIO, WASAPI…), salida, tamaño de búfer y frecuencia")
        self.btn_audio.clicked.connect(self.settings_requested)
        self.meter = QProgressBar()
        self.meter.setObjectName("meter")
        self.meter.setRange(0, 100)
        self.meter.setTextVisible(False)
        self.meter.setFixedHeight(8)
        self.note = QLabel("—")
        self.note.setObjectName("stemTitle")
        self.note.setMinimumWidth(70)
        self.note.setToolTip("La nota que estás cantando")
        self.volume = ParamSlider("Volumen", 0, 2, 0.01, _pct, "Volumen del micro en la mezcla")
        self.volume.changed.connect(self._params_changed)

        grid.addWidget(self.btn_on, 0, 0)
        grid.addWidget(self.monitor, 0, 1)
        grid.addWidget(self.btn_audio, 0, 3, Qt.AlignRight)
        grid.addWidget(QLabel("Entrada"), 1, 0)
        row = QHBoxLayout()
        row.addWidget(self.input, 1)
        row.addWidget(QLabel("Canal"))
        row.addWidget(self.channel)
        grid.addLayout(row, 1, 1, 1, 3)
        grid.addWidget(QLabel("Nivel"), 2, 0)
        lv = QHBoxLayout()
        lv.addWidget(self.meter, 1)
        lv.addWidget(self.note)
        grid.addLayout(lv, 2, 1, 1, 3)
        grid.addWidget(self.volume, 3, 0, 1, 4)
        grid.setColumnStretch(2, 1)
        outer.addWidget(top)

        # ---- presets ---------------------------------------------------------
        prow = QHBoxLayout()
        prow.addWidget(QLabel("Efectos"))
        self.preset = QComboBox()
        self.preset.setMinimumWidth(200)
        self.preset.activated.connect(self._preset_chosen)
        self.btn_save = QPushButton("Guardar como…")
        self.btn_save.setToolTip("Guarda los efectos actuales con un nombre")
        self.btn_save.clicked.connect(self._save_preset)
        self.btn_delete = QPushButton("Borrar")
        self.btn_delete.setToolTip("Borra el preset propio elegido")
        self.btn_delete.clicked.connect(self._delete_preset)
        prow.addWidget(self.preset)
        prow.addWidget(self.btn_save)
        prow.addWidget(self.btn_delete)
        prow.addStretch(1)
        outer.addLayout(prow)

        # ---- efectos -----------------------------------------------------------
        fx_box = QWidget()
        fx_grid = QGridLayout(fx_box)
        fx_grid.setContentsMargins(0, 0, 0, 0)
        fx_grid.setSpacing(10)
        self.toggles: dict[str, QCheckBox] = {}
        self.sliders: dict[str, ParamSlider] = {}
        for i, (flag, name, tip, params) in enumerate(EFFECTS):
            box = QGroupBox()
            v = QVBoxLayout(box)
            cb = QCheckBox(name)
            cb.setObjectName("stemTitle")
            cb.setToolTip(tip)
            cb.toggled.connect(self._params_changed)
            v.addWidget(cb)
            self.toggles[flag] = cb
            for field_, label, lo, hi, step, fmt, ptip in params:
                s = ParamSlider(label, lo, hi, step, fmt, ptip)
                s.changed.connect(self._params_changed)
                v.addWidget(s)
                self.sliders[field_] = s
            v.addStretch(1)
            fx_grid.addWidget(box, i // 2, i % 2)

        # ---- puntuación --------------------------------------------------------
        sc = QGroupBox()
        v = QVBoxLayout(sc)
        head = QLabel("Guía de tono y puntuación")
        head.setObjectName("stemTitle")
        v.addWidget(head)
        self.guide = QCheckBox("Mostrar la guía de tono en el karaoke (T)")
        self.guide.setChecked(settings.pitch_guide)
        self.guide.toggled.connect(self._score_changed)
        self.scoring = QCheckBox("Puntuar al cantar")
        self.scoring.setChecked(settings.scoring)
        self.scoring.toggled.connect(self._score_changed)
        self.difficulty = QComboBox()
        for key, label in DIFFICULTY_LABELS.items():
            self.difficulty.addItem(label, key)
        self.difficulty.setCurrentIndex(max(0, self.difficulty.findData(settings.score_difficulty)))
        self.difficulty.setToolTip("Cuánto se perdona desafinar (Fácil: 1,5 semitonos; Difícil: 0,6)")
        self.difficulty.currentIndexChanged.connect(self._score_changed)
        self.offset = ParamSlider("Retardo", -300, 300, 5, lambda v: f"{v:+.0f} ms",
                                  "Si la puntuación va desfasada con tu voz, corrígelo aquí "
                                  "(negativo: tu voz llega antes)")
        self.offset.set_value(settings.mic_offset_ms)
        self.offset.changed.connect(self._score_changed)
        v.addWidget(self.guide)
        v.addWidget(self.scoring)
        d = QHBoxLayout()
        d.addWidget(QLabel("Dificultad"))
        d.addWidget(self.difficulty, 1)
        v.addLayout(d)
        v.addWidget(self.offset)
        v.addStretch(1)
        fx_grid.addWidget(sc, 2, 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(fx_box)
        outer.addWidget(scroll, 1)

        self.refresh_devices()
        self._refresh_presets()
        self.sync_from_params()
        self.sync_state()

    # ---- dispositivos ----------------------------------------------------------
    def refresh_devices(self) -> None:
        self.input.blockSignals(True)
        self.input.clear()
        self.input.addItem("Predeterminada de Windows", "")
        for dev in input_devices(self.settings.audio_api):
            self.input.addItem(dev.label, dev.label)
        idx = self.input.findData(self.settings.input_device)
        if idx < 0 and self.settings.input_device:  # elegida en otra API: se deja visible
            self.input.addItem(self.settings.input_device, self.settings.input_device)
            idx = self.input.count() - 1
        self.input.setCurrentIndex(max(0, idx))
        self.input.blockSignals(False)
        self._fill_channels()

    def _fill_channels(self) -> None:
        from ..player import device_info

        info = device_info(self.input.currentData() or "")
        n = max(1, info.max_input if info else 1)
        self.channel.blockSignals(True)
        self.channel.clear()
        for i in range(min(n, 32)):
            self.channel.addItem(str(i + 1), i)
        self.channel.setCurrentIndex(max(0, min(self.settings.input_channel, self.channel.count() - 1)))
        self.channel.setEnabled(n > 1)
        self.channel.blockSignals(False)

    def _input_changed(self) -> None:
        self.settings.input_device = self.input.currentData() or ""
        self.settings.input_channel = 0
        self._fill_channels()
        self.settings.save()
        self.player.configure(input_label=self.settings.input_device, input_channel=0)
        self.sync_state()

    def _channel_changed(self) -> None:
        ch = int(self.channel.currentData() or 0)
        self.settings.input_channel = ch
        self.settings.save()
        self.player.configure(input_channel=ch)

    def _toggle(self, on: bool) -> None:
        self.mic_toggled.emit(on)

    def _monitor_changed(self, on: bool) -> None:
        self.player.mic_monitor = on
        self.settings.mic_monitor = on
        self.settings.save()

    # ---- efectos -----------------------------------------------------------------
    def sync_from_params(self) -> None:
        p = self.params
        for flag, cb in self.toggles.items():
            cb.blockSignals(True)
            cb.setChecked(bool(getattr(p, flag)))
            cb.blockSignals(False)
        for field_, s in self.sliders.items():
            s.set_value(float(getattr(p, field_)))
            s.setEnabled(True)
        self.volume.set_value(p.volume)
        self._enable_groups()

    def _enable_groups(self) -> None:
        for flag, _name, _tip, params in EFFECTS:
            on = self.toggles[flag].isChecked()
            for field_, *_ in params:
                self.sliders[field_].setEnabled(on)

    def _params_changed(self) -> None:
        p = self.params
        for flag, cb in self.toggles.items():
            setattr(p, flag, cb.isChecked())
        for field_, s in self.sliders.items():
            setattr(p, field_, float(s.value()))
        p.volume = float(self.volume.value())
        self._enable_groups()
        self._apply(custom=True)

    def _apply(self, custom: bool = False) -> None:
        self.player.set_mic_params(self.params)
        self.settings.mic_fx = self.params.to_dict()
        if custom:
            # Si ya no coincide con el preset elegido, se marca como cambiado
            base = preset_params(self.settings.mic_preset, self.settings.mic_presets)
            same = base is not None and {k: v for k, v in base.to_dict().items() if k != "volume"} == \
                {k: v for k, v in self.params.to_dict().items() if k != "volume"}
            self.preset.setItemText(self.preset.currentIndex(),
                                    self.settings.mic_preset + ("" if same else " (cambiado)"))
        self._save_timer.start()

    def _refresh_presets(self) -> None:
        self.preset.blockSignals(True)
        self.preset.clear()
        for name in FX_PRESETS:
            self.preset.addItem(name, name)
        for name in self.settings.mic_presets:
            self.preset.addItem(f"{name}  (propio)", name)
        self.preset.setCurrentIndex(max(0, self.preset.findData(self.settings.mic_preset)))
        self.preset.blockSignals(False)
        self.btn_delete.setEnabled(self.preset.currentData() in self.settings.mic_presets)

    def preset_names(self) -> list[str]:
        return list(FX_PRESETS) + list(self.settings.mic_presets)

    def choose_preset(self, name: str) -> None:
        params = preset_params(name, self.settings.mic_presets)
        if params is None:
            return
        params.volume = self.params.volume  # el volumen no cambia con el preset
        self.params = params
        self.settings.mic_preset = name
        self._refresh_presets()
        self.sync_from_params()
        self._apply()

    def _preset_chosen(self, index: int) -> None:
        self.choose_preset(self.preset.itemData(index))

    def _save_preset(self) -> None:
        current = self.settings.mic_preset if self.settings.mic_preset in self.settings.mic_presets else ""
        name, ok = QInputDialog.getText(self, "Guardar efectos", "Nombre del preset:", text=current)
        name = name.strip()
        if not ok or not name:
            return
        if name in FX_PRESETS:
            QMessageBox.information(self, "Guardar efectos", "Ese nombre es de un preset de serie: elige otro.")
            return
        self.settings.mic_presets[name] = self.params.to_dict()
        self.settings.mic_preset = name
        self.settings.save()
        self._refresh_presets()

    def _delete_preset(self) -> None:
        name = self.preset.currentData()
        if name in self.settings.mic_presets:
            del self.settings.mic_presets[name]
            self.settings.mic_preset = "Natural"
            self.settings.save()
            self._refresh_presets()

    # ---- puntuación ----------------------------------------------------------------
    def _score_changed(self) -> None:
        s = self.settings
        s.pitch_guide = self.guide.isChecked()
        s.scoring = self.scoring.isChecked()
        s.score_difficulty = self.difficulty.currentData()
        s.mic_offset_ms = int(self.offset.value())
        self.player.mic_offset = s.mic_offset_ms / 1000.0
        self._save_timer.start()

    # ---- estado ------------------------------------------------------------------------
    def sync_state(self) -> None:
        p = self.player
        self.btn_on.blockSignals(True)
        self.btn_on.setChecked(p.mic_enabled)
        self.btn_on.setText("Apagar micrófono" if p.mic_enabled else "Activar micrófono")
        self.btn_on.blockSignals(False)
        self.guide.blockSignals(True)
        self.guide.setChecked(self.settings.pitch_guide)
        self.guide.blockSignals(False)
        if not p.mic_enabled:
            self.status.setText("El micrófono está apagado. Actívalo para oírte con efectos sobre la música "
                                "y para la guía de tono y la puntuación en la pantalla de karaoke.")
        elif p.mic_error:
            self.status.setText(f"⚠ {p.mic_error}. Prueba otra entrada o, con ASIO, elige la misma "
                                "tarjeta para la entrada y la salida en Ajustes de audio.")
        else:
            lat = (p.input_latency + p.output_latency) * 1000
            how = "entrada y salida juntas" if p.duplex else "entrada aparte"
            out = p.device_label or "salida predeterminada"
            self.status.setText(f"Micrófono activo · {out} · {how} · {p.stream_rate} Hz"
                                + (f" · latencia ≈ {lat:.0f} ms" if lat > 0 else ""))

    def tick(self) -> None:
        p = self.player
        self.meter.setValue(_level_to_meter(p.mic_level) if p.mic_enabled else 0)
        an = p.mic_analyzer
        m = an.last_midi if (an is not None and p.mic_enabled) else math.nan
        self.note.setText(note_name(m) if m == m else "—")
