"""Ventana de Ajustes (0.15): cada tema en su propia sección, con una lista a la izquierda.

Todo se guarda al momento (no hay botón «Guardar»): lo que cambias ya se oye o se ve. Las secciones de
audio esperan medio segundo antes de reabrir la tarjeta, para no cortar el sonido en cada clic.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, config, error_reports
from ..engine_setup import engine_installed
from ..player import SAME_DEVICE, host_apis, input_devices, output_devices

# (clave, título en la lista, descripción bajo el título). Los grupos son cabeceras de la lista.
SECTIONS = [
    ("grupo", "SONIDO", ""),
    ("audio", "Audio y tarjeta", "Sistema de audio (ASIO, WASAPI…), altavoces, cascos, búfer y frecuencia."),
    ("micro", "Micrófono", "Entradas, cuántos micros, ganancia, volumen y pruebas de la tarjeta."),
    ("efectos", "Efectos de voz", "Reverb, eco, compresor, auto-tune… y presets propios."),
    ("puntuacion", "Tono y puntuación", "Guía de tono en la pantalla y cómo se puntúa."),
    ("grupo", "OPCIONES DE LA FIESTA", ""),
    ("fiesta", "Modo fiesta (móviles)", "Tus amigos ponen canciones en la cola desde su móvil."),
    ("bgm", "Música entre turnos", "Música de fondo mientras no canta nadie."),
    ("cantantes", "Cantantes", "Perfiles: foto, tono preferido y récords de cada uno."),
    ("grupo", "PANTALLA", ""),
    ("pantalla", "Pantalla de karaoke", "Fondo, vídeos y aspecto de la letra en la tele."),
    ("grupo", "ANÁLISIS CON IA", ""),
    ("separacion", "Separación de pistas", "Modelos de IA para separar la voz y los instrumentos."),
    ("letra", "Letra", "Búsqueda en internet, transcripción y sincronización palabra a palabra."),
    ("grupo", "APLICACIÓN", ""),
    ("biblioteca", "Carpetas de música", "Carpetas de música que la app vigila."),
    ("acerca", "Actualizaciones y errores", "Versión instalada, nuevas versiones e informes de errores."),
]


def _form() -> tuple[QWidget, QFormLayout]:
    w = QWidget()
    form = QFormLayout(w)
    form.setContentsMargins(0, 0, 0, 0)
    form.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
    return w, form


def _note(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("muted")
    lab.setWordWrap(True)
    return lab


class SettingsWindow(QDialog):
    """Ajustes organizados por secciones. `host` es la ventana principal (None en las pruebas sueltas:
    entonces solo salen las secciones que no necesitan el reproductor)."""

    def __init__(self, settings: config.Settings, host=None, parent=None, embedded: bool = False):
        super().__init__(parent if parent is not None or embedded else host)
        self.embedded = embedded
        if embedded:  # 0.20: va dentro de la ventana principal, como una página más
            self.setWindowFlags(Qt.Widget)
        self.settings = settings
        self.host = host
        self.setWindowTitle("Ajustes")
        self.setObjectName("settingsWindow")
        self.resize(1060, 720)
        self.setMinimumSize(760, 480)
        self._loading = True
        self._audio_timer = QTimer(self)
        self._audio_timer.setSingleShot(True)
        self._audio_timer.setInterval(500)
        self._audio_timer.timeout.connect(self._audio_apply_now)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QHBoxLayout()
        body.setSpacing(0)
        outer.addLayout(body, 1)

        self.nav = QListWidget()
        self.nav.setObjectName("settingsNav")
        self.nav.setFixedWidth(230)
        self.nav.setFocusPolicy(Qt.StrongFocus)
        body.addWidget(self.nav)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)

        self.page_index: dict[str, int] = {}
        self.pages: dict[str, QWidget] = {}
        builders = {
            "audio": self._build_audio, "micro": self._build_mic, "efectos": self._build_fx,
            "puntuacion": self._build_score, "fiesta": self._build_party, "bgm": self._build_bgm,
            "cantantes": self._build_singers, "pantalla": self._build_screen,
            "separacion": self._build_separation, "letra": self._build_lyrics,
            "biblioteca": self._build_library, "acerca": self._build_about,
        }
        pending_group = None
        for key, title, desc in SECTIONS:
            if key == "grupo":
                pending_group = title
                continue
            content = builders[key]()
            if content is None:  # sin ventana principal no hay micro, fiesta…
                continue
            if pending_group:
                head = QListWidgetItem(pending_group)
                head.setFlags(Qt.NoItemFlags)
                head.setData(Qt.UserRole, "")
                f = head.font()
                f.setPointSizeF(max(7.0, f.pointSizeF() * 0.8))
                f.setBold(True)
                head.setFont(f)
                self.nav.addItem(head)
                pending_group = None
            item = QListWidgetItem(title)
            item.setData(Qt.UserRole, key)
            item.setToolTip(desc)
            self.nav.addItem(item)
            self.page_index[key] = self.stack.addWidget(self._page(title, desc, content))
            self.pages[key] = content
        self.nav.currentItemChanged.connect(self._nav_changed)

        if embedded:
            self._loading = False
            self.show_section("audio")
            return
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText("Cerrar")
        buttons.rejected.connect(self.close)
        foot = QHBoxLayout()
        foot.setContentsMargins(16, 8, 16, 12)
        foot.addWidget(_note("Los cambios se guardan solos."), 1)
        foot.addWidget(buttons)
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setObjectName("settingsLine")
        outer.addWidget(line)
        outer.addLayout(foot)
        self._loading = False
        self.show_section("audio")

    # ---- navegación ---------------------------------------------------------------------
    def _page(self, title: str, desc: str, content: QWidget) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(24, 18, 16, 8)
        v.setSpacing(6)
        t = QLabel(title)
        t.setObjectName("songTitle")
        v.addWidget(t)
        if desc:
            v.addWidget(_note(desc))
        v.addSpacing(8)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # el texto se parte, no se desliza
        holder = QWidget()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(0, 0, 8, 0)
        hv.addWidget(content)
        hv.addStretch(1)
        scroll.setWidget(holder)
        v.addWidget(scroll, 1)
        return page

    def sections(self) -> list[str]:
        return list(self.page_index)

    def current_section(self) -> str:
        item = self.nav.currentItem()
        return item.data(Qt.UserRole) if item is not None else ""

    def show_section(self, key: str) -> None:
        if key not in self.page_index:
            return
        for i in range(self.nav.count()):
            if self.nav.item(i).data(Qt.UserRole) == key:
                self.nav.setCurrentRow(i)
                break
        self.stack.setCurrentIndex(self.page_index[key])
        self._refresh_section(key)

    def _nav_changed(self, item, _prev=None) -> None:
        key = item.data(Qt.UserRole) if item is not None else ""
        if key in self.page_index:
            self.stack.setCurrentIndex(self.page_index[key])
            self._refresh_section(key)

    def _refresh_section(self, key: str) -> None:
        h = self.host
        if h is None:
            return
        if key in ("micro", "efectos", "puntuacion"):
            h.mic_panel.sync_state()
        elif key == "fiesta":
            self.pages["fiesta"].refresh()
        elif key == "bgm":  # 0.20: también se cambia desde la página Turnos
            page, s = self.pages["bgm"], self.settings
            for widget, value in ((page.bgm_on, bool(s.bgm_enabled)),
                                  (page.bgm_vol, int(round(float(s.bgm_volume) * 100)))):
                widget.blockSignals(True)
                widget.setChecked(value) if widget is page.bgm_on else widget.setValue(value)
                widget.blockSignals(False)
        elif key == "biblioteca":
            self._refresh_folders()
        elif key == "separacion":
            self._refresh_engine()

    def mic_visible(self) -> bool:
        return self.isVisible() and self.current_section() in ("micro", "efectos", "puntuacion")

    def flush(self) -> None:
        """Aplica ya un cambio de tarjeta que estaba esperando (al salir de Ajustes o cerrar)."""
        if self._audio_timer.isActive():
            self._audio_timer.stop()
            self._audio_apply_now()

    def closeEvent(self, event):
        self.flush()
        super().closeEvent(event)

    def apply(self) -> None:
        """Guarda todo lo de las secciones (normalmente ya está guardado, cada cambio se guarda solo)."""
        self._audio_store()
        self._other_store()
        self.settings.save()

    # ---- Audio y tarjeta ------------------------------------------------------------------
    def _build_audio(self) -> QWidget:
        s = self.settings
        w, audio = _form()
        self.api = QComboBox()
        self.api.addItem("Todas", "")
        for name in host_apis():
            label = {"ASIO": "ASIO (menor latencia, recomendado si tu tarjeta lo tiene)",
                     "Windows WASAPI": "WASAPI (Windows, baja latencia)"}.get(name, name)
            self.api.addItem(label, name)
        idx = self.api.findData(s.audio_api)
        if idx < 0 and s.audio_api:
            self.api.addItem(s.audio_api, s.audio_api)
            idx = self.api.count() - 1
        self.api.setCurrentIndex(max(0, idx))
        self.api.currentIndexChanged.connect(self._api_changed)
        audio.addRow("Sistema de audio", self.api)
        self.output = QComboBox()
        self.output.setAccessibleName("Salida de la sala (altavoces)")
        self.pa_pair = QComboBox()
        self.pa_pair.setAccessibleName("Canales de la sala")
        self.pa_pair.setToolTip("Canales de la tarjeta donde están los altavoces de la sala")
        out_row = QHBoxLayout()
        out_row.addWidget(self.output, 1)
        out_row.addWidget(QLabel("Canales"))
        out_row.addWidget(self.pa_pair)
        audio.addRow("Sala (altavoces)", out_row)
        self.iem = QComboBox()
        self.iem.setToolTip("Una segunda mezcla para los cascos o el monitor de quien canta.\n"
                            "En el mezclador eliges qué pistas van a la sala, a los cascos o a las dos\n"
                            "(por ejemplo, la voz guía solo en los cascos).")
        self.iem.setAccessibleName("Salida de los cascos (IEM)")
        self.iem_pair = QComboBox()
        self.iem_pair.setAccessibleName("Canales de los cascos")
        self.iem_pair.setToolTip("Canales de la misma tarjeta donde van los cascos")
        iem_row = QHBoxLayout()
        iem_row.addWidget(self.iem, 1)
        iem_row.addWidget(QLabel("Canales"))
        iem_row.addWidget(self.iem_pair)
        audio.addRow("Cascos (IEM)", iem_row)
        for combo, value in ((self.pa_pair, s.pa_channel), (self.iem_pair, s.iem_channel)):
            for c in range(0, 16, 2):
                combo.addItem(f"{c + 1}-{c + 2}", c)
            combo.setCurrentIndex(max(0, combo.findData(value)))
        self.iem.currentIndexChanged.connect(self._iem_changed)
        self.input = QComboBox()
        self.input.setToolTip("Los canales de cada micro se eligen en la sección Micrófono")
        audio.addRow("Entrada (micrófono)", self.input)
        self.blocksize = QComboBox()
        self.blocksize.addItem("Automático", 0)
        for n in (64, 128, 256, 512, 1024, 2048):
            self.blocksize.addItem(f"{n} muestras", n)
        self.blocksize.setCurrentIndex(max(0, self.blocksize.findData(s.audio_blocksize)))
        self.blocksize.setToolTip("Más pequeño: menos retraso al oírte, pero más carga y riesgo de cortes.\n"
                                  "Con ASIO, 128 o 256 suele ir bien.")
        audio.addRow("Tamaño de búfer", self.blocksize)
        self.rate = QComboBox()
        self.rate.addItem("La de cada canción", 0)
        for r in (44100, 48000, 96000):
            self.rate.addItem(f"{r} Hz", r)
        self.rate.setCurrentIndex(max(0, self.rate.findData(s.audio_samplerate)))
        self.rate.setToolTip("Fíjala si tu tarjeta (sobre todo con ASIO) trabaja a una frecuencia concreta:\n"
                             "las pistas se convierten al cargarlas.")
        audio.addRow("Frecuencia", self.rate)
        self.normalize = QCheckBox("Igualar el volumen de las canciones (todas suenan igual de fuerte)")
        self.normalize.setToolTip("Cada canción se mide al analizarla (LUFS) y se sube o se baja al reproducirla,\n"
                                  "para que el micro no quede bajo en unas y alto en otras. Los archivos no se tocan.")
        self.normalize.setChecked(s.normalize_loudness)
        audio.addRow("", self.normalize)
        self._fill_devices()
        for combo in (self.output, self.pa_pair, self.iem, self.iem_pair, self.input, self.blocksize, self.rate):
            combo.currentIndexChanged.connect(self._audio_changed)
        self.normalize.toggled.connect(self._audio_changed)
        audio.addRow("", _note("Las pistas que suenan en la sala o en los cascos se eligen en la Mezcla "
                               "de cada canción. Los cambios de tarjeta se aplican al momento."))
        return w

    def _api_changed(self) -> None:
        self._fill_devices()
        self._audio_changed()

    def _iem_changed(self) -> None:
        self.iem_pair.setEnabled(self.iem.currentData() == SAME_DEVICE)

    def _fill_devices(self) -> None:
        api = self.api.currentData() or ""
        keep = self.iem.currentData() if self.iem.count() else self.settings.iem_device
        self.iem.blockSignals(True)
        self.iem.clear()
        self.iem.addItem("Sin cascos", "")
        self.iem.addItem("La misma tarjeta que la sala, otros canales", SAME_DEVICE)
        for dev in output_devices(api):
            self.iem.addItem(dev.label, dev.label)
        idx = self.iem.findData(keep)
        if idx < 0 and keep:
            self.iem.addItem(keep, keep)
            idx = self.iem.count() - 1
        self.iem.setCurrentIndex(max(0, idx))
        self.iem.blockSignals(False)
        self._iem_changed()
        for combo, devices, current in ((self.output, output_devices(api), self.settings.output_device),
                                        (self.input, input_devices(api), self.settings.input_device)):
            keep = combo.currentData() if combo.count() else current
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("Predeterminada de Windows", "")
            for dev in devices:
                combo.addItem(dev.label, dev.label)
            combo.setCurrentIndex(max(0, combo.findData(keep)))
            combo.blockSignals(False)

    def _audio_store(self) -> None:
        s = self.settings
        s.audio_api = self.api.currentData() or ""
        s.output_device = self.output.currentData()
        if self.input.currentData() != s.input_device:
            s.input_channel = 0
        s.input_device = self.input.currentData()
        s.audio_blocksize = int(self.blocksize.currentData() or 0)
        s.audio_samplerate = int(self.rate.currentData() or 0)
        s.normalize_loudness = self.normalize.isChecked()
        s.pa_channel = int(self.pa_pair.currentData() or 0)
        s.iem_device = self.iem.currentData() or ""
        s.iem_channel = int(self.iem_pair.currentData() or 0)

    def _audio_changed(self, *_args) -> None:
        if self._loading:
            return
        self._audio_timer.start()

    def _audio_apply_now(self) -> None:
        h = self.host
        old = h.audio_key() if h is not None else None
        self._audio_store()
        self.settings.save()
        if h is not None:
            h.audio_settings_changed(old)

    def sync_audio_from_settings(self) -> None:
        """Otra parte de la app cambió la tarjeta (p. ej. el perfil Scarlett): se refleja aquí."""
        s = self.settings
        self._loading = True  # que estos cambios no vuelvan a reabrir la tarjeta
        self.api.setCurrentIndex(max(0, self.api.findData(s.audio_api)))
        self.blocksize.setCurrentIndex(max(0, self.blocksize.findData(s.audio_blocksize)))
        self.rate.setCurrentIndex(max(0, self.rate.findData(s.audio_samplerate)))
        self.pa_pair.setCurrentIndex(max(0, self.pa_pair.findData(s.pa_channel)))
        self.iem_pair.setCurrentIndex(max(0, self.iem_pair.findData(s.iem_channel)))
        self.normalize.setChecked(s.normalize_loudness)
        self.output.clear()
        self.input.clear()
        self.iem.clear()
        self._fill_devices()
        self._loading = False

    # ---- Micrófono, efectos y puntuación (los bloques del panel del micro) -----------------
    def _build_mic(self):
        if self.host is None:
            return None
        return self.host.mic_panel.section_input

    def _build_fx(self):
        if self.host is None:
            return None
        return self.host.mic_panel.section_fx

    def _build_score(self):
        if self.host is None:
            return None
        return self.host.mic_panel.section_score

    # ---- Fiesta -----------------------------------------------------------------------------
    def _build_party(self):
        if self.host is None:
            return None
        from .party_panel import PartyPage

        return PartyPage(self.host)

    def _build_bgm(self):
        if self.host is None:
            return None
        from .party_panel import BgmPage

        return BgmPage(self.host)

    def _build_singers(self) -> QWidget:
        s = self.settings
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        self.profiles_auto = QCheckBox("Crear un perfil para cada nombre nuevo que se apunte a un turno")
        self.profiles_auto.setChecked(s.profiles_auto)
        self.profile_keys = QCheckBox("Poner el tono preferido de quien canta al empezar su turno")
        self.profile_keys.setChecked(s.profile_keys)
        for cb in (self.profiles_auto, self.profile_keys):
            cb.toggled.connect(self._other_changed)
            v.addWidget(cb)
        if self.host is not None:
            btn = QPushButton("Ver y editar cantantes…")
            btn.setToolTip("Foto o emoji, color, tono preferido, historial y récords de cada cantante")
            btn.clicked.connect(self.host.open_profiles)
            v.addWidget(btn, 0, Qt.AlignLeft)
        v.addWidget(_note("También desde Turnos > Cantantes…"))
        return w

    # ---- Pantalla de karaoke -------------------------------------------------------------------
    def _build_screen(self) -> QWidget:
        s = self.settings
        w, screen = _form()
        self.video_mode = QComboBox()
        for key, label in config.VIDEO_MODES.items():
            self.video_mode.addItem(label, key)
        self.video_mode.setCurrentIndex(max(0, self.video_mode.findData(s.video_mode)))
        screen.addRow("Fondo", self.video_mode)
        folder_row = QHBoxLayout()
        self.video_folder = QLineEdit(s.video_folder)
        self.video_folder.setAccessibleName("Carpeta de vídeos de fondo")
        self.video_folder.setPlaceholderText("Ninguna: fondo animado")
        self.video_folder.setToolTip("Carpeta con vídeos (MP4, MKV, WEBM…) que se ponen en bucle detrás de la letra")
        pick = QPushButton("Elegir…")
        pick.clicked.connect(self._pick_video_folder)
        folder_row.addWidget(self.video_folder, 1)
        folder_row.addWidget(pick)
        screen.addRow("Vídeos de fondo", folder_row)
        self.video_dim = QSlider(Qt.Horizontal)
        self.video_dim.setRange(0, 80)
        self.video_dim.setValue(int(round(s.video_dim * 100)))
        self.video_dim.setToolTip("Cuánto se oscurece el vídeo para que la letra se lea bien")
        screen.addRow("Oscurecer el vídeo", self.video_dim)
        style_btn = QPushButton("Aspecto de la letra…")
        style_btn.setToolTip("Tipo de letra, colores, contorno, posición y tamaño (también con la tecla A\n"
                             "en la pantalla de karaoke)")
        style_btn.clicked.connect(self._edit_style)
        screen.addRow("Letra", style_btn)
        screen.addRow("", _note("El vídeo propio de una canción se elige en su ficha (panel Canción)."))
        self.video_mode.currentIndexChanged.connect(self._other_changed)
        self.video_folder.editingFinished.connect(self._other_changed)
        self.video_dim.valueChanged.connect(self._other_changed)
        return w

    def _edit_style(self) -> None:
        from ..lyric_style import LyricStyle
        from .lyrics_style_dialog import LyricsStyleDialog

        karaoke = getattr(self.host, "karaoke", None)
        live = karaoke.apply_style if karaoke is not None and karaoke.isVisible() else None
        dlg = LyricsStyleDialog(self.settings, self, on_change=live)
        if dlg.exec():
            dlg.apply()
            self.settings.save()
        if karaoke is not None:
            karaoke.canvas.text_scale = float(self.settings.karaoke_text_size or 1.0)
            karaoke.apply_style(LyricStyle.from_dict(self.settings.lyrics_style))

    def _pick_video_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Carpeta de vídeos de fondo", self.video_folder.text())
        if folder:
            self.video_folder.setText(folder)
            self._other_changed()

    # ---- Separación de pistas ------------------------------------------------------------------
    def _build_separation(self) -> QWidget:
        s = self.settings
        w, sep = _form()
        self.mode = QComboBox()
        for key, label in config.SEPARATION_MODES.items():
            self.mode.addItem(label, key)
        self.mode.setCurrentIndex(max(0, self.mode.findData(s.separation_mode)))
        sep.addRow("Voz", self.mode)
        self.model = QComboBox()
        for key, label in config.DEMUCS_MODELS.items():
            self.model.addItem(label, key)
        self.model.setCurrentIndex(max(0, self.model.findData(s.demucs_model)))
        sep.addRow("Batería, bajo y otros", self.model)
        self.device = QComboBox()
        for key, label in (("auto", "Automático (GPU si hay)"), ("cuda", "GPU NVIDIA"), ("cpu", "CPU")):
            self.device.addItem(label, key)
        self.device.setCurrentIndex(max(0, self.device.findData(s.device)))
        sep.addRow("Procesar con", self.device)
        self.stem_format = QComboBox()
        for key, label in config.STEM_FORMATS.items():
            self.stem_format.addItem(label, key)
        self.stem_format.setCurrentIndex(max(0, self.stem_format.findData(s.stem_format)))
        self.stem_format.setToolTip("En .stem.mp4 la batería y el bajo van juntos en «Ritmo». "
                                    "La separación y la letra salen igual con los dos.")
        sep.addRow("Guardar pistas en", self.stem_format)
        self.pause_singing = QCheckBox("Pausar el análisis mientras se canta")
        self.pause_singing.setChecked(s.pause_while_singing)
        self.pause_singing.setToolTip("Con la pantalla de karaoke abierta la cola espera: analizar a la vez "
                                      "puede provocar cortes en el sonido. Sigue al cerrarla.")
        self.pause_singing.toggled.connect(self._other_changed)
        sep.addRow("", self.pause_singing)
        self.engine_info = QLabel("")
        self.engine_info.setWordWrap(True)
        sep.addRow("", self.engine_info)
        self.btn_engine = QPushButton("Descargar motor de IA…")
        self.btn_engine.clicked.connect(self._install_engine)
        sep.addRow("", self.btn_engine)
        sep.addRow("", _note("Se aplica a lo que separes a partir de ahora. Para rehacer una canción, "
                             "usa “Más acciones > Volver a separar pistas”."))
        for combo in (self.mode, self.model, self.device, self.stem_format):
            combo.currentIndexChanged.connect(self._other_changed)
        self._refresh_engine()
        return w

    def _refresh_engine(self) -> None:
        installed = engine_installed()
        text = ""
        if self.host is not None:
            text = getattr(self.host, "engine_text", "").replace("\n", " · ")
        if not installed:
            text = "Motor de IA sin descargar"
        self.engine_info.setText(text)
        self.engine_info.setVisible(bool(text))
        self.btn_engine.setVisible(not installed)

    def _install_engine(self) -> None:
        if self.host is not None:
            self.host.offer_engine_install()
            self._refresh_engine()

    # ---- Letra ------------------------------------------------------------------------------------
    def _build_lyrics(self) -> QWidget:
        from ..alignment import ALIGN_MODES, WHISPER_LABELS

        s = self.settings
        w, lyr = _form()
        self.auto_lyrics = QCheckBox("Buscar y sincronizar la letra al terminar de separar")
        self.auto_lyrics.setChecked(s.auto_lyrics)
        self.search_online = QCheckBox("Buscar la letra en internet (LRCLIB, lyrics.ovh)")
        self.search_online.setChecked(s.search_online)
        self.auto_transcribe = QCheckBox("Si no aparece, transcribirla de la voz con Whisper")
        self.auto_transcribe.setChecked(s.auto_transcribe)
        self.verify_lyrics = QCheckBox("Comprobar la letra con lo que se canta y quedarse con la que cuadra")
        self.verify_lyrics.setChecked(s.verify_lyrics)
        for cb in (self.auto_lyrics, self.search_online, self.auto_transcribe, self.verify_lyrics):
            lyr.addRow(cb)
            cb.toggled.connect(self._other_changed)
        self.whisper = QComboBox()
        for key, label in WHISPER_LABELS.items():
            self.whisper.addItem(label, key)
        self.whisper.setCurrentIndex(max(0, self.whisper.findData(s.whisper_model)))
        lyr.addRow("Reconocer la voz con", self.whisper)
        self.align_mode = QComboBox()
        for key, label in ALIGN_MODES.items():
            self.align_mode.addItem(label, key)
        self.align_mode.setCurrentIndex(max(0, self.align_mode.findData(s.align_mode)))
        self.align_mode.setToolTip("Qué modelo coloca cada palabra en su instante. MMS se descarga "
                                   "la primera vez (1,2 GB). Si una canción sale peor, prueba otro "
                                   "y vuelve a sincronizarla.")
        lyr.addRow("Colocar las palabras con", self.align_mode)
        for combo in (self.whisper, self.align_mode):
            combo.currentIndexChanged.connect(self._other_changed)
        lyr.addRow("", _note("Para corregir la letra o los tiempos de una canción, ábrela y usa la pestaña Letra."))
        return w

    # ---- Biblioteca y actualizaciones ---------------------------------------------------------------
    def _build_library(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        self.folders_label = QLabel("")
        self.folders_label.setWordWrap(True)
        self.folders_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.folders_label)
        if self.host is not None:
            row = QHBoxLayout()
            b1 = QPushButton("Carpetas de música…")
            b1.clicked.connect(lambda: (self.host.open_folders(), self._refresh_folders()))
            b2 = QPushButton("Revisar las carpetas ahora")
            b2.clicked.connect(self.host.scan_music_folders)
            row.addWidget(b1)
            row.addWidget(b2)
            row.addStretch(1)
            v.addLayout(row)
        v.addWidget(_note("Las canciones nuevas de esas carpetas aparecen solas en la Biblioteca. Para "
                          "copiar archivos sueltos usa «Importar canciones…» o arrástralos a la ventana."))
        self._refresh_folders()
        return w

    def _refresh_folders(self) -> None:
        folders = self.settings.music_folders
        self.folders_label.setText("\n".join(folders) if folders else "No hay carpetas de música elegidas.")

    def _build_about(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(QLabel(f"Karaoke IA {__version__}"))
        if self.host is not None:
            btn = QPushButton("Buscar actualizaciones")
            btn.clicked.connect(lambda: self.host.check_updates(manual=True))
            v.addWidget(btn, 0, Qt.AlignLeft)
        v.addWidget(_note("La app también mira si hay una versión nueva al arrancar."))

        # 0.18.0: informes de errores (Sentry)
        v.addSpacing(14)
        self.error_reports = QCheckBox("Enviar informes de errores y cierres inesperados")
        self.error_reports.setChecked(self.settings.error_reports)
        self.error_reports.toggled.connect(self._error_reports_changed)
        v.addWidget(self.error_reports)
        v.addWidget(_note("Si la app falla o se cierra de golpe, manda un informe técnico (en qué parte del "
                          "programa falló, versión, Windows y tarjeta gráfica) para poder arreglarlo. No se "
                          "manda tu nombre, el del equipo, la IP ni las rutas de tus carpetas, que se cambian "
                          "por marcadores como «<usuario>» antes de salir del ordenador."))
        row = QHBoxLayout()
        self.error_test = QPushButton("Enviar un informe de prueba")
        self.error_test.clicked.connect(self._error_test)
        row.addWidget(self.error_test)
        row.addStretch(1)
        v.addLayout(row)
        self.error_status = _note("")
        v.addWidget(self.error_status)
        self._refresh_error_reports()
        return w

    def _error_reports_changed(self, on: bool) -> None:
        if self._loading:
            return
        self.settings.error_reports = bool(on)
        self.settings.save()
        if on:
            error_reports.start(self.settings)
        else:
            error_reports.stop()
        self._refresh_error_reports()

    def _refresh_error_reports(self) -> None:
        if not error_reports.dsn():
            text = "Esta versión todavía no tiene el código del proyecto Sentry: no se manda nada."
        elif not error_reports.available():
            text = "Falta la librería de Sentry en esta instalación: no se manda nada."
        elif error_reports.is_active():
            text = "Activado."
        else:
            text = "Apagado: no se manda nada."
        self.error_status.setText(text)
        self.error_test.setEnabled(error_reports.is_active())

    def _error_test(self) -> None:
        self.error_status.setText("Enviando…")
        self.error_status.repaint()
        try:
            self.error_status.setText(error_reports.send_test())
        except Exception as exc:  # noqa: BLE001
            self.error_status.setText(f"No se pudo enviar: {exc}")

    # ---- guardar lo que no es audio ---------------------------------------------------------------
    def _other_store(self) -> None:
        s = self.settings
        s.separation_mode = self.mode.currentData()
        s.demucs_model = self.model.currentData()
        s.device = self.device.currentData()
        s.stem_format = self.stem_format.currentData()
        s.auto_lyrics = self.auto_lyrics.isChecked()
        s.pause_while_singing = self.pause_singing.isChecked()
        s.search_online = self.search_online.isChecked()
        s.auto_transcribe = self.auto_transcribe.isChecked()
        s.verify_lyrics = self.verify_lyrics.isChecked()
        s.whisper_model = self.whisper.currentData()
        s.align_mode = self.align_mode.currentData()
        s.video_mode = self.video_mode.currentData()
        s.video_folder = self.video_folder.text().strip()
        s.video_dim = self.video_dim.value() / 100.0
        s.profiles_auto = self.profiles_auto.isChecked()
        s.profile_keys = self.profile_keys.isChecked()

    def _other_changed(self, *_args) -> None:
        if self._loading:
            return
        old_device = self.settings.device
        self._other_store()
        self.settings.save()
        if self.host is not None and hasattr(self.host, "update_queue_pause"):
            self.host.update_queue_pause()
        if self.host is not None and self.settings.device != old_device:
            self.host._update_engine_status()
