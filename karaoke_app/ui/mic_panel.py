"""Página «Micrófono»: activar el micro, elegir la entrada, ganancia y medidor, asistente de ajuste,
prueba de latencia, efectos con presets y puntuación."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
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
from ..mic_fx import (
    FX_PRESETS,
    SCALE_LABELS,
    SCARLETT_SM57,
    TRIM_RANGE,
    FxParams,
    apply_preset,
    preset_params,
    same_effects,
    suggest_mic,
)
from ..pitch import NOTE_NAMES, note_name
from ..player import MAX_MICS, ROUTE_LABELS, MultitrackPlayer, input_devices, output_devices
from ..scoring import DIFFICULTY_LABELS
from .meters import DbMeter

SCARLETT_TIPS = (
    "En la Scarlett Solo:\n"
    "• 48V apagado (el SM57 no lo necesita) e INST apagado.\n"
    "• AIR encendido: da algo de brillo a la voz.\n"
    "• Direct Monitor apagado si usas los efectos de la app (si no, te oyes dos veces).\n"
    "• Mando de ganancia: canta fuerte y súbelo hasta que el aro se ponga ámbar de vez en cuando, "
    "nunca rojo. Con el SM57 suele ir casi al final, es normal.\n"
    "• Canta a 2-5 cm del micro.\n\n"
    "Después pulsa «Ajustar mi micro» para que la app fije la ganancia y la puerta."
)


def is_scarlett(label: str) -> bool:
    low = (label or "").lower()
    return "focusrite" in low or "scarlett" in low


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
        self.slider.setAccessibleName(label)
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
    ("hpf_on", "Filtro de graves", "Quita golpes, ruido al manipular el micro y el exceso de graves al cantar pegado", [
        ("hpf_hz", "Corte", 40, 200, 5, lambda v: f"{v:.0f} Hz", "Por debajo de esta frecuencia se atenúa (12 dB/octava)"),
    ]),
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
        self.channel.setAccessibleName(f"Canal del micro {index + 1}")
        self.name = QLineEdit()
        self.name.setPlaceholderText("Quien tenga el turno" if index == 0 else f"Micro {index + 1}")
        self.name.setToolTip("Nombre que sale en la pantalla de karaoke y en las puntuaciones")
        self.name.setMaximumWidth(170)
        self.name.setAccessibleName(f"Nombre del micro {index + 1}")
        self.gain = QSlider(Qt.Horizontal)
        self.gain.setRange(0, 200)
        self.gain.setValue(100)
        self.gain.setToolTip("Volumen de este micro")
        self.gain.setAccessibleName(f"Volumen del micro {index + 1}")
        self.gain.setMaximumWidth(140)
        self.meter = DbMeter(show_scale=index == 0)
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
    audio_changed = Signal()       # el perfil de la Scarlett cambió la tarjeta, el búfer o la frecuencia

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
        self.input.setAccessibleName("Entrada del micrófono")
        self.input.currentIndexChanged.connect(self._input_changed)
        self.count = QComboBox()
        for i in range(1, MAX_MICS + 1):
            self.count.addItem("1 micro" if i == 1 else f"{i} micros", i)
        self.count.setToolTip("Varios micros a la vez: cada uno en un canal de la misma entrada (tarjeta con\n"
                              "varias entradas). Cada uno tiene su volumen, su rastro y su puntuación.")
        self.count.setAccessibleName("Número de micros")
        self.count.setCurrentIndex(max(0, min(MAX_MICS, settings.mic_count) - 1))
        self.count.currentIndexChanged.connect(self._mics_changed)
        self.rows = [MicRow(i) for i in range(MAX_MICS)]
        for r in self.rows:
            r.changed.connect(self._mics_changed)
        self.mic_route = QComboBox()
        for key, label in ROUTE_LABELS.items():
            self.mic_route.addItem(label, key)
        self.mic_route.setAccessibleName("Por dónde se oyen los micros")
        self.mic_route.setToolTip("Por dónde se oyen los micros cuando hay cascos (Ajustes > Audio y tarjeta)")
        self.mic_route.setCurrentIndex(max(0, self.mic_route.findData(settings.routes.get("mic", "both"))))
        self.mic_route.currentIndexChanged.connect(self._route_changed)
        self.btn_audio = QPushButton("Ajustes de audio…")
        self.btn_audio.setToolTip("API (ASIO, WASAPI…), salida, tamaño de búfer y frecuencia")
        self.btn_audio.clicked.connect(self.settings_requested)
        self.meter = self.rows[0].meter   # compatibilidad: el primer micro
        self.note = self.rows[0].note
        self.volume = ParamSlider("Volumen", 0, 2, 0.01, _pct, "Volumen de todos los micros en la mezcla "
                                  "(en el karaoke: Re Pág / Av Pág o la rueda del ratón)")
        self.volume.changed.connect(self._params_changed)
        self.trim = ParamSlider("Ganancia", TRIM_RANGE[0], TRIM_RANGE[1], 0.5, _db,
                                "Ganancia de entrada, antes de todos los efectos. Con un micro dinámico como "
                                "el SM57 suele hacer falta +10 a +18 dB. Al cantar fuerte, los picos del "
                                "medidor deberían rondar −12 dB.")
        self.trim.changed.connect(self._params_changed)
        self.hint = QLabel("")
        self.hint.setObjectName("warning")
        self.hint.setStyleSheet("color: #ffb43c;")
        self.hint.setWordWrap(True)
        self.dyn = QLabel("")
        self.dyn.setObjectName("muted")
        self.dyn.setToolTip("Puerta: si el micro está abierto. Compresor y limitador: cuánto están bajando ahora")
        self.btn_wizard = QPushButton("Ajustar mi micro…")
        self.btn_wizard.setToolTip("Calla 3 s y canta 8 s: la app fija la ganancia de entrada y la puerta\n"
                                   "y te dice si debes tocar el mando de la tarjeta")
        self.btn_wizard.clicked.connect(self.run_wizard)
        self.btn_latency = QPushButton("Probar latencia…")
        self.btn_latency.setToolTip("Suena un pitido por la salida y se mide cuánto tarda en volver por el micro")
        self.btn_latency.clicked.connect(self.run_latency_test)
        self.btn_scarlett = QPushButton("Perfil Scarlett Solo + SM57")
        self.btn_scarlett.setToolTip("ASIO, 48 kHz, búfer 128, canal 1, filtro de graves a 80 Hz, ganancia +12 dB\n"
                                     "y efectos pensados para el SM57")
        self.btn_scarlett.clicked.connect(self.apply_scarlett_profile)

        grid.addWidget(self.btn_on, 0, 0)
        grid.addWidget(self.monitor, 0, 1)
        grid.addWidget(self.btn_audio, 0, 3, Qt.AlignRight)
        tools = QHBoxLayout()
        tools.addWidget(self.btn_wizard)
        tools.addWidget(self.btn_latency)
        tools.addWidget(self.btn_scarlett)
        tools.addStretch(1)
        grid.addLayout(tools, 1, 0, 1, 4)
        grid.addWidget(QLabel("Entrada"), 2, 0)
        row = QHBoxLayout()
        row.addWidget(self.input, 1)
        row.addWidget(self.count)
        grid.addLayout(row, 2, 1, 1, 3)
        rows_box = QVBoxLayout()
        rows_box.setSpacing(4)
        for r in self.rows:
            rows_box.addWidget(r)
        grid.addLayout(rows_box, 3, 0, 1, 4)
        grid.addWidget(self.dyn, 4, 0, 1, 4)
        grid.addWidget(self.hint, 5, 0, 1, 4)
        grid.addWidget(self.trim, 6, 0, 1, 2)
        grid.addWidget(self.volume, 6, 2, 1, 2)
        route_row = QHBoxLayout()
        route_row.addWidget(QLabel("Se oyen en"))
        route_row.addWidget(self.mic_route, 1)
        grid.addLayout(route_row, 7, 2, 1, 2)
        grid.setColumnStretch(2, 1)

        # ---- presets ---------------------------------------------------------
        prow = QHBoxLayout()
        prow.addWidget(QLabel("Efectos"))
        self.preset = QComboBox()
        self.preset.setMinimumWidth(200)
        self.preset.setAccessibleName("Efectos guardados")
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
        # Tres bloques que la ventana de Ajustes muestra en secciones distintas (0.15):
        # micrófono (entrada y nivel), efectos de voz, y guía de tono y puntuación.
        self.section_input = QWidget()
        iv = QVBoxLayout(self.section_input)
        iv.setContentsMargins(0, 0, 0, 0)
        iv.setSpacing(10)
        iv.addWidget(self.status)
        iv.addWidget(top)
        iv.addStretch(1)
        self.section_fx = QWidget()
        fv = QVBoxLayout(self.section_fx)
        fv.setContentsMargins(0, 0, 0, 0)
        fv.setSpacing(10)
        fv.addLayout(prow)
        fx_box = QWidget()
        fv.addWidget(fx_box)
        fv.addStretch(1)
        content = QWidget()
        cv = QVBoxLayout(content)
        cv.setContentsMargins(0, 0, 8, 0)
        cv.setSpacing(10)
        cv.addWidget(self.section_input)
        cv.addWidget(self.section_fx)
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
        cv_comp = self.boxes["comp_on"].layout()
        self.makeup = QCheckBox("Compensar el volumen automáticamente")
        self.makeup.setToolTip("Sube la voz lo que el compresor le quita, para que comprimir no la deje más baja")
        self.makeup.toggled.connect(self._params_changed)
        cv_comp.insertWidget(cv_comp.count() - 1, self.makeup)
        self.limit = QCheckBox("Limitador final (techo −1 dB)")
        self.limit.setToolTip("Nunca distorsiona aunque grites: baja los picos justo antes de que saturen,\n"
                              "en lugar de recortarlos.\n"
                              "La salida general (música y micros) lleva otro limitador.")
        self.limit.toggled.connect(self._params_changed)
        cv_comp.insertWidget(cv_comp.count() - 1, self.limit)
        # Auto-tune: tonalidad y escala
        tv = self.boxes["tune_on"].layout()
        self.tune_key = QComboBox()
        self.tune_key.addItem("La de la canción", -1)
        for i, n in enumerate(NOTE_NAMES):
            self.tune_key.addItem(n, i)
        self.tune_key.setToolTip("Tónica de la escala. «La de la canción» usa la tonalidad que la app detecta\n"
                                 "en la voz original")
        self.tune_key.setAccessibleName("Tonalidad")
        self.tune_scale = QComboBox()
        self.tune_scale.setAccessibleName("Escala")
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
        self.difficulty.setAccessibleName("Dificultad de la puntuación")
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
        self.section_score = sc
        cv.addWidget(sc)
        cv.addStretch(1)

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
        self.trim.set_value(p.trim_db)
        for cb, value in ((self.makeup, p.comp_makeup), (self.limit, p.limit_on)):
            cb.blockSignals(True)
            cb.setChecked(bool(value))
            cb.blockSignals(False)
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
        self.makeup.setEnabled(self.toggles["comp_on"].isChecked())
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
        p.trim_db = float(self.trim.value())
        p.comp_makeup = self.makeup.isChecked()
        p.limit_on = self.limit.isChecked()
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
            same = base is not None and same_effects(base, self.params)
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
        # la ganancia, la puerta y el volumen son del micro, no del efecto: se conservan
        params = apply_preset(self.params, name, self.settings.mic_presets)
        if params is None:
            return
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

    def set_volume(self, volume: float) -> None:
        """Volumen de los micros desde fuera (teclas o rueda en la pantalla de karaoke)."""
        self.params.volume = max(0.0, min(2.0, round(float(volume), 2)))
        self.volume.set_value(self.params.volume)
        self._apply()

    def tick(self) -> None:
        p = self.player
        hint = ""
        for i, r in enumerate(self.rows):
            if not r.isVisible() and i > 0:
                continue
            slot = p.mics[i] if i < len(p.mics) else None
            on = p.mic_enabled and slot is not None
            ch = slot.chain if on else None
            if ch is not None:
                r.meter.set_level(ch.level, ch.raw_level, ch.gate_open)
                hint = hint or r.meter.state.advice()
            else:
                r.meter.set_level(0.0, active=False)
            an = slot.analyzer if on else None
            m = an.last_midi if an is not None else math.nan
            r.note.setText(note_name(m) if m == m else "—")
        self.hint.setText(("⚠ " + hint) if hint else "")
        ch = p.mics[0].chain if p.mic_enabled and p.mics else None
        if ch is None:
            self.dyn.setText("")
        else:
            parts = ["Puerta abierta" if ch.gate_open else "Puerta cerrada"]
            if self.params.comp_on:
                parts.append(f"Compresor −{ch.comp_gr_db:.0f} dB")
            if self.params.limit_on and ch.limit_db >= 0.5:
                parts.append(f"Limitador −{ch.limit_db:.0f} dB")
            if p.out_limit_db >= 0.5:
                parts.append(f"Salida limitada −{p.out_limit_db:.0f} dB")
            self.dyn.setText(" · ".join(parts))
        self.btn_scarlett.setVisible(is_scarlett(self.settings.input_device) or
                                     is_scarlett(self.settings.output_device) or
                                     any(is_scarlett(d.label) for d in self._devices_cache()))

    def _devices_cache(self):
        if not hasattr(self, "_dev_cache"):
            try:
                self._dev_cache = input_devices()
            except Exception:
                self._dev_cache = []
        return self._dev_cache

    # ---- asistente «Ajustar mi micro» ------------------------------------------------
    def run_wizard(self) -> None:
        if not self.player.mic_enabled:
            self.mic_toggled.emit(True)
        if not self.player.mic_enabled or not self.player.mics or self.player.mics[0].chain is None:
            QMessageBox.warning(self, "Ajustar mi micro", "No se pudo activar el micrófono. " +
                                (self.player.mic_error or "Revisa la entrada en Ajustes de audio."))
            return
        dlg = MicWizard(self.player, self)
        if dlg.exec() == QDialog.Accepted and dlg.result_ is not None:
            sug = dlg.result_
            self.params.trim_db = sug.trim_db
            self.params.gate_db = sug.gate_db
            self.params.gate_on = True
            self.sync_from_params()
            self._apply(custom=True)

    # ---- perfil Scarlett Solo + SM57 -------------------------------------------------
    def apply_scarlett_profile(self) -> None:
        from ..player import host_apis

        st = self.settings
        api = "ASIO" if "ASIO" in host_apis() else st.audio_api
        ins = [d for d in input_devices(api) if is_scarlett(d.label)] or \
            [d for d in input_devices() if is_scarlett(d.label)]
        outs = [d for d in output_devices(api) if is_scarlett(d.label)] or \
            [d for d in output_devices() if is_scarlett(d.label)]
        changed = []
        if ins:
            st.audio_api = api if ins[0].hostapi == api else ""
            st.input_device = ins[0].label
            changed.append(f"Entrada: {ins[0].label}")
        if outs:
            st.output_device = outs[0].label
            changed.append(f"Salida: {outs[0].label}")
        st.audio_samplerate = 48000
        st.audio_blocksize = 128
        st.input_channel = 0
        chans = list(st.mic_channels or [0, 1, 2, 3])
        chans[0] = 0
        st.mic_channels = chans
        st.mic_count = 1
        self.count.blockSignals(True)
        self.count.setCurrentIndex(0)
        self.count.blockSignals(False)
        changed += ["48 kHz, búfer de 128 muestras", "Micro en el canal 1 (la entrada XLR)",
                    "Filtro de graves a 80 Hz, ganancia de entrada +12 dB, efectos «Scarlett Solo + SM57»"]
        params = apply_preset(self.params, SCARLETT_SM57)
        params.trim_db, params.hpf_hz, params.gate_db = 12.0, 80.0, -50.0
        self.params = params
        st.mic_preset = SCARLETT_SM57
        st.save()
        self.refresh_devices()
        self._refresh_presets()
        self.sync_from_params()
        self._apply()
        self.player.set_mics([0], [st.mic_gains[0] if st.mic_gains else 1.0])
        self.audio_changed.emit()
        found = "" if ins else ("\n\nNo encuentro la Scarlett conectada: he puesto el resto de ajustes. "
                                "Conéctala y elige «Focusrite USB ASIO» en Ajustes de audio.\n")
        QMessageBox.information(self, "Perfil Scarlett Solo + SM57",
                                "He puesto:\n• " + "\n• ".join(changed) + found + "\n\n" + SCARLETT_TIPS)

    # ---- prueba de latencia ----------------------------------------------------------
    def run_latency_test(self) -> None:
        dlg = LatencyDialog(self.player, self.settings, self)
        dlg.exec()
        self.offset.set_value(self.settings.mic_offset_ms)  # la prueba puede haberlo ajustado
        self.sync_state()


class MicWizard(QDialog):
    """Asistente: 3 s en silencio para medir el ruido y 8 s cantando fuerte para medir la voz."""

    SILENCE_S = 3.0
    SING_S = 8.0

    def __init__(self, player: MultitrackPlayer, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Ajustar mi micro")
        self.setMinimumWidth(520)
        self.player = player
        self.result_ = None
        self._phase = "ready"
        self._t0 = 0.0
        self._noise = None
        v = QVBoxLayout(self)
        self.title = QLabel("Vamos a ajustar tu micro en 11 segundos")
        self.title.setObjectName("songTitle")
        self.text = QLabel("1. Pulsa Empezar y quédate en silencio 3 segundos (mide el ruido de la sala).\n"
                           "2. Después canta la parte más fuerte de una canción durante 8 segundos,\n"
                           "    a 2-5 cm del micro, como cantarías en la fiesta.")
        self.text.setWordWrap(True)
        self.meter = DbMeter()
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.buttons = QDialogButtonBox()
        self.btn_start = self.buttons.addButton("Empezar", QDialogButtonBox.ActionRole)
        self.btn_apply = self.buttons.addButton("Aplicar", QDialogButtonBox.AcceptRole)
        self.buttons.addButton("Cancelar", QDialogButtonBox.RejectRole)
        self.btn_apply.setEnabled(False)
        self.btn_start.clicked.connect(self._start)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        for w in (self.title, self.text, self.meter, self.progress, self.buttons):
            v.addWidget(w)
        self.timer = QTimer(self)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

    def _chain(self):
        mics = self.player.mics
        return mics[0].chain if mics else None

    def _start(self) -> None:
        import time

        ch = self._chain()
        if ch is None:
            return
        ch.take_stats()
        self._phase, self._t0 = "silence", time.monotonic()
        self.btn_start.setEnabled(False)
        self.btn_apply.setEnabled(False)
        self.title.setText("Silencio… (3 s)")
        self.text.setText("No hables ni toques el micro: estoy midiendo el ruido de fondo.")

    def _tick(self) -> None:
        import time

        ch = self._chain()
        if ch is not None:
            # el medidor muestra la entrada tal cual llega (sin la ganancia de la app)
            self.meter.set_level(ch.raw_level, ch.raw_level, True)
        if self._phase not in ("silence", "sing") or ch is None:
            return
        el = time.monotonic() - self._t0
        if self._phase == "silence":
            self.progress.setValue(int(min(1.0, el / (self.SILENCE_S + self.SING_S)) * 1000))
            if el >= self.SILENCE_S:
                self._noise = ch.take_stats()
                self._phase, self._t0 = "sing", time.monotonic()
                self.title.setText("¡Canta fuerte! (8 s)")
                self.text.setText("Canta la parte más fuerte de una canción, pegado al micro.")
        else:
            self.progress.setValue(int(min(1.0, (self.SILENCE_S + el) / (self.SILENCE_S + self.SING_S)) * 1000))
            if el >= self.SING_S:
                self._finish(ch.take_stats())

    def _finish(self, sing: dict) -> None:
        self._phase = "done"
        sug = suggest_mic(self._noise or {}, sing)
        self.btn_start.setText("Repetir")
        self.btn_start.setEnabled(True)
        lines = [f"Ruido de fondo: {sug.noise_db:.0f} dBFS · Picos al cantar: {sug.peak_db:.0f} dBFS"]
        if sug.ok:
            self.result_ = sug
            self.btn_apply.setEnabled(True)
            self.title.setText("¡Listo!")
            lines.append(f"Ganancia de entrada: {sug.trim_db:+.0f} dB · Puerta: {sug.gate_db:.0f} dB")
        else:
            self.result_ = None
            self.title.setText("No ha funcionado")
        if sug.advice:
            lines.append("⚠ " + sug.advice)
        elif sug.ok:
            lines.append("El mando de la tarjeta está bien. Pulsa Aplicar.")
        self.text.setText("\n".join(lines))


class LatencyDialog(QDialog):
    """Prueba de latencia: pitidos por la salida que se graban por el micro."""

    def __init__(self, player: MultitrackPlayer, settings: config.Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Prueba de latencia")
        self.setMinimumWidth(520)
        self.player, self.settings = player, settings
        self._thread = None
        self._result = None
        self._error = ""
        v = QVBoxLayout(self)
        self.text = QLabel("Acerca el micro al altavoz o a los cascos y pulsa Medir. Sonarán cuatro pitidos "
                           "cortos; la música se para un momento.\n\nSe mide el retraso de ida y vuelta: lo que "
                           "tarda tu voz en salir por los altavoces. Por debajo de 15 ms no se nota al cantar. "
                           "Con la medida se ajusta solo el retardo de la puntuación.")
        self.text.setWordWrap(True)
        self.result = QLabel("")
        self.result.setObjectName("songTitle")
        self.result.setWordWrap(True)
        self.detail = QLabel("")
        self.detail.setWordWrap(True)
        buttons = QDialogButtonBox()
        self.btn = buttons.addButton("Medir", QDialogButtonBox.ActionRole)
        buttons.addButton("Cerrar", QDialogButtonBox.RejectRole)
        self.btn.clicked.connect(self._measure)
        buttons.rejected.connect(self.reject)
        for w in (self.text, self.result, self.detail, buttons):
            v.addWidget(w)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._poll)
        if settings.latency_ms > 0:
            self.result.setText(f"Última medida: {settings.latency_ms:.0f} ms")

    def _measure(self) -> None:
        import threading

        from .. import latency

        st = self.settings
        self.btn.setEnabled(False)
        self.result.setText("Midiendo…")
        self.detail.setText("")
        self._was_mic = self.player.mic_enabled
        self.player.pause()
        self.player.close_audio()
        rate = st.audio_samplerate or int(self.player.samplerate or 48000)

        def work():
            try:
                self._result = latency.run(st.output_device, st.input_device, st.input_channel, rate,
                                           st.audio_blocksize, st.pa_channel)
            except Exception as exc:
                self._error = str(exc) or exc.__class__.__name__
        self._result, self._error = None, ""
        self._thread = threading.Thread(target=work, daemon=True)
        self._thread.start()
        self.timer.start()

    def _poll(self) -> None:
        from ..latency import GOOD_MS

        if self._thread is None or self._thread.is_alive():
            return
        self.timer.stop()
        self._thread = None
        self.btn.setEnabled(True)
        self.btn.setText("Medir otra vez")
        self.player.ensure_monitor()
        r = self._result
        if r is None:
            self.result.setText("No se pudo medir")
            self.detail.setText(f"{self._error}\n\nCon ASIO, la entrada y la salida deben ser la misma tarjeta "
                                "(Ajustes de audio).")
            return
        if not r.ok:
            self.result.setText("No se oyó el pitido")
            self.detail.setText("Acerca más el micro al altavoz o a los cascos, sube el volumen y repite. "
                                "Comprueba también el canal del micro.")
            return
        self.settings.latency_ms = float(r.roundtrip_ms)
        # La puntuación ya descuenta lo que dice el controlador; el resto se ajusta solo (0.16.1)
        from ..latency import score_offset_ms
        reported = r.reported_ms
        if reported <= 0:
            reported = (self.player.input_latency + self.player.output_latency) * 1000.0
        old_offset = int(self.settings.mic_offset_ms)
        offset = score_offset_ms(r.roundtrip_ms, reported)
        self.settings.mic_offset_ms = offset
        self.player.mic_offset = offset / 1000.0
        self.settings.save()
        if r.roundtrip_ms <= GOOD_MS:
            self.result.setText(f"✓ {r.roundtrip_ms:.0f} ms de ida y vuelta: perfecto para cantar")
            tips = ""
        else:
            self.result.setText(f"⚠ {r.roundtrip_ms:.0f} ms de ida y vuelta: se nota el retraso")
            tips = ("Para bajarla: usa ASIO (Focusrite USB ASIO), búfer de 128 o 64 muestras y 48 kHz en "
                    "Ajustes de audio. Si aun así se nota, enciende Direct Monitor en la Scarlett y desmarca "
                    "«Oírme por los altavoces» (te oirás sin efectos, pero sin retraso).")
        rep = f"El controlador dice {r.reported_ms:.0f} ms. " if r.reported_ms > 0 else ""
        adj = (f"Retardo de la puntuación ajustado a {offset:+d} ms (antes {old_offset:+d} ms) para que "
               "tu voz se compare con el punto justo de la canción. ")
        self.detail.setText(adj + rep + "La cifra incluye el camino del sonido por el aire (unos 3 ms por metro). "
                            + tips)

