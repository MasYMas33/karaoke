"""Cola de trabajos en segundo plano: separación de pistas y letra (buscar + sincronizar).

Un único hilo de trabajo, porque todos los trabajos usan la misma GPU.
"""
from __future__ import annotations

import queue
import threading
import traceback

from PySide6.QtCore import QObject, Signal

from . import library as lib
from .config import Settings
from .separation import Cancelled, separate

SEPARATE = "separar"
LYRICS = "letra"        # buscar letra si falta + sincronizar palabra a palabra
TRANSCRIBE = "transcribir"  # ignorar la letra que haya y transcribir la voz con Whisper

ENGINE_MISSING = "Falta el motor de IA. Descárgalo en Ajustes > Descargar motor de IA."


class JobQueue(QObject):
    progress = Signal(int, str, float, str)  # song_id, tipo, 0..1, mensaje
    finished = Signal(int, str)
    failed = Signal(int, str, str)  # song_id, tipo, mensaje
    status_changed = Signal(int)

    def __init__(self, library: lib.Library, settings: Settings):
        super().__init__()
        self.library = library
        self.settings = settings
        self._queue: "queue.Queue[tuple[str, int] | None]" = queue.Queue()
        self._pending: set[tuple[str, int]] = set()
        self._current: tuple[str, int] | None = None
        self._cancel = threading.Event()
        self._thread = threading.Thread(target=self._run, name="karaoke-jobs", daemon=True)
        self._thread.start()

    @property
    def current(self) -> int | None:
        return self._current[1] if self._current else None

    @property
    def current_job(self) -> tuple[str, int] | None:
        return self._current

    def is_busy(self, song_id: int, kind: str | None = None) -> bool:
        jobs = set(self._pending) | ({self._current} if self._current else set())
        return any(sid == song_id and (kind is None or k == kind) for k, sid in jobs)

    def _enqueue(self, kind: str, song_id: int) -> bool:
        job = (kind, song_id)
        if job in self._pending or job == self._current:
            return False
        self._pending.add(job)
        self._queue.put(job)
        return True

    def enqueue_separation(self, song_id: int) -> None:
        if self._enqueue(SEPARATE, song_id):
            self.library.set_status(song_id, lib.QUEUED)
            self.status_changed.emit(song_id)

    def enqueue_lyrics(self, song_id: int, transcribe: bool = False) -> None:
        kind = TRANSCRIBE if transcribe else LYRICS
        if self.is_busy(song_id, LYRICS) or self.is_busy(song_id, TRANSCRIBE):
            return
        if self._enqueue(kind, song_id):
            self.library.set_lyrics_status(song_id, lib.LYR_QUEUED)
            self.status_changed.emit(song_id)

    def cancel(self, song_id: int) -> None:
        if self._current and self._current[1] == song_id:
            self._cancel.set()
        for job in [j for j in self._pending if j[1] == song_id]:
            self._pending.discard(job)
            self._restore(job)
            self.status_changed.emit(song_id)

    def _restore(self, job: tuple[str, int]) -> None:
        kind, song_id = job
        song = self.library.get(song_id)
        if song is None:
            return
        if kind == SEPARATE:
            self.library.set_status(song_id, lib.SEPARATED if song.has_stems() else lib.IMPORTED)
        else:
            lyr = song.load_lyrics()
            status = (lib.LYR_SYNCED if lyr and lyr.is_synced() else
                      lib.LYR_TEXT if lyr and lyr.lines else lib.LYR_NONE)
            self.library.set_lyrics_status(song_id, status)

    def shutdown(self) -> None:
        self._cancel.set()
        self._queue.put(None)

    # ---- hilo de trabajo --------------------------------------------------
    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            if job not in self._pending:
                continue  # cancelado mientras esperaba
            self._current = job  # antes de quitarlo de pendientes: nunca parece "libre" a medias
            self._pending.discard(job)
            kind, song_id = job
            song = self.library.get(song_id)
            if song is None:
                self._current = None
                continue
            self._cancel.clear()
            try:
                if kind == SEPARATE:
                    self._separate(song)
                else:
                    self._lyrics(song, force_transcribe=(kind == TRANSCRIBE))
                self.finished.emit(song_id, kind)
            except Exception as exc:  # noqa: BLE001 - cualquier fallo se muestra en la interfaz
                if self._is_cancel(exc):
                    self._restore(job)
                else:
                    msg = ENGINE_MISSING if isinstance(exc, ImportError) else str(exc)
                    traceback.print_exc()
                    if kind == SEPARATE:
                        self.library.set_status(song_id, lib.ERROR, msg)
                    else:
                        self.library.set_lyrics_status(song_id, lib.LYR_ERROR, msg)
                    self.failed.emit(song_id, kind, msg)
            finally:
                self._current = None
                self.status_changed.emit(song_id)

    @staticmethod
    def _is_cancel(exc: Exception) -> bool:
        from .alignment import Cancelled as AlignCancelled
        from .model_store import DownloadCancelled

        return isinstance(exc, (Cancelled, AlignCancelled, DownloadCancelled))

    def _separate(self, song: lib.Song) -> None:
        song_id = song.id
        self.library.set_status(song_id, lib.SEPARATING)
        self.status_changed.emit(song_id)
        mode = self.settings.separation_mode
        model = self.settings.demucs_model
        label = model if mode == "demucs" else f"RoFormer {mode} + {model}"
        separate(
            song.original_path,
            song.stems_dir,
            mode=mode,
            model_name=model,
            device_pref=self.settings.device,
            progress=lambda f, m: self.progress.emit(song_id, SEPARATE, f, m),
            cancel_event=self._cancel,
        )
        self.library.update(song_id, status=lib.SEPARATED, model=label, error="")
        if self.settings.auto_lyrics and song.lyrics_status in (lib.LYR_NONE, lib.LYR_TEXT):
            self.enqueue_lyrics(song_id)

    def _lyrics(self, song: lib.Song, force_transcribe: bool = False) -> None:
        from . import alignment, lyrics_search
        from .lyrics import from_text, parse_lrc

        song_id = song.id
        self.library.set_lyrics_status(song_id, lib.LYR_WORKING)
        self.status_changed.emit(song_id)
        emit = lambda f, m: self.progress.emit(song_id, LYRICS, f, m)  # noqa: E731

        lyr = None if force_transcribe else song.load_lyrics()
        language = song.language
        # 1. Buscar la letra en internet si no la tenemos
        if not force_transcribe and (lyr is None or not lyr.words) and self.settings.search_online:
            emit(0.0, "Buscando la letra en internet…")
            try:
                found = lyrics_search.best_match(song.title, song.artist, song.album, song.duration)
            except lyrics_search.SearchError as exc:
                print("Búsqueda de letra:", exc)
                found = None
            if found and found.synced:
                lyr = parse_lrc(found.synced, source=found.source)
            elif found:
                lyr = from_text(found.plain, source=found.source)
            if lyr is not None:
                from .lyrics import detect_language

                lyr.language = language or detect_language(lyr.text)
                self.library.save_lyrics(song_id, lyr)
                self.library.set_lyrics_status(song_id, lib.LYR_WORKING)
                self.status_changed.emit(song_id)

        if not song.has_stems():
            # Sin la pista de voz no se puede sincronizar: se queda con la letra encontrada
            status = lib.LYR_TEXT if lyr and lyr.lines else lib.LYR_MISSING
            self.library.set_lyrics_status(song_id, status,
                                           "" if lyr else "Separa las pistas para poder transcribir la voz")
            return
        if (lyr is None or not lyr.words) and not (self.settings.auto_transcribe or force_transcribe):
            self.library.set_lyrics_status(song_id, lib.LYR_MISSING, "No se encontró la letra en internet")
            return

        # 2. Transcribir (si sigue sin letra) y alinear palabra a palabra
        result = alignment.synchronize(
            song.vocals_path,
            lyr if lyr and lyr.words else None,
            language=language if language else (lyr.language if lyr else ""),
            device_pref=self.settings.device,
            progress=emit,
            cancel_event=self._cancel,
        )
        self.library.save_lyrics(song_id, result)
