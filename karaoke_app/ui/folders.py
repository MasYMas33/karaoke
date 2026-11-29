"""Carpetas de música (la biblioteca se llena sola) y panel de la cola de análisis."""
from __future__ import annotations

import threading
from pathlib import Path

from datetime import datetime, timedelta

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import library as lib
from ..jobs import LYRICS, SEPARATE, TRANSCRIBE, JobQueue


class FolderScanner(QObject):
    """Revisa las carpetas de música en segundo plano y añade las canciones nuevas."""

    progress = Signal(int, int, str)      # hechos, total, nombre
    finished = Signal(list, list)         # ids añadidos, errores

    def __init__(self, library: lib.Library):
        super().__init__()
        self.library = library
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._again: list[Path] | None = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def scan(self, folders: list[Path]) -> None:
        with self._lock:
            if self.running:
                self._again = list(folders)  # se revisa otra vez al terminar
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, args=(list(folders),),
                                            name="karaoke-scan", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self, folders: list[Path]) -> None:
        while True:
            added: list[int] = []
            errors: list[str] = []
            for folder in folders:
                if self._stop.is_set():
                    break
                if not Path(folder).is_dir():
                    errors.append(f"{folder}: la carpeta no existe o no está conectada")
                    continue
                try:
                    ids, errs = self.library.scan_folder(
                        Path(folder), progress=lambda i, n, name: self.progress.emit(i, n, name),
                        cancel=self._stop.is_set)
                except Exception as exc:  # noqa: BLE001 - permisos, disco desconectado…
                    ids, errs = [], [f"{folder}: {exc}"]
                added += ids
                errors += errs
            self.finished.emit(added, errors)
            with self._lock:
                folders, self._again = self._again, None
                if not folders or self._stop.is_set():
                    self._thread = None
                    return


