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

    MIN_MATCH = 0.25  # por debajo, la letra encontrada no es la que se canta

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
        """Conseguir la letra con los menos errores posibles y sincronizarla.

        Orden: la que ya tiene la canción > la del propio archivo (.lrc al lado o etiquetas) >
        varias candidatas de internet. Si hay pista de voz, todas se comparan con lo que se canta
        (Whisper) y se queda la que más se parece; si ninguna cuadra, se usa la transcripción.
        """
        from . import alignment, lyrics_local, lyrics_search, lyrics_verify
        from .lyrics import detect_language, from_text, parse_lrc

        song_id = song.id
        self.library.set_lyrics_status(song_id, lib.LYR_WORKING)
        self.status_changed.emit(song_id)
        emit = lambda f, m: self.progress.emit(song_id, LYRICS, f, m)  # noqa: E731
        span = lambda a, b: (lambda f, m: emit(a + (b - a) * f, m))  # noqa: E731

        st = self.settings
        stems = song.has_stems()
        verify = stems and st.verify_lyrics
        language = song.language
        transcript = None

        def heard():
            nonlocal transcript
            if transcript is None:
                transcript = alignment.transcribe_vocals(
                    song.vocals_path, language, st.device, st.whisper_model,
                    progress=span(0.05, 0.45), cancel_event=self._cancel)
            return transcript

        lyr = None if force_transcribe else song.load_lyrics()
        if lyr is not None and not lyr.words:
            lyr = None
        if lyr is None and not force_transcribe:
            lyr = self._find_lyrics(song, verify, heard, emit, lyrics_local, lyrics_search,
                                    lyrics_verify, parse_lrc, from_text)
            if lyr is not None:
                lyr.language = language or lyr.language or detect_language(lyr.text)
                self.library.save_lyrics(song_id, lyr)
                self.library.set_lyrics_status(song_id, lib.LYR_WORKING)
                self.status_changed.emit(song_id)
        elif lyr is not None and verify and not lyr.has_line_times():
            # Letra pegada a mano: se comprueba y se usa la voz para saber dónde va cada línea
            m = lyrics_verify.compare(lyr, heard())
            lyr.match = m.similarity
            lyrics_verify.place_lines(lyr, transcript, m)

        if not stems:
            # Sin la pista de voz no se puede sincronizar: se queda con la letra encontrada
            status = lib.LYR_TEXT if lyr and lyr.lines else lib.LYR_MISSING
            self.library.set_lyrics_status(song_id, status,
                                           "" if lyr else "Separa las pistas para poder transcribir la voz")
            return
        if lyr is None and transcript is not None and transcript.words and (st.auto_transcribe or force_transcribe):
            lyr = transcript
        if lyr is None and not (st.auto_transcribe or force_transcribe):
            self.library.set_lyrics_status(song_id, lib.LYR_MISSING, "No se encontró la letra")
            return

        # Alinear palabra a palabra (transcribiendo antes si sigue sin letra)
        result = alignment.synchronize(
            song.vocals_path,
            lyr,
            language=language if language else (lyr.language if lyr else ""),
            device_pref=st.device,
            progress=span(0.45, 1.0) if transcript is not None else emit,
            cancel_event=self._cancel,
            whisper_model=st.whisper_model,
        )
        if lyr is not None:
            result.match = lyr.match
        self.library.save_lyrics(song_id, result)

    def _find_lyrics(self, song, verify, heard, emit, lyrics_local, lyrics_search, lyrics_verify,
                     parse_lrc, from_text):
        """Busca candidatas (archivo y luego internet) y elige la que cuadra con lo que se canta."""
        from pathlib import Path

        cands: list = []
        bonus: list[float] = []
        local = lyrics_local.find_local(song.original_path, Path(song.source_path))
        if local is not None:
            cands.append(local)
            bonus.append(0.05)  # la puso alguien para esta grabación: gana en caso de empate
        if self.settings.search_online and (verify or local is None):
            emit(0.0, "Buscando la letra en internet…")
            try:
                if verify:
                    found = lyrics_search.candidates(song.title, song.artist, song.album, song.duration)
                else:
                    best = lyrics_search.best_match(song.title, song.artist, song.album, song.duration)
                    found = [best] if best else []
            except lyrics_search.SearchError as exc:
                print("Búsqueda de letra:", exc)
                found = []
            for r in found:
                c = parse_lrc(r.synced, source=r.source) if r.synced else from_text(r.plain, source=r.source)
                if c.words:
                    cands.append(c)
                    bonus.append(0.0)
        if not cands:
            if verify and self.settings.auto_transcribe:
                heard()  # se usará la transcripción
            return None
        if not verify:
            return cands[0]

        tr = heard()
        idx, m = lyrics_verify.choose(cands, tr, bonus)
        chosen = cands[idx]
        is_local = local is not None and idx == 0
        print(f"Letra: {len(cands)} candidata(s); la mejor coincide un {m.similarity:.0%} con la voz")
        if m.similarity < self.MIN_MATCH and not is_local and len(tr.words) >= 20:
            # Ninguna letra de internet se parece a lo que se canta: mejor lo que se oye
            return None
        chosen.match = m.similarity
        if not chosen.has_line_times():
            lyrics_verify.place_lines(chosen, tr, m)
        return chosen
