"""Cola de trabajos en segundo plano (separación y, más adelante, letra y sincronización)."""
from __future__ import annotations

import queue
import threading
import traceback

from PySide6.QtCore import QObject, Signal

from . import library as lib
from .config import Settings
from .separation import Cancelled, separate


class JobQueue(QObject):
    progress = Signal(int, float, str)  # song_id, 0..1, mensaje
    finished = Signal(int)
    failed = Signal(int, str)
    status_changed = Signal(int)

    def __init__(self, library: lib.Library, settings: Settings):
        super().__init__()
        self.library = library
        self.settings = settings
        self._queue: "queue.Queue[int | None]" = queue.Queue()
        self._pending: set[int] = set()
        self._current: int | None = None
        self._cancel = threading.Event()
        self._thread = threading.Thread(target=self._run, name="karaoke-jobs", daemon=True)
        self._thread.start()

    @property
    def current(self) -> int | None:
        return self._current

    def enqueue_separation(self, song_id: int) -> None:
        if song_id in self._pending or song_id == self._current:
            return
        self._pending.add(song_id)
        self.library.set_status(song_id, lib.QUEUED)
        self.status_changed.emit(song_id)
        self._queue.put(song_id)

    def cancel(self, song_id: int) -> None:
        if song_id == self._current:
            self._cancel.set()
        elif song_id in self._pending:
            self._pending.discard(song_id)
            self.library.set_status(song_id, lib.IMPORTED)
            self.status_changed.emit(song_id)

    def shutdown(self) -> None:
        self._cancel.set()
        self._queue.put(None)

    def _run(self) -> None:
        while True:
            song_id = self._queue.get()
            if song_id is None:
                return
            if song_id not in self._pending:
                continue  # cancelada mientras esperaba
            self._pending.discard(song_id)
            song = self.library.get(song_id)
            if song is None:
                continue
            self._current = song_id
            self._cancel.clear()
            self.library.set_status(song_id, lib.SEPARATING)
            self.status_changed.emit(song_id)
            mode = self.settings.separation_mode
            model = self.settings.demucs_model
            label = model if mode == "demucs" else f"RoFormer {mode} + {model}"
            try:
                separate(
                    song.original_path,
                    song.stems_dir,
                    mode=mode,
                    model_name=model,
                    device_pref=self.settings.device,
                    progress=lambda f, m, sid=song_id: self.progress.emit(sid, f, m),
                    cancel_event=self._cancel,
                )
                self.library.update(song_id, status=lib.SEPARATED, model=label, error="")
                self.finished.emit(song_id)
            except Cancelled:
                self.library.set_status(song_id, lib.IMPORTED)
            except ImportError as exc:
                msg = "Falta el motor de IA. Descárgalo en Ajustes > Descargar motor de IA."
                print(exc)
                self.library.set_status(song_id, lib.ERROR, msg)
                self.failed.emit(song_id, msg)
            except Exception as exc:
                traceback.print_exc()
                self.library.set_status(song_id, lib.ERROR, str(exc))
                self.failed.emit(song_id, str(exc))
            finally:
                self._current = None
                self.status_changed.emit(song_id)
