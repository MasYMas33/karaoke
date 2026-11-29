"""Cambio de tono y de velocidad de las pistas separadas.

Se procesa cada pista por separado con Rubber Band (a través de `pedalboard`), así el mezclador
sigue funcionando igual. Cambiar el tono no cambia la velocidad y cambiar la velocidad no cambia el
tono. El trabajo se hace en segundo plano: mientras tanto la canción sigue sonando como estaba y,
cuando la versión nueva está lista, el reproductor cambia a ella en el mismo punto de la canción.

Las versiones hechas se guardan en una caché en disco (%LOCALAPPDATA%\\Karaoke IA\\tono-velocidad),
así volver a cantar una canción con el mismo ajuste es instantáneo.
"""
from __future__ import annotations

import hashlib
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import config

MIN_SEMITONES, MAX_SEMITONES = -6, 6
MIN_TEMPO, MAX_TEMPO = 0.70, 1.30
TEMPO_STEP = 0.05
CACHE_DIR = config.DATA_DIR / "tono-velocidad"
CACHE_LIMIT_BYTES = 3 * 1024 ** 3  # se borran las versiones más antiguas por encima de 3 GB


def clamp_semitones(value: int) -> int:
    return int(max(MIN_SEMITONES, min(MAX_SEMITONES, int(round(value)))))


def clamp_tempo(value: float) -> float:
    return float(max(MIN_TEMPO, min(MAX_TEMPO, round(float(value) / TEMPO_STEP) * TEMPO_STEP)))


def is_neutral(tempo: float, semitones: int) -> bool:
    return abs(tempo - 1.0) < 1e-6 and semitones == 0


def describe(tempo: float, semitones: int) -> str:
    """Texto corto para la pantalla: «Tono +2 · Velocidad 90 %»."""
    parts = []
    if semitones:
        parts.append(f"Tono {semitones:+d}")
    if abs(tempo - 1.0) > 1e-6:
        parts.append(f"Velocidad {int(round(tempo * 100))} %")
    return " · ".join(parts) or "Tono y velocidad originales"


def available() -> bool:
    try:
        import pedalboard  # noqa: F401
    except Exception:
        return False
    return True


def stretch(audio: np.ndarray, sr: int, tempo: float, semitones: int) -> np.ndarray:
    """Una pista (muestras, canales) a otra velocidad y tono. Devuelve (muestras/tempo, canales)."""
    if is_neutral(tempo, semitones):
        return audio
    try:
        import pedalboard
    except Exception as exc:  # pragma: no cover - solo si falta en la instalación
        raise RuntimeError("Falta el componente de cambio de tono (pedalboard). Reinstala la app.") from exc
    out = pedalboard.time_stretch(
        np.ascontiguousarray(audio.T, dtype=np.float32), float(sr),
        stretch_factor=float(tempo), pitch_shift_in_semitones=float(semitones),
    )
    return np.ascontiguousarray(out.T, dtype=np.float32)


def render(tracks: dict[str, np.ndarray], sr: int, tempo: float, semitones: int,
           progress=None, cancel=None, workers: int = 0) -> dict[str, np.ndarray] | None:
    """Procesa todas las pistas en paralelo. Devuelve None si se cancela."""
    names = list(tracks)
    if not names:
        return {}
    length = int(round(max(len(t) for t in tracks.values()) / tempo))
    out: dict[str, np.ndarray] = {}
    done = 0
    lock = threading.Lock()

    def one(name):
        nonlocal done
        if cancel is not None and cancel():
            return
        y = stretch(tracks[name], sr, tempo, semitones)
        if len(y) < length:
            y = np.vstack([y, np.zeros((length - len(y), y.shape[1]), np.float32)])
        with lock:
            out[name] = y[:length]
            done += 1
            if progress:
                progress(done / len(names))

    import os

    n = workers or max(1, min(len(names), (os.cpu_count() or 2)))
    with ThreadPoolExecutor(n) as ex:
        list(ex.map(one, names))  # pedalboard suelta el GIL: las pistas van a la vez
    if cancel is not None and cancel():
        return None
    return out


# ---- caché en disco -----------------------------------------------------------
def cache_key(song_key: str, sr: int, tempo: float, semitones: int) -> str:
    raw = f"{song_key}|{sr}|{tempo:.3f}|{semitones:+d}"
    return hashlib.blake2b(raw.encode("utf-8"), digest_size=10).hexdigest()


