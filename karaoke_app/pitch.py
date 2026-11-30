"""Tono (afinación): detección con YIN, contorno de referencia de la voz original y notas.

- `yin`: frecuencia fundamental de muchos fragmentos a la vez (vectorizado con FFT).
- `reference_contour`: el tono de la pista de voz separada, cada 10 ms, guardado en caché junto a
  las pistas (tono.npz). Se calcula una vez por canción.
- `contour_to_notes`: convierte el contorno en notas (barras) para dibujar la guía de tono.
- `MicAnalyzer`: tono del micrófono en directo, con el instante de la canción en que se cantó.
"""
from __future__ import annotations

import collections
import math
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

HOP = 0.01          # segundos entre medidas de tono
FMIN, FMAX = 70.0, 1000.0
NOTE_NAMES = ["Do", "Do#", "Re", "Re#", "Mi", "Fa", "Fa#", "Sol", "Sol#", "La", "La#", "Si"]
CACHE_NAME = "tono.npz"
CACHE_VERSION = 1


def hz_to_midi(f):
    f = np.asarray(f, dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        return 69.0 + 12.0 * np.log2(f / 440.0)


def note_name(midi: float) -> str:
    m = int(round(midi))
    return f"{NOTE_NAMES[m % 12]}{m // 12 - 1}"


def yin(frames: np.ndarray, sr: int, fmin: float = FMIN, fmax: float = FMAX,
        threshold: float = 0.15) -> tuple[np.ndarray, np.ndarray]:
    """frames: [n, N]. Devuelve (frecuencia en Hz con NaN si no hay tono claro, claridad 0..1)."""
    frames = np.asarray(frames, dtype=np.float64)
    if frames.ndim == 1:
        frames = frames[None, :]
    n, N = frames.shape
    tmin = max(2, int(sr / fmax))
    tmax = min(int(sr / fmin), N // 2)
    W = N - tmax
    if n == 0 or W <= tmin:
        return np.full(n, np.nan), np.zeros(n)
    frames = frames - frames.mean(axis=1, keepdims=True)
    size = 1 << int(math.ceil(math.log2(N + W)))
    fx = np.fft.rfft(frames, size)
    fw = np.fft.rfft(frames[:, :W], size)
    corr = np.fft.irfft(fx * np.conj(fw), size)[:, : tmax + 1]
    sq = np.concatenate([np.zeros((n, 1)), np.cumsum(frames ** 2, axis=1)], axis=1)
    e0 = sq[:, W][:, None]
    taus = np.arange(tmax + 1)
    e_tau = sq[:, taus + W] - sq[:, taus]
    d = np.maximum(e0 + e_tau - 2 * corr, 0.0)
    # Diferencia normalizada acumulada (CMND)
    cum = np.cumsum(d[:, 1:], axis=1)
    cmnd = np.ones_like(d)
    with np.errstate(divide="ignore", invalid="ignore"):
        cmnd[:, 1:] = np.where(cum > 0, d[:, 1:] * taus[1:] / cum, 1.0)
    region = cmnd[:, tmin:tmax]
    below = region < threshold
    has = below.any(axis=1)
    first = np.where(has, below.argmax(axis=1), region.argmin(axis=1))
    # Bajar hasta el mínimo local
    rows = np.arange(n)
    for _ in range(64):
        nxt = np.minimum(first + 1, region.shape[1] - 1)
        better = region[rows, nxt] < region[rows, first]
        if not better.any():
            break
        first = np.where(better, nxt, first)
    tau = first + tmin
    # Interpolación parabólica
    t0 = np.clip(tau - 1, 0, tmax)
    t2 = np.clip(tau + 1, 0, tmax)
    s0, s1, s2 = cmnd[rows, t0], cmnd[rows, tau], cmnd[rows, t2]
    denom = s0 + s2 - 2 * s1
    with np.errstate(divide="ignore", invalid="ignore"):
        shift = np.where(np.abs(denom) > 1e-12, 0.5 * (s0 - s2) / denom, 0.0)
    best = tau + np.clip(shift, -1, 1)
    clarity = 1.0 - np.clip(region[rows, first], 0, 1)
    voiced = (region[rows, first] < max(threshold * 2, 0.3)) & (best > 0)
    f0 = np.where(voiced, sr / best, np.nan)
    return f0, clarity


def _frames(x: np.ndarray, size: int, hop: int) -> np.ndarray:
    if len(x) < size:
        return np.zeros((0, size))
    n = 1 + (len(x) - size) // hop
    return np.lib.stride_tricks.sliding_window_view(x, size)[::hop][:n]


def track_pitch(x: np.ndarray, sr: int, hop_s: float = HOP, rel_silence: float = 0.04,
                abs_silence: float = 0.005, chunk: int = 2000) -> np.ndarray:
    """Tono en MIDI (NaN = sin voz) cada `hop_s` segundos, centrado en cada instante."""
    x = np.asarray(x, dtype=np.float64)
    if x.ndim > 1:
        x = x.mean(axis=1)
    # Para ir rápido se trabaja a ~22 kHz
    factor = max(1, int(sr // 22050))
    if factor > 1:
        from scipy.signal import resample_poly

        x = resample_poly(x, 1, factor)
        sr = sr // factor
    size = int(sr * 0.045)
    hop = max(1, int(round(sr * hop_s)))
    pad = np.concatenate([np.zeros(size // 2), x, np.zeros(size // 2)])
    frames = _frames(pad, size, hop)
    n_out = int(math.ceil(len(x) / hop))
    frames = frames[:n_out]
    rms = np.sqrt((frames ** 2).mean(axis=1)) if len(frames) else np.zeros(0)
    loud = rms > max(abs_silence, rel_silence * (np.percentile(rms, 95) if len(rms) else 0))
    out = np.full(len(frames), np.nan)
    for s in range(0, len(frames), chunk):
        idx = np.nonzero(loud[s:s + chunk])[0] + s
        if len(idx):
            f0, _ = yin(frames[idx], sr)
            out[idx] = hz_to_midi(f0)
    return out


def clean_contour(midi: np.ndarray, min_run: int = 6) -> np.ndarray:
    """Quita saltos sueltos (mediana de 5) y trozos con voz de menos de `min_run` medidas."""
    m = np.asarray(midi, dtype=float).copy()
    if len(m) >= 5:
        from scipy.ndimage import median_filter

        voiced = ~np.isnan(m)
        filled = np.where(voiced, m, 0.0)
        med = median_filter(filled, size=5, mode="nearest")
        m = np.where(voiced & (med > 0), med, np.nan)
        # medianas que mezclan 0 (silencio) con notas: quedarse con el original
        bad = voiced & (np.abs(m - np.where(voiced, midi, 0)) > 2)
        m[bad] = np.asarray(midi)[bad]
    voiced = ~np.isnan(m)
    # Trozos cortos fuera
    edges = np.diff(np.concatenate([[0], voiced.astype(int), [0]]))
    starts, ends = np.nonzero(edges == 1)[0], np.nonzero(edges == -1)[0]
    for s, e in zip(starts, ends):
        if e - s < min_run:
            m[s:e] = np.nan
    return m


@dataclass
class Note:
    start: float
    end: float
    midi: int


def contour_to_notes(midi: np.ndarray, hop: float = HOP, min_len: float = 0.08,
                     max_gap: float = 0.04) -> list[Note]:
    """Agrupa el contorno en notas: medidas seguidas en el mismo semitono."""
    notes: list[Note] = []
    m = np.asarray(midi, dtype=float)
    cur, start, last = None, 0, 0
    for i, v in enumerate(m):
        if np.isnan(v):
            continue
        r = int(round(v))
        if cur is not None and (abs(v - cur) <= 0.6 or r == cur) and (i - last) * hop <= max_gap + hop:
            last = i
            continue
        if cur is not None:
            notes.append(Note(start * hop, (last + 1) * hop, cur))
        cur, start, last = r, i, i
    if cur is not None:
        notes.append(Note(start * hop, (last + 1) * hop, cur))
    notes = [n for n in notes if n.end - n.start >= min_len]
    # Unir notas iguales separadas por un hueco muy corto
    merged: list[Note] = []
    for n in notes:
        if merged and merged[-1].midi == n.midi and n.start - merged[-1].end <= max_gap * 2:
            merged[-1].end = n.end
        else:
            merged.append(n)
    return merged


class Reference:
    """Tono de la voz original de una canción."""

    def __init__(self, midi: np.ndarray, hop: float = HOP):
        self.midi = np.asarray(midi, dtype=float)
        self.hop = hop
        self.notes = contour_to_notes(self.midi, hop)
        self.voiced = ~np.isnan(self.midi)
        v = self.midi[self.voiced]
        self.low = float(np.percentile(v, 3)) if len(v) else 55.0
        self.high = float(np.percentile(v, 97)) if len(v) else 72.0
        self.key = detect_key(self.midi)

    @property
    def has_voice(self) -> bool:
        return bool(self.voiced.sum() > 50)

    def notes_between(self, t0: float, t1: float) -> list[Note]:
        return [n for n in self.notes if n.end >= t0 and n.start <= t1]

    def at(self, t: float) -> float:
        i = int(round(t / self.hop))
        return float(self.midi[i]) if 0 <= i < len(self.midi) else float("nan")


def reference_contour(vocals_path: Path, cache_dir: Path | None = None) -> Reference:
    """Contorno de tono de la pista de voz (de la caché si está y es más nueva que la pista)."""
    vocals_path = Path(vocals_path)
    cache = (cache_dir or vocals_path.parent) / CACHE_NAME
    try:
        if cache.exists() and cache.stat().st_mtime >= vocals_path.stat().st_mtime:
            data = np.load(cache)
            if int(data["version"]) == CACHE_VERSION:
                return Reference(data["midi"], float(data["hop"]))
    except Exception:
        pass
    import soundfile as sf

    x, sr = sf.read(str(vocals_path), dtype="float32", always_2d=True)
    midi = clean_contour(track_pitch(x.mean(axis=1), sr))
    try:
        np.savez_compressed(cache, midi=midi.astype(np.float32), hop=HOP, version=CACHE_VERSION)
    except OSError:
        pass
    return Reference(midi)


def save_contour(vocals_path: Path, audio: np.ndarray, sr: int) -> None:
    """Calcula el contorno de una voz ya en memoria y lo deja en la caché junto a la pista.

    Se usa justo después de separar, así la primera vez que se canta la canción la guía de
    tono ya está lista. Da lo mismo que `reference_contour` leyendo el archivo.
    """
    vocals_path = Path(vocals_path)
    x = np.asarray(audio, dtype=np.float32)
    if x.ndim == 2:
        x = x.mean(axis=1)
    midi = clean_contour(track_pitch(x, sr))
    tmp = vocals_path.parent / ("tmp_" + CACHE_NAME)
    np.savez_compressed(tmp, midi=midi.astype(np.float32), hop=HOP, version=CACHE_VERSION)
    tmp.replace(vocals_path.parent / CACHE_NAME)


class ReferenceLoader:
    """Calcula la referencia en segundo plano (tarda unos segundos la primera vez)."""

    def __init__(self):
        self._lock = threading.Lock()
        self.key = None
        self.result: Reference | None = None
        self.busy = False
        self.error = ""

    def request(self, key, vocals_path: Path | None) -> None:
        with self._lock:
            if key == self.key:
                return
            self.key = key
            self.result = None
            self.error = ""
            if vocals_path is None or not Path(vocals_path).exists():
                self.busy = False
                return
            self.busy = True

        def work():
            try:
                ref = reference_contour(vocals_path)
                err = ""
            except Exception as exc:  # pista ilegible: sin guía, pero el karaoke sigue
                ref, err = None, str(exc)
            with self._lock:
                if self.key == key:
                    self.result, self.error, self.busy = ref, err, False

        threading.Thread(target=work, daemon=True, name="tono-referencia").start()


class MicAnalyzer:
    """Tono del micrófono. El callback de audio llama a `push`; la interfaz, a `process`.

    `push(samples, song_time)` guarda un bloque con el instante de la canción en que se cantó su
    primera muestra (None si la canción no avanza). `process()` devuelve [(instante, midi|NaN)].
    """

    def __init__(self, sr: int, maxlen: int = 2000):
        self.sr = int(sr)
        self.queue: collections.deque = collections.deque(maxlen=maxlen)
        self.size = int(self.sr * 0.045)
        self.hop = max(1, int(round(self.sr * HOP)))
        self.buf = np.zeros(0)
        self.buf_time: float | None = None   # instante de la canción de buf[0]
        self.last_midi = float("nan")
        self.last_level = 0.0
        self.rate = 1.0   # segundos de canción por segundo real (velocidad cambiada en la fase 5)

    def push(self, samples: np.ndarray, song_time: float | None) -> None:
        self.queue.append((np.array(samples, dtype=np.float32, copy=True), song_time))

    def process(self) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        while self.queue:
            samples, t = self.queue.popleft()
            if t is None:
                self.buf = np.zeros(0)
                self.buf_time = None
                self._live_only(samples)
                continue
            k = self.rate / self.sr  # segundos de canción por muestra
            expected = None if self.buf_time is None else self.buf_time + len(self.buf) * k
            if expected is None or abs(expected - t) > 0.05:  # salto (seek, pausa): empezar de nuevo
                self.buf = np.zeros(0)
                self.buf_time = t
            self.buf = np.concatenate([self.buf, samples])
            n = 0 if len(self.buf) < self.size else 1 + (len(self.buf) - self.size) // self.hop
            if n:
                frames = _frames(self.buf, self.size, self.hop)[:n]
                midi = self._pitch(frames)
                times = self.buf_time + (np.arange(n) * self.hop + self.size / 2) * k
                out.extend(zip(times.tolist(), midi.tolist()))
                cut = n * self.hop
                self.buf = self.buf[cut:]
                self.buf_time += cut * k
        return out

    def _live_only(self, samples: np.ndarray) -> None:
        """Sin canción en marcha: solo el tono actual (para la prueba del micro)."""
        if len(samples) >= self.size:
            self._pitch(samples[-self.size:][None, :])
        else:
            self.buf = np.concatenate([self.buf, samples])[-self.size:]
            if len(self.buf) == self.size:
                self._pitch(self.buf[None, :])

    def _pitch(self, frames: np.ndarray) -> np.ndarray:
        rms = np.sqrt((frames.astype(np.float64) ** 2).mean(axis=1))
        midi = np.full(len(frames), np.nan)
        loud = rms > 0.008
        if loud.any():
            f0, _ = yin(frames[loud], self.sr)
            midi[loud] = hz_to_midi(f0)
        self.last_midi = float(midi[-1]) if len(midi) else float("nan")
        self.last_level = float(rms[-1]) if len(rms) else 0.0
        return midi


# ---- tonalidad ---------------------------------------------------------------------------------
# Perfiles de Krumhansl-Kessler (peso de cada grado en una tonalidad mayor y menor)
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


@dataclass
class Key:
    tonic: int        # 0 = Do … 11 = Si
    mode: str         # "mayor" | "menor"
    confidence: float

    @property
    def label(self) -> str:
        return f"{NOTE_NAMES[self.tonic]} {self.mode}"


def detect_key(midi: np.ndarray) -> Key | None:
    """Tonalidad a partir del contorno de la voz (cuánto tiempo suena cada nota)."""
    m = np.asarray(midi, dtype=float)
    m = m[~np.isnan(m)]
    if len(m) < 100:
        return None
    hist = np.bincount(np.round(m).astype(int) % 12, minlength=12).astype(float)
    best = None
    for mode, prof in (("mayor", _MAJOR), ("menor", _MINOR)):
        for tonic in range(12):
            r = float(np.corrcoef(hist, np.roll(prof, tonic))[0, 1])
            if best is None or r > best.confidence:
                best = Key(tonic, mode, r)
    return best
