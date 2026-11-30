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
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import config
from ..mic_fx import FX_PRESETS, SCALE_LABELS, FxParams, preset_params
from ..pitch import NOTE_NAMES, note_name
from ..player import MAX_MICS, ROUTE_LABELS, MultitrackPlayer, input_devices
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
    ("tune_on", "Auto-tune", "Lleva tu voz a la nota más cercana de la tonalidad", [
        ("tune_strength", "Fuerza", 0, 1, 0.01, _pct, "Cuánto se corrige (100 %: siempre en la nota)"),
        ("tune_speed", "Velocidad", 5, 200, 5, lambda v: f"{v:.0f} ms",
         "Lo que tarda en llegar a la nota: poco tiempo da el efecto robótico"),
    ]),
    ("reverb_on", "Reverb", "Sensación de sala", [
        ("reverb_size", "Tamaño", 0, 1, 0.01, _pct, "De habitación pequeña a catedral"),
        ("reverb_damp", "Apagado", 0, 1, 0.01, _pct, "Más alto, cola más oscura"),
        ("reverb_mix", "Cantidad", 0, 0.6, 0.01, _pct, "Volumen de la reverb"),
    ]),
]


MIC_COLORS = ["#6eeb96", "#5ac8ff", "#ffaf50", "#c896ff"]  # los mismos que en la pantalla de karaoke


