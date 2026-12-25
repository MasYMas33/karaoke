"""Ventana principal: biblioteca, cola de trabajos, letra, mezclador, turnos y reproductor."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QImage, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import config
from .. import library as lib
from ..engine_setup import EngineInstallDialog, engine_installed
from ..jobs import SEPARATE, JobQueue
from ..updater import UpdateChecker, UpdateDialog
from .. import __version__
from ..mic_fx import FxParams
from ..player import MultitrackPlayer
from ..singing import SingSession
from .. import transform
from ..separation import device_description
from ..turns import TurnQueue
from ..profiles import ProfileBook
from .profiles_dialog import ProfilesDialog
from .. import party, tunnel
from ..song_requests import WAITING
from ..bgm import BackgroundMusic
from .party_panel import PartyBox
from .settings_window import SettingsWindow
from .folders import FolderScanner, FoldersDialog, QueuePanel
from .karaoke_screen import KaraokeWindow
from .mixer import MixerPanel, StemStrip  # noqa: F401  (StemStrip: compatibilidad)
from .lyrics_ui import LyricsPanel
from .mic_panel import MicPanel
from .song_info import SongInfoPanel
from .turns_panel import TurnsPanel
from .pages import MicQuickPanel, PrepPage, Segmented, TurnsPage
from .requests_panel import Requests


def fmt_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


class SeekSlider(QSlider):
    """Barra de posición: un clic salta a ese punto (no a saltos de página) y arrastrar se oye al soltar."""

    seek_requested = Signal(int)  # valor 0..maximum

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.sliderReleased.connect(lambda: self.seek_requested.emit(self.value()))

    def _value_at(self, x: float) -> int:
        from PySide6.QtWidgets import QStyle, QStyleOptionSlider

        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)
        handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        span = max(1, groove.width() - handle.width())
        pos = int(x - groove.x() - handle.width() / 2)
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), pos, span, opt.upsideDown)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.isEnabled():
            self.setValue(self._value_at(event.position().x()))
            self.setSliderDown(True)  # para que el reproductor no lo mueva mientras arrastras
            self.seek_requested.emit(self.value())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self.setValue(self._value_at(event.position().x()))
            self.sliderMoved.emit(self.value())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.isSliderDown() and event.button() == Qt.LeftButton:
            self.setSliderDown(False)  # emite sliderReleased → seek_requested
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        # Accesibilidad: con el teclado (flechas, RePág/AvPág, Inicio/Fin) también se salta
        before = self.value()
        super().keyPressEvent(event)
        if self.value() != before:
            self.seek_requested.emit(self.value())


class MainWindow(QMainWindow):
    COLS = ["Título", "Artista", "Duración", "Pistas", "Letra"]
    _engine_text = Signal(str)  # descripción de la GPU, calculada en segundo plano

    def __init__(self, library: lib.Library, settings: config.Settings, jobs: JobQueue):
        super().__init__()
        self.library = library
        self.settings = settings
        self.jobs = jobs
        self.player = MultitrackPlayer()
        self.player.device_label = settings.output_device
        self.player.set_master(settings.master_volume)
        p = self.player
        p.input_label = settings.input_device
        p.input_channel = settings.input_channel
        p.blocksize = settings.audio_blocksize
        p.forced_rate = settings.audio_samplerate
        p.mic_monitor = settings.mic_monitor
        p.mic_offset = settings.mic_offset_ms / 1000.0
        p.set_mic_params(FxParams.from_dict(settings.mic_fx))
        count = max(1, min(4, int(settings.mic_count or 1)))
        chans = list(settings.mic_channels or [0, 1, 2, 3])
        chans[0] = settings.input_channel
        p.set_mics(chans[:count], list(settings.mic_gains or [])[:count])
        p.pa_channel = settings.pa_channel
        p.iem_label = settings.iem_device
        p.iem_channel = settings.iem_channel
        p.iem_volume = settings.iem_volume
        p.routes = dict(settings.routes or {})
        self.singing = SingSession(self.player, settings)
        self.transformer = transform.Transformer()  # tono y velocidad (fase 5)
        self.current_song: lib.Song | None = None  # la elegida en la biblioteca
        self.loaded_id: int | None = None          # la que está cargada en el reproductor
        self.lyrics_version = 0                    # sube cada vez que cambia una letra
        self.turns = TurnQueue()
        self.now_singer = ""
        # Perfiles de cantante (0.13)
        self.profiles = ProfileBook()
        self.profiles.bootstrap(self.singing.book.items, list(self.turns.singers))
        self._avatars: dict = {}            # nombre -> (emoji, color, QImage) para la tele
        self._history_done: int | None = None  # canción cuyo turno ya se apuntó en el historial
        # Modo fiesta y música entre turnos (0.12)
        self.party_state = party.PartyState()
        self.party_server: party.PartyServer | None = None
        self.party_tunnel: tunnel.Tunnel | None = None  # 0.19: entrar sin la wifi de casa
        self._tunnel_seen = 0.0
        self._party_qr_cache: tuple[str, list] | None = None
        self._party_labels: dict[int, str] = {}
        self._party_ticks = 0
        self.requests = Requests(self)  # 0.22: canciones pedidas que no están en la biblioteca
        self._party_dialog = None  # sección «Modo fiesta» de Ajustes, cuando ya existe
        self.settings_window: SettingsWindow | None = None
        self.bgm = BackgroundMusic(self.player, settings,
                                   sources=lambda: [s.original_path for s in self.library.all_songs()])
        self.karaoke: KaraokeWindow | None = None
        self.progress_by_song: dict[int, tuple[float, str]] = {}
        self.lyrics_progress: dict[int, tuple[float, str]] = {}

        self.setWindowTitle(f"Karaoke IA {__version__}")
        self.updates = UpdateChecker()
        self._manual_check = False
        self.updates.found.connect(self._update_found)
        self.updates.up_to_date.connect(self._update_none)
        self.updates.error.connect(self._update_error)
        self.resize(1200, 720)
        self.setAcceptDrops(True)

        self._build_toolbar()
        self._build_body()
        self._update_engine_status()

        jobs.progress.connect(self._on_progress)
        jobs.status_changed.connect(self._on_status_changed)
        jobs.failed.connect(self._on_failed)
        jobs.slow_notice.connect(self._on_slow_notice)

        jobs.queue_changed.connect(self._queue_changed)
        self.scanner = FolderScanner(library)
        self.scanner.progress.connect(self._scan_progress)
        self.scanner.finished.connect(self._scan_finished)

        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

        self.refresh()
        self.loudness_worker = LoudnessWorker(library, self)
        QTimer.singleShot(4000, self.loudness_worker.measure_missing)  # las ya analizadas se igualan solas
        if self.settings.mic_enabled:
            QTimer.singleShot(300, lambda: self.set_mic_enabled(True))
        if self.settings.music_folders:
            QTimer.singleShot(500, self.scan_music_folders)
        if self.settings.party_enabled:
            QTimer.singleShot(700, lambda: self.set_party(True, ask_firewall=False))

    # ---- construcción ----------------------------------------------------
    # Distribución inspirada en las apps de karaoke (KaraFun, Singa): menú lateral, contenido en el
    # centro, la cola a la derecha y el reproductor siempre visible abajo.
    def _build_toolbar(self) -> None:
        """Acciones (con atajos de teclado). Se usan en botones y menús, ya no hay barra de herramientas."""
        def action(text, slot, tip="", shortcut=None):
            act = QAction(text, self)
            act.triggered.connect(slot)
            if tip:
                act.setToolTip(tip)
                act.setStatusTip(tip)
            if shortcut is not None:
                act.setShortcut(shortcut)
            self.addAction(act)  # para que el atajo funcione en toda la ventana
            return act

        self.act_import = action("Importar canciones…", self.import_dialog,
                                 "Copia archivos MP3 o FLAC sueltos a la biblioteca", QKeySequence.Open)
        self.act_folders = action("Carpetas de música…", self.open_folders,
                                  "Elige carpetas para que sus canciones aparezcan en la biblioteca")
        self.act_analyze = action("Preparar", self.analyze_selected,
                                  "La IA prepara las canciones marcadas (o las seleccionadas), después de las que ya esperan: "
                                  "separa las pistas y sincroniza la letra", QKeySequence("Ctrl+Return"))
        self.act_analyze_next = action("Preparar primero", lambda: self.analyze_selected(first=True),
                                       "La IA prepara las canciones marcadas (o las seleccionadas) antes que las demás")
        self.act_analyze_all = action("Preparar todo lo pendiente", self.analyze_pending,
                                      "La IA prepara todas las canciones que aún no están listas, en el orden de la tabla")
        self.act_separate = action("Volver a separar pistas", self.separate_selected,
                                   "Separa voz, coros, batería, bajo y otros con IA")
        self.act_lyrics = action("Volver a sincronizar la letra", self.lyrics_selected,
                                 "Busca la letra si falta y la sincroniza palabra a palabra con la voz")
        self.act_cancel = action("Quitar de la preparación", self.cancel_selected,
                                 "Cancela lo que se esté haciendo con las canciones seleccionadas")
        self.act_delete = action("Borrar de la biblioteca…", self.delete_selected, "", QKeySequence.Delete)
        self.act_settings = action("Ajustes", lambda: self.open_settings(), "Todos los ajustes, por secciones",
                                   QKeySequence.Preferences)
        self.act_karaoke = action("Pantalla de karaoke", self.open_karaoke,
                                  "Abre la letra en grande en otra ventana (llévala a la tele con P)",
                                  QKeySequence("Ctrl+K"))
        self.act_sing = action("Cantar ahora", self.sing_selected,
                               "Abre la pantalla de karaoke con la canción elegida y empieza")
        self.act_turn = action("Añadir a turnos…", self.add_turns_selected,
                               "Apunta quién canta la canción y la pone en la lista de turnos",
                               QKeySequence("Ctrl+T"))
        self.act_update = action("Buscar actualizaciones", lambda: self.check_updates(manual=True))

    def _nav_button(self, text: str, tip: str = "") -> QPushButton:
        b = QPushButton(text)
        b.setObjectName("navButton")
        b.setCheckable(True)
        b.setCursor(Qt.PointingHandCursor)
        if tip:
            b.setToolTip(tip)
        return b

    def _side_link(self, text: str, slot, tip: str = "") -> QPushButton:
        b = QPushButton(text)
        b.setObjectName("sideLink")
        b.setCursor(Qt.PointingHandCursor)
        if tip:
            b.setToolTip(tip)
        b.clicked.connect(slot)
        return b

    # 0.20: un solo menú con cuatro sitios. Cada cosa vive en un único lugar.
    def _build_sidebar(self) -> QWidget:
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(210)
        v = QVBoxLayout(side)
        v.setContentsMargins(12, 16, 12, 12)
        v.setSpacing(4)
        logo = QLabel("Karaoke IA")
        logo.setObjectName("logo")
        v.addWidget(logo)
        v.addSpacing(14)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_library = self._nav_button("Biblioteca", "Todas tus canciones: buscar, preparar y cantar")
        self.nav_turns = self._nav_button("Turnos", "Quién canta y qué, el QR para los móviles y la "
                                                    "música entre turnos")
        self.nav_prep = self._nav_button("Preparación", "Lo que la IA está separando y sincronizando")
        self.nav_settings = self._nav_button("Ajustes", "Tarjeta de sonido, micrófonos, pantalla e IA")
        for page, b in ((self.PAGE_LIBRARY, self.nav_library), (self.PAGE_TURNS, self.nav_turns),
                        (self.PAGE_PREP, self.nav_prep)):
            self.nav_group.addButton(b, page)
            v.addWidget(b)
        self.nav_group.addButton(self.nav_settings, self.PAGE_SETTINGS)
        self.nav_group.idClicked.connect(self.show_page)
        # Atajos: Ctrl+1 a Ctrl+3 para los tres sitios (Ajustes ya tiene el suyo, Ctrl+,)
        for key, (page, b) in enumerate(((self.PAGE_LIBRARY, self.nav_library), (self.PAGE_TURNS, self.nav_turns),
                                         (self.PAGE_PREP, self.nav_prep)), start=1):
            act = QAction(self)
            act.setShortcut(QKeySequence(f"Ctrl+{key}"))
            act.triggered.connect(lambda _c=False, p=page: self.show_page(p))
            self.addAction(act)
            b.setToolTip(f"{b.toolTip()} (Ctrl+{key})")

        v.addStretch(1)
        # Aviso de lo que se está preparando (lleva a Preparación)
        self.prep_card = QPushButton("")
        self.prep_card.setObjectName("prepCard")
        self.prep_card.setCursor(Qt.PointingHandCursor)
        self.prep_card.setToolTip("Ver la preparación")
        self.prep_card.setAccessibleName("Ver la preparación")
        self.prep_card.clicked.connect(lambda: self.show_page(self.PAGE_PREP))
        self.prep_card.hide()
        v.addWidget(self.prep_card)
        self.prep_mini = QProgressBar()
        self.prep_mini.setRange(0, 1000)
        self.prep_mini.setTextVisible(False)
        self.prep_mini.setFixedHeight(4)
        self.prep_mini.setAccessibleName("Avance de la preparación")
        self.prep_mini.hide()
        v.addWidget(self.prep_mini)
        v.addSpacing(6)
        v.addWidget(self.nav_settings)
        ver = QLabel(f"Versión {__version__}")
        ver.setObjectName("muted")
        ver.setContentsMargins(12, 4, 0, 0)
        v.addWidget(ver)
        return side

    def _build_library_page(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(28, 22, 28, 12)
        v.setSpacing(12)

        head = QHBoxLayout()
        self.page_title = title = QLabel("Biblioteca")
        title.setObjectName("pageTitle")
        self.count_label = QLabel("")
        self.count_label.setObjectName("muted")
        head.addWidget(title)
        head.addWidget(self.count_label, 0, Qt.AlignBottom)
        head.addStretch(1)
        self.btn_add_music = QPushButton("Añadir música")
        self.btn_add_music.setToolTip("Carpetas de tu ordenador o archivos sueltos (MP3 o FLAC)")
        add_menu = QMenu(self.btn_add_music)
        add_menu.addAction(self.act_folders)
        add_menu.addAction(self.act_import)
        self.btn_add_music.setMenu(add_menu)
        head.addWidget(self.btn_add_music)
        v.addLayout(head)

        row = QHBoxLayout()
        row.setSpacing(12)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText("Buscar título, artista, álbum o letra")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Buscar canciones")
        self.search.textChanged.connect(self.refresh)
        self.view_filter = Segmented([(k, label) for k, label in self.VIEWS], "Mostrar canciones")
        self.view_filter.changed.connect(self.set_library_view)
        row.addWidget(self.search, 1)
        row.addWidget(self.view_filter)
        v.addLayout(row)

        # Barra de las marcadas: solo aparece cuando hay alguna
        self.mark_bar = QFrame()
        self.mark_bar.setObjectName("markBar")
        mb = QHBoxLayout(self.mark_bar)
        mb.setContentsMargins(14, 6, 10, 6)
        mb.setSpacing(8)
        self.mark_label = QLabel("")
        self.mark_label.setObjectName("markCount")
        mb.addWidget(self.mark_label)
        mb.addStretch(1)
        # 0.21: «Añadir a turnos» y «Preparar» de las marcadas están en el panel de la derecha
        self.btn_more = QPushButton("Más")
        more = QMenu(self.btn_more)
        for act in (self.act_sing, None, self.act_separate, self.act_lyrics, self.act_cancel,
                    None, self.act_delete):
            more.addSeparator() if act is None else more.addAction(act)
        self.btn_more.setMenu(more)
        self.btn_unmark = QPushButton("Desmarcar")
        self.btn_unmark.setObjectName("flat")
        self.btn_unmark.clicked.connect(self.clear_marks)
        for b in (self.btn_more, self.btn_unmark):
            mb.addWidget(b)
        self.mark_bar.hide()

        marks = QHBoxLayout()
        self.mark_all = QCheckBox("Marcar todas")
        self.mark_all.setToolTip("Marca o desmarca todas las canciones de la lista. "
                                 "Con Mayúsculas + clic en una casilla marcas un tramo entero.")
        self.mark_all.setTristate(False)
        self.mark_all.clicked.connect(lambda _c: self._toggle_all_marks())
        marks.addWidget(self.mark_all)
        marks.addStretch(1)
        self.btn_analyze_all = QPushButton("Preparar todo lo pendiente")
        self.btn_analyze_all.setObjectName("flat")
        self.btn_analyze_all.setToolTip(self.act_analyze_all.toolTip())
        self.btn_analyze_all.clicked.connect(self.act_analyze_all.trigger)
        marks.addWidget(self.btn_analyze_all)
        v.addLayout(marks)
        v.addWidget(self.mark_bar)

        self.empty_hint = QLabel("")
        self.empty_hint.setAlignment(Qt.AlignCenter)
        self.empty_hint.setObjectName("hint")
        self.empty_hint.setWordWrap(True)
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setObjectName("library")
        self.table.setAccessibleName("Canciones de la biblioteca")
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(1, Qt.AscendingOrder)
        self.table.setWordWrap(False)
        hh = self.table.horizontalHeader()
        hh.setHighlightSections(False)
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        for col in (2, 3, 4):
            hh.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        # Para ajustar el ancho basta con mirar unas cuantas filas (no las 1000 de la biblioteca)
        hh.setResizeContentsPrecision(60)
        self.table.itemSelectionChanged.connect(self._on_selection)
        self.marked: set[int] = set()
        self._last_marked_row: int | None = None
        self.table.itemChanged.connect(self._mark_changed)
        self.table.doubleClicked.connect(lambda _i: self._open_song())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        for key in (Qt.Key_Return, Qt.Key_Enter):  # Intro abre la página completa de la canción
            QShortcut(QKeySequence(key), self.table, self._open_song, context=Qt.WidgetShortcut)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(self.empty_hint, 1)
        lv.addWidget(self.table, 1)
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(left)
        split.addWidget(self._build_side_panel())
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 0)
        v.addWidget(split, 1)
        return page

    def _build_side_panel(self) -> QWidget:
        """0.21: panel a la derecha de la lista con todo lo de la canción elegida (o de las marcadas)."""
        box = QFrame()
        box.setObjectName("sidePanel")
        box.setMinimumWidth(320)
        box.setMaximumWidth(460)
        v = QVBoxLayout(box)
        v.setContentsMargins(16, 4, 0, 0)
        v.setSpacing(8)
        self.side_empty = QLabel("Elige una canción de la lista para ver qué le falta, ponerle la letra "
                                 "o mandarla a preparar.")
        self.side_empty.setObjectName("hint")
        self.side_empty.setWordWrap(True)
        self.side_empty.setAlignment(Qt.AlignCenter)
        v.addWidget(self.side_empty, 1)

        self.side_body = QWidget()
        b = QVBoxLayout(self.side_body)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(8)
        self.side_title = QLabel("")
        self.side_title.setObjectName("songTitle")
        self.side_title.setWordWrap(True)
        self.side_status = QLabel("")
        self.side_status.setObjectName("muted")
        self.side_status.setWordWrap(True)
        self.side_status.setAccessibleName("Estado de la canción")
        self.side_bar = QProgressBar()
        self.side_bar.setRange(0, 1000)
        self.side_bar.setTextVisible(False)
        self.side_bar.setFixedHeight(6)
        self.side_bar.setAccessibleName("Avance de la preparación")
        for w in (self.side_title, self.side_status, self.side_bar):
            b.addWidget(w)

        def button(text, slot, tip=""):
            btn = QPushButton(text)
            btn.clicked.connect(slot)
            if tip:
                btn.setToolTip(tip)
            return btn

        self.btn_side_prep = button("Añadir a la cola de preparación", self.act_analyze.trigger,
                                    "La IA separa las pistas y sincroniza la letra, después de las que ya esperan")
        self.btn_side_first = button("Preparar ya (pasa delante)", self.act_analyze_next.trigger,
                                     "La pone la primera de la cola de preparación")
        self.btn_side_cancel = button("Quitar de la cola", self.act_cancel.trigger)
        self.btn_side_sing = button("Cantar ahora", self.act_sing.trigger)
        self.btn_side_turn = button("Añadir a turnos…", self.act_turn.trigger, self.act_turn.toolTip())
        self.btn_side_open = button("Mezcla, tono y vídeo…", lambda: self._open_song(),
                                    "Abre la página completa de la canción (Intro)")
        self.btn_side_delete = button("Borrar…", self.act_delete.trigger)
        self.btn_side_delete.setObjectName("flat")
        b.addWidget(self.btn_side_prep)
        for pair in ((self.btn_side_first, self.btn_side_cancel), (self.btn_side_sing, self.btn_side_turn),
                     (self.btn_side_open, self.btn_side_delete)):
            row = QHBoxLayout()  # en filas: si se oculta uno, el otro ocupa el hueco
            row.setSpacing(8)
            for btn in pair:
                row.addWidget(btn, 1)
            b.addLayout(row)

        self.side_lyrics = LyricsPanel(self.library)
        self.side_lyrics.player = self.player
        self.side_lyrics.load_player = self._load_current
        self.side_lyrics.request_sync.connect(self._sync_current)
        self.side_lyrics.lyrics_changed.connect(self._lyrics_edited)
        self.side_lyrics.setAccessibleName("Letra de la canción")
        b.addWidget(self.side_lyrics, 1000)
        b.addStretch(1)  # con varias marcadas (sin letra) los botones quedan arriba, juntos
        v.addWidget(self.side_body, 1)
        return box

    @staticmethod
    def _set_primary(button: QPushButton, on: bool) -> None:
        if (button.objectName() == "primary") != on:
            button.setObjectName("primary" if on else "")
            button.style().unpolish(button)
            button.style().polish(button)

    def _missing_text(self, song: lib.Song) -> tuple[str, float | None]:
        """Qué le falta a la canción, en palabras, y el avance (0-1) si se está preparando."""
        if song.status == lib.SEPARATING:
            frac, msg = self.progress_by_song.get(song.id, (0.0, "Empezando…"))
            return f"Separando las pistas: {msg}", frac
        if song.status == lib.QUEUED:
            return f"{self._status_text(song)} para separar las pistas.", None
        if song.lyrics_status == lib.LYR_WORKING:
            frac, msg = self.lyrics_progress.get(song.id, (0.0, "Sincronizando…"))
            return f"Letra: {msg}", frac
        if song.lyrics_status == lib.LYR_QUEUED:
            return "En cola para sincronizar la letra.", None
        if song.status == lib.ERROR:
            return f"No se pudieron separar las pistas: {song.error}", None
        if song.lyrics_status == lib.LYR_ERROR:
            return f"Error con la letra: {song.lyrics_error}", None
        if self._is_analyzed(song):
            return "Lista para cantar.", None
        parts = []
        if not song.has_stems():
            parts.append("separar las pistas")
        if song.lyrics_status != lib.LYR_SYNCED:
            parts.append("sincronizar la letra" if song.lyrics_status == lib.LYR_TEXT else "la letra")
        return "Falta: " + " y ".join(parts) + ".", None

    def _update_side_panel(self) -> None:
        if not hasattr(self, "side_body"):
            return
        marked = self.marked_ids()
        song = self.current_song
        self.side_empty.setVisible(not marked and song is None)
        self.side_body.setVisible(bool(marked) or song is not None)
        single = not marked and song is not None
        self.side_lyrics.setVisible(single)
        self.btn_side_open.setVisible(single)
        if marked:
            songs = [s for s in (self.library.get(i) for i in marked) if s is not None]
            need = sum(1 for s in songs if not self._is_analyzed(s))
            busy = sum(1 for s in songs if self.jobs.is_busy(s.id))
            self.side_title.setText(f"{len(marked)} marcadas")
            self.side_status.setText("Los botones actúan sobre las canciones marcadas. "
                                     + (f"{need} sin preparar." if need else "Todas listas para cantar."))
            self.side_bar.hide()
            self.btn_side_prep.setText(f"Añadir {need} a la cola de preparación" if need > 1
                                       else "Añadir a la cola de preparación")
            ready, can_prep, can_cancel = need == 0, need > busy, busy > 0
        elif song is not None:
            self.side_title.setText(song.display_name)
            text, frac = self._missing_text(song)
            self.side_status.setText(text)
            self.side_bar.setVisible(frac is not None)
            if frac is not None:
                self.side_bar.setValue(int(frac * 1000))
            busy = self.jobs.is_busy(song.id)
            ready = self._is_analyzed(song)
            can_prep, can_cancel = not ready and not busy, busy
            self.btn_side_prep.setText("Reintentar la preparación" if self._has_error(song)
                                       else "Añadir a la cola de preparación")
            self.side_lyrics.set_song(song, busy=song.lyrics_status in (lib.LYR_QUEUED, lib.LYR_WORKING))
        else:
            return
        self.btn_side_prep.setVisible(can_prep)
        self.btn_side_first.setVisible(can_prep or (can_cancel and not ready))
        self.btn_side_cancel.setVisible(can_cancel)
        self._set_primary(self.btn_side_prep, can_prep)
        self._set_primary(self.btn_side_sing, ready)
        self.btn_side_sing.setText("Cantar ahora" if ready else "Cantar sin preparar")
        self.btn_side_sing.setToolTip(self.act_sing.toolTip() if ready else
                                      "Sonará la canción original: sin quitar la voz y sin letra sincronizada")

    def _build_song_page(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(28, 14, 28, 12)
        v.setSpacing(8)
        back = QPushButton("← Biblioteca")
        back.setObjectName("linkButton")
        back.setCursor(Qt.PointingHandCursor)
        back.setToolTip("Volver a la biblioteca (Alt+←)")
        back.setShortcut(QKeySequence("Alt+Left"))
        back.clicked.connect(lambda: self.show_page(self.PAGE_LIBRARY))
        v.addWidget(back, 0, Qt.AlignLeft)

        head = QHBoxLayout()
        head.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.song_title = QLabel("Elige una canción")
        self.song_title.setObjectName("songTitle")
        self.song_title.setWordWrap(True)
        self.song_status = QLabel("")
        self.song_status.setObjectName("muted")
        self.song_status.setWordWrap(True)
        col.addWidget(self.song_title)
        col.addWidget(self.song_status)
        head.addLayout(col, 1)
        self.btn_separate = QPushButton("Añadir a la cola de preparación")
        self.btn_separate.setToolTip("La IA separa las pistas y sincroniza la letra")
        self.btn_separate.clicked.connect(
            lambda: self.current_song and self.analyze_songs([self.current_song.id]))
        self.btn_song_turn = QPushButton("Añadir a turnos")
        self.btn_song_turn.setToolTip(self.act_turn.toolTip())
        self.btn_song_turn.clicked.connect(self.act_turn.trigger)
        self.btn_song_sing = QPushButton("Cantar ahora")
        self.btn_song_sing.setObjectName("primary")
        self.btn_song_sing.setToolTip(self.act_sing.toolTip())
        self.btn_song_sing.clicked.connect(self.act_sing.trigger)
        for b in (self.btn_separate, self.btn_song_turn, self.btn_song_sing):
            head.addWidget(b, 0, Qt.AlignBottom)
        v.addLayout(head)
        self.job_bar = QProgressBar()
        self.job_bar.setRange(0, 1000)
        self.job_bar.setTextVisible(False)
        self.job_bar.setFixedHeight(6)
        self.job_bar.setAccessibleName("Avance de la preparación de esta canción")
        self.job_bar.hide()
        v.addWidget(self.job_bar)

        self.mixer_box = MixerPanel(self.player, self.settings)
        self.mixer_box.changed.connect(lambda: self.mixer_changed(self.mixer_box))
        self.mixer_box.tone.tone_requested.connect(self.set_tone)
        self.strips = self.mixer_box.strips

        self.lyrics_panel = LyricsPanel(self.library)
        self.lyrics_panel.player = self.player
        self.lyrics_panel.load_player = self._load_current
        self.lyrics_panel.request_sync.connect(self._sync_current)
        self.lyrics_panel.lyrics_changed.connect(self._lyrics_edited)

        # Datos, vídeo y carpeta de la canción (antes era el panel «Canción» de la derecha)
        self.info_panel = SongInfoPanel()
        self.info_panel.set_compact(True)
        self.info_panel.play_requested.connect(self._play_selected)
        self.info_panel.sing_requested.connect(self.sing_selected)
        self.info_panel.turn_requested.connect(self.add_turns_selected)
        self.info_panel.video_choose.connect(lambda: self.choose_video(self.info_panel.song))
        self.info_panel.video_offset.connect(lambda: self.ask_video_offset(self.info_panel.song))
        self.info_panel.video_remove.connect(lambda: self.remove_video(self.info_panel.song))

        for panel in (self.lyrics_panel, self.mixer_box, self.info_panel):
            if panel.layout() is not None:
                panel.layout().setContentsMargins(12, 12, 12, 12)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.lyrics_panel, "Letra")
        self.tabs.addTab(self.mixer_box, "Mezcla, tono y velocidad")
        self.tabs.addTab(self.info_panel, "Vídeo y detalles")
        v.addWidget(self.tabs, 1)
        return page

    def _build_player_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("playerBar")
        bar.setFixedHeight(76)
        h = QHBoxLayout(bar)
        h.setContentsMargins(16, 8, 16, 8)
        h.setSpacing(14)

        info = QVBoxLayout()
        info.setSpacing(0)
        self.np_title = QLabel("Nada sonando")
        self.np_title.setObjectName("npTitle")
        self.np_artist = QLabel("Elige una canción de la biblioteca")
        self.np_artist.setObjectName("muted")
        for lab in (self.np_title, self.np_artist):
            lab.setMinimumWidth(80)
            lab.setMaximumWidth(220)
        info.addStretch(1)
        info.addWidget(self.np_title)
        info.addWidget(self.np_artist)
        info.addStretch(1)
        h.addLayout(info)

        self.btn_play = QPushButton("Reproducir")
        self.btn_play.setObjectName("playButton")
        self.btn_play.setShortcut(Qt.Key_Space)
        self.btn_play.setToolTip("Reproducir o pausar (barra espaciadora)")
        self.btn_play.clicked.connect(self._toggle_play)
        h.addWidget(self.btn_play)
        self.btn_skip = QPushButton("Saltar ⏭")
        self.btn_skip.setToolTip("Saltar la intro, una parte instrumental larga o el final\n"
                                 "(se activa cuando hay algo que saltar; en la pantalla de karaoke, tecla S)")
        self.btn_skip.setEnabled(False)
        self.btn_skip.clicked.connect(self.skip_part)
        h.addWidget(self.btn_skip)
        self._skip_timeline = None   # (clave, Timeline) de la canción cargada
        self._skip_target = None

        self.pos_slider = SeekSlider()
        self.pos_slider.setRange(0, 1000)
        self.pos_slider.setPageStep(50)
        self.pos_slider.setAccessibleName("Posición de la canción")
        self.pos_slider.seek_requested.connect(self._seek)
        self.pos_slider.sliderMoved.connect(self._preview_seek)
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setObjectName("muted")
        h.addWidget(self.pos_slider, 1)
        h.addWidget(self.time_label)

        voice = QLabel("Voz guía")
        voice.setObjectName("muted")
        self.voice_slider = QSlider(Qt.Horizontal)
        self.voice_slider.setRange(0, 150)
        self.voice_slider.setFixedWidth(110)
        self.voice_slider.setValue(self.strips["vocals"].slider.value())
        self.voice_slider.setToolTip("Volumen de la voz principal (como en la mezcla)")
        self.voice_slider.setAccessibleName("Volumen de la voz guía")
        self.voice_slider.valueChanged.connect(lambda val: self.strips["vocals"].slider.setValue(val))
        self.strips["vocals"].slider.valueChanged.connect(self._sync_voice_slider)
        self.btn_karaoke = QPushButton("Pantalla karaoke")
        self.btn_karaoke.setObjectName("primary")
        self.btn_karaoke.setToolTip("Letra en grande en otra ventana, para la tele o un segundo monitor (Ctrl+K)")
        self.btn_karaoke.clicked.connect(self.open_karaoke)
        # Micro: el botón lo enciende o apaga; la flecha abre el menú rápido (volumen y efecto)
        mic = QHBoxLayout()
        mic.setSpacing(0)
        self.btn_mic = QPushButton("Micro")
        self.btn_mic.setObjectName("micButton")
        self.btn_mic.setCheckable(True)
        self.btn_mic.setToolTip("Encender o apagar el micrófono (Ctrl+M en el karaoke)")
        self.btn_mic.toggled.connect(self.set_mic_enabled)
        self.btn_mic_menu = QPushButton("▴")
        self.btn_mic_menu.setObjectName("micMenuButton")
        self.btn_mic_menu.setToolTip("Volumen y efecto del micro")
        self.btn_mic_menu.setAccessibleName("Volumen y efecto del micro")
        self.btn_mic_menu.clicked.connect(lambda: self.mic_quick.popup_over(self.btn_mic_menu))
        mic.addWidget(self.btn_mic)
        mic.addWidget(self.btn_mic_menu)
        h.addWidget(voice)
        h.addWidget(self.voice_slider)
        h.addLayout(mic)
        h.addWidget(self.btn_karaoke)
        return bar

    def _sync_voice_slider(self, value: int) -> None:
        self.voice_slider.blockSignals(True)
        self.voice_slider.setValue(value)
        self.voice_slider.blockSignals(False)

    def _build_body(self) -> None:
        root = QWidget()
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        main = QHBoxLayout()
        main.setSpacing(0)
        main.addWidget(self._build_sidebar())

        self.mic_panel = MicPanel(self.player, self.settings)
        self.mic_panel.mic_toggled.connect(self.set_mic_enabled)
        self.mic_panel.settings_requested.connect(lambda: self.open_settings("audio"))
        self.mic_panel.audio_changed.connect(self._mic_panel_audio_changed)

        self.queue_panel = QueuePanel(self.library, self.jobs)
        self.turns_panel = TurnsPanel(self.library, self.turns, avatar=self.avatar_emoji)
        self.turns_panel.profiles_requested.connect(self.open_profiles)
        self.turns_panel.start_requested.connect(self.start_next_turn)
        self.turns_panel.add_requested.connect(self.add_turns_selected)
        self.turns_panel.changed.connect(self._turns_changed)
        self.party_box = PartyBox()
        self.party_box.toggled.connect(self.set_party)
        self.party_box.options_requested.connect(self.open_party_dialog)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_library_page())     # PAGE_LIBRARY
        self.turns_page = TurnsPage(self)
        self.pages.addWidget(self.turns_page)                # PAGE_TURNS
        self.prep_page = PrepPage(self)
        self.pages.addWidget(self.prep_page)                 # PAGE_PREP
        self.settings_holder = QWidget()                     # PAGE_SETTINGS (se rellena al abrirla)
        QVBoxLayout(self.settings_holder).setContentsMargins(0, 0, 0, 0)
        self.pages.addWidget(self.settings_holder)
        self.pages.addWidget(self._build_song_page())        # PAGE_SONG
        main.addWidget(self.pages, 1)

        outer.addLayout(main, 1)
        outer.addWidget(self._build_player_bar())
        self.mic_quick = MicQuickPanel(self)
        self.setCentralWidget(root)
        self.library_view = ""
        songs = self.library.all_songs()
        self.set_library_view("ready" if any(self._is_analyzed(s) for s in songs) else "todo")
        self.show_page(self.PAGE_LIBRARY)
        self._turns_changed()
        self._update_detail()
        QTimer.singleShot(0, self.search.setFocus)

    # Páginas (en el orden del QStackedWidget) y accesos antiguos que siguen funcionando
    PAGE_LIBRARY, PAGE_TURNS, PAGE_PREP, PAGE_SETTINGS, PAGE_SONG = 0, 1, 2, 3, 4
    PAGE_TODO, PAGE_READY, PAGE_MIC = 10, 11, 12
    # 0.21: dos partes (más «Con error» solo si hay). «all» sigue valiendo por código, sin botón.
    VIEWS = (("ready", "Para cantar"), ("todo", "Por preparar"), ("error", "Con error"))

    def show_page(self, index: int) -> None:
        if index == self.PAGE_TODO:
            return self.show_library("todo")
        if index == self.PAGE_READY:
            return self.show_library("ready")
        if index == self.PAGE_MIC:
            self.open_settings("micro")
            return
        if index == self.PAGE_SETTINGS:
            self.open_settings()
            return
        leaving = self.pages.currentIndex()
        if leaving == self.PAGE_SETTINGS and index != leaving and self.settings_window is not None:
            self.settings_window.flush()
        self.pages.setCurrentIndex(index)
        nav = {self.PAGE_SONG: self.PAGE_LIBRARY}.get(index, index)
        b = self.nav_group.button(nav)
        if b is not None:
            b.setChecked(True)
        if index == self.PAGE_TURNS:
            self.turns_page.refresh()
        elif index == self.PAGE_PREP:
            self.prep_page.refresh()

    def current_page(self) -> int:
        return self.pages.currentIndex()

    def show_library(self, view: str | None = None) -> None:
        if view is not None:
            self.set_library_view(view)
        self.show_page(self.PAGE_LIBRARY)

    def select_song(self, song_id: int) -> bool:
        for row in range(self.table.rowCount()):
            it = self.table.item(row, 0)
            if it is not None and it.data(Qt.UserRole) == song_id:
                self.table.selectRow(row)
                self.table.scrollToItem(it)
                return True
        song = self.library.get(song_id)
        if song is not None and self.library_view != "all" and not self.search.text():
            # 0.21: está en la otra parte de la biblioteca: se cambia a esa y se elige allí
            view = "ready" if self._is_analyzed(song) else "todo"
            if view != self.library_view:
                self.set_library_view(view)
                return self.select_song(song_id)
        return False

    def set_library_view(self, view: str) -> None:
        """Filtro de la biblioteca: all (todas), ready (listas), todo (por preparar) o error."""
        view = view or "all"
        if view == self.library_view:
            return
        self.library_view = view
        self.view_filter.set_value(view)
        self.refresh()

    def _is_analyzed(self, song: lib.Song) -> bool:
        """Lista para cantar: pistas separadas y letra terminada (sincronizada o sin letra, p. ej. instrumental)."""
        # Lo barato primero: mirar si existen las pistas en el disco es lo que más cuesta
        return (song.status == lib.SEPARATED
                and song.lyrics_status in (lib.LYR_SYNCED, lib.LYR_MISSING)
                and not self.jobs.is_busy(song.id)
                and song.has_stems())

    def _update_side_for(self, song) -> None:
        """La pestaña «Vídeo y detalles» de la página de la canción."""
        self.info_panel.set_song(song)

    def _open_song(self, play: bool = False) -> None:
        self.show_page(self.PAGE_SONG)
        if play:
            self._play_selected()

    # ---- biblioteca ------------------------------------------------------
    def refresh(self) -> None:
        if not getattr(self, "library_view", ""):
            return  # todavía construyendo la ventana
        selected = self.selected_ids()
        everything = self.library.all_songs()
        ready_n = sum(1 for s in everything if self._is_analyzed(s))
        if self.party_running():  # lo que se puede buscar desde los móviles
            self.party_state.set_catalog([party.CatalogSong(s.id, s.title, s.artist or "", s.duration or 0.0)
                                          for s in everything if self._is_analyzed(s)])
            self._party_labels = {}
        counts = self._update_counts(everything, ready_n)
        in_view = counts.get(self.library_view, len(everything))
        songs = [s for s in self.library.all_songs(self.search.text().strip()) if self._passes_filter(s)]
        self.table.blockSignals(True)  # no confundir el relleno con marcar casillas
        self.table.setUpdatesEnabled(False)
        # Con "ajustar al contenido" Qt vuelve a medir toda la columna con cada celda que se pone
        # (con 1000 canciones, casi un minuto). Se rellena con ancho fijo y se ajusta una vez al final.
        hh = self.table.horizontalHeader()
        for col in (2, 3, 4):
            hh.setSectionResizeMode(col, QHeaderView.Interactive)
        self.table.setSortingEnabled(False)
        self.table.clearSelection()  # las filas cambian de canción: se vuelve a marcar abajo por id
        self.table.setRowCount(len(songs))
        for row, song in enumerate(songs):
            values = [song.title, song.artist, fmt_time(song.duration), self._status_text(song),
                      self._lyrics_text(song)]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.UserRole, song.id)
                if col == 0:
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Checked if song.id in self.marked else Qt.Unchecked)
                if col == 2:
                    item.setData(Qt.UserRole + 1, song.duration)
                color = self._state_color(song, col)
                if color:
                    item.setForeground(QColor(color))
                if col == 3 and song.status == lib.ERROR:
                    item.setToolTip(song.error)
                if col == 4 and song.lyrics_error:
                    item.setToolTip(song.lyrics_error)
                self.table.setItem(row, col, item)
        self.table.setSortingEnabled(True)
        for col in (2, 3, 4):
            hh.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.table.setUpdatesEnabled(True)
        self.table.blockSignals(False)
        self.marked &= {s.id for s in everything}
        filtering = bool(self.search.text())
        self.count_label.setText(f"{len(songs)} de {in_view}" if filtering else "")
        for col in (3, 4):  # en «Para cantar» todo está hecho: sobran las columnas de estado
            self.table.setColumnHidden(col, self.library_view == "ready")
        has_any = bool(songs) or filtering
        if not everything:
            hint = ("Tu biblioteca está vacía.\n\nPulsa «Añadir música» para elegir las carpetas donde "
                    "tienes tus canciones,\no arrastra aquí archivos MP3 o FLAC.")
        elif self.library_view == "todo":
            hint = "Todo preparado.\n\nTodas tus canciones están listas para cantar."
        elif self.library_view == "error":
            hint = "Ninguna canción tiene errores."
        else:
            hint = ("Todavía no hay canciones listas.\n\nEn «Por preparar», elige una canción y pulsa "
                    "«Añadir a la cola de preparación».\nCuando la IA termine aparecerá aquí.")
        self.empty_hint.setText(hint)
        self.empty_hint.setVisible(not has_any)
        self.table.setVisible(has_any)
        from PySide6.QtCore import QItemSelectionModel

        sel_model = self.table.selectionModel()
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(Qt.UserRole) in selected:
                sel_model.select(self.table.model().index(row, 0),
                                 QItemSelectionModel.Select | QItemSelectionModel.Rows)
        self._update_mark_bar()
        self._update_detail()

    def refresh_song(self, song: lib.Song) -> bool:
        """0.19.2: actualiza solo la fila de una canción (antes cada cambio de estado rehacía la
        tabla entera y, con muchas canciones, la ventana se trababa). Devuelve False si hace falta
        rehacerla: la canción entra o sale de esta vista, o no está en la tabla."""
        if not getattr(self, "library_view", ""):
            return False
        row = next((r for r in range(self.table.rowCount())
                    if self.table.item(r, 0) is not None and self.table.item(r, 0).data(Qt.UserRole) == song.id),
                   None)
        if self.search.text().strip():
            return False  # la búsqueda mira también la letra, que puede acabar de cambiar
        passes = self._passes_filter(song)
        if row is None and not passes:
            # No estaba ni entra en lo que se ve: solo pueden cambiar los contadores del menú
            if self.party_running():
                return False
            everything = self.library.all_songs()
            self._update_counts(everything, sum(1 for s in everything if self._is_analyzed(s)))
            return True
        if row is None or not passes:
            return False
        self.table.blockSignals(True)
        sorting = self.table.isSortingEnabled()
        self.table.setSortingEnabled(False)  # que la fila no cambie de sitio a medio actualizar
        for col, value in ((3, self._status_text(song)), (4, self._lyrics_text(song))):
            item = self.table.item(row, col)
            item.setText(value)
            color = self._state_color(song, col)
            item.setForeground(QColor(color) if color else self.table.palette().text().color())
            tip = song.error if col == 3 and song.status == lib.ERROR else (
                song.lyrics_error if col == 4 and song.lyrics_error else "")
            item.setToolTip(tip)
        self.table.setSortingEnabled(sorting)
        self.table.blockSignals(False)
        self._update_mark_bar()
        self._update_detail()
        return True

    @staticmethod
    def _state_color(song: lib.Song, col: int) -> str:
        """Colores de estado como en las apps de karaoke: verde listo, rosa en marcha, rojo error."""
        if col == 3:
            return {lib.SEPARATED: "#5fd38d", lib.QUEUED: "#e85fb6", lib.SEPARATING: "#ff9ad5",
                    lib.ERROR: "#ff6b6b"}.get(song.status, "#8b9098")
        if col == 4:
            return {lib.LYR_SYNCED: "#5fd38d", lib.LYR_QUEUED: "#e85fb6", lib.LYR_WORKING: "#ff9ad5",
                    lib.LYR_ERROR: "#ff6b6b", lib.LYR_MISSING: "#f0b35a", lib.LYR_TEXT: "#d7c46a"}.get(
                song.lyrics_status, "#8b9098")
        return ""

    @staticmethod
    def _has_error(song: lib.Song) -> bool:
        return song.status == lib.ERROR or song.lyrics_status == lib.LYR_ERROR

    def _passes_filter(self, song: lib.Song) -> bool:
        view = self.library_view
        if view == "ready":
            return self._is_analyzed(song)
        if view == "todo":
            return not self._is_analyzed(song)
        if view == "error":
            return self._has_error(song) and not self.jobs.is_busy(song.id)
        return True

    def _update_counts(self, everything: list, ready_n: int) -> dict:
        """Números del filtro de la biblioteca y del menú."""
        errors = sum(1 for s in everything if self._has_error(s) and not self.jobs.is_busy(s.id))
        counts = {"all": len(everything), "ready": ready_n, "todo": len(everything) - ready_n, "error": errors}
        for key, n in counts.items():
            self.view_filter.set_count(key, n)
        self.view_filter.buttons["error"].setVisible(errors > 0 or self.library_view == "error")
        self.nav_library.setText(f"Biblioteca   {len(everything)}" if everything else "Biblioteca")
        return counts

    @staticmethod
    def _needs_analysis(song: lib.Song) -> bool:
        return not song.has_stems() or song.lyrics_status in (lib.LYR_NONE, lib.LYR_TEXT)

    def _status_text(self, song: lib.Song) -> str:
        if song.status == lib.SEPARATING and song.id in self.progress_by_song:
            return f"Separando… {int(self.progress_by_song[song.id][0] * 100)} %"
        if song.status == lib.QUEUED:
            pos = self.jobs.queue_position(song.id)
            return f"En cola ({pos}º)" if pos else lib.STATUS_LABELS[lib.QUEUED]
        return lib.STATUS_LABELS.get(song.status, song.status)

    def _lyrics_text(self, song: lib.Song) -> str:
        if song.lyrics_status == lib.LYR_WORKING and song.id in self.lyrics_progress:
            return f"Sincronizando… {int(self.lyrics_progress[song.id][0] * 100)} %"
        return lib.LYRICS_LABELS.get(song.lyrics_status, song.lyrics_status)

    def selected_ids(self) -> list[int]:
        rows = {i.row() for i in self.table.selectedItems()}
        return [self.table.item(r, 0).data(Qt.UserRole) for r in sorted(rows)]

    # ---- marcar varias canciones ------------------------------------------
    def marked_ids(self) -> list[int]:
        """Canciones marcadas con la casilla, en el orden en que se ven en la tabla."""
        rows = [self.table.item(r, 0) for r in range(self.table.rowCount())]
        visible = [it.data(Qt.UserRole) for it in rows if it]
        return [sid for sid in visible if sid in self.marked]

    def target_ids(self) -> list[int]:
        """Sobre qué canciones actúan los botones: las marcadas o, si no hay, las seleccionadas."""
        return self.marked_ids() or self.selected_ids()

    def set_marked(self, ids, on: bool = True) -> None:
        ids = set(ids)
        self.marked = (self.marked | ids) if on else (self.marked - ids)
        self._apply_marks()

    def clear_marks(self) -> None:
        self.marked.clear()
        self._apply_marks()

    def _apply_marks(self) -> None:
        self.table.blockSignals(True)
        for r in range(self.table.rowCount()):
            it = self.table.item(r, 0)
            if it:
                it.setCheckState(Qt.Checked if it.data(Qt.UserRole) in self.marked else Qt.Unchecked)
        self.table.blockSignals(False)
        self._update_mark_bar()

    def _mark_changed(self, item) -> None:
        if item.column() != 0:
            return
        sid = item.data(Qt.UserRole)
        on = item.checkState() == Qt.Checked
        from PySide6.QtWidgets import QApplication

        if QApplication.keyboardModifiers() & Qt.ShiftModifier and self._last_marked_row is not None:
            # Mayúsculas + clic: marcar (o desmarcar) todo el tramo desde la última casilla
            a, b = sorted((self._last_marked_row, item.row()))
            ids = [self.table.item(r, 0).data(Qt.UserRole) for r in range(a, b + 1)]
            self.set_marked(ids, on)
        else:
            self.marked = (self.marked | {sid}) if on else (self.marked - {sid})
            self._update_mark_bar()
        self._last_marked_row = item.row()

    def _toggle_all_marks(self) -> None:
        visible = [self.table.item(r, 0).data(Qt.UserRole) for r in range(self.table.rowCount())]
        all_on = bool(visible) and all(sid in self.marked for sid in visible)
        self.set_marked(visible, not all_on)

    def _update_mark_bar(self) -> None:
        visible = [self.table.item(r, 0).data(Qt.UserRole) for r in range(self.table.rowCount())]
        n_marked = sum(1 for sid in visible if sid in self.marked)
        self.mark_all.blockSignals(True)
        self.mark_all.setCheckState(Qt.Unchecked if n_marked == 0 else
                                    Qt.Checked if n_marked == len(visible) else Qt.PartiallyChecked)
        self.mark_all.blockSignals(False)
        self.mark_all.setEnabled(bool(visible))
        self.mark_label.setText(f"{n_marked} marcada" if n_marked == 1 else
                                f"{n_marked} marcadas" if n_marked else "")
        self.btn_unmark.setVisible(n_marked > 0)
        self.mark_bar.setVisible(n_marked > 0)
        pending = self.library_view != "ready"
        self.btn_analyze_all.setVisible(pending and n_marked == 0)
        self._update_side_panel()

    def _table_menu(self, pos) -> None:
        if not self.target_ids():
            return
        menu = QMenu(self)
        for act in (self.act_sing, self.act_turn, None, self.act_analyze, self.act_analyze_next, None,
                    self.act_separate, self.act_lyrics, self.act_cancel, None, self.act_delete):
            menu.addSeparator() if act is None else menu.addAction(act)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # ---- análisis en cola -------------------------------------------------
    def analyze_songs(self, ids: list[int], first: bool = False) -> int:
        """Pone en cola las canciones (pistas y letra), en el orden dado. Devuelve cuántas."""
        queued = [sid for sid in ids if self.jobs.enqueue_analysis(sid)]
        if first and queued:
            current = self.jobs.current
            rest = [s for s in self.jobs.pending_songs() if s not in queued]
            self.jobs.set_song_order([s for s in queued if s != current] + rest)
        self.refresh()
        return len(queued)

    def analyze_selected(self, first: bool = False) -> None:
        ids = self.target_ids()
        if not ids:
            self.statusBar().showMessage("Marca primero las casillas de las canciones que quieres preparar.", 6000)
            return
        n = self.analyze_songs(ids, first=first)
        if n:
            self.set_marked(ids, False)  # ya están en la cola
            self.statusBar().showMessage(f"{n} canción(es) añadida(s) a la cola.", 6000)
        if n == 0:
            self.statusBar().showMessage("Esas canciones ya están preparadas (pistas y letra sincronizada).", 6000)

    def analyze_pending(self) -> None:
        ids = [self.table.item(r, 0).data(Qt.UserRole) for r in range(self.table.rowCount())]
        ids = [sid for sid in ids if (s := self.library.get(sid)) and self._needs_analysis(s)
               and s.status != lib.ERROR]
        n = self.analyze_songs(ids)
        self.statusBar().showMessage(f"{n} canción(es) añadida(s) a la cola." if n
                                     else "No hay canciones pendientes de preparar.", 8000)

    # ---- carpetas de música ----------------------------------------------
    def open_folders(self) -> None:
        dlg = FoldersDialog(self.settings.music_folders, self)
        dlg.exec()
        new = dlg.folders()
        changed = new != self.settings.music_folders
        if changed:
            self.settings.music_folders = new
            self.settings.save()
        if dlg.rescan and new:
            self.scan_music_folders()

    def add_music_folder(self, folder: Path) -> None:
        path = str(folder)
        if path not in self.settings.music_folders:
            self.settings.music_folders.append(path)
            self.settings.save()
        self.scan_music_folders()

    def scan_music_folders(self) -> None:
        folders = [Path(f) for f in self.settings.music_folders]
        if folders:
            self.statusBar().showMessage("Revisando las carpetas de música…")
            self.scanner.scan(folders)

    def _scan_progress(self, done: int, total: int, name: str) -> None:
        if total and name:
            self.statusBar().showMessage(f"Añadiendo canciones nuevas… {done + 1} de {total}: {name}")
            if done % 25 == 0:
                self.refresh()

    def _scan_finished(self, added: list, errors: list) -> None:
        if added and self.library_view == "ready":
            self.library_view = ""  # las nuevas están en «Por preparar»: se enseñan
            self.set_library_view("todo")
        self.refresh()
        if added:
            self.statusBar().showMessage(
                f"{len(added)} canción(es) nueva(s) en «Por preparar». Elige una y pulsa «Añadir a la cola "
                "de preparación» (o «Preparar todo lo pendiente»).", 15000)
        else:
            self.statusBar().showMessage("Carpetas revisadas: no hay canciones nuevas.", 6000)
        if errors:
            print("Revisión de carpetas:", *errors[:50], sep="\n  ")

    def import_dialog(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Importar canciones", str(Path.home() / "Music"), "Audio (*.mp3 *.flac)"
        )
        self.import_files([Path(f) for f in files])

    def import_files(self, paths: list[Path]) -> None:
        errors = []
        imported = 0
        for path in paths:
            if path.is_dir():
                paths.extend(p for p in path.rglob("*") if p.suffix.lower() in config.SUPPORTED_EXTENSIONS)
                continue
            try:
                song = self.library.import_file(path)
                imported += 1
                if not song.has_stems():
                    self.jobs.enqueue_separation(song.id)
            except Exception as exc:
                errors.append(f"{path.name}: {exc}")
        if imported and self.library_view == "ready":
            self.set_library_view("todo")  # las nuevas están en «Por preparar»
        self.refresh()
        if imported:
            self.statusBar().showMessage(f"{imported} canción(es) importada(s). Separando pistas en segundo plano…", 8000)
        if errors:
            QMessageBox.warning(self, "Algunos archivos no se importaron", "\n".join(errors[:20]))

    def separate_selected(self) -> None:
        for sid in self.target_ids():
            song = self.library.get(sid)
            if song and song.status not in (lib.QUEUED, lib.SEPARATING):
                self.jobs.enqueue_separation(sid)
        self.refresh()

    def lyrics_selected(self) -> None:
        for sid in self.target_ids():
            song = self.library.get(sid)
            if song and song.status not in (lib.SEPARATED,) and not song.has_stems():
                # Sin pistas todavía: primero separar (la letra se busca sola al terminar)
                if song.status not in (lib.QUEUED, lib.SEPARATING):
                    self.jobs.enqueue_separation(sid)
                continue
            self.jobs.enqueue_lyrics(sid)
        self.refresh()

    def _sync_current(self, transcribe: bool) -> None:
        if self.current_song:
            self.jobs.enqueue_lyrics(self.current_song.id, transcribe=transcribe)
            self.refresh()

    def cancel_selected(self) -> None:
        for sid in self.target_ids():
            self.jobs.cancel(sid)
        self.refresh()

    def delete_selected(self) -> None:
        ids = self.target_ids()
        if not ids:
            return
        names = [self.library.get(i).display_name for i in ids if self.library.get(i)]
        text = (f"¿Borrar “{names[0]}” de la biblioteca?" if len(names) == 1
                else f"¿Borrar {len(names)} canciones de la biblioteca?")
        box = QMessageBox(QMessageBox.Warning, "Borrar canciones",
                          text + "\nSe borran las pistas separadas. Tu archivo original no se toca.",
                          parent=self)
        btn_delete = box.addButton("Borrar", QMessageBox.DestructiveRole)
        box.addButton("Cancelar", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not btn_delete:
            return
        for sid in ids:
            self.jobs.cancel(sid)
            if self.loaded_id == sid:
                self._unload()
            if self.current_song and self.current_song.id == sid:
                self.current_song = None
            if sid != self.jobs.current:
                self.library.delete(sid)
            else:
                # 0.17.2: la canción se está procesando ahora: se borra en cuanto se pare
                # (antes se quedaba en la biblioteca sin avisar)
                self.__dict__.setdefault("_delete_after", set()).add(sid)
        self.turns.drop_songs(ids)
        self.profiles.drop_songs(ids)
        self.turns_panel.refresh()
        self.refresh()

    def open_settings(self, section: str = "") -> SettingsWindow:
        """0.20: los Ajustes son una página más de la ventana (antes, una ventana aparte)."""
        if self.settings_window is None:
            self.settings_window = SettingsWindow(self.settings, host=self, embedded=True)
            self.settings_holder.layout().addWidget(self.settings_window)
            self._party_dialog = self.settings_window.pages.get("fiesta")
        w = self.settings_window
        self.pages.setCurrentIndex(self.PAGE_SETTINGS)
        self.nav_settings.setChecked(True)
        w.show()
        if section:
            w.show_section(section)
        else:
            w._refresh_section(w.current_section())
        return w

    def audio_key(self) -> tuple:
        s = self.settings
        return (s.output_device, s.input_device, s.audio_blocksize, s.audio_samplerate,
                s.pa_channel, s.iem_device, s.iem_channel)

    def audio_settings_changed(self, old_key: tuple | None = None) -> None:
        """Ajustes > Audio cambió: reabrir la tarjeta solo si hace falta."""
        if old_key is None or self.audio_key() != old_key:
            self._device_changed()
        self.mixer_box.sync_routes()
        self.mic_panel.refresh_devices()
        self.apply_loudness()

    def _mic_panel_audio_changed(self) -> None:
        self._device_changed()
        if self.settings_window is not None:
            self.settings_window.sync_audio_from_settings()

    # ---- actualizaciones --------------------------------------------------
    def check_updates(self, manual: bool = False) -> None:
        self._manual_check = manual
        if manual:
            self.statusBar().showMessage("Buscando actualizaciones…")
        self.updates.check()

    def _update_found(self, release) -> None:
        UpdateDialog(release, self).exec()
        self._update_engine_status()

    def _update_none(self) -> None:
        if self._manual_check:
            self.statusBar().showMessage(f"Ya tienes la última versión ({__version__}).", 8000)

    def _update_error(self, message: str) -> None:
        if self._manual_check:
            self.statusBar().showMessage(f"No se pudo comprobar si hay actualizaciones: {message}", 10000)

    def offer_engine_install(self) -> None:
        dlg = EngineInstallDialog(self)
        dlg.exec()
        self._update_engine_status()
        if dlg.succeeded:
            self.jobs.restore()  # la cola guardada que no se pudo empezar sin motor
            # Reintentar las canciones que fallaron por falta del motor
            for song in self.library.all_songs():
                if song.status == lib.ERROR and "motor de IA" in song.error:
                    self.jobs.enqueue_separation(song.id)
                elif song.lyrics_status == lib.LYR_ERROR and "motor de IA" in song.lyrics_error:
                    self.jobs.enqueue_lyrics(song.id)
            self.refresh()

    def _update_engine_status(self) -> None:
        if engine_installed():
            # Cargar PyTorch y despertar la GPU tarda varios segundos: se hace en segundo plano
            # para que la ventana salga ya. De paso, el primer análisis empieza antes.
            if not getattr(self, "_engine_signal_ok", False):
                self._engine_text.connect(self._show_engine_text)
                self._engine_signal_ok = True
            self._set_engine_label("Motor de IA listo\nComprobando la GPU…")
            pref = self.settings.device
            import threading

            threading.Thread(target=lambda: self._engine_text.emit(device_description(pref)),
                             name="karaoke-gpu", daemon=True).start()
            return
        else:
            self._set_engine_label("Falta el motor de IA\n(Ajustes > Separación de pistas)")

    def _set_engine_label(self, text: str) -> None:
        self.engine_text = text
        self.prep_page.set_engine_text(text.replace("\n", " · "))

    def _show_engine_text(self, text: str) -> None:
        if engine_installed():
            self._set_engine_label(f"Motor de IA listo\n{text}")
    
    # ---- detalle y reproductor ------------------------------------------
    def _on_selection(self) -> None:
        ids = self.selected_ids()
        song = self.library.get(ids[0]) if ids else None
        if (song and self.current_song and song.id == self.current_song.id):
            self.current_song = song
        else:
            if not self.player.playing:  # lo que está sonando sigue sonando mientras miras la biblioteca
                self._unload()
                self.btn_play.setText("Reproducir")
            self.current_song = song
        self._update_detail()

    def _update_detail(self) -> None:
        song = self.current_song = (self.library.get(self.current_song.id) if self.current_song else None)
        self.lyrics_panel.set_song(song, busy=bool(song and song.lyrics_status in (lib.LYR_QUEUED,
                                                                                  lib.LYR_WORKING)))
        self._update_now_playing(song)
        self._update_side_for(song)
        self._update_side_panel()
        if song is None:
            self.song_title.setText("Elige una canción")
            self.song_status.setText("Vuelve a la Biblioteca y elige una canción.")
            self.job_bar.hide()
            self.btn_separate.hide()
            self.mixer_box.setEnabled(False)
            self.btn_play.setEnabled(False)
            return
        self.song_title.setText(song.display_name)
        separated = song.status == lib.SEPARATED and song.has_stems()
        if song.status == lib.SEPARATING:
            frac, msg = self.progress_by_song.get(song.id, (0.0, "Empezando…"))
            self.song_status.setText(msg)
            self.job_bar.setValue(int(frac * 1000))
            self.job_bar.show()
        elif song.lyrics_status in (lib.LYR_WORKING, lib.LYR_QUEUED):
            frac, msg = self.lyrics_progress.get(song.id, (0.0, "Letra en cola…"))
            self.song_status.setText(msg)
            self.job_bar.setValue(int(frac * 1000))
            self.job_bar.show()
        else:
            self.job_bar.hide()
            texts = {
                lib.QUEUED: "En cola para separar.",
                lib.SEPARATED: f"Pistas separadas con {song.model or 'Demucs'}.",
                lib.IMPORTED: "Sin separar todavía. Puedes escuchar el original.",
                lib.ERROR: f"Error al separar: {song.error}",
            }
            self.song_status.setText(texts.get(song.status, ""))
        ready = self._is_analyzed(song)
        self.btn_separate.setVisible(not ready and not self.jobs.is_busy(song.id))
        self.btn_separate.setText("Reintentar la preparación" if self._has_error(song)
                                  else "Añadir a la cola de preparación")
        self._set_primary(self.btn_separate, not ready)
        self._set_primary(self.btn_song_sing, ready)
        self.btn_song_sing.setText("Cantar ahora" if ready else "Cantar sin preparar")
        self.btn_song_sing.setToolTip(self.act_sing.toolTip() if ready else
                                      "Sonará la canción original: sin quitar la voz y sin letra sincronizada")
        self.mixer_box.setEnabled(separated)
        self.btn_play.setEnabled(True)

    def _update_now_playing(self, song) -> None:
        if self.loaded_id is not None and self.player.tracks:
            song = self.library.get(self.loaded_id) or song  # lo que está cargado, no lo elegido
        if song is None:
            self.np_title.setText("Nada sonando")
            self.np_artist.setText("Elige una canción de la biblioteca")
            self.voice_slider.setEnabled(False)
            return
        fm = self.np_title.fontMetrics()
        self.np_title.setText(fm.elidedText(song.title, Qt.ElideRight, 250))
        self.np_title.setToolTip(song.display_name)
        self.np_artist.setText(self.np_artist.fontMetrics().elidedText(
            song.artist or "Artista desconocido", Qt.ElideRight, 250))
        separated = song.has_stems()
        self.voice_slider.setEnabled(separated)
        self._sync_voice_slider(self.strips["vocals"].slider.value())

    def _load_current(self) -> bool:
        song = self.current_song
        if song is None:
            return False
        if self.player.tracks and self.loaded_id == song.id:
            return True
        if self.player.tracks:
            self._unload()
        try:
            if song.has_stems():
                available = song.available_stems()
                self.player.load({n: song.stem_path(n) for n in available})
                for name in available:
                    self.player.set_gain(name, float(self.settings.stem_volumes.get(name, 1.0)))
                    self.player.set_mute(name, False)
                    self.player.set_solo(name, False)
                self.mixer_box.set_available(available)
                self.mixer_box.sync_from_player()
                self._sync_voice_slider(self.strips["vocals"].slider.value())
            else:
                self.player.load({"original": song.original_path})
        except Exception as exc:
            QMessageBox.warning(self, "No se pudo cargar la canción", str(exc))
            return False
        self.loaded_id = song.id
        self.apply_loudness(song)
        self._find_video(song)
        self._apply_saved_tone(song)
        if self.now_singer and self._singer_song != song.id:
            self.now_singer = ""
        self._update_now_playing(song)
        return True

    def _unload(self) -> None:
        self.transformer.cancel()
        self.player.unload()
        self.loaded_id = None
        self.now_singer = ""
        self.turns_panel.set_now("")

    def _play_selected(self) -> None:
        if self._load_current() and not self.player.playing:
            self._toggle_play()

    def _toggle_play(self) -> None:
        if self.player.playing:  # pausa lo que suene, aunque en la biblioteca hayas elegido otra
            self.player.pause()
            self.btn_play.setText("Reproducir")
            return
        if not self._load_current():
            return
        try:
            self.player.toggle()
        except Exception as exc:
            QMessageBox.warning(self, "No se pudo abrir la salida de audio",
                                f"{exc}\n\nPrueba otra salida de audio en Ajustes.")
        self.btn_play.setText("Pausa" if self.player.playing else "Reproducir")

    def _seek(self, value: int | None = None) -> None:
        """Mover la canción al punto elegido en la barra (cargándola si aún no se había abierto)."""
        if value is None:
            value = self.pos_slider.value()
        if not self.player.length and not self._load_current():
            return
        if self.player.length:
            self.player.seek(value / 1000 * self.player.duration)
            if self.current_song and self.current_song.id == self.loaded_id:
                self.lyrics_panel.update_time(self.player.time)
            self._update_time_label(self.player.time)

    def _preview_seek(self, value: int) -> None:
        """Mientras arrastras, el tiempo muestra adónde vas a saltar."""
        if self.player.length:
            self._update_time_label(value / 1000 * self.player.duration)

    def _update_time_label(self, seconds: float) -> None:
        self.time_label.setText(f"{fmt_time(seconds)} / {fmt_time(self.player.duration)}")

    def _device_changed(self) -> None:
        s = self.settings
        rate_changed = s.audio_samplerate != self.player.forced_rate
        p = self.player
        p.pa_channel, p.iem_label, p.iem_channel = s.pa_channel, s.iem_device, s.iem_channel
        try:
            self.player.configure(output=s.output_device, input_label=s.input_device,
                                  input_channel=s.input_channel, blocksize=s.audio_blocksize,
                                  forced_rate=s.audio_samplerate)
        except Exception as exc:
            QMessageBox.warning(self, "No se pudo abrir la salida de audio", str(exc))
        if rate_changed and self.player.tracks:  # volver a cargar las pistas a la nueva frecuencia
            pos, sid = self.player.time, self.loaded_id
            self._unload()
            if self.current_song is not None and self.current_song.id == sid and self._load_current():
                self.player.seek(pos)
        self.mic_panel.sync_state()

    # ---- micrófono -------------------------------------------------------------
    def set_mic_enabled(self, on: bool) -> bool:
        try:
            self.player.set_mic_enabled(on)
        except Exception as exc:
            self.player.mic_error = str(exc)
        self.settings.mic_enabled = self.player.mic_enabled
        self.settings.save()
        self.mic_panel.sync_state()
        self.btn_mic.blockSignals(True)
        self.btn_mic.setChecked(self.player.mic_enabled)
        self.btn_mic.setText("Micro encendido" if self.player.mic_enabled else "Micro")
        self.btn_mic.blockSignals(False)
        return self.player.mic_enabled

    def apply_loudness(self, song: lib.Song | None = None) -> None:
        """Ganancia para igualar el volumen de la canción cargada (la mide si aún no se sabe)."""
        from .. import loudness

        song = song or self.loaded_song()
        if song is None or not self.settings.normalize_loudness:
            self.player.set_norm_gain(1.0)
            return
        if song.loudness:
            self.player.set_norm_gain(loudness.gain_for(song.loudness))
        else:
            self.player.set_norm_gain(1.0)
            self.loudness_worker.request(song.id)

    def _loudness_measured(self, song_id: int) -> None:
        if song_id == self.loaded_id:
            self.apply_loudness()

    def change_mic_volume(self, delta: float) -> float:
        """Volumen de los micros (teclas y rueda de la pantalla de karaoke)."""
        self.mic_panel.set_volume(self.mic_panel.params.volume + delta)
        return self.mic_panel.params.volume

    def change_music_volume(self, delta: float) -> float:
        """Volumen de la música (todo menos los micros)."""
        self.player.set_master(max(0.0, min(1.5, round(self.player.master + delta, 2))))
        self.mixer_changed(None)
        return self.player.master

    def cycle_mic_preset(self) -> str:
        names = self.mic_panel.preset_names()
        cur = self.settings.mic_preset
        name = names[(names.index(cur) + 1) % len(names)] if cur in names else names[0]
        self.mic_panel.choose_preset(name)
        return name

    def _save_volumes(self) -> None:
        if self.player.tracks and "original" not in self.player.tracks:
            self.settings.stem_volumes.update(
                {n: round(float(self.player.gains.get(n, 1.0)), 2) for n in self.player.tracks})
        self.settings.master_volume = round(float(self.player.master), 2)
        self.settings.save()

    def between_turns(self) -> bool:
        """Con la pantalla de karaoke abierta y sin nadie cantando (una canción en pausa no cuenta)."""
        p = self.player
        return (self.karaoke is not None and self.karaoke.isVisible() and not p.playing
                and (not p.tracks or p.position == 0 or p.position >= p.length))

    def _tick(self) -> None:
        self._poll_tone()
        self._party_tick()
        self.requests.tick()
        self.bgm.update(self.between_turns())
        self.singing.set_song(self.loaded_song(), self.now_singer)
        self.singing.update()
        self._record_history()
        if self.settings_window is not None and self.settings_window.mic_visible():
            self.mic_panel.set_song_key(self.singing.song_key)
            self.mic_panel.tick()
        if self.player.length:
            if not self.pos_slider.isSliderDown():
                self.pos_slider.setValue(int(self.player.position / self.player.length * 1000))
            if not self.pos_slider.isSliderDown():
                self._update_time_label(self.player.time)
            if self.current_song and self.current_song.id == self.loaded_id:
                self.lyrics_panel.update_time(self.player.heard_time)
            if self.tabs.currentWidget() is self.mixer_box and self.mixer_box.isVisible():
                self.mixer_box.update_meters()
        else:
            self.time_label.setText("0:00 / 0:00")
            if not self.pos_slider.isSliderDown() and self.pos_slider.value():
                self.pos_slider.setValue(0)
        if not self.player.playing and self.btn_play.text() == "Pausa":
            self.btn_play.setText("Reproducir")
        self._update_skip_button()

    # ---- saltar la intro, una parte instrumental o el final (0.16.1) -----------------
    def _timeline_for_skip(self):
        """Línea de tiempo de la letra de la canción que suena (se rehace si cambia la letra)."""
        song = self.loaded_song()
        if song is None:
            return None
        key = (song.id, self.lyrics_version)
        if self._skip_timeline is None or self._skip_timeline[0] != key:
            from ..karaoke_timeline import Timeline
            try:
                tl = Timeline(song.load_lyrics())
            except Exception:
                tl = None
            self._skip_timeline = (key, tl)
        tl = self._skip_timeline[1]
        return tl if tl is not None and tl.synced else None

    def _update_skip_button(self) -> None:
        p = self.player
        label, target = "", None
        if p.playing and p.length and p.position < p.length:
            tl = self._timeline_for_skip()
            if tl is not None:
                t = p.heard_time
                label = tl.skip_label(t, p.duration)
                target = tl.skip_target(t, p.duration) if label else None
        self._skip_target = target
        self.btn_skip.setEnabled(target is not None)
        tip = label or "Saltar la intro, una parte instrumental larga o el final"
        if self.btn_skip.toolTip().split("\n")[0] != tip:
            self.btn_skip.setToolTip(tip + "\n(se activa cuando hay algo que saltar; en la pantalla de karaoke, "
                                     "tecla S)")

    def skip_part(self) -> None:
        if self.karaoke is not None and self.karaoke.isVisible():
            self.karaoke.skip()  # mismo comportamiento y aviso en pantalla que la tecla S
            return
        self._update_skip_button()
        if self._skip_target is not None:
            self.seek_to(self._skip_target)
            self._update_time_label(self.player.time)

    # ---- tono y velocidad (fase 5) ----------------------------------------------
    def _tone_song_key(self) -> str:
        """Identifica las pistas cargadas (si se vuelven a separar, la caché ya no vale)."""
        song = self.loaded_song()
        if song is None:
            return ""
        parts = [str(song.id)]
        for name in sorted(self.player.original_tracks):
            path = song.original_path if name == "original" else song.stem_path(name)
            try:
                parts.append(f"{name}:{int(path.stat().st_mtime)}")
            except OSError:
                parts.append(name)
        return "|".join(parts)

    def tone_target(self) -> tuple[float, int]:
        """Tono y velocidad pedidos (puede que aún se estén preparando)."""
        tgt = self.transformer.target
        if tgt is not None and self.player.tracks:
            return float(tgt[1]), int(tgt[2])
        return self.player.tempo, self.player.semitones

    def set_tone(self, tempo: float, semitones: int, save: bool = True) -> str:
        """Pide la canción cargada con otro tono y/o velocidad. Devuelve el texto para mostrar."""
        tempo = transform.clamp_tempo(tempo)
        semitones = transform.clamp_semitones(semitones)
        if not self.player.tracks and not self._load_current():
            return "Elige una canción primero"
        if not transform.is_neutral(tempo, semitones) and not transform.available():
            QMessageBox.warning(self, "Tono y velocidad",
                                "Falta el componente de cambio de tono (pedalboard). Actualiza o reinstala la app.")
            return "No disponible"
        self.transformer.request(self._tone_song_key(), self.player.original_tracks,
                                 self.player.samplerate, tempo, semitones)
        prof = self.singer_profile()
        if save and self.loaded_id is not None and prof is not None and self.settings.profile_keys:
            # Canta alguien con perfil: el tono se le recuerda a esa persona para esta canción
            # (la canción sigue con el suyo para los demás); la velocidad sí es de la canción.
            prof.set_song_key(self.loaded_id, semitones)
            self.profiles.save()
            self.library.update(self.loaded_id, tempo=tempo)
        elif save and self.loaded_id is not None:
            self.library.update(self.loaded_id, tempo=tempo, key_shift=semitones)
        self._poll_tone()
        return transform.describe(tempo, semitones)

    def _apply_saved_tone(self, song) -> None:
        tempo, semis = float(song.tempo or 1.0), int(song.key_shift or 0)
        if not transform.is_neutral(tempo, semis) and transform.available():
            self.set_tone(tempo, semis, save=False)
        else:
            self._sync_tone_bars()

    def _poll_tone(self) -> None:
        ready = self.transformer.take()
        if ready is not None:
            key, tempo, semis, tracks = ready
            if key == self._tone_song_key():
                self.player.set_variant(tracks, tempo, semis)
                if self.karaoke is not None and self.karaoke.isVisible():
                    self.karaoke.show_osd(transform.describe(tempo, semis))
        if self.transformer.error:
            err, self.transformer.error = self.transformer.error, ""
            QMessageBox.warning(self, "No se pudo cambiar el tono", err)
        self._sync_tone_bars()

    def tone_status(self) -> str:
        """«Preparando tono +2… 40 %» mientras se procesa; vacío si no."""
        if not self.transformer.busy:
            return ""
        tempo, semis = self.tone_target()
        return f"Preparando {transform.describe(tempo, semis).lower()}… {int(self.transformer.progress * 100)} %"

    def _sync_tone_bars(self) -> None:
        tempo, semis = self.tone_target()
        status = self.tone_status()
        bars = [self.mixer_box.tone] + ([self.karaoke.mixer.tone] if self.karaoke is not None else [])
        for bar in bars:
            bar.show_state(tempo, semis, status)

    # ---- vídeo de la canción (fase 5) -------------------------------------------------
    def _find_video(self, song) -> None:
        """Canciones añadidas antes de la fase 5: buscar un vídeo con el mismo nombre junto al audio."""
        if song.video_file or not song.source_path:
            return
        video = lib.find_side_video(Path(song.source_path))
        if video is not None:
            self.library.update(song.id, video_file=str(video))

    def choose_video(self, song=None) -> None:
        song = song or self.current_song
        if song is None:
            return
        exts = " ".join(f"*{e}" for e in sorted(config.VIDEO_EXTENSIONS))
        start = str(Path(song.source_path).parent) if song.source_path else ""
        path, _ = QFileDialog.getOpenFileName(self, f"Vídeo para «{song.title}»", start,
                                              f"Vídeos ({exts});;Todos los archivos (*)")
        if not path:
            return
        self.library.update(song.id, video_file=str(Path(path).resolve()), video_offset=0.0)
        self.refresh()

    def remove_video(self, song=None) -> None:
        song = song or self.current_song
        if song is None or not song.video_file:
            return
        self.library.update(song.id, video_file="", video_offset=0.0)
        self.refresh()

    def set_video_offset(self, song_id: int, offset: float) -> None:
        self.library.update(song_id, video_offset=round(float(offset), 2))
        self.refresh()

    def ask_video_offset(self, song=None) -> None:
        song = song or self.current_song
        if song is None:
            return
        value, ok = QInputDialog.getDouble(
            self, "Sincronizar el vídeo",
            "Segundos que se adelanta el vídeo (negativo para retrasarlo).\n"
            "Si los labios van por detrás de la música, pon un número positivo.\n"
            "En la pantalla de karaoke también puedes usar las teclas [ y ].",
            float(song.video_offset or 0.0), -60.0, 60.0, 2)
        if ok:
            self.set_video_offset(song.id, value)

    # ---- modo karaoke y turnos ----------------------------------------------
    _singer_song: int | None = None

    def loaded_song(self) -> lib.Song | None:
        return self.library.get(self.loaded_id) if self.loaded_id is not None and self.player.tracks else None

    def song_label(self, song_id: int) -> str:
        song = self.library.get(song_id)
        return song.display_name if song else "(canción borrada)"

    def toggle_play(self) -> None:
        if not self.player.tracks and self.current_song is None:
            return
        if self.player.tracks and self.loaded_id is not None and not self.player.playing:
            try:  # en la pantalla de karaoke, Espacio sigue con lo que está cargado
                self.player.play()
            except Exception as exc:
                QMessageBox.warning(self, "No se pudo abrir la salida de audio",
                                    f"{exc}\n\nPrueba otra salida de audio en Ajustes.")
            self.btn_play.setText("Pausa" if self.player.playing else "Reproducir")
            return
        self._toggle_play()

    def seek_to(self, seconds: float) -> None:
        if self.player.length:
            self.player.seek(max(0.0, min(self.player.duration, seconds)))

    def mixer_changed(self, source) -> None:
        """Un mezclador (o un atajo de teclado) cambió el reproductor: poner al día los demás."""
        panels = [self.mixer_box] + ([self.karaoke.mixer] if self.karaoke is not None else [])
        for panel in panels:
            if panel is not source:
                panel.sync_from_player()
        self._sync_voice_slider(int(round(self.player.gains.get("vocals", 1.0) * 100)))
        self._save_volumes()

    def _lyrics_edited(self) -> None:
        self.lyrics_version += 1
        self.refresh()

    def open_karaoke(self) -> None:
        if self.karaoke is None:
            self.karaoke = KaraokeWindow(self)
            self.karaoke.closed.connect(self._karaoke_closed)
        if not self.player.tracks and self.current_song is not None:
            self._load_current()
        self.karaoke.open()
        self.update_queue_pause()

    def _karaoke_closed(self) -> None:
        self.update_queue_pause(closing=True)
        self.activateWindow()

    def update_queue_pause(self, closing: bool = False) -> None:
        """0.19.2: con la pantalla de karaoke abierta la cola espera (si está así en Ajustes), para
        que analizar canciones no provoque cortes en el sonido mientras se canta."""
        singing = not closing and self.karaoke is not None and self.karaoke.isVisible()
        if singing and self.requests.needs_breaks() and self.between_turns():
            singing = False  # 0.22: lo que piden los invitados se prepara en los descansos
        if singing and getattr(self.settings, "pause_while_singing", True):
            if not self.jobs.paused:
                self.jobs.pause()
                if self.jobs.pending_jobs() or self.jobs.current_job:
                    self.statusBar().showMessage(
                        "Análisis en pausa mientras se canta: sigue al cerrar la pantalla de karaoke.", 8000)
        elif self.jobs.paused:
            self.jobs.resume()

    def play_song(self, song_id: int, singer: str = "") -> bool:
        """Carga una canción (aunque no sea la elegida en la biblioteca) y empieza desde el principio."""
        song = self.library.get(song_id)
        if song is None:
            return False
        self.player.stop()
        self._unload()
        self.current_song = song
        if not self._load_current():
            return False
        self.now_singer = singer
        self._singer_song = song.id if singer else None
        self._history_done = None
        self._apply_singer_key(song)
        self.turns_panel.set_now(f"Ahora canta {singer}: {song.display_name}" if singer
                                 else f"Sonando: {song.display_name}")
        self._update_detail()
        self.toggle_play()
        return True

    def sing_selected(self) -> None:
        ids = self.target_ids() or ([self.current_song.id] if self.current_song else [])
        if not ids:
            self.statusBar().showMessage("Elige primero una canción de la biblioteca.", 6000)
            return
        if len(ids) > 1:  # varias marcadas: la primera ahora y el resto a los turnos
            for sid in ids[1:]:
                self.turns.add(sid, "")
            self.turns_panel.refresh()
        self.open_karaoke()
        self.play_song(ids[0])

    def ask_singer(self, title: str) -> tuple[str, bool]:
        names = self.profiles.names()
        names += [n for n in self.turns.singers if self.profiles.find(n) is None]
        dlg = QInputDialog(self)
        dlg.setWindowTitle("Añadir a turnos")
        dlg.setLabelText(f"¿Quién canta {title}?\n(puedes dejarlo vacío)")
        dlg.setComboBoxEditable(True)
        dlg.setComboBoxItems([""] + names)
        dlg.setTextValue("")
        dlg.setOkButtonText("Añadir")
        dlg.setCancelButtonText("Cancelar")
        ok = dlg.exec() == QDialog.Accepted
        return dlg.textValue().strip(), ok

    def add_turns_selected(self) -> None:
        ids = self.target_ids() or ([self.current_song.id] if self.current_song else [])
        if not ids:
            self.statusBar().showMessage("Elige primero una canción de la biblioteca.", 6000)
            return
        song = self.library.get(ids[0])
        what = f"«{song.title}»" if len(ids) == 1 and song else f"estas {len(ids)} canciones"
        singer, ok = self.ask_singer(what)
        if not ok:
            return
        singer = self.singer_name(singer)
        for sid in ids:
            self.turns.add(sid, singer)
        self._turns_changed()
        self.statusBar().showMessage(
            f"Añadido a los turnos{(' para ' + singer) if singer else ''}: {len(self.turns)} en la lista.", 6000)

    # ---- perfiles de cantante (0.13) ------------------------------------------------
    def singer_name(self, name: str, guest: str = "") -> str:
        """Nombre con el que queda apuntado: el de su perfil («lucia» -> «Lucía»), creándolo si hace falta."""
        name = " ".join(str(name or "").split())
        if not name:
            return ""
        prof = self.profiles.resolve(name, guest, create=bool(self.settings.profiles_auto))
        if prof is not None:
            self._avatars.pop(prof.name, None)
            return prof.name
        return name

    def singer_profile(self):
        return self.profiles.find(self.now_singer) if self.now_singer else None

    def avatar_emoji(self, name: str) -> str:
        prof = self.profiles.find(name) if name else None
        return prof.avatar if prof is not None else ""

    def avatar(self, name: str):
        """(emoji, color, foto o None) del perfil de `name` para la tele; None si no tiene perfil."""
        if name in self._avatars:
            return self._avatars[name]
        prof = self.profiles.find(name) if name else None
        info = None
        if prof is not None:
            path = self.profiles.photo_path(prof)
            photo = QImage(str(path)) if path is not None else None
            info = (prof.avatar, prof.color, photo if photo is not None and not photo.isNull() else None)
        if len(self._avatars) > 100:
            self._avatars.clear()
        self._avatars[name] = info
        return info

    def _apply_singer_key(self, song) -> None:
        """Al empezar un turno: el tono preferido de quien canta (si tiene uno para esta canción)."""
        prof = self.singer_profile()
        if prof is None or not self.settings.profile_keys:
            return
        semis = prof.key_for(song.id)
        tempo, current = self.tone_target()
        if semis is None or semis == current:
            return
        msg = self.set_tone(tempo, semis, save=False)
        if self.karaoke is not None and self.karaoke.isVisible():
            self.karaoke.show_osd(f"Tono de {prof.name}: {msg}", 2.5)

    def _record_history(self) -> None:
        """Al acabar una canción con alguien cantando: se apunta en su perfil (con su nota, si la hubo)."""
        p = self.player
        finished = bool(p.length) and p.position >= p.length and not p.playing
        sid = self.loaded_id
        if not finished or sid is None or self._history_done == sid:
            return
        self._history_done = sid
        semis = int(p.semitones)
        scored = {}
        for res in self.singing.results or []:
            if res.singer:
                scored[res.singer] = res.rating.score
        names = list(scored) or ([self.now_singer] if self.now_singer else [])
        for name in names:
            if self.profiles.record(name, sid, scored.get(name), semis) is not None:
                self._avatars.pop(name, None)

    def open_profiles(self) -> None:
        dlg = ProfilesDialog(self.profiles, song_label=self.song_label, parent=self, select=self.now_singer)
        dlg.changed.connect(self._profiles_changed)
        dlg.exec()
        self._profiles_changed()

    def _profiles_changed(self) -> None:
        self._avatars.clear()
        self.turns_panel.refresh()
        self.turns_page.refresh()
        self._publish_party()

    def set_mic_monitor(self, on: bool) -> None:
        """Oírse o no por los altavoces (tecla R de la pantalla de karaoke)."""
        self.player.mic_monitor = bool(on)
        self.settings.mic_monitor = bool(on)
        self.settings.save()
        box = getattr(self.mic_panel, "monitor", None)
        if box is not None:
            box.blockSignals(True)
            box.setChecked(bool(on))
            box.blockSignals(False)

    def start_next_turn(self) -> None:
        while True:
            turn = self.turns.pop_next()
            if turn is None:
                self._turns_changed()
                return
            if self.library.get(turn.song_id) is not None:
                break
        self._turns_changed()
        self.open_karaoke()
        self.play_song(turn.song_id, turn.singer)

    def _turns_changed(self) -> None:
        self.turns_panel.refresh()
        self.update_turns_badge()
        self._publish_party()

    def update_turns_badge(self) -> None:
        n, asks = len(self.turns), self.requests.list.count(WAITING)
        self.nav_turns.setText("Turnos" + (f"   {n}" if n else "") + (f"   ({asks} pedidas)" if asks > 1 else
                                                                         "   (1 pedida)" if asks else ""))

    # ---- modo fiesta (0.12) -------------------------------------------------------
    def party_running(self) -> bool:
        return self.party_server is not None and self.party_server.running

    def party_error(self) -> str:
        return self.party_server.error if self.party_server is not None else ""

    def party_remote_on(self) -> bool:
        return self.party_tunnel is not None

    def party_remote_status(self) -> str:
        """Texto para Ajustes y el panel de Turnos sobre la conexión por internet."""
        t = self.party_tunnel
        if t is None:
            return ""
        return {tunnel.DOWNLOADING: "Preparando la conexión por internet (descarga única de unos 60 MB)…",
                tunnel.STARTING: "Abriendo la conexión por internet…",
                tunnel.READY: "Por internet: no hace falta la wifi de casa.",
                tunnel.ERROR: t.error or "No se pudo abrir la conexión por internet.",
                }.get(t.state, "")

    def party_url(self, local: bool = False) -> str:
        if not self.party_running():
            return ""
        if local:
            return self.party_server.url("127.0.0.1")
        if self.party_tunnel is not None and self.party_tunnel.ready:
            return self.party_server.public_url(self.party_tunnel.url)
        ips = party.lan_ips()
        ip = self.settings.party_ip if self.settings.party_ip in ips else (ips[0] if ips else "127.0.0.1")
        return self.party_server.url(ip)

    def party_qr(self) -> tuple[list | None, str]:
        """(módulos del QR, dirección) para la pantalla de karaoke; (None, "") si está apagado."""
        url = self.party_url()
        if not url:
            return None, ""
        if self._party_qr_cache is None or self._party_qr_cache[0] != url:
            try:
                self._party_qr_cache = (url, party.qr_matrix(url))
            except Exception:  # sin segno: se ve la dirección pero no el código
                self._party_qr_cache = (url, None)
        return self._party_qr_cache[1], url

    def set_party(self, on: bool, ask_firewall: bool = True) -> None:
        s = self.settings
        if on:
            if self.party_server is None:
                self.party_server = party.PartyServer(self.party_state, int(s.party_port or party.DEFAULT_PORT),
                                                      hours=int(s.party_hours))
            # Por internet no hace falta tocar el firewall (la conexión sale de este equipo)
            if ask_firewall and not s.party_remote and party.firewall_rule_exists() is False:
                answer = QMessageBox.question(
                    self, "Modo fiesta",
                    "Para que los móviles puedan entrar, el firewall de Windows tiene que dejar pasar la "
                    "conexión desde tu red de casa.\n\n¿Lo permito ahora? Windows te pedirá permiso de "
                    "administrador una sola vez.")
                if answer == QMessageBox.Yes:
                    party.allow_in_firewall(int(s.party_port or party.DEFAULT_PORT))
            if not self.party_server.running:
                self.party_server.new_token(int(s.party_hours))  # cada fiesta, un código nuevo
            if not self.party_server.start():
                QMessageBox.warning(self, "Modo fiesta", self.party_server.error)
                on = False
            else:
                self._publish_catalog()
                self.requests.publish()
                self._set_party_remote(bool(s.party_remote))
                self.party_settings_changed()
        else:
            self._set_party_remote(False)
            if self.party_server is not None:
                self.party_server.stop()
        s.party_enabled = on
        s.save()
        self._refresh_party_views()
        if on:
            self.statusBar().showMessage("Modo fiesta: los móviles entran escaneando el código QR", 10000)

    def _set_party_remote(self, on: bool) -> None:
        """Enciende o apaga el túnel de internet (solo con el modo fiesta encendido)."""
        if on and self.party_running():
            if self.party_tunnel is None or self.party_tunnel.port != self.party_server.port:
                if self.party_tunnel is not None:
                    self.party_tunnel.stop()
                self.party_tunnel = tunnel.Tunnel(self.party_server.port)
                self.party_tunnel.start()
        elif self.party_tunnel is not None:
            self.party_tunnel.stop()
            self.party_tunnel = None

    def set_party_remote(self, on: bool) -> None:
        self.settings.party_remote = bool(on)
        self.settings.save()
        self._set_party_remote(bool(on))
        self._refresh_party_views()

    def renew_party_code(self) -> None:
        """Código nuevo para el QR: los móviles que ya entraron tienen que volver a escanear."""
        if self.party_server is not None:
            self.party_server.new_token(int(self.settings.party_hours))
        self._refresh_party_views()

    def _refresh_party_views(self) -> None:
        on = self.party_running()
        self.party_box.set_state(on, self.party_url(), remote=self.party_remote_status())
        if self._party_dialog is not None:
            self._party_dialog.refresh()
        self.turns_page.refresh()

    def open_party_dialog(self):
        """QR en grande y opciones del modo fiesta: Ajustes > Modo fiesta."""
        self.open_settings("fiesta")
        return self._party_dialog

    def party_settings_changed(self) -> None:
        self._publish_party()
        if self.party_running():
            self._refresh_party_views()

    def _publish_catalog(self) -> None:
        """Las canciones listas para cantar (lo que se puede buscar desde el móvil)."""
        if not self.party_running():
            return
        songs = [party.CatalogSong(s.id, s.title, s.artist or "", s.duration or 0.0)
                 for s in self.library.all_songs() if self._is_analyzed(s)]
        self.party_state.set_catalog(songs)
        self._party_labels = {}

    def _party_label(self, song_id: int) -> str:
        if song_id not in self._party_labels:
            song = self.library.get(song_id)
            self._party_labels[song_id] = (f"{song.title} ({song.artist})" if song and song.artist
                                           else song.title if song else "(canción borrada)")
        return self._party_labels[song_id]

    def _publish_party(self) -> None:
        if not self.party_running():
            return
        song = self.loaded_song()
        now = ({"cantante": self.now_singer, "cancion": self._party_label(song.id)}
               if song is not None and self.player.playing else None)
        turns = [{"uid": t.uid, "cantante": t.singer, "cancion": self._party_label(t.song_id), "guest": t.guest,
                  "avatar": self.avatar_emoji(t.singer)} for t in self.turns.turns]
        if now is not None:
            now["avatar"] = self.avatar_emoji(self.now_singer)
        s = self.settings
        singers = [{"nombre": p.name, "avatar": p.avatar, "guests": list(p.guests)}
                   for p in (self.profiles.find(n) for n in self.profiles.names()[:40])]
        self.party_state.publish(now, turns, open_=bool(s.party_open), max_per_guest=int(s.party_max_turns),
                                 singers=singers)

    def _party_tick(self) -> None:
        if not self.party_running():
            return
        if self.party_server.expired:  # el código caducó: uno nuevo (el QR de la tele cambia solo)
            self.renew_party_code()
        t = self.party_tunnel
        if t is not None:
            t.poll()
            if t.changed_at != self._tunnel_seen:  # cambió la conexión por internet: QR y textos
                self._tunnel_seen = t.changed_at
                self._refresh_party_views()
        changed = False
        for req in self.party_state.take_requests():
            if req.kind == "add" and self.library.get(req.song_id) is not None:
                req.singer = self.singer_name(req.singer, req.guest)
                self.turns.add(req.song_id, req.singer, guest=req.guest)
                self.statusBar().showMessage(f"Desde el móvil: {req.singer} se apunta a "
                                             f"{self._party_label(req.song_id)}", 8000)
                changed = True
            elif req.kind == "remove":
                changed = self.turns.remove_uid(req.uid, req.guest) or changed
            else:
                self.requests.handle(req)
        if changed:
            self._turns_changed()  # también publica
            return
        self._party_ticks += 1
        if self._party_ticks % 5 == 0:  # cada medio segundo: lo que suena y la cola
            self._publish_party()

    # ---- señales de la cola ----------------------------------------------
    def _on_progress(self, song_id: int, kind: str, frac: float, msg: str) -> None:
        col = 3 if kind == SEPARATE else 4
        store = self.progress_by_song if kind == SEPARATE else self.lyrics_progress
        store[song_id] = (frac, msg)
        self.queue_panel.set_progress(song_id, kind, frac, msg)
        self._update_prep_status()
        label = "Separando…" if kind == SEPARATE else "Sincronizando…"
        text = f"{label} {int(frac * 100)} %"
        # Llega muchas veces por segundo: se recuerda en qué fila está la canción
        rows = self.__dict__.setdefault("_progress_rows", {})
        row = rows.get(song_id)
        item = self.table.item(row, col) if row is not None else None
        if item is None or item.data(Qt.UserRole) != song_id:
            item = None
            for r in range(self.table.rowCount()):
                it = self.table.item(r, col)
                if it and it.data(Qt.UserRole) == song_id:
                    rows[song_id], item = r, it
                    break
        if item is not None and item.text() != text:
            item.setText(text)
        if self.current_song and self.current_song.id == song_id:
            self.song_status.setText(msg)
            self.job_bar.setValue(int(frac * 1000))
            self.job_bar.show()

    def _on_slow_notice(self, song_id: int, msg: str) -> None:
        """La letra de una canción va por el camino lento: avisar aunque no esté seleccionada."""
        song = self.library.get(song_id)
        name = f"«{song.title}»: " if song and song.title else ""
        self.statusBar().showMessage(name + msg, 20000)

    def _on_status_changed(self, song_id: int) -> None:
        pending_delete = self.__dict__.get("_delete_after", set())
        if song_id in pending_delete and self.jobs.current != song_id:
            pending_delete.discard(song_id)
            self.jobs.cancel(song_id)  # por si al terminar dejó la letra en cola
            self.library.delete(song_id)
        song = self.library.get(song_id)
        if song and song.status != lib.SEPARATING:
            self.progress_by_song.pop(song_id, None)
        if song and song.lyrics_status != lib.LYR_WORKING:
            self.lyrics_progress.pop(song_id, None)
        if (self.loaded_id == song_id and not self.player.playing
                and song and "original" in self.player.tracks and song.has_stems()):
            self._unload()  # recargar con las pistas nuevas
        self.lyrics_version += 1
        if song is None or not self.refresh_song(song):
            self.refresh()
        self.turns_panel.refresh()
        self.prep_page.refresh()

    def _queue_changed(self) -> None:
        self._update_prep_status()
        # Actualizar la posición en cola de la columna Pistas sin reconstruir la tabla
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 3)
            if not item or not item.text().startswith("En cola"):
                continue
            song = self.library.get(item.data(Qt.UserRole))
            if song and song.status == lib.QUEUED:
                item.setText(self._status_text(song))

    def _update_prep_status(self) -> None:
        """Menú «Preparación»: cuántas quedan, y el aviso de abajo con lo que está en marcha."""
        n = len(self.jobs.pending_songs()) + (1 if self.jobs.current_job else 0)
        paused = self.jobs.paused
        self.nav_prep.setText(f"Preparación   {n}" if n else "Preparación")
        if not n:
            self.prep_card.hide()
            self.prep_mini.hide()
            return
        current = self.jobs.current_job
        song = self.library.get(current[1]) if current else None
        frac = self.jobs.overall_progress() or 0.0
        if paused:
            first = "Preparación en pausa"
        elif song is not None:
            first = f"Preparando «{song.title}»"
        else:
            first = "Preparando…"
        left = self.jobs.remaining_seconds() if not paused else 0
        from .folders import fmt_eta

        second = f"{n} en cola" + (f" · faltan {fmt_eta(left)}" if left else "")
        self.prep_card.setText(f"{first}\n{second}")
        self.prep_card.setAccessibleName(f"{first}. {second}. Ver la preparación")
        self.prep_mini.setValue(int(frac * 1000))
        self.prep_card.show()
        self.prep_mini.show()
        if self.pages.currentIndex() == self.PAGE_PREP:
            self.prep_page.refresh()

    def _on_failed(self, song_id: int, kind: str, message: str) -> None:
        song = self.library.get(song_id)
        name = song.display_name if song else f"#{song_id}"
        what = "separar" if kind == SEPARATE else "sincronizar la letra de"
        self.statusBar().showMessage(f"No se pudo {what} {name}: {message}", 15000)

    # ---- arrastrar y soltar ----------------------------------------------
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        # Una carpeta soltada pasa a ser carpeta de música (sin copiar nada); los archivos se importan
        for folder in [p for p in paths if p.is_dir()]:
            self.add_music_folder(folder)
        self.import_files([p for p in paths if not p.is_dir()])

    def closeEvent(self, event):
        self.timer.stop()
        if self.party_tunnel is not None:
            self.party_tunnel.stop()
        if self.party_server is not None:
            self.party_server.stop()
        self.bgm.stop()
        if self.karaoke is not None:
            self.karaoke.close()
        self.player.stop()
        self.scanner.stop()
        self.requests.shutdown()
        self.jobs.shutdown()
        super().closeEvent(event)


class LoudnessWorker:
    """Mide en segundo plano el volumen (LUFS) de las canciones que aún no lo tienen."""

    def __init__(self, library: lib.Library, window: "MainWindow"):
        import queue
        import threading

        self.library = library
        self.window = window
        self._queue: "queue.Queue[int]" = queue.Queue()
        self._pending: set[int] = set()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True, name="sonoridad")
        self._thread.start()
        self._done: list[int] = []
        self._timer = QTimer(window)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._deliver)
        self._timer.start()

    def request(self, song_id: int, front: bool = False) -> None:
        with self._lock:
            if song_id in self._pending:
                return
            self._pending.add(song_id)
        self._queue.put(song_id)

    def measure_missing(self) -> None:
        try:
            songs = self.library.all_songs()
        except Exception:
            return
        for song in songs:
            if not song.loudness and song.has_stems():
                self.request(song.id)

    def _run(self) -> None:
        from .. import loudness

        import time

        while True:
            song_id = self._queue.get()
            # mientras suena otra canción no se mide (no quitar CPU al audio en directo)
            while self.window.player.playing and song_id != self.window.loaded_id:
                time.sleep(1.0)
            try:
                song = self.library.get(song_id)
                if song is not None and not song.loudness:
                    value = loudness.measure_song(song)
                    self.library.update(song_id, loudness=round(value, 2))
                    with self._lock:
                        self._done.append(song_id)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._pending.discard(song_id)

    def _deliver(self) -> None:
        with self._lock:
            done, self._done = self._done, []
        for song_id in done:
            try:
                self.window._loudness_measured(song_id)
            except Exception:  # la biblioteca ya se cerró (al salir)
                pass
