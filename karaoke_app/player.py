"""Reproductor multipista: mezcla las pistas separadas en tiempo real.

Usa PortAudio (sounddevice) con ASIO activado en Windows, además de WASAPI y MME.
"""
from __future__ import annotations

import collections
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

os.environ.setdefault("SD_ENABLE_ASIO", "1")  # debe ir antes de importar sounddevice

from .audio_io import load_audio, to_stereo  # noqa: E402
from .mic_fx import FxParams, MicChain  # noqa: E402
from .pitch import MicAnalyzer  # noqa: E402

try:
    import sounddevice as sd  # noqa: E402
except Exception:  # sin PortAudio o sin ningún dispositivo de audio: la app abre igual
    sd = None


@dataclass
class AudioDevice:
    index: int
    name: str
    hostapi: str
    max_output: int
    max_input: int
    default_samplerate: float

    @property
    def label(self) -> str:
        return f"{self.hostapi} :: {self.name}"


def list_devices() -> list[AudioDevice]:
    if sd is None:
        return []
    hostapis = sd.query_hostapis()
    devices = []
    for i, d in enumerate(sd.query_devices()):
        devices.append(
            AudioDevice(
                index=i,
                name=d["name"],
                hostapi=hostapis[d["hostapi"]]["name"],
                max_output=d["max_output_channels"],
                max_input=d["max_input_channels"],
                default_samplerate=d["default_samplerate"],
            )
        )
    return devices


def output_devices(api: str = "") -> list[AudioDevice]:
    return [d for d in list_devices() if d.max_output >= 1 and (not api or d.hostapi == api)]


def input_devices(api: str = "") -> list[AudioDevice]:
    return [d for d in list_devices() if d.max_input >= 1 and (not api or d.hostapi == api)]


def host_apis() -> list[str]:
    """APIs de audio disponibles (ASIO primero: es la de menor latencia)."""
    if sd is None:
        return []
    names = [h["name"] for h in sd.query_hostapis() if h.get("devices")]
    order = ["ASIO", "Windows WASAPI", "Windows WDM-KS", "Windows DirectSound", "MME"]
    return sorted(names, key=lambda n: order.index(n) if n in order else len(order))


def device_info(label: str) -> AudioDevice | None:
    for d in list_devices():
        if d.label == label:
            return d
    return None


