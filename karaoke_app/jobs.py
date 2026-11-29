"""Cola de trabajos en segundo plano: separación de pistas y letra (buscar + sincronizar).

Un único hilo de trabajo, porque todos los trabajos usan la misma GPU.
"""
from __future__ import annotations

import json
import threading
import traceback

from PySide6.QtCore import QObject, Signal

from . import config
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
    queue_changed = Signal()
    failed = Signal(int, str, str)  # song_id, tipo, mensaje
    status_changed = Signal(int)

    def __init__(self, library: lib.Library, settings: Settings):
        super().__init__()
        self.library = library
        self.settings = settings
        # Cola ordenada: el usuario puede reordenarla. El hilo siempre coge el primero.
        self._order: list[tuple[str, int]] = []
        self._pending: set[tuple[str, int]] = set()
        self._cond = threading.Condition()
        self._stopping = False
        self._current: tuple[str, int] | None = None
        self._lyrics_after: set[int] = set()  # "Analizar": letra al terminar de separar aunque no sea automática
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

    def _enqueue(self, kind: str, song_id: int, front: bool = False) -> bool:
        job = (kind, song_id)
        with self._cond:
            if job in self._pending or job == self._current:
                return False
            self._pending.add(job)
            if front:
                self._order.insert(0, job)
            else:
                self._order.append(job)
            self._cond.notify()
        self._changed()
        return True

    def enqueue_separation(self, song_id: int, front: bool = False) -> None:
        if self._enqueue(SEPARATE, song_id, front):
            self.library.set_status(song_id, lib.QUEUED)
            self.status_changed.emit(song_id)

    def enqueue_lyrics(self, song_id: int, transcribe: bool = False, front: bool = False) -> None:
        kind = TRANSCRIBE if transcribe else LYRICS
        if self.is_busy(song_id, LYRICS) or self.is_busy(song_id, TRANSCRIBE):
            return
        if self._enqueue(kind, song_id, front):
            self.library.set_lyrics_status(song_id, lib.LYR_QUEUED)
            self.status_changed.emit(song_id)

    def enqueue_analysis(self, song_id: int) -> bool:
        """Analizar una canción entera: separar si hace falta y, justo después, la letra.

        Devuelve True si quedó algo en cola (o ya lo estaba).
        """
        if self.is_busy(song_id):
            return True
        song = self.library.get(song_id)
        if song is None:
            return False
        if not song.has_stems() or song.status == lib.ERROR:
            self._lyrics_after.add(song_id)
            self.enqueue_separation(song_id)
            return True
        if song.lyrics_status in (lib.LYR_NONE, lib.LYR_TEXT, lib.LYR_ERROR, lib.LYR_MISSING):
            self.enqueue_lyrics(song_id)
            return True
        return False

    def lyrics_follows(self, song_id: int) -> bool:
        """True si al terminar de separar esta canción se hará también la letra."""
        return self.settings.auto_lyrics or song_id in self._lyrics_after

    # ---- orden de la cola ------------------------------------------------
    def pending_jobs(self) -> list[tuple[str, int]]:
        with self._cond:
            return list(self._order)

    def pending_songs(self) -> list[int]:
        """Canciones en cola, en orden y sin repetir."""
        seen: list[int] = []
        for _kind, sid in self.pending_jobs():
            if sid not in seen:
                seen.append(sid)
        return seen

    def move_song(self, song_id: int, new_index: int) -> None:
        """Mueve todos los trabajos de una canción a la posición `new_index` (en canciones)."""
        with self._cond:
            songs: list[int] = []
            for _k, sid in self._order:
                if sid not in songs:
                    songs.append(sid)
            if song_id not in songs:
                return
            songs.remove(song_id)
            new_index = max(0, min(len(songs), new_index))
            songs.insert(new_index, song_id)
            rank = {sid: i for i, sid in enumerate(songs)}
            self._order.sort(key=lambda job: rank[job[1]])  # estable: respeta separar → letra
        self._changed()

    def set_song_order(self, song_ids: list[int]) -> None:
        """Reordena la cola según `song_ids` (las que no aparezcan quedan detrás, en su orden)."""
        with self._cond:
            rank = {sid: i for i, sid in enumerate(song_ids)}
            self._order.sort(key=lambda job: rank.get(job[1], len(rank)))
        self._changed()

    def queue_position(self, song_id: int) -> int | None:
        """Posición (1, 2, 3…) de la canción en la cola, o None si no está."""
        songs = self.pending_songs()
        return songs.index(song_id) + 1 if song_id in songs else None

    def move_song_by(self, song_id: int, delta: int) -> None:
        songs = self.pending_songs()
        if song_id in songs:
            self.move_song(song_id, songs.index(song_id) + delta)

    def cancel(self, song_id: int) -> None:
        if self._current and self._current[1] == song_id:
            self._cancel.set()
        with self._cond:
            self._lyrics_after.discard(song_id)
            removed = [j for j in self._order if j[1] == song_id]
            for job in removed:
                self._pending.discard(job)
                self._order.remove(job)
        for job in removed:
            self._restore(job)
            self.status_changed.emit(song_id)
        if removed:
            self._changed()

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

    # ---- cola guardada en disco --------------------------------------------
    @staticmethod
    def queue_path():
        return config.DB_PATH.with_name("cola.json")

    def _changed(self) -> None:
        self._save()
        self.queue_changed.emit()

    def _save(self) -> None:
        """Guarda la cola (con el trabajo en curso delante) para retomarla al volver a abrir la app."""
        with self._cond:
            if self._stopping:
                return  # al cerrar se conserva la cola tal cual estaba
            jobs = ([self._current] if self._current else []) + list(self._order)
            data = {"jobs": [[k, sid] for k, sid in jobs], "lyrics_after": sorted(self._lyrics_after)}
        try:
            path = self.queue_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            print("No se pudo guardar la cola:", exc)

    def restore(self) -> int:
        """Vuelve a poner en cola lo que quedó pendiente al cerrar. Devuelve cuántas canciones."""
        try:
            data = json.loads(self.queue_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0
        self._lyrics_after |= {int(s) for s in data.get("lyrics_after", [])}
        songs = set()
        for kind, sid in data.get("jobs", []):
            song = self.library.get(int(sid))
            if song is None:
                continue
            if kind == SEPARATE:
                self.enqueue_separation(song.id)
            elif kind in (LYRICS, TRANSCRIBE):
                self.enqueue_lyrics(song.id, transcribe=(kind == TRANSCRIBE))
            else:
                continue
            songs.add(song.id)
        self._lyrics_after &= songs
        return len(songs)

    def shutdown(self) -> None:
        self._cancel.set()
        with self._cond:
            self._stopping = True
            self._cond.notify_all()

    # ---- hilo de trabajo --------------------------------------------------
    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._order and not self._stopping:
                    self._cond.wait()
                if self._stopping:
                    return
                job = self._order.pop(0)
                self._current = job  # antes de quitarlo de pendientes: nunca parece "libre" a medias
                self._pending.discard(job)
            self._changed()
            kind, song_id = job
            song = self.library.get(song_id)
            if song is None:
                self._current = None
                self._save()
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
                self._save()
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
        wanted = song_id in self._lyrics_after
        self._lyrics_after.discard(song_id)
        redo = (lib.LYR_NONE, lib.LYR_TEXT) + ((lib.LYR_MISSING, lib.LYR_ERROR) if wanted else ())
        if (self.settings.auto_lyrics or wanted) and song.lyrics_status in redo:
            # Justo a continuación: cada canción queda lista (pistas + letra) antes de pasar a la siguiente
            self.enqueue_lyrics(song_id, front=True)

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