class MicRow(QWidget):
    """Un micro: canal de la entrada, nombre en pantalla, volumen, nivel y nota."""

    changed = Signal()

    def __init__(self, index: int, parent=None):
        super().__init__(parent)
        self.index = index
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        self.title = QLabel(f"● Micro {index + 1}")
        self.title.setStyleSheet(f"color: {MIC_COLORS[index % len(MIC_COLORS)]}; font-weight: 600;")
        self.title.setMinimumWidth(70)
        self.channel = QComboBox()
        self.channel.setToolTip("Canal de la entrada donde está enchufado este micro")
        self.name = QLineEdit()
        self.name.setPlaceholderText("Quien tenga el turno" if index == 0 else f"Micro {index + 1}")
        self.name.setToolTip("Nombre que sale en la pantalla de karaoke y en las puntuaciones")
        self.name.setMaximumWidth(170)
        self.gain = QSlider(Qt.Horizontal)
        self.gain.setRange(0, 150)
        self.gain.setValue(100)
        self.gain.setToolTip("Volumen de este micro")
        self.gain.setMaximumWidth(140)
        self.meter = QProgressBar()
        self.meter.setObjectName("meter")
        self.meter.setRange(0, 100)
        self.meter.setTextVisible(False)
        self.meter.setFixedHeight(8)
        self.note = QLabel("—")
        self.note.setObjectName("stemTitle")
        self.note.setMinimumWidth(52)
        self.note.setToolTip("La nota que se está cantando")
        h.addWidget(self.title)
        h.addWidget(QLabel("Canal"))
        h.addWidget(self.channel)
        h.addWidget(self.name)
        h.addWidget(self.gain)
        h.addWidget(self.meter, 1)
        h.addWidget(self.note)
        for sig in (self.channel.currentIndexChanged, self.gain.valueChanged, self.name.editingFinished):
            sig.connect(lambda *_: self.changed.emit())

    def fill_channels(self, n: int, current: int) -> None:
        self.channel.blockSignals(True)
        self.channel.clear()
        for i in range(max(1, min(n, 32))):
            self.channel.addItem(str(i + 1), i)
        if current >= self.channel.count():  # la entrada tiene menos canales: se deja visible
            self.channel.addItem(f"{current + 1} (no está)", current)
        self.channel.setCurrentIndex(max(0, self.channel.findData(current)))
        self.channel.blockSignals(False)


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
        self.input.setMinimumWidth(180)
        self.input.currentIndexChanged.connect(self._input_changed)
        self.count = QComboBox()
        for i in range(1, MAX_MICS + 1):
            self.count.addItem("1 micro" if i == 1 else f"{i} micros", i)
        self.count.setToolTip("Varios micros a la vez: cada uno en un canal de la misma entrada (tarjeta con\n"
                              "varias entradas). Cada uno tiene su volumen, su rastro y su puntuación.")
        self.count.setCurrentIndex(max(0, min(MAX_MICS, settings.mic_count) - 1))
        self.count.currentIndexChanged.connect(self._mics_changed)
        self.rows = [MicRow(i) for i in range(MAX_MICS)]
        for r in self.rows:
            r.changed.connect(self._mics_changed)
        self.mic_route = QComboBox()
        for key, label in ROUTE_LABELS.items():
            self.mic_route.addItem(label, key)
        self.mic_route.setToolTip("Por dónde se oyen los micros cuando hay cascos (Ajustes > Audio)")
        self.mic_route.setCurrentIndex(max(0, self.mic_route.findData(settings.routes.get("mic", "both"))))
        self.mic_route.currentIndexChanged.connect(self._route_changed)
        self.btn_audio = QPushButton("Ajustes de audio…")
        self.btn_audio.setToolTip("API (ASIO, WASAPI…), salida, tamaño de búfer y frecuencia")
        self.btn_audio.clicked.connect(self.settings_requested)
        self.meter = self.rows[0].meter   # compatibilidad: el primer micro
        self.note = self.rows[0].note
        self.volume = ParamSlider("Volumen", 0, 2, 0.01, _pct, "Volumen de todos los micros en la mezcla")
        self.volume.changed.connect(self._params_changed)

        grid.addWidget(self.btn_on, 0, 0)
        grid.addWidget(self.monitor, 0, 1)
        grid.addWidget(self.btn_audio, 0, 3, Qt.AlignRight)
        grid.addWidget(QLabel("Entrada"), 1, 0)
        row = QHBoxLayout()
        row.addWidget(self.input, 1)
        row.addWidget(self.count)
        grid.addLayout(row, 1, 1, 1, 3)
        rows_box = QVBoxLayout()
        rows_box.setSpacing(4)
        for r in self.rows:
            rows_box.addWidget(r)
        grid.addLayout(rows_box, 2, 0, 1, 4)
        grid.addWidget(self.volume, 3, 0, 1, 2)
        route_row = QHBoxLayout()
        route_row.addWidget(QLabel("Se oyen en"))
        route_row.addWidget(self.mic_route, 1)
        grid.addLayout(route_row, 3, 2, 1, 2)
        grid.setColumnStretch(2, 1)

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

        # ---- efectos -----------------------------------------------------------
        content = QWidget()
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 8, 0)
        cv.setSpacing(10)
        cv.addWidget(top)
        cv.addLayout(prow)
        fx_box = QWidget()
        cv.addWidget(fx_box)
        cv.addStretch(1)
        fx_grid = QGridLayout(fx_box)
        fx_grid.setContentsMargins(0, 0, 0, 0)
        fx_grid.setSpacing(10)
        self.boxes: dict[str, QGroupBox] = {}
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
            self.boxes[flag] = box
            fx_grid.addWidget(box, i // 2, i % 2)
        # Auto-tune: tonalidad y escala
        tv = self.boxes["tune_on"].layout()
        self.tune_key = QComboBox()
        self.tune_key.addItem("La de la canción", -1)
        for i, n in enumerate(NOTE_NAMES):
            self.tune_key.addItem(n, i)
        self.tune_key.setToolTip("Tónica de la escala. «La de la canción» usa la tonalidad que la app detecta\n"
                                 "en la voz original")
        self.tune_scale = QComboBox()
        for key, label in SCALE_LABELS.items():
            self.tune_scale.addItem(label, key)
        self.tune_key.currentIndexChanged.connect(self._params_changed)
        self.tune_scale.currentIndexChanged.connect(self._params_changed)
        krow = QGridLayout()
        krow.addWidget(QLabel("Tonalidad"), 0, 0)
        krow.addWidget(self.tune_key, 0, 1)
        krow.addWidget(QLabel("Escala"), 1, 0)
        krow.addWidget(self.tune_scale, 1, 1)
        krow.setColumnStretch(1, 1)
        tv.insertLayout(tv.count() - 1, krow)
        self.key_label = QLabel("")
        self.key_label.setObjectName("muted")
        self.key_label.setWordWrap(True)
        tv.insertWidget(tv.count() - 1, self.key_label)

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
        fx_grid.addWidget(sc, 3, 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(content)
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
        st = self.settings
        count = int(self.count.currentData() or 1)
        chans = list(st.mic_channels or [0, 1, 2, 3])
        chans[0] = st.input_channel
        names = list(st.mic_names or [])
        gains = list(st.mic_gains or [])
        for i, r in enumerate(self.rows):
            r.blockSignals(True)
            r.fill_channels(n, chans[i] if i < len(chans) else i)
            r.name.setText(names[i] if i < len(names) else "")
            r.gain.setValue(int(round((gains[i] if i < len(gains) else 1.0) * 100)))
            r.setVisible(i < count)
            r.blockSignals(False)

    def _input_changed(self) -> None:
        self.settings.input_device = self.input.currentData() or ""
        self._fill_channels()
        self.settings.save()
        self.player.configure(input_label=self.settings.input_device)
        self.sync_state()

    def _mics_changed(self) -> None:
        """Cambió el número de micros, un canal, un nombre o un volumen."""
        st = self.settings
        count = int(self.count.currentData() or 1)
        st.mic_count = count
        chans, gains, names = [], [], []
        for i, r in enumerate(self.rows):
            r.setVisible(i < count)
            chans.append(int(r.channel.currentData() if r.channel.currentData() is not None else i))
            gains.append(round(r.gain.value() / 100.0, 2))
            names.append(r.name.text().strip())
        st.mic_channels, st.mic_gains, st.mic_names = chans, gains, names
        st.input_channel = chans[0]
        self.player.set_mics(chans[:count], gains[:count])
        self._save_timer.start()
        self.sync_state()

    def _route_changed(self) -> None:
        r = self.mic_route.currentData()
        self.player.set_route("mic", r)
        self.settings.routes = dict(self.settings.routes or {}, mic=r)
        self._save_timer.start()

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
        for combo, value in ((self.tune_key, p.tune_key), (self.tune_scale, p.tune_scale)):
            combo.blockSignals(True)
            combo.setCurrentIndex(max(0, combo.findData(value)))
            combo.blockSignals(False)
        self._enable_groups()

    def _enable_groups(self) -> None:
        for flag, _name, _tip, params in EFFECTS:
            on = self.toggles[flag].isChecked()
            for field_, *_ in params:
                self.sliders[field_].setEnabled(on)
        tune = self.toggles["tune_on"].isChecked()
        self.tune_key.setEnabled(tune)
        self.tune_scale.setEnabled(tune)

    def _params_changed(self) -> None:
        p = self.params
        for flag, cb in self.toggles.items():
            setattr(p, flag, cb.isChecked())
        for field_, s in self.sliders.items():
            setattr(p, field_, float(s.value()))
        p.volume = float(self.volume.value())
        p.tune_key = int(self.tune_key.currentData())
        p.tune_scale = str(self.tune_scale.currentData())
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

    def set_song_key(self, key) -> None:
        """Tonalidad detectada de la canción cargada (para el auto-tune)."""
        self.key_label.setText(f"Tonalidad de la canción: {key.label}" if key is not None else
                               "Tonalidad de la canción: aún sin detectar (carga una canción separada)")

    def tick(self) -> None:
        p = self.player
        for i, r in enumerate(self.rows):
            if not r.isVisible() and i > 0:
                continue
            slot = p.mics[i] if i < len(p.mics) else None
            on = p.mic_enabled and slot is not None
            r.meter.setValue(_level_to_meter(slot.level) if on else 0)
            an = slot.analyzer if on else None
            m = an.last_midi if an is not None else math.nan
            r.note.setText(note_name(m) if m == m else "—")