def resample(data: np.ndarray, src: int, dst: int) -> np.ndarray:
    from math import gcd

    from scipy.signal import resample_poly

    g = gcd(int(src), int(dst))
    return resample_poly(data, dst // g, src // g, axis=0).astype(np.float32)


def find_device(label: str) -> int | None:
    if not label:
        return None
    for d in list_devices():
        if d.label == label:
            return d.index
    return None


class MultitrackPlayer:
    """Reproduce varias pistas sincronizadas con volumen, silencio y solo por pista."""

    def __init__(self):
        self._lock = threading.Lock()
        self.tracks: dict[str, np.ndarray] = {}
        # Tono y velocidad (fase 5): `tracks` puede ser una versión procesada de `original_tracks`.
        # `position` y `length` cuentan muestras de lo que suena; `time`, `duration` y `seek`
        # hablan siempre en segundos de la canción original (la letra y la guía no cambian).
        self.original_tracks: dict[str, np.ndarray] = {}
        self.tempo = 1.0
        self.semitones = 0
        self.gains: dict[str, float] = {}
        self.mutes: dict[str, bool] = {}
        self.solos: dict[str, bool] = {}
        self.master = 1.0
        self.samplerate = 44100
        self.length = 0
        self.position = 0
        self.playing = False
        self.device_label = ""
        self._stream = None
        self.levels: dict[str, float] = {}  # pico de cada pista en el último bloque (ya con su volumen)
        self.master_level = 0.0
        # Audio profesional (fase 4)
        self.blocksize = 0           # 0 = el que elija el controlador
        self.forced_rate = 0         # 0 = la frecuencia de la canción; si no, se convierten las pistas
        # Micrófono
        self.mic_enabled = False
        self.mic_monitor = True      # oír el micro por la salida (si no, solo se analiza el tono)
        self.input_label = ""
        self.input_channel = 0       # canal de la entrada (0 = el primero)
        self.mic_offset = 0.0        # ajuste fino del retardo del micro para la puntuación (s)
        self.mic_params = FxParams()
        self.mic_chain: MicChain | None = None
        self.mic_analyzer: MicAnalyzer | None = None
        self.mic_level = 0.0
        self.mic_error = ""          # por qué no se pudo abrir el micro
        self.duplex = False          # entrada y salida en el mismo stream (lo normal con ASIO)
        self._in_stream = None       # entrada aparte cuando no se puede abrir en el mismo stream
        self._mic_fifo: collections.deque = collections.deque(maxlen=64)

    # ---- tiempo que se oye -------------------------------------------------
    @property
    def output_latency(self) -> float:
        """Retraso entre lo que se mezcla y lo que sale por el altavoz (segundos)."""
        try:
            lat = self._stream.latency if self._stream is not None else 0.0
            return float(lat[1] if isinstance(lat, (tuple, list)) else lat)
        except Exception:
            return 0.0

    @property
    def input_latency(self) -> float:
        """Retraso entre lo que entra por el micro y lo que nos llega (segundos)."""
        try:
            if self.duplex and self._stream is not None:
                return float(self._stream.latency[0])
            if self._in_stream is not None:
                return float(self._in_stream.latency)
        except Exception:
            pass
        return 0.0

    @property
    def stream_rate(self) -> int:
        return int(self.samplerate)

    @property
    def running(self) -> bool:
        return self._stream is not None and self._stream.active

    @property
    def heard_time(self) -> float:
        """Instante de la canción que se está oyendo ahora (descontando el retraso de la salida)."""
        t = self.time
        return max(0.0, t - self.output_latency * self.tempo) if self.playing else t

    # ---- carga -----------------------------------------------------------
    def load(self, paths: dict[str, Path]) -> None:
        self.stop()
        tracks: dict[str, np.ndarray] = {}
        sr = None
        for name, path in paths.items():
            data, rate = load_audio(path)
            if sr is None:
                sr = rate
            elif rate != sr:
                raise RuntimeError(f"La pista {name} tiene otra frecuencia ({rate} Hz frente a {sr} Hz)")
            tracks[name] = to_stereo(data)
        if self.forced_rate and sr and sr != self.forced_rate:
            tracks = {n: resample(t, sr, self.forced_rate) for n, t in tracks.items()}
            sr = self.forced_rate
        length = max((len(t) for t in tracks.values()), default=0)
        for name, t in tracks.items():  # igualar longitudes
            if len(t) < length:
                tracks[name] = np.vstack([t, np.zeros((length - len(t), 2), np.float32)])
        with self._lock:
            self.tracks = tracks
            self.original_tracks = tracks
            self.tempo = 1.0
            self.semitones = 0
            self.samplerate = sr or 44100
            self.length = length
            self.position = 0
            for name in tracks:
                self.gains.setdefault(name, 1.0)
                self.mutes.setdefault(name, False)
                self.solos.setdefault(name, False)
        self.ensure_monitor()

    def unload(self) -> None:
        self.stop()
        with self._lock:
            self.tracks = {}
            self.original_tracks = {}
            self.tempo = 1.0
            self.semitones = 0
            self.length = 0
            self.position = 0
        self.ensure_monitor()

    # ---- control ---------------------------------------------------------
    @property
    def duration(self) -> float:
        """Duración de la canción original (segundos)."""
        return self.length / self.samplerate * self.tempo if self.samplerate else 0.0

    @property
    def time(self) -> float:
        """Punto de la canción original que se está mezclando (segundos)."""
        return self.position / self.samplerate * self.tempo if self.samplerate else 0.0

    def seek(self, seconds: float) -> None:
        with self._lock:
            self.position = int(max(0, min(self.length, seconds / self.tempo * self.samplerate)))

    def set_variant(self, tracks: dict[str, np.ndarray], tempo: float, semitones: int) -> None:
        """Cambia a otra versión de las mismas pistas (otro tono o velocidad) sin cortar."""
        length = max((len(t) for t in tracks.values()), default=0)
        with self._lock:
            if not self.tracks or set(tracks) != set(self.tracks):
                return
            song_t = self.position / self.samplerate * self.tempo
            self.tracks = tracks
            self.length = length
            self.tempo = float(tempo)
            self.semitones = int(semitones)
            self.position = int(max(0, min(length, song_t / self.tempo * self.samplerate)))

    def set_gain(self, name: str, gain: float) -> None:
        self.gains[name] = float(gain)

    def set_mute(self, name: str, muted: bool) -> None:
        self.mutes[name] = bool(muted)

    def set_solo(self, name: str, solo: bool) -> None:
        self.solos[name] = bool(solo)

    def set_master(self, gain: float) -> None:
        self.master = max(0.0, float(gain))

    def set_device(self, label: str) -> None:
        self.device_label = label
        self.restart()

    def configure(self, *, output: str | None = None, input_label: str | None = None,
                  input_channel: int | None = None, blocksize: int | None = None,
                  forced_rate: int | None = None) -> None:
        """Cambia los dispositivos o el búfer y vuelve a abrir el audio si estaba abierto."""
        if output is not None:
            self.device_label = output
        if input_label is not None:
            self.input_label = input_label
        if input_channel is not None:
            self.input_channel = max(0, int(input_channel))
        if blocksize is not None:
            self.blocksize = max(0, int(blocksize))
        if forced_rate is not None:
            self.forced_rate = max(0, int(forced_rate))
        self.restart()

    def restart(self) -> None:
        was_playing = self.playing
        was_open = self._stream is not None
        self._close_stream()
        if was_playing:
            self.play()
        elif was_open or self.mic_enabled:
            self.ensure_monitor()

    # ---- micrófono ---------------------------------------------------------
    def set_mic_enabled(self, on: bool) -> None:
        on = bool(on)
        if on == self.mic_enabled:
            return
        self.mic_enabled = on
        self.mic_error = ""
        self.restart()
        if not on:
            self.mic_level = 0.0
            if not self.playing:
                self._close_stream()

    def set_mic_params(self, params: FxParams) -> None:
        self.mic_params = params
        if self.mic_chain is not None:
            self.mic_chain.params = params

    def ensure_monitor(self) -> None:
        """Con el micro activado, el audio queda abierto aunque no suene ninguna canción."""
        if self.mic_enabled and self._stream is None and sd is not None:
            try:
                self._open_stream()
                self._stream.start()
            except Exception as exc:
                self.mic_error = str(exc)
                self._close_stream()

    def play(self) -> None:
        if sd is None:
            raise RuntimeError("No hay sistema de audio disponible (PortAudio).")
        if not self.tracks:
            return
        if self.position >= self.length:
            self.position = 0
        if self._stream is not None and int(self._stream.samplerate) != int(self.samplerate):
            self._close_stream()  # el micro estaba abierto con otra frecuencia
        if self._stream is None:
            self._open_stream()
        elif not self._stream.stopped and not self.mic_enabled:
            self._stream.stop()  # tras terminar la canción el stream queda inactivo pero no parado
        self.playing = True
        if self._stream.stopped:
            self._stream.start()

    def pause(self) -> None:
        self.playing = False
        self.levels = {}
        self.master_level = 0.0
        if self._stream is not None and not self.mic_enabled:
            self._stream.stop()

    def toggle(self) -> None:
        self.pause() if self.playing else self.play()

    def stop(self) -> None:
        self.playing = False
        self._close_stream()
        self.position = 0

    def _open_stream(self) -> None:
        """Abre la salida y, si el micro está activado, la entrada.

        Primero se intenta un único stream de entrada y salida (dúplex: la menor latencia, y lo
        único posible con ASIO). Si no se puede (dispositivos de distinta API o tarjeta), se abre
        la entrada aparte y sus muestras se pasan a la salida por una cola.
        """
        rate = int(self.samplerate if self.tracks or not self.forced_rate else self.forced_rate)
        if not self.tracks and not self.forced_rate:
            info = device_info(self.device_label)
            rate = int(info.default_samplerate) if info else 48000
            self.samplerate = rate
        out_dev = find_device(self.device_label)
        common = dict(samplerate=rate, dtype="float32", latency="low", blocksize=self.blocksize or 0)
        self.duplex = False
        self.mic_error = ""
        if self.mic_enabled:
            in_dev = find_device(self.input_label)
            info = device_info(self.input_label) if self.input_label else None
            if self.input_label and info is None:
                self.mic_error = f"No se encuentra la entrada «{self.input_label}»"
            in_channels = max(1, min(self.input_channel + 1, info.max_input if info else 1))
            self.mic_chain = MicChain(rate, self.mic_params)
            self.mic_analyzer = MicAnalyzer(rate)
            self._mic_fifo.clear()
            if not self.mic_error:
                try:
                    self._stream = sd.Stream(device=(in_dev, out_dev), channels=(in_channels, 2),
                                             callback=self._duplex_callback, **common)
                    self.duplex = True
                    return
                except Exception as exc:  # p. ej. entrada y salida en APIs distintas
                    duplex_error = exc
                try:
                    self._in_stream = sd.InputStream(device=in_dev, channels=in_channels,
                                                     callback=self._input_callback, **common)
                    self._in_stream.start()
                except Exception as exc:
                    self._in_stream = None
                    self.mic_error = f"No se pudo abrir el micrófono: {exc or duplex_error}"
        self._stream = sd.OutputStream(device=out_dev, channels=2, callback=self._callback, **common)

    def _close_stream(self) -> None:
        for attr in ("_stream", "_in_stream"):
            stream = getattr(self, attr)
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
                setattr(self, attr, None)
        self.duplex = False
        self.playing = False

    # ---- mezcla ----------------------------------------------------------
    def effective_gains(self) -> dict[str, float]:
        any_solo = any(self.solos.get(n) for n in self.tracks)
        out = {}
        for name in self.tracks:
            if self.mutes.get(name) or (any_solo and not self.solos.get(name)):
                out[name] = 0.0
            else:
                out[name] = self.gains.get(name, 1.0)
        return out

    def mix(self, start: int, frames: int) -> np.ndarray:
        out = np.zeros((frames, 2), np.float32)
        end = min(start + frames, self.length)
        n = max(0, end - start)
        levels = {}
        if n:
            for name, gain in self.effective_gains().items():
                if gain > 0:
                    chunk = self.tracks[name][start:end] * gain
                    out[:n] += chunk
                    levels[name] = float(np.abs(chunk).max()) * self.master
                else:
                    levels[name] = 0.0
            out *= self.master
            np.clip(out, -1.0, 1.0, out=out)
        self.levels = levels
        self.master_level = float(np.abs(out).max()) if n else 0.0
        return out

    def _song_block(self, outdata, frames) -> None:
        """Escribe en outdata el siguiente bloque de la canción (o silencio)."""
        if not self.playing or not self.tracks:
            outdata.fill(0)
            self.levels = {}
            self.master_level = 0.0
            return
        outdata[:] = self.mix(self.position, frames)
        self.position += frames
        if self.position >= self.length:
            self.position = self.length
            self.playing = False

    def _mic_block(self, mono: np.ndarray, outdata, song_time: float | None) -> None:
        chain = self.mic_chain
        if chain is None:
            return
        wet = chain.process(mono)
        self.mic_level = chain.level
        if self.mic_monitor:
            outdata[: len(wet)] += wet
            np.clip(outdata, -1.0, 1.0, out=outdata)
        if self.mic_analyzer is not None:
            self.mic_analyzer.rate = self.tempo
            self.mic_analyzer.push(mono, song_time)

    def _mic_song_time(self) -> float | None:
        """Instante de la canción que oía quien canta cuando entró al micro este bloque."""
        if not self.playing or not self.tracks:
            return None
        lag = self.output_latency + self.input_latency
        return (self.position / self.samplerate - lag) * self.tempo + self.mic_offset

    def _duplex_callback(self, indata, outdata, frames, _time, _status):
        with self._lock:
            t = self._mic_song_time()
            self._song_block(outdata, frames)
            if self.mic_enabled:
                ch = min(self.input_channel, indata.shape[1] - 1)
                self._mic_block(indata[:, ch], outdata, t)

    def _input_callback(self, indata, frames, _time, _status):
        ch = min(self.input_channel, indata.shape[1] - 1)
        self._mic_fifo.append(indata[:, ch].copy())

    def _callback(self, outdata, frames, _time, _status):
        with self._lock:
            t = self._mic_song_time()
            self._song_block(outdata, frames)
            if self.mic_enabled and self._in_stream is not None:
                mono = self._take_fifo(frames)
                if mono is not None:
                    self._mic_block(mono, outdata, t)
            if not self.playing and not self.mic_enabled:
                raise sd.CallbackStop()

    def _take_fifo(self, frames: int) -> np.ndarray | None:
        if not self._mic_fifo:
            return None
        while len(self._mic_fifo) > 6:  # la entrada va por delante: no acumular retraso
            self._mic_fifo.popleft()
        parts, n = [], 0
        while self._mic_fifo and n < frames:
            part = self._mic_fifo.popleft()
            if n + len(part) > frames:  # lo que sobra vuelve a la cola
                self._mic_fifo.appendleft(part[frames - n:])
                part = part[: frames - n]
            parts.append(part)
            n += len(part)
        return np.concatenate(parts)
