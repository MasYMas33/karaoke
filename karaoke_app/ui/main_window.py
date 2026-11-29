"""Ventana principal: biblioteca, cola de trabajos, letra y reproductor de prueba."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from .. import config
from .. import library as lib
from ..engine_setup import EngineInstallDialog, engine_installed
from ..jobs import SEPARATE, JobQueue
from ..updater import UpdateChecker, UpdateDialog
from .. import __version__
from ..player import MultitrackPlayer, output_devices
from ..separation import device_description
from .folders import FolderScanner, FoldersDialog, QueuePanel
from .lyrics_ui import LyricsPanel


def fmt_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


class StemStrip(QWidget):
    """Canal del mezclador: volumen, silencio y solo."""

    def __init__(self, name: str, player: MultitrackPlayer, on_change, parent=None):
        super().__init__(parent)
        self.name = name
        self.player = player
        self.on_change = on_change
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)

        self.title = QLabel(config.STEM_LABELS.get(name, name.capitalize()))
        self.title.setAlignment(Qt.AlignCenter)
        self.title.setObjectName("stemTitle")
        self.value = QLabel("100 %")
        self.value.setAlignment(Qt.AlignCenter)

        self.slider = QSlider(Qt.Vertical)
        self.slider.setRange(0, 150)
        self.slider.setValue(100)
        self.slider.setMinimumHeight(140)
        self.slider.setToolTip(f"Volumen de {self.title.text()}")
        self.slider.valueChanged.connect(self._gain_changed)

        self.mute = QPushButton("Silenciar")
        self.mute.setCheckable(True)
        self.mute.toggled.connect(lambda on: (player.set_mute(name, on), self.on_change()))
        self.solo = QPushButton("Solo")
        self.solo.setCheckable(True)
        self.solo.toggled.connect(lambda on: player.set_solo(name, on))

        layout.addWidget(self.title)
        layout.addWidget(self.slider, 1, Qt.AlignHCenter)
        layout.addWidget(self.value)
        layout.addWidget(self.mute)
        layout.addWidget(self.solo)

    def set_gain(self, gain: float) -> None:
        self.slider.setValue(int(round(gain * 100)))

    def _gain_changed(self, value: int) -> None:
        self.value.setText(f"{value} %")
        self.player.set_gain(self.name, value / 100.0)
        self.on_change()


class SettingsDialog(QDialog):
    def __init__(self, settings: config.Settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Ajustes")
        self.settings = settings
        form = QFormLayout(self)

        self.mode = QComboBox()
        for key, label in config.SEPARATION_MODES.items():
            self.mode.addItem(label, key)
        self.mode.setCurrentIndex(max(0, self.mode.findData(settings.separation_mode)))
        form.addRow("Separación de la voz", self.mode)

        self.model = QComboBox()
        for key, label in config.DEMUCS_MODELS.items():
            self.model.addItem(label, key)
        self.model.setCurrentIndex(max(0, self.model.findData(settings.demucs_model)))
        form.addRow("Batería, bajo y otros", self.model)
        note = QLabel("Los cambios se aplican a las canciones que separes a partir de ahora. "
                      "Para rehacer una ya separada, selecciónala y pulsa “Separar pistas”.")
        note.setWordWrap(True)
        form.addRow("", note)

        self.device = QComboBox()
        for key, label in (("auto", "Automático (GPU si hay)"), ("cuda", "GPU NVIDIA"), ("cpu", "CPU")):
            self.device.addItem(label, key)
        self.device.setCurrentIndex(max(0, self.device.findData(settings.device)))
        form.addRow("Procesar con", self.device)
        form.addRow("", QLabel(device_description(settings.device) if engine_installed()
                               else "Motor de IA sin descargar"))
        if not engine_installed():
            btn = QPushButton("Descargar motor de IA…")
            btn.clicked.connect(lambda: (self.done(2)))
            form.addRow("", btn)

        self.auto_lyrics = QCheckBox("Buscar y sincronizar la letra al terminar de separar")
        self.auto_lyrics.setChecked(settings.auto_lyrics)
        self.search_online = QCheckBox("Buscar la letra en internet (LRCLIB, lyrics.ovh)")
        self.search_online.setChecked(settings.search_online)
        self.auto_transcribe = QCheckBox("Si no aparece, transcribirla de la voz con Whisper")
        self.auto_transcribe.setChecked(settings.auto_transcribe)
        self.verify_lyrics = QCheckBox("Comprobar la letra con lo que se canta y quedarse con la que cuadra")
        self.verify_lyrics.setChecked(settings.verify_lyrics)
        self.whisper = QComboBox()
        from ..alignment import WHISPER_LABELS

        for key, label in WHISPER_LABELS.items():
            self.whisper.addItem(label, key)
        self.whisper.setCurrentIndex(max(0, self.whisper.findData(settings.whisper_model)))
        form.addRow("Letra", self.auto_lyrics)
        form.addRow("", self.search_online)
        form.addRow("", self.auto_transcribe)
        form.addRow("", self.verify_lyrics)
        form.addRow("Reconocer la voz", self.whisper)

        buttons = QDialogButtonBox()
        buttons.addButton("Guardar", QDialogButtonBox.AcceptRole)
        buttons.addButton("Cancelar", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def apply(self) -> None:
        self.settings.separation_mode = self.mode.currentData()
        self.settings.demucs_model = self.model.currentData()
        self.settings.device = self.device.currentData()
        self.settings.auto_lyrics = self.auto_lyrics.isChecked()
        self.settings.search_online = self.search_online.isChecked()
        self.settings.auto_transcribe = self.auto_transcribe.isChecked()
        self.settings.verify_lyrics = self.verify_lyrics.isChecked()
        self.settings.whisper_model = self.whisper.currentData()
        self.settings.save()


class MainWindow(QMainWindow):
    COLS = ["Título", "Artista", "Duración", "Pistas", "Letra"]

    def __init__(self, library: lib.Library, settings: config.Settings, jobs: JobQueue):
        super().__init__()
        self.library = library
        self.settings = settings
        self.jobs = jobs
        self.player = MultitrackPlayer()
        self.player.device_label = settings.output_device
        self.current_song: lib.Song | None = None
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

        jobs.queue_changed.connect(self._queue_changed)
        self.scanner = FolderScanner(library)
        self.scanner.progress.connect(self._scan_progress)
        self.scanner.finished.connect(self._scan_finished)

        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

        self.refresh()
        if self.settings.music_folders:
            QTimer.singleShot(500, self.scan_music_folders)

    # ---- construcción ----------------------------------------------------
    def _build_toolbar(self) -> None:
        tb = QToolBar("Principal")
        tb.setMovable(False)
        self.addToolBar(tb)

        self.act_import = QAction("Importar canciones…", self)
        self.act_import.setShortcut(QKeySequence.Open)
        self.act_import.triggered.connect(self.import_dialog)
        tb.addAction(self.act_import)

        self.act_folders = QAction("Carpetas de música…", self)
        self.act_folders.setToolTip("Elige carpetas para que sus canciones aparezcan en la biblioteca")
        self.act_folders.triggered.connect(self.open_folders)
        tb.addAction(self.act_folders)
        tb.addSeparator()

        self.act_analyze = QAction("Analizar", self)
        self.act_analyze.setToolTip("Pone las canciones seleccionadas al final de la cola: "
                                    "separa las pistas y sincroniza la letra")
        self.act_analyze.setShortcut(QKeySequence("Ctrl+Return"))
        self.act_analyze.triggered.connect(self.analyze_selected)
        tb.addAction(self.act_analyze)

        self.act_analyze_next = QAction("Analizar a continuación", self)
        self.act_analyze_next.setToolTip("Pone las canciones seleccionadas las primeras de la cola")
        self.act_analyze_next.triggered.connect(lambda: self.analyze_selected(first=True))

        self.act_analyze_all = QAction("Analizar todo lo pendiente", self)
        self.act_analyze_all.setToolTip("Pone en cola todas las canciones sin analizar, en el orden de la tabla")
        self.act_analyze_all.triggered.connect(self.analyze_pending)
        tb.addAction(self.act_analyze_all)

        self.act_separate = QAction("Separar pistas", self)
        self.act_separate.setToolTip("Separa voz, batería, bajo y otros con IA (Demucs)")
        self.act_separate.triggered.connect(self.separate_selected)

        self.act_lyrics = QAction("Sincronizar letra", self)
        self.act_lyrics.setToolTip("Busca la letra si falta y la sincroniza palabra a palabra con la voz")
        self.act_lyrics.triggered.connect(self.lyrics_selected)

        self.act_cancel = QAction("Cancelar", self)
        self.act_cancel.triggered.connect(self.cancel_selected)
        tb.addAction(self.act_cancel)

        self.act_delete = QAction("Borrar de la biblioteca", self)
        self.act_delete.setShortcut(QKeySequence.Delete)
        self.act_delete.triggered.connect(self.delete_selected)
        tb.addAction(self.act_delete)

        tb.addSeparator()
        self.act_settings = QAction("Ajustes…", self)
        self.act_settings.triggered.connect(self.open_settings)
        tb.addAction(self.act_settings)

        self.act_update = QAction("Buscar actualizaciones", self)
        self.act_update.triggered.connect(lambda: self.check_updates(manual=True))
        tb.addAction(self.act_update)

        spacer = QWidget()
        spacer.setSizePolicy(spacer.sizePolicy().horizontalPolicy().Expanding,
                             spacer.sizePolicy().verticalPolicy())
        tb.addWidget(spacer)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar título, artista o álbum")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(320)
        self.search.textChanged.connect(self.refresh)
        self.status_filter = QComboBox()
        for key, label in (("", "Todas"), ("pending", "Sin analizar"), ("queued", "En cola"),
                           ("ready", "Listas para cantar"), ("error", "Con errores")):
            self.status_filter.addItem(label, key)
        self.status_filter.setToolTip("Mostrar solo algunas canciones")
        self.status_filter.currentIndexChanged.connect(self.refresh)
        tb.addWidget(self.status_filter)
        tb.addWidget(self.search)

    def _build_body(self) -> None:
        splitter = QSplitter()

        # Biblioteca
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(8, 8, 8, 8)
        self.empty_hint = QLabel(
            "La biblioteca está vacía.\nPulsa “Carpetas de música…” para elegir dónde tienes tus canciones,\n"
            "o arrastra aquí archivos MP3 o FLAC."
        )
        self.empty_hint.setAlignment(Qt.AlignCenter)
        self.empty_hint.setObjectName("hint")
        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setSortingEnabled(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_selection)
        self.table.doubleClicked.connect(lambda _i: self._play_selected())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        lv.addWidget(self.empty_hint)
        lv.addWidget(self.table, 1)
        self.queue_panel = QueuePanel(self.library, self.jobs)
        lv.addWidget(self.queue_panel)
        splitter.addWidget(left)

        # Detalle y reproductor
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(12, 8, 12, 8)
        self.song_title = QLabel("Elige una canción")
        self.song_title.setObjectName("songTitle")
        self.song_title.setWordWrap(True)
        self.song_status = QLabel("")
        self.song_status.setWordWrap(True)
        self.job_bar = QProgressBar()
        self.job_bar.setRange(0, 1000)
        self.job_bar.setTextVisible(False)
        self.job_bar.hide()
        self.btn_separate = QPushButton("Separar pistas")
        self.btn_separate.clicked.connect(self.separate_selected)
        rv.addWidget(self.song_title)
        rv.addWidget(self.song_status)
        rv.addWidget(self.job_bar)
        rv.addWidget(self.btn_separate, 0, Qt.AlignLeft)

        mixer = QHBoxLayout()
        self.strips: dict[str, StemStrip] = {}
        for name in config.STEM_NAMES:
            strip = StemStrip(name, self.player, self._save_volumes)
            self.strips[name] = strip
            mixer.addWidget(strip)
        self.mixer_box = QWidget()
        self.mixer_box.setLayout(mixer)

        self.lyrics_panel = LyricsPanel(self.library)
        self.lyrics_panel.player = self.player
        self.lyrics_panel.load_player = self._load_current
        self.lyrics_panel.request_sync.connect(self._sync_current)
        self.lyrics_panel.lyrics_changed.connect(self.refresh)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.lyrics_panel, "Letra")
        self.tabs.addTab(self.mixer_box, "Mezclador")
        rv.addWidget(self.tabs, 1)

        transport = QHBoxLayout()
        self.btn_play = QPushButton("Reproducir")
        self.btn_play.setShortcut(Qt.Key_Space)
        self.btn_play.clicked.connect(self._toggle_play)
        self.pos_slider = QSlider(Qt.Horizontal)
        self.pos_slider.setRange(0, 1000)
        self.pos_slider.sliderReleased.connect(self._seek)
        self.time_label = QLabel("0:00 / 0:00")
        transport.addWidget(self.btn_play)
        transport.addWidget(self.pos_slider, 1)
        transport.addWidget(self.time_label)
        rv.addLayout(transport)

        out_row = QHBoxLayout()
        out_row.addWidget(QLabel("Salida de audio"))
        self.out_combo = QComboBox()
        self.out_combo.addItem("Predeterminada de Windows", "")
        for dev in output_devices():
            self.out_combo.addItem(dev.label, dev.label)
        idx = self.out_combo.findData(self.settings.output_device)
        self.out_combo.setCurrentIndex(max(0, idx))
        self.out_combo.currentIndexChanged.connect(self._device_changed)
        out_row.addWidget(self.out_combo, 1)
        rv.addLayout(out_row)

        splitter.addWidget(right)
        splitter.setSizes([700, 500])
        self.setCentralWidget(splitter)
        self._update_detail()

    # ---- biblioteca ------------------------------------------------------
    def refresh(self) -> None:
        selected = self.selected_ids()
        songs = [s for s in self.library.all_songs(self.search.text().strip()) if self._passes_filter(s)]
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(songs))
        for row, song in enumerate(songs):
            values = [song.title, song.artist, fmt_time(song.duration), self._status_text(song),
                      self._lyrics_text(song)]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.UserRole, song.id)
                if col == 2:
                    item.setData(Qt.UserRole + 1, song.duration)
                if col == 3 and song.status == lib.ERROR:
                    item.setToolTip(song.error)
                if col == 4 and song.lyrics_error:
                    item.setToolTip(song.lyrics_error)
                self.table.setItem(row, col, item)
        self.table.setSortingEnabled(True)
        has_any = bool(songs) or bool(self.search.text()) or bool(self.status_filter.currentData())
        self.empty_hint.setVisible(not has_any)
        self.table.setVisible(has_any)
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).data(Qt.UserRole) in selected:
                self.table.selectRow(row)
        self._update_detail()

    def _passes_filter(self, song: lib.Song) -> bool:
        key = self.status_filter.currentData()
        if not key:
            return True
        if key == "queued":
            return self.jobs.is_busy(song.id)
        if key == "ready":
            return song.has_stems() and song.lyrics_status == lib.LYR_SYNCED
        if key == "error":
            return song.status == lib.ERROR or song.lyrics_status == lib.LYR_ERROR
        return self._needs_analysis(song) and not self.jobs.is_busy(song.id)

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

    def _table_menu(self, pos) -> None:
        if not self.selected_ids():
            return
        menu = QMenu(self)
        for act in (self.act_analyze, self.act_analyze_next, None, self.act_separate, self.act_lyrics,
                    self.act_cancel, None, self.act_delete):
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
        ids = self.selected_ids()
        if not ids:
            self.statusBar().showMessage("Selecciona primero las canciones que quieres analizar.", 6000)
            return
        n = self.analyze_songs(ids, first=first)
        if n == 0:
            self.statusBar().showMessage("Esas canciones ya están analizadas (pistas y letra sincronizada).", 6000)

    def analyze_pending(self) -> None:
        ids = [self.table.item(r, 0).data(Qt.UserRole) for r in range(self.table.rowCount())]
        ids = [sid for sid in ids if (s := self.library.get(sid)) and self._needs_analysis(s)
               and s.status != lib.ERROR]
        n = self.analyze_songs(ids)
        self.statusBar().showMessage(f"{n} canción(es) añadida(s) a la cola." if n
                                     else "No hay canciones pendientes de analizar.", 8000)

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
        self.refresh()
        if added:
            self.statusBar().showMessage(
                f"{len(added)} canción(es) nueva(s) en la biblioteca. Selecciónalas y pulsa “Analizar” "
                "(o “Analizar todo lo pendiente”).", 15000)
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
        self.refresh()
        if imported:
            self.statusBar().showMessage(f"{imported} canción(es) importada(s). Separando pistas en segundo plano…", 8000)
        if errors:
            QMessageBox.warning(self, "Algunos archivos no se importaron", "\n".join(errors[:20]))

    def separate_selected(self) -> None:
        for sid in self.selected_ids():
            song = self.library.get(sid)
            if song and song.status not in (lib.QUEUED, lib.SEPARATING):
                self.jobs.enqueue_separation(sid)
        self.refresh()

    def lyrics_selected(self) -> None:
        for sid in self.selected_ids():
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
        for sid in self.selected_ids():
            self.jobs.cancel(sid)
        self.refresh()

    def delete_selected(self) -> None:
        ids = self.selected_ids()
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
            if self.current_song and self.current_song.id == sid:
                self.player.unload()
                self.current_song = None
            if sid != self.jobs.current:
                self.library.delete(sid)
        self.refresh()

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self)
        result = dlg.exec()
        if result == 2:
            self.offer_engine_install()
        elif result:
            dlg.apply()
            self._update_engine_status()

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
            self.statusBar().showMessage(f"Separación: {device_description(self.settings.device)}")
        else:
            self.statusBar().showMessage("Falta el motor de IA: ve a Ajustes > Descargar motor de IA")

    # ---- detalle y reproductor ------------------------------------------
    def _on_selection(self) -> None:
        ids = self.selected_ids()
        song = self.library.get(ids[0]) if ids else None
        if (song and self.current_song and song.id == self.current_song.id):
            self.current_song = song
        else:
            self.player.unload()
            self.current_song = song
            self.btn_play.setText("Reproducir")
        self._update_detail()

    def _update_detail(self) -> None:
        song = self.current_song = (self.library.get(self.current_song.id) if self.current_song else None)
        self.lyrics_panel.set_song(song, busy=bool(song and song.lyrics_status in (lib.LYR_QUEUED,
                                                                                  lib.LYR_WORKING)))
        if song is None:
            self.song_title.setText("Elige una canción")
            self.song_status.setText("Selecciona canciones y pulsa “Analizar” para separar las pistas y sincronizar la letra.")
            self.job_bar.hide()
            self.btn_separate.hide()
            self.mixer_box.setEnabled(False)
            self.btn_play.setEnabled(False)
            return
        self.song_title.setText(song.display_name)
        separated = song.status == lib.SEPARATED and song.has_stems()
        busy = song.status in (lib.QUEUED, lib.SEPARATING)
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
        self.btn_separate.setVisible(not separated and not busy)
        self.btn_separate.setText("Reintentar separación" if song.status == lib.ERROR else "Separar pistas")
        self.mixer_box.setEnabled(separated)
        self.btn_play.setEnabled(True)

    def _load_current(self) -> bool:
        song = self.current_song
        if song is None:
            return False
        if self.player.tracks:
            return True
        try:
            if song.has_stems():
                available = song.available_stems()
                self.player.load({n: song.stem_path(n) for n in available})
                for name, strip in self.strips.items():
                    strip.setVisible(name in available)
                    strip.set_gain(self.settings.stem_volumes.get(name, 1.0))
            else:
                self.player.load({"original": song.original_path})
        except Exception as exc:
            QMessageBox.warning(self, "No se pudo cargar la canción", str(exc))
            return False
        return True

    def _play_selected(self) -> None:
        if self._load_current() and not self.player.playing:
            self._toggle_play()

    def _toggle_play(self) -> None:
        if not self._load_current():
            return
        try:
            self.player.toggle()
        except Exception as exc:
            QMessageBox.warning(self, "No se pudo abrir la salida de audio",
                                f"{exc}\n\nPrueba otra salida de audio en la lista.")
        self.btn_play.setText("Pausa" if self.player.playing else "Reproducir")

    def _seek(self) -> None:
        if self.player.length:
            self.player.seek(self.pos_slider.value() / 1000 * self.player.duration)

    def _device_changed(self) -> None:
        label = self.out_combo.currentData()
        self.settings.output_device = label
        self.settings.save()
        try:
            self.player.set_device(label)
        except Exception as exc:
            QMessageBox.warning(self, "No se pudo abrir la salida de audio", str(exc))

    def _save_volumes(self) -> None:
        if self.player.tracks and "original" not in self.player.tracks:
            self.settings.stem_volumes.update(
                {n: s.slider.value() / 100 for n, s in self.strips.items() if n in self.player.tracks})
            self.settings.save()

    def _tick(self) -> None:
        if self.player.length:
            if not self.pos_slider.isSliderDown():
                self.pos_slider.setValue(int(self.player.position / self.player.length * 1000))
            self.time_label.setText(f"{fmt_time(self.player.time)} / {fmt_time(self.player.duration)}")
            self.lyrics_panel.update_time(self.player.time)
        else:
            self.time_label.setText("0:00 / 0:00")
        if not self.player.playing and self.btn_play.text() == "Pausa":
            self.btn_play.setText("Reproducir")

    # ---- señales de la cola ----------------------------------------------
    def _on_progress(self, song_id: int, kind: str, frac: float, msg: str) -> None:
        col = 3 if kind == SEPARATE else 4
        store = self.progress_by_song if kind == SEPARATE else self.lyrics_progress
        store[song_id] = (frac, msg)
        self.queue_panel.set_progress(song_id, kind, frac, msg)
        label = "Separando…" if kind == SEPARATE else "Sincronizando…"
        for row in range(self.table.rowCount()):
            item = self.table.item(row, col)
            if item and item.data(Qt.UserRole) == song_id:
                item.setText(f"{label} {int(frac * 100)} %")
        if self.current_song and self.current_song.id == song_id:
            self.song_status.setText(msg)
            self.job_bar.setValue(int(frac * 1000))
            self.job_bar.show()

    def _on_status_changed(self, song_id: int) -> None:
        song = self.library.get(song_id)
        if song and song.status != lib.SEPARATING:
            self.progress_by_song.pop(song_id, None)
        if song and song.lyrics_status != lib.LYR_WORKING:
            self.lyrics_progress.pop(song_id, None)
        if (self.current_song and self.current_song.id == song_id and not self.player.playing
                and song and "original" in self.player.tracks and song.has_stems()):
            self.player.unload()  # recargar con las pistas nuevas
        self.refresh()

    def _queue_changed(self) -> None:
        # Actualizar la posición en cola de la columna Pistas sin reconstruir la tabla
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 3)
            if not item or not item.text().startswith("En cola"):
                continue
            song = self.library.get(item.data(Qt.UserRole))
            if song and song.status == lib.QUEUED:
                item.setText(self._status_text(song))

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
        self.player.stop()
        self.scanner.stop()
        self.jobs.shutdown()
        super().closeEvent(event)
