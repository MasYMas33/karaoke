"""Cola de trabajos en segundo plano: separación de pistas y letra (buscar + sincronizar).

Un único hilo de trabajo, porque todos los trabajos usan la misma GPU.
"""
from __future__ import annotations

import json
import threading
import time
import traceback

from PySide6.QtCore import QObject, Signal

from . import config, error_reports
from . import library as lib
from .config import Settings
from .separation import Cancelled, separate

SEPARATE = "separar"
LYRICS = "letra"        # buscar letra si falta + sincronizar palabra a palabra
TRANSCRIBE = "transcribir"  # ignorar la letra que haya y transcribir la voz con Whisper

ENGINE_MISSING = "Falta el motor de IA. Descárgalo en Ajustes > Separación de pistas."


class JobQueue(QObject):
    progress = Signal(int, str, float, str)  # song_id, tipo, 0..1, mensaje
    finished = Signal(int, str)
    queue_changed = Signal()
    failed = Signal(int, str, str)  # song_id, tipo, mensaje
    status_changed = Signal(int)
    slow_notice = Signal(int, str)  # song_id, aviso: la letra va por el camino lento (más preciso)

    MIN_MATCH = 0.25  # por debajo, la letra encontrada no es la que se canta

    def __init__(self, library: lib.Library, settings: Settings):
        super().__init__()
        self.library = library
        self.settings = settings
        # Cola ordenada: el usuario puede reordenarla. El hilo siempre coge el primero.
        self._order: list[tuple[str, int]] = []
        self._pending: set[tuple[str, int]] = set()
        self._cond = threading.Condition()
        self._save_lock = threading.Lock()  # 0.20.1: guardar cola.json de uno en uno
        self._stopping = False
        self._current: tuple[str, int] | None = None
        self._lyrics_after: set[int] = set()
        # 0.19.2: en pausa mientras se canta (la cola no empieza trabajos nuevos)
        self._paused = False
        self._requeue_current = False  # al cancelar el trabajo en curso, volver a ponerlo delante
        # Estimación del tiempo: segundos de trabajo por segundo de canción, aprendidos de lo ya hecho
        self._job_started = 0.0
        self._current_frac = 0.0
        self._current_est = 0.0
        self._batch_done = 0.0  # trabajo (estimado) terminado desde que la cola dejó de estar vacía  # "Analizar": letra al terminar de separar aunque no sea automática
        self._cancel = threading.Event()
        # Trabajo de CPU que no necesita la GPU (medir el volumen, calcular la guía de tono):
        # se hace en otro hilo mientras la GPU sigue con el siguiente trabajo de la cola.
        from concurrent.futures import ThreadPoolExecutor

        self._post = ThreadPoolExecutor(max_workers=1, thread_name_prefix="karaoke-post")
        self._thread = threading.Thread(target=self._run, name="karaoke-jobs", daemon=True)
        self._thread.start()

    @property
    def current(self) -> int | None:
        return self._current[1] if self._current else None

    @property
    def current_job(self) -> tuple[str, int] | None:
        return self._current

    def is_busy(self, song_id: int, kind: str | None = None) -> bool:
        # 0.17.2: copia con el candado (el hilo de la cola cambia `_pending` a la vez)
        with self._cond:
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
        with self._cond:
            if self._current and self._current[1] == song_id:
                self._requeue_current = False  # cancelado a propósito: no vuelve a la cola
                self._cancel.set()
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

    def _do_job(self, kind: str, song: lib.Song) -> None:
        """Hace un trabajo. 0.20.1: si se queda sin memoria en la GPU, suelta todos los modelos y
        lo repite una vez (con la GPU limpia cabe; antes Windows lo pasaba a la RAM, lentísimo)."""
        for attempt in (1, 2):
            try:
                if kind == SEPARATE:
                    self._separate(song)
                else:
                    self._lyrics(song, force_transcribe=(kind == TRANSCRIBE))
                return
            except Exception as exc:  # noqa: BLE001
                from . import gpu_memory

                if attempt == 2 or self._is_cancel(exc) or not gpu_memory.is_oom(exc):
                    raise
                print(f"GPU: sin memoria en «{kind}»; se sueltan todos los modelos y se repite")
                gpu_memory.release_all()
                song = self.library.get(song.id) or song

    # ---- pausa mientras se canta (0.19.2) ------------------------------------
    @property
    def paused(self) -> bool:
        return self._paused

    def pause(self, interrupt_lyrics: bool = True) -> None:
        """No empezar trabajos nuevos. Con `interrupt_lyrics`, la letra que se esté haciendo se
        para y vuelve a la cola, delante: su alineado tiene partes en Python que compiten con el
        sonido en directo y pueden provocar cortes. Una separación en curso se deja terminar (va
        casi toda en la GPU) para no tirar minutos de trabajo."""
        with self._cond:
            if self._paused:
                return
            self._paused = True
            if interrupt_lyrics and self._current and self._current[0] in (LYRICS, TRANSCRIBE):
                self._requeue_current = True
                self._cancel.set()
        self._changed()

    def resume(self) -> None:
        with self._cond:
            if not self._paused:
                return
            self._paused = False
            self._cond.notify_all()
        self._changed()

    def _put_back(self, job: tuple[str, int]) -> None:
        """Un trabajo parado por la pausa vuelve el primero de la cola."""
        with self._cond:
            if job not in self._pending:
                self._pending.add(job)
                self._order.insert(0, job)
        kind, song_id = job
        if kind == SEPARATE:
            self.library.set_status(song_id, lib.QUEUED)
        else:
            self.library.set_lyrics_status(song_id, lib.LYR_QUEUED)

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
        """Guarda la cola (con el trabajo en curso delante) para retomarla al volver a abrir la app.

        0.20.1: de uno en uno. Se guarda desde la ventana y desde el hilo de la cola; en Windows,
        dos a la vez chocaban al renombrar cola.tmp ("WinError 32") y podía quedar la cola vieja.
        """
        with self._save_lock:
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

    def wait_background(self, timeout: float | None = None) -> None:
        """Espera a que termine el trabajo de CPU pendiente (para pruebas y al cerrar)."""
        import concurrent.futures

        fut = self._post.submit(lambda: None)
        concurrent.futures.wait([fut], timeout=timeout)

    def shutdown(self) -> None:
        self._post.shutdown(wait=False, cancel_futures=True)
        self._cancel.set()
        with self._cond:
            self._stopping = True
            self._cond.notify_all()

    # ---- hilo de trabajo --------------------------------------------------
    def _run(self) -> None:
        while True:
            with self._cond:
                while (not self._order or self._paused) and not self._stopping:
                    self._cond.wait()
                if self._stopping:
                    return
                job = self._order.pop(0)
                self._current = job  # antes de quitarlo de pendientes: nunca parece "libre" a medias
                self._pending.discard(job)
                # 0.17.2: se limpia aquí, con el candado; antes un «Cancelar» pulsado justo al
                # empezar el trabajo se perdía
                self._cancel.clear()
                self._requeue_current = False
            self._changed()
            kind, song_id = job
            song = self.library.get(song_id)
            if song is None:
                self._current = None
                self._save()
                continue
            self._job_started = time.monotonic()
            self._current_frac = 0.0
            self._current_est = self.estimate_job(kind, song)
            try:
                try:
                    from . import gpu_memory

                    gpu_memory.make_room("separar" if kind == SEPARATE else "letra", self.settings.device)
                except Exception:  # noqa: BLE001 - solo es una precaución
                    traceback.print_exc()
                self._do_job(kind, song)
                try:
                    self._learn(kind, song, time.monotonic() - self._job_started)
                except Exception:  # noqa: BLE001 - el trabajo ya está hecho
                    traceback.print_exc()
                self.finished.emit(song_id, kind)
            except Exception as exc:  # noqa: BLE001 - cualquier fallo se muestra en la interfaz
                if self._is_cancel(exc) and self._requeue_current:
                    self._put_back(job)
                elif self._is_cancel(exc):
                    self._restore(job)
                else:
                    msg = ENGINE_MISSING if isinstance(exc, ImportError) else str(exc)
                    traceback.print_exc()
                    if not isinstance(exc, ImportError):  # sin motor de IA no es un fallo de la app
                        error_reports.capture_job_error(exc, kind)
                    if kind == SEPARATE:
                        self.library.set_status(song_id, lib.ERROR, msg)
                    else:
                        self.library.set_lyrics_status(song_id, lib.LYR_ERROR, msg)
                    self.failed.emit(song_id, kind, msg)
            finally:
                self._batch_done += self._current_est
                self._current = None
                self._current_frac = 0.0
                if not self._order:
                    self._batch_done = 0.0  # cola terminada: la próxima empieza de cero
                self._save()
                self.status_changed.emit(song_id)

    # ---- tiempo estimado ----------------------------------------------------
    def _report(self, song_id: int, kind: str, frac: float, msg: str) -> None:
        self._current_frac = max(0.0, min(1.0, frac))
        self.progress.emit(song_id, kind, frac, msg)

    def _rate(self, kind: str) -> float:
        return self.settings.rate_separate if kind == SEPARATE else self.settings.rate_lyrics

    def estimate_job(self, kind: str, song: lib.Song | None) -> float:
        """Segundos que se espera que tarde un trabajo (proporcional a lo que dura la canción)."""
        duration = max(30.0, song.duration if song else 240.0)
        return 5.0 + self._rate(kind) * duration

    def _learn(self, kind: str, song: lib.Song, elapsed: float) -> None:
        """Ajusta la velocidad con lo que de verdad ha tardado (media móvil, sin saltos bruscos)."""
        duration = max(30.0, song.duration)
        measured = max(0.0, elapsed - 5.0) / duration
        if measured <= 0:
            return
        old = self._rate(kind)
        # La primera vez que se descarga un modelo tarda mucho más: no dejar que lo estropee todo
        measured = min(measured, old * 4)
        new = round(0.6 * old + 0.4 * measured, 4)
        if kind == SEPARATE:
            self.settings.rate_separate = new
        else:
            self.settings.rate_lyrics = new
        try:
            self.settings.save()
        except Exception:  # noqa: BLE001 - 0.17.2: un fallo al guardar no puede marcar el trabajo como fallido
            pass

    def remaining_seconds(self) -> float:
        """Tiempo que falta para vaciar la cola (trabajo en curso + pendientes + letras que vendrán)."""
        total = 0.0
        current = self._current
        if current is not None:
            elapsed = time.monotonic() - self._job_started
            est = self._current_est
            frac = self._current_frac
            if frac > 0.1:  # con algo de avance, fiarse más de lo que está tardando de verdad
                est = 0.5 * est + 0.5 * (elapsed / frac)
                total += est * (1 - frac)
            else:
                total += max(est - elapsed, est * 0.1)
        jobs = self.pending_jobs()
        queued_lyrics = {sid for k, sid in jobs if k in (LYRICS, TRANSCRIBE)}
        songs = self._songs_for({sid for _k, sid in jobs})
        for kind, sid in jobs:
            song = songs.get(sid)
            total += self.estimate_job(kind, song)
            if kind == SEPARATE and sid not in queued_lyrics and self.lyrics_follows(sid):
                total += self.estimate_job(LYRICS, song)
        if current and current[0] == SEPARATE and current[1] not in queued_lyrics \
                and self.lyrics_follows(current[1]):
            total += self.estimate_job(LYRICS, self.library.get(current[1]))
        return total

    def _songs_for(self, ids: set[int]) -> dict:
        """Canciones de la cola (se recuerdan: la cuenta atrás se pide varias veces por segundo
        y antes hacía una consulta a la base de datos por cada trabajo pendiente)."""
        cache = self.__dict__.setdefault("_song_cache", {})
        for sid in ids - cache.keys():
            cache[sid] = self.library.get(sid)
        for sid in list(cache.keys() - ids):
            del cache[sid]
        return cache

    def overall_progress(self) -> float | None:
        """Avance de toda la cola (0..1), o None si no hay nada que hacer."""
        if self._current is None and not self._order:
            return None
        done = self._batch_done + (self._current_est * self._current_frac if self._current else 0.0)
        left = self.remaining_seconds()
        return done / (done + left) if done + left > 0 else 0.0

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
        kept: dict = {}
        separate(
            song.original_path,
            song.stems_dir,
            mode=mode,
            model_name=model,
            device_pref=self.settings.device,
            progress=lambda f, m: self._report(song_id, SEPARATE, f, m),
            cancel_event=self._cancel,
            keep=kept,
            fmt=self.settings.stem_format,
        )
        self.library.update(song_id, status=lib.SEPARATED, model=label, error="")
        self._prime_vocals(song, kept)
        try:
            self._post.submit(self._after_separation, song, kept)
        except RuntimeError:  # cerrando la app: se hace aquí mismo
            self._after_separation(song, kept)
        wanted = song_id in self._lyrics_after
        self._lyrics_after.discard(song_id)
        redo = (lib.LYR_NONE, lib.LYR_TEXT) + ((lib.LYR_MISSING, lib.LYR_ERROR) if wanted else ())
        if (self.settings.auto_lyrics or wanted) and song.lyrics_status in redo:
            # Justo a continuación: cada canción queda lista (pistas + letra) antes de pasar a la siguiente
            self.enqueue_lyrics(song_id, front=True)

    @staticmethod
    def _prime_vocals(song: lib.Song, kept: dict) -> None:
        """Deja preparada en memoria la voz a 16 kHz para la letra (evita releer la pista)."""
        if "vocals" not in kept:
            return
        try:
            from . import alignment

            alignment.prime_vocals_16k(song.vocals_path, kept["vocals"], kept["sr"])
        except Exception:  # noqa: BLE001 - si falla, la letra la leerá del disco
            pass

    def _after_separation(self, song: lib.Song, kept: dict) -> None:
        """En segundo plano: volumen de la canción y guía de tono, para que al cantarla ya estén."""
        self._measure_loudness(song)
        if "vocals" in kept:
            try:
                from . import pitch

                pitch.save_contour(song.vocals_path, kept["vocals"], kept["sr"])
            except Exception:  # noqa: BLE001 - se calculará al abrir el karaoke
                pass
        kept.clear()

    def _measure_loudness(self, song: lib.Song) -> None:
        """Mide el volumen de la canción para igualarlo al reproducir (no es grave si falla)."""
        from . import loudness

        try:
            fresh = self.library.get(song.id) or song
            self.library.update(song.id, loudness=round(loudness.measure_song(fresh), 2))
        except Exception:
            pass

    def _lyrics(self, song: lib.Song, force_transcribe: bool = False) -> None:
        """Conseguir la letra con los menos errores posibles y sincronizarla.

        Orden: la que ya tiene la canción > la del propio archivo (.lrc al lado o etiquetas) >
        varias candidatas de internet. Desde la 0.17, si hay pista de voz, el modelo de alineado
        coloca cada candidata sobre la voz y se queda la que mejor encaja (rápido, sin Whisper).
        Whisper solo se usa si ninguna encaja lo suficiente o no hay letra en ningún sitio.
        0.17.1: si la rápida encaja pero con dudas (menos de AUDIO_MATCH_SURE), se repasa con
        Whisper avisando de que tardará más, y se queda la que mejor encaje de las dos.
        """
        import copy

        from . import alignment, lyrics_local, lyrics_search, lyrics_verify
        from .lyrics import detect_language, from_text, parse_lrc

        song_id = song.id
        self.library.set_lyrics_status(song_id, lib.LYR_WORKING)
        self.status_changed.emit(song_id)
        emit = lambda f, m: self._report(song_id, LYRICS, f, m)  # noqa: E731
        span = lambda a, b: (lambda f, m: emit(a + (b - a) * f, m))  # noqa: E731

        st = self.settings
        stems = song.has_stems()
        verify = stems and st.verify_lyrics
        language = song.language
        transcript = None
        align_mode = getattr(st, "align_mode", "auto")
        backing = song.stem_path("backing") if stems else None

        def heard():
            nonlocal transcript
            if transcript is None:
                transcript = alignment.transcribe_vocals(
                    song.vocals_path, language, st.device, st.whisper_model,
                    progress=span(0.05, 0.45), cancel_event=self._cancel)
            return transcript

        # 0.19.2: lo corregido a mano en el editor de tiempos se respeta al volver a sincronizar
        before = None if force_transcribe else song.load_lyrics()
        manual = alignment.manual_times(before)
        manual_texts = [w.text for w in before.words] if manual else None

        def keep_manual(result):
            if manual:
                kept = alignment.keep_manual(result, manual, manual_texts)
                if kept:
                    print(f"Letra: se mantienen {kept} palabra(s) corregidas a mano")

        def save(result, match):
            keep_manual(result)
            result.match = match
            self.library.save_lyrics(song_id, result)

        fast = None  # (letra ya sincronizada por el camino rápido, cuánto encaja) si quedó dudosa

        def go_slow(match: float, frac: float) -> None:
            secs = alignment.slow_pass_seconds(song.duration, st.whisper_model)
            why = ("La letra no encaja del todo con la voz" if match >= alignment.AUDIO_MATCH_MIN
                   else "Ninguna letra encaja bien con la voz")
            msg = f"{why}: repasándola con Whisper, más preciso (tardará unos {secs} s más)…"
            print(f"Letra: encaja un {match:.0%}; {msg}")
            emit(frac, msg)
            self.slow_notice.emit(song_id, msg)

        def guide_text(text_lyr, match: float) -> bool:
            """0.20.4: letra sin tiempos que ya encaja: Whisper dice más o menos dónde va cada
            línea para que un estribillo o un «ooh» no salte a otra repetición (medido con
            UltraStar el 04-12). False si Whisper no la reconoce lo bastante."""
            secs = alignment.slow_pass_seconds(song.duration, st.whisper_model)
            msg = f"Letra sin tiempos: comprobando con Whisper dónde va cada línea (unos {secs} s más)…"
            print(f"Letra: encaja un {match:.0%}; {msg}")
            emit(0.05, msg)
            self.slow_notice.emit(song_id, msg)
            m = lyrics_verify.compare(text_lyr, heard())
            text_lyr.match = m.similarity
            text_lyr.whisper_guided = lyrics_verify.place_lines(text_lyr, transcript, m)
            if not text_lyr.whisper_guided:
                print(f"Letra: Whisper la reconoce un {m.similarity:.0%}; se queda la colocada sin guía")
            return text_lyr.whisper_guided

        def keep_fast_if_better(match_slow: float) -> bool:
            if getattr(lyr, "whisper_guided", False):
                # 0.20.4: la guía de Whisper solo se queda si la letra encaja claramente mejor
                better_fast = fast is not None and match_slow < fast[1] + alignment.GUIDE_MIN_GAIN
            else:
                better_fast = fast is not None and fast[1] >= match_slow
            if better_fast and fast[1] >= alignment.AUDIO_MATCH_MIN:
                print(f"Letra: el repaso con Whisper no mejora ({match_slow:.0%} frente a {fast[1]:.0%}); "
                      "se queda la rápida")
                save(fast[0], fast[1])
                return True
            return False

        lyr = None if force_transcribe else song.load_lyrics()
        if lyr is not None and not lyr.words:
            lyr = None
        loaded = lyr is not None
        if lyr is None and not force_transcribe:
            cands, bonus = self._lyrics_candidates(song, verify, emit, lyrics_local, lyrics_search,
                                                   parse_lrc, from_text)
            if cands and cands[0].source == "ultrastar" and cands[0].is_synced():
                # 0.20.8: UltraStar de la carpeta: ya está sincronizada a mano, se usa tal cual
                lyr = cands[0]
                lyr.language = language or lyr.language or detect_language(lyr.text)
                print("Letra: UltraStar de la carpeta, se usa con sus tiempos")
                save(lyr, None)
                return
            if cands and verify:
                choice = alignment.choose_and_sync(
                    cands, song.vocals_path, language, st.device, bonus, progress=emit,
                    cancel_event=self._cancel, align_mode=align_mode, backing_path=backing)
                if choice.lyrics is not None:
                    print(f"Letra: {len(cands)} candidata(s); la mejor encaja un {choice.match:.0%} "
                          f"con la voz ({', '.join(f'{m:.0%}' for m in choice.matches)})")
                    if choice.match >= alignment.AUDIO_MATCH_SURE:
                        if cands[choice.index].has_line_times() or not alignment.TEXT_WHISPER:
                            save(choice.lyrics, choice.match)
                            return
                        # 0.20.4: encaja, pero sin tiempos por línea los estribillos pueden saltar
                        fast = (choice.lyrics, choice.final_match)
                        lyr = copy.deepcopy(cands[choice.index])
                        if not guide_text(lyr, choice.match):
                            save(choice.lyrics, choice.match)
                            return
                    else:
                        fast = (choice.lyrics, choice.match)
                        go_slow(choice.match, 0.05)
            if lyr is None:
                lyr = self._pick_lyrics(song, cands, bonus, verify, heard, lyrics_verify)
            if lyr is not None:
                lyr.language = language or lyr.language or detect_language(lyr.text)
                self.library.save_lyrics(song_id, lyr)
                self.library.set_lyrics_status(song_id, lib.LYR_WORKING)
                self.status_changed.emit(song_id)
        elif loaded and verify and not lyr.has_line_times():
            # Letra pegada a mano. 0.17: primero se coloca directamente sobre la voz; solo si
            # encaja poco se usa Whisper para saber más o menos dónde va cada línea.
            direct = copy.deepcopy(lyr)
            stats: dict = {}
            result = alignment.synchronize(
                song.vocals_path, direct, language=language or lyr.language, device_pref=st.device,
                progress=span(0.0, 0.45), cancel_event=self._cancel, whisper_model=st.whisper_model,
                align_mode=align_mode, backing_path=backing, stats=stats)
            fast = (result, stats.get("match", 0.0))
            if fast[1] >= alignment.AUDIO_MATCH_SURE:
                if not alignment.TEXT_WHISPER or not guide_text(lyr, fast[1]):
                    save(result, fast[1])
                    return
            else:
                go_slow(fast[1], 0.05)
                m = lyrics_verify.compare(lyr, heard())
                lyr.match = m.similarity
                lyr.whisper_guided = lyrics_verify.place_lines(lyr, transcript, m)

        if not stems:
            # Sin la pista de voz no se puede sincronizar: se queda con la letra encontrada
            status = lib.LYR_TEXT if lyr and lyr.lines else lib.LYR_MISSING
            self.library.set_lyrics_status(song_id, status,
                                           "" if lyr else "Separa las pistas para poder transcribir la voz")
            return
        if lyr is None and transcript is not None and transcript.words and (st.auto_transcribe or force_transcribe):
            lyr = transcript
        if lyr is None and not (st.auto_transcribe or force_transcribe):
            if keep_fast_if_better(0.0):
                return
            self.library.set_lyrics_status(song_id, lib.LYR_MISSING, "No se encontró la letra")
            return

        # Alinear palabra a palabra (transcribiendo antes si sigue sin letra)
        stats = {}
        result = alignment.synchronize(
            song.vocals_path,
            lyr,
            language=language if language else (lyr.language if lyr else ""),
            device_pref=st.device,
            progress=span(0.45, 1.0) if transcript is not None else emit,
            cancel_event=self._cancel,
            whisper_model=st.whisper_model,
            align_mode=align_mode,
            backing_path=backing,
            stats=stats,
        )
        if keep_fast_if_better(stats.get("match", 0.0)):
            return
        keep_manual(result)
        result.match = lyr.match if lyr is not None else None
        self.library.save_lyrics(song_id, result)

    def _lyrics_candidates(self, song, verify, emit, lyrics_local, lyrics_search, parse_lrc, from_text):
        """Letras posibles: la del propio archivo (con ventaja si empatan) y las de internet."""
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
        self._local_lyrics = local
        return cands, bonus

    def _pick_lyrics(self, song, cands, bonus, verify, heard, lyrics_verify):
        """Elige la candidata comparándola con lo que oye Whisper (como antes de la 0.17)."""
        local = getattr(self, "_local_lyrics", None)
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
            chosen.whisper_guided = lyrics_verify.place_lines(chosen, tr, m)
        else:
            # LRC de otra edición de la canción: todas las líneas desplazadas lo mismo (el
            # alineado guiado de la 0.17 también lo detecta, pero ya que Whisper ha escuchado…)
            offset = lyrics_verify.line_offset(chosen, tr, m)
            if offset:
                print(f"Letra: los tiempos del LRC van {offset:+.2f} s desplazados; se corrigen")
                lyrics_verify.shift_lines(chosen, offset)
        return chosen
