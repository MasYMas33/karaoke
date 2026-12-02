"""Prueba de latencia con pitido: cuánto tarda tu voz en volver por los altavoces o los cascos.

Se emiten unos pitidos cortos por la salida y se graban por la entrada del micro a la vez (en
un solo stream, como canta la app). El retraso entre lo que sale y lo que vuelve se busca con
correlación cruzada. Para medir, acerca el micro al altavoz o a los cascos.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import numpy as np

os.environ.setdefault("SD_ENABLE_ASIO", "1")

GOOD_MS = 15.0       # por encima se nota el retraso al cantar
OFFSET_LIMIT_MS = 300  # el mismo margen que el mando «Retardo» de la puntuación


@dataclass
class LatencyResult:
    roundtrip_ms: float        # medido: sale el pitido → vuelve por el micro
    reported_ms: float         # lo que dice el controlador (entrada + salida)
    confidence: float          # 0..1: lo claro que se oyó el pitido
    ok: bool                   # se oyó el pitido

    @property
    def good(self) -> bool:
        return self.ok and self.roundtrip_ms <= GOOD_MS


def probe_signal(sr: int, beeps: int = 4, spacing_s: float = 0.35, lead_s: float = 0.3) -> np.ndarray:
    """Pitidos de 1 kHz de 12 ms con envolvente suave, separados `spacing_s`."""
    sr = int(sr)
    n_beep = int(0.012 * sr)
    t = np.arange(n_beep) / sr
    beep = np.sin(2 * np.pi * 1000.0 * t) * np.hanning(n_beep)
    total = int((lead_s + beeps * spacing_s + 0.3) * sr)
    out = np.zeros(total)
    for k in range(beeps):
        s = int((lead_s + k * spacing_s) * sr)
        out[s:s + n_beep] += beep
    return (out * 0.5).astype(np.float32)


def estimate_delay(sent: np.ndarray, recorded: np.ndarray, sr: int, max_s: float = 0.25) -> tuple[float, float]:
    """Retraso (segundos) de `recorded` respecto a `sent`, y una confianza 0..1."""
    a = np.asarray(sent, dtype=np.float64).ravel()
    b = np.asarray(recorded, dtype=np.float64)
    if b.ndim == 2:  # el canal donde más se oye
        b = b[:, int(np.argmax(np.abs(b).max(axis=0)))]
    b = b.ravel()
    n = min(len(a), len(b))
    if n == 0 or not np.any(b):
        return 0.0, 0.0
    a, b = a[:n], b[:n] - b[:n].mean()
    size = 1 << int(np.ceil(np.log2(2 * n)))
    corr = np.fft.irfft(np.fft.rfft(b, size) * np.conj(np.fft.rfft(a, size)), size)
    max_lag = min(n - 1, int(max_s * sr))
    lags = corr[:max_lag + 1]
    k = int(np.argmax(np.abs(lags)))
    peak = float(np.abs(lags[k]))
    norm = float(np.sqrt(np.dot(a, a) * np.dot(b, b))) or 1.0
    conf = max(0.0, min(1.0, peak / norm * 2.0))
    # afinar con una parábola alrededor del máximo
    if 0 < k < max_lag:
        y0, y1, y2 = np.abs(lags[k - 1:k + 2])
        den = y0 - 2 * y1 + y2
        frac = 0.5 * (y0 - y2) / den if den else 0.0
    else:
        frac = 0.0
    return (k + frac) / sr, conf


def score_offset_ms(roundtrip_ms: float, reported_ms: float) -> int:
    """Ajuste de «Retardo» de la puntuación a partir de la prueba de latencia.

    La puntuación ya descuenta la latencia que dice el controlador (entrada + salida). Lo que
    falta es lo que el controlador no cuenta (búferes de seguridad, conversores): la diferencia
    entre lo medido y lo dicho. Tu voz llega más tarde de lo previsto, así que el ajuste es negativo.
    Se redondea a 5 ms, como el mando.
    """
    extra = float(roundtrip_ms) - max(0.0, float(reported_ms))
    ms = int(round(-extra / 5.0)) * 5
    return max(-OFFSET_LIMIT_MS, min(OFFSET_LIMIT_MS, ms))


def run(output_label: str, input_label: str, channel: int, samplerate: int, blocksize: int = 0,
        out_channel: int = 0) -> LatencyResult:
    """Mide en la tarjeta indicada. El reproductor debe tener cerrado su audio mientras tanto."""
    import sounddevice as sd

    from .player import device_info, find_device

    out_dev, in_dev = find_device(output_label), find_device(input_label)
    in_info = device_info(input_label) if input_label else None
    out_info = device_info(output_label) if output_label else None
    sr = int(samplerate or (out_info.default_samplerate if out_info else 48000))
    in_ch = max(1, min(channel + 1, in_info.max_input if in_info else channel + 1))
    out_ch = max(2, min(out_channel + 2, out_info.max_output if out_info else 2))
    sig = probe_signal(sr)
    play = np.zeros((len(sig), out_ch), np.float32)
    play[:, out_channel] = sig
    play[:, min(out_channel + 1, out_ch - 1)] = sig
    rec = sd.playrec(play, samplerate=sr, channels=in_ch, device=(in_dev, out_dev), dtype="float32",
                     latency="low", blocksize=blocksize or None, blocking=True)
    try:
        st = sd.get_stream()
        lat = st.latency
        reported = (float(lat[0]) + float(lat[1])) * 1000.0
    except Exception:
        reported = 0.0
    delay, conf = estimate_delay(sig, rec[:, min(channel, rec.shape[1] - 1)], sr)
    heard = conf > 0.25 and float(np.abs(rec).max()) > 0.003
    return LatencyResult(round(delay * 1000.0, 1), round(reported, 1), conf, heard)
