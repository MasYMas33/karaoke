"""Volumen percibido de cada canción (LUFS, norma ITU-R BS.1770-4) para igualarlas al reproducir.

Al analizar una canción se mide su sonoridad integrada y se guarda en la biblioteca. Al
cargarla, el reproductor aplica la ganancia que la lleva a `TARGET_LUFS` (como ReplayGain):
así el micro no queda bajo en una canción y alto en la siguiente. Las pistas en disco no se
tocan. Las canciones analizadas antes de esta versión se miden solas en segundo plano.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

TARGET_LUFS = -14.0           # la referencia de las plataformas de streaming
MAX_BOOST_DB = 6.0            # el limitador de la salida evita que se sature al subir
MAX_CUT_DB = -12.0
UNKNOWN = 0.0                 # en la biblioteca: aún sin medir (una sonoridad real siempre es < 0)


def _k_weighting(sr: int):
    """Los dos filtros de la ponderación K (estante de agudos + paso alto), para cualquier frecuencia."""
    # Coeficientes analógicos de la norma, llevados a `sr` con la transformada bilineal (pyloudnorm)
    G, Q, fc = 3.999843853973347, 0.7071752369554196, 1681.974450955533
    K = math.tan(math.pi * fc / sr)
    Vh = 10 ** (G / 20.0)
    Vb = Vh ** 0.4996667741545416
    a0 = 1.0 + K / Q + K * K
    b1 = [(Vh + Vb * K / Q + K * K) / a0, 2.0 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0]
    a1 = [1.0, 2.0 * (K * K - 1.0) / a0, (1.0 - K / Q + K * K) / a0]
    Q2, fc2 = 0.5003270373238773, 38.13547087602444
    K = math.tan(math.pi * fc2 / sr)
    a0 = 1.0 + K / Q2 + K * K
    b2 = [1.0, -2.0, 1.0]
    a2 = [1.0, 2.0 * (K * K - 1.0) / a0, (1.0 - K / Q2 + K * K) / a0]
    return (b1, a1), (b2, a2)


def integrated_loudness(data: np.ndarray, sr: int) -> float:
    """Sonoridad integrada en LUFS de audio [muestras, canales] (o mono). −70 si es silencio."""
    from scipy.signal import lfilter

    x = np.asarray(data, dtype=np.float64)
    if x.ndim == 1:
        x = x[:, None]
    x = x[:, :2]
    if len(x) < int(0.4 * sr):
        return -70.0
    (b1, a1), (b2, a2) = _k_weighting(int(sr))
    y = lfilter(b2, a2, lfilter(b1, a1, x, axis=0), axis=0)
    # bloques de 400 ms con 75 % de solape
    block, step = int(0.4 * sr), int(0.1 * sr)
    sq = np.concatenate([np.zeros((1, y.shape[1])), np.cumsum(y * y, axis=0)])
    starts = np.arange(0, len(y) - block + 1, step)
    z = (sq[starts + block] - sq[starts]) / block         # potencia media por bloque y canal
    power = z.sum(axis=1)                                   # canales izquierdo y derecho con peso 1
    with np.errstate(divide="ignore"):
        lk = -0.691 + 10 * np.log10(np.maximum(power, 1e-20))
    gated = power[lk > -70.0]
    if not len(gated):
        return -70.0
    rel = -0.691 + 10 * math.log10(gated.mean()) - 10.0
    gated = power[(lk > -70.0) & (lk > rel)]
    if not len(gated):
        return -70.0
    return float(-0.691 + 10 * math.log10(gated.mean()))


def measure_file(path: Path) -> float:
    from .audio_io import load_audio

    data, sr = load_audio(Path(path))
    return integrated_loudness(data, sr)


def measure_stems(paths: list[Path]) -> float:
    """La sonoridad de la canción completa sumando sus pistas separadas."""
    from .audio_io import load_audio, to_stereo

    total, sr = None, None
    for path in paths:
        data, rate = load_audio(Path(path))
        data = to_stereo(data)
        if total is None:
            total, sr = data.astype(np.float64), rate
        else:
            n = min(len(total), len(data))
            total = total[:n] + data[:n]
    if total is None:
        return -70.0
    return integrated_loudness(total, sr)


def measure_song(song) -> float:
    """Mide la canción: el archivo original si está, si no la suma de las pistas."""
    try:
        if song.original_path.exists():
            return measure_file(song.original_path)
    except Exception:
        pass
    if song.uses_stem_file():
        from .audio_io import load_audio

        data, sr = load_audio(song.stem_file, "master")
        return integrated_loudness(data, sr)
    if song.has_stems():
        return measure_stems([song.stem_path(n) for n in song.available_stems()])
    raise FileNotFoundError(f"No se encuentra el audio de «{song.title}»")


def gain_for(lufs: float, target: float = TARGET_LUFS) -> float:
    """Ganancia lineal para llevar la canción al objetivo (1.0 si no se conoce su sonoridad)."""
    if not lufs or lufs >= 0 or lufs <= -69.0:
        return 1.0
    db = max(MAX_CUT_DB, min(MAX_BOOST_DB, target - lufs))
    return 10 ** (db / 20.0)