class FoldersDialog(QDialog):
    """Lista de carpetas de música: añadir, quitar y revisar."""

    def __init__(self, folders: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Carpetas de música")
        self.setMinimumWidth(560)
        self.rescan = False
        layout = QVBoxLayout(self)
        info = QLabel(
            "Las canciones MP3 y FLAC de estas carpetas (y sus subcarpetas) aparecen en tu biblioteca. "
            "No se copian ni se mueven: la app las lee desde donde están. Se revisan al abrir la app "
            "y cada vez que pulses “Revisar ahora”.<br><br>"
            "Las canciones nuevas no se analizan solas: selecciónalas y pulsa <b>Analizar</b>, "
            "en el orden que quieras."
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        self.list = QListWidget()
        self.list.setMinimumHeight(140)
        for folder in folders:
            self.list.addItem(folder)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.list)
        self.empty = QLabel("Todavía no has añadido ninguna carpeta.")
        self.empty.setObjectName("hint")
        layout.addWidget(self.empty)

        row = QHBoxLayout()
        self.btn_add = QPushButton("Añadir carpeta…")
        self.btn_add.clicked.connect(self._add)
        self.btn_remove = QPushButton("Quitar carpeta")
        self.btn_remove.setToolTip("Deja de revisarla. Las canciones ya añadidas siguen en la biblioteca.")
        self.btn_remove.clicked.connect(self._remove)
        row.addWidget(self.btn_add)
        row.addWidget(self.btn_remove)
        row.addStretch(1)
        self.btn_scan = QPushButton("Revisar ahora")
        self.btn_scan.clicked.connect(self._scan)
        btn_close = QPushButton("Cerrar")
        btn_close.clicked.connect(self.accept)
        row.addWidget(self.btn_scan)
        row.addWidget(btn_close)
        layout.addLayout(row)
        self._update_buttons()

    def folders(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def _update_buttons(self) -> None:
        has = self.list.count() > 0
        self.empty.setVisible(not has)
        self.btn_remove.setEnabled(bool(self.list.selectedItems()))
        self.btn_scan.setEnabled(has)

    def _add(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Elegir carpeta de música", str(Path.home() / "Music"))
        if not path:
            return
        path = str(Path(path))
        if path not in self.folders():
            self.list.addItem(path)
            self.rescan = True
        self._update_buttons()

    def _remove(self) -> None:
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))
        self._update_buttons()

    def _scan(self) -> None:
        self.rescan = True
        self.accept()


def fmt_eta(seconds: float) -> str:
    """Tiempo aproximado en palabras: “menos de 1 min”, “unos 12 min”, “1 h 20 min”."""
    minutes = int(round(seconds / 60))
    if minutes < 1:
        return "menos de 1 min"
    if minutes < 60:
        return f"unos {minutes} min"
    h, m = divmod(minutes, 60)
    m = int(round(m / 5) * 5) % 60  # en horas, de 5 en 5 minutos
    return f"{h} h {m} min" if m else f"{h} h"


KIND_LABELS = {SEPARATE: "pistas", LYRICS: "letra", TRANSCRIBE: "transcribir la letra"}


class QueuePanel(QWidget):
    """La cola de análisis: lo que se está haciendo ahora y lo que viene, reordenable."""

    def __init__(self, library: lib.Library, jobs: JobQueue, parent=None):
        super().__init__(parent)
        self.library = library
        self.jobs = jobs
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)

        head = QHBoxLayout()
        self.title = QLabel("Cola de análisis")
        self.title.setObjectName("queueTitle")
        head.addWidget(self.title)
        head.addStretch(1)
        layout.addLayout(head)
        # Avance total de la cola y tiempo que falta
        self.total_box = QWidget()
        tv = QVBoxLayout(self.total_box)
        tv.setContentsMargins(0, 2, 0, 6)
        tv.setSpacing(4)
        self.total_bar = QProgressBar()
        self.total_bar.setObjectName("totalBar")
        self.total_bar.setRange(0, 1000)
        self.total_bar.setTextVisible(False)
        self.total_bar.setFixedHeight(8)
        self.eta = QLabel("")
        self.eta.setObjectName("eta")
        self.eta.setWordWrap(True)
        tv.addWidget(self.total_bar)
        tv.addWidget(self.eta)
        layout.addWidget(self.total_box)

        self.now = QLabel("")
        self.now.setObjectName("queueNow")
        self.now.setWordWrap(True)
        layout.addWidget(self.now)
        self.job_bar = QProgressBar()
        self.job_bar.setRange(0, 1000)
        self.job_bar.setTextVisible(False)
        self.job_bar.setFixedHeight(5)
        layout.addWidget(self.job_bar)

        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.setDefaultDropAction(Qt.MoveAction)
        self.list.setToolTip("Arrastra las canciones para cambiar el orden")
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setWordWrap(True)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.model().rowsMoved.connect(self._dragged)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.list, 1)

        row = QHBoxLayout()
        self.btn_first = QPushButton("Primera")
        self.btn_first.setToolTip("Poner la primera de la cola")
        self.btn_first.clicked.connect(self._first)
        self.btn_up = QPushButton("Subir")
        self.btn_up.clicked.connect(lambda: self._move(-1))
        self.btn_down = QPushButton("Bajar")
        self.btn_down.clicked.connect(lambda: self._move(1))
        self.btn_remove = QPushButton("Quitar")
        self.btn_remove.setToolTip("Quitar de la cola")
        self.btn_remove.clicked.connect(self._remove)
        row.setSpacing(4)
        for b in (self.btn_first, self.btn_up, self.btn_down, self.btn_remove):
            b.setStyleSheet("padding: 5px 6px;")
            row.addWidget(b)
        layout.addLayout(row)

        self._now_msg = ""
        self._now_frac = 0.0
        jobs.queue_changed.connect(self.refresh)
        self.eta_timer = QTimer(self)
        self.eta_timer.setInterval(1000)  # la cuenta atrás se actualiza sola
        self.eta_timer.timeout.connect(self._update_eta)
        self.eta_timer.start()
        self.refresh()

    # ---- datos -----------------------------------------------------------
    def refresh(self) -> None:
        selected = set(self.selected_ids())
        jobs = self.jobs.pending_jobs()
        kinds: dict[int, list[str]] = {}
        for kind, sid in jobs:
            label = KIND_LABELS.get(kind, kind)
            if kind == SEPARATE and self.jobs.lyrics_follows(sid):
                label = "pistas y letra"
            if label not in kinds.setdefault(sid, []):
                kinds[sid].append(label)
        self.list.blockSignals(True)
        self.list.clear()
        for pos, sid in enumerate(self.jobs.pending_songs(), start=1):
            song = self.library.get(sid)
            name = song.display_name if song else f"#{sid}"
            item = QListWidgetItem(f"{pos}. {name}\n     {', '.join(kinds.get(sid, []))}")
            item.setData(Qt.UserRole, sid)
            self.list.addItem(item)
            item.setSelected(sid in selected)
        self.list.blockSignals(False)
        n = self.list.count()
        self.title.setText(f"Cola de análisis · {n}" if n else "Cola de análisis")
        self._update_now()
        self._update_buttons()

    def set_progress(self, song_id: int, kind: str, frac: float, msg: str) -> None:
        current = self.jobs.current_job
        if current and current[1] == song_id:
            self._now_msg = f"{msg}"
            self._now_frac = frac
            self._update_now()

    def _update_now(self) -> None:
        current = self.jobs.current_job
        self.job_bar.setVisible(current is not None)
        self.job_bar.setValue(int(self._now_frac * 1000) if current else 0)
        self._update_eta()
        if current is None:
            self._now_msg = ""
            self._now_frac = 0.0
            waiting = self.list.count()
            self.now.setText("Empezando…" if waiting else
                             "No hay nada en cola.\nSelecciona canciones en la biblioteca y pulsa "
                             "“Analizar selección”.")
            return
        kind, sid = current
        song = self.library.get(sid)
        name = song.display_name if song else f"#{sid}"
        what = "Separando pistas" if kind == SEPARATE else "Letra"
        self.now.setText(f"<span style='color:#8b9098'>AHORA</span><br><b>{name}</b><br>"
                         f"<span style='color:#c9ccd1'>{self._now_msg or what + '…'}</span>")

    def _update_eta(self) -> None:
        frac = self.jobs.overall_progress()
        if frac is None:
            self.total_box.hide()
            return
        self.total_box.show()
        self.total_bar.setValue(int(frac * 1000))
        left = self.jobs.remaining_seconds()
        songs = len(self.jobs.pending_songs()) + (1 if self.jobs.current_job else 0)
        end = datetime.now() + timedelta(seconds=left)
        what = "1 canción" if songs == 1 else f"{songs} canciones"
        self.eta.setText(f"<b>{int(frac * 100)} %</b> · faltan {fmt_eta(left)}<br>"
                         f"<span style='color:#8b9098'>{what} · termina hacia las {end:%H:%M}</span>")
        self.eta.setToolTip("Estimación según lo que duran las canciones y lo que han tardado las anteriores")

    def selected_ids(self) -> list[int]:
        return [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())
                if self.list.item(i).isSelected()]

    def _update_buttons(self) -> None:
        sel = bool(self.list.selectedItems())
        for b in (self.btn_first, self.btn_up, self.btn_down, self.btn_remove):
            b.setEnabled(sel)

    # ---- acciones --------------------------------------------------------
    def _dragged(self, *_args) -> None:
        order = [self.list.item(i).data(Qt.UserRole) for i in range(self.list.count())]
        self.jobs.set_song_order(order)

    def _first(self) -> None:
        ids = self.selected_ids()
        order = ids + [sid for sid in self.jobs.pending_songs() if sid not in ids]
        self.jobs.set_song_order(order)

    def _move(self, delta: int) -> None:
        ids = self.selected_ids()
        order = self.jobs.pending_songs()
        # Mover en bloque, empezando por el extremo hacia el que se mueve para no pisarse
        for sid in (ids if delta < 0 else reversed(ids)):
            i = order.index(sid)
            j = i + delta
            if 0 <= j < len(order) and order[j] not in ids:
                order[i], order[j] = order[j], order[i]
        self.jobs.set_song_order(order)

    def _remove(self) -> None:
        for sid in self.selected_ids():
            if sid != self.jobs.current:
                self.jobs.cancel(sid)