def cache_load(key: str, names, cache_dir: Path | None = None) -> dict[str, np.ndarray] | None:
    folder = (cache_dir or CACHE_DIR) / key
    if not (folder / "ok").exists():
        return None
    import soundfile as sf

    try:
        out = {n: sf.read(str(folder / f"{n}.flac"), dtype="float32", always_2d=True)[0] for n in names}
    except Exception:
        return None
    try:
        (folder / "ok").touch()  # para saber cuál se usó hace menos
    except OSError:
        pass
    return out


def cache_save(key: str, tracks: dict[str, np.ndarray], sr: int, cache_dir: Path | None = None) -> None:
    import soundfile as sf

    base = cache_dir or CACHE_DIR
    folder = base / key
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in tracks.items():
            sf.write(str(folder / f"{name}.flac"), np.clip(data, -1, 1), sr, subtype="PCM_16")
        (folder / "ok").write_text("1", encoding="utf-8")
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        return
    prune_cache(base)


def prune_cache(base: Path | None = None, limit: int = CACHE_LIMIT_BYTES) -> None:
    base = base or CACHE_DIR
    try:
        entries = []
        for d in base.iterdir():
            if d.is_dir():
                size = sum(f.stat().st_size for f in d.iterdir() if f.is_file())
                mark = d / "ok"
                entries.append((mark.stat().st_mtime if mark.exists() else 0, size, d))
    except OSError:
        return
    total = sum(e[1] for e in entries)
    for _mtime, size, d in sorted(entries, key=lambda e: e[0]):
        if total <= limit:
            break
        shutil.rmtree(d, ignore_errors=True)
        total -= size


class Transformer:
    """Prepara en segundo plano la versión de la canción con otro tono o velocidad.

    La interfaz llama a `request(...)` y luego, en cada fotograma, a `take()`: cuando la versión
    está lista la devuelve (una sola vez) para pasarla al reproductor.
    """

    def __init__(self, cache_dir: Path | None = None, use_cache: bool = True):
        self._lock = threading.Lock()
        self.cache_dir = cache_dir
        self.use_cache = use_cache
        self.target: tuple | None = None    # (song_key, tempo, semitones) pedido
        self.progress = 0.0
        self.busy = False
        self.error = ""
        self._ready: tuple | None = None    # (song_key, tempo, semitones, tracks)
        self._gen = 0
        self.started = 0.0

    def cancel(self) -> None:
        with self._lock:
            self._gen += 1
            self.target = None
            self.busy = False
            self._ready = None

    def request(self, song_key: str, tracks: dict[str, np.ndarray], sr: int, tempo: float,
                semitones: int) -> None:
        target = (song_key, round(tempo, 3), int(semitones))
        with self._lock:
            if target == self.target:
                return
            self._gen += 1
            gen = self._gen
            self.target = target
            self._ready = None
            self.error = ""
            self.progress = 0.0
            if is_neutral(tempo, semitones):
                self._ready = (*target, tracks)
                self.busy = False
                return
            self.busy = True
            self.started = time.monotonic()

        def cancelled():
            return self._gen != gen

        def set_progress(frac):
            if not cancelled():
                self.progress = frac

        def work():
            key = cache_key(song_key, sr, tempo, semitones)
            out, err, fresh = None, "", False
            try:
                if self.use_cache:
                    out = cache_load(key, tracks.keys(), self.cache_dir)
                if out is None:
                    out = render(tracks, sr, tempo, semitones, set_progress, cancelled)
                    fresh = out is not None
            except Exception as exc:
                out, err = None, str(exc)
            with self._lock:
                if self._gen != gen:
                    return
                self.busy = False
                self.error = err
                if out is not None:
                    self._ready = (*target, out)
            if fresh and self.use_cache:  # se guarda después: la canción ya suena con el cambio
                cache_save(key, out, sr, self.cache_dir)

        threading.Thread(target=work, daemon=True, name="tono-velocidad").start()

    def take(self):
        """(song_key, tempo, semitones, pistas) cuando hay una versión nueva lista; si no, None."""
        with self._lock:
            ready, self._ready = self._ready, None
        return ready
