"""Reproductor multipista: mezcla las pistas separadas en tiempo real.

Usa PortAudio (sounddevice) con ASIO activado en Windows, además de WASAPI y MME.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

os.environ.setdefault("SD_ENABLE_ASIO", "1")  # debe ir antes de importar sounddevice

from .audio_io import load_audio, to_stereo  # noqa: E402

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


def output_devices() -> list[AudioDevice]:
    return [d for d in list_devices() if d.max_output >= 2]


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

    # ---- tiempo que se oye -------------------------------------------------
    @property
    def output_latency(self) -> float:
        """Retraso entre lo que se mezcla y lo que sale por el altavoz (segundos)."""
        try:
            lat = self._stream.latency if self._stream is not None else 0.0
            return float(lat[0] if isinstance(lat, (tuple, list)) else lat)
        except Exception:
            return 0.0

    @property
    def heard_time(self) -> float:
        """Instante de la canción que se está oyendo ahora (descontando el retraso de la salida)."""
        t = self.time
        return max(0.0, t - self.output_latency) if self.playing else t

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
        length = max((len(t) for t in tracks.values()), default=0)
        for name, t in tracks.items():  # igualar longitudes
            if len(t) < length:
                tracks[name] = np.vstack([t, np.zeros((length - len(t), 2), np.float32)])
        with self._lock:
            self.tracks = tracks
            self.samplerate = sr or 44100
            self.length = length
            self.position = 0
            for name in tracks:
                self.gains.setdefault(name, 1.0)
                self.mutes.setdefault(name, False)
                self.solos.setdefault(name, False)

    def unload(self) -> None:
        self.stop()
        with self._lock:
            self.tracks = {}
            self.length = 0
            self.position = 0

    # ---- control ---------------------------------------------------------
    @property
    def duration(self) -> float:
        return self.length / self.samplerate if self.samplerate else 0.0

    @property
    def time(self) -> float:
        return self.position / self.samplerate if self.samplerate else 0.0

    def seek(self, seconds: float) -> None:
        with self._lock:
            self.position = int(max(0, min(self.length, seconds * self.samplerate)))

    def set_gain(self, name: str, gain: float) -> None:
        self.gains[name] = float(gain)

    def set_mute(self, name: str, muted: bool) -> None:
        self.mutes[name] = bool(muted)

    def set_solo(self, name: str, solo: bool) -> None:
        self.solos[name] = bool(solo)

    def set_master(self, gain: float) -> None:
        self.master = max(0.0, float(gain))

    def set_device(self, label: str) -> None:
        was_playing = self.playing
        self._close_stream()
        self.device_label = label
        if was_playing:
            self.play()

    def play(self) -> None:
        if sd is None:
            raise RuntimeError("No hay sistema de audio disponible (PortAudio).")
        if not self.tracks:
            return
        if self.position >= self.length:
            self.position = 0
        if self._stream is None:
            self._stream = sd.OutputStream(
                samplerate=self.samplerate,
                channels=2,
                dtype="float32",
                device=find_device(self.device_label),
                callback=self._callback,
                latency="low",
            )
        elif not self._stream.stopped:
            self._stream.stop()  # tras terminar la canción el stream queda inactivo pero no parado
        self.playing = True
        self._stream.start()

    def pause(self) -> None:
        self.playing = False
        self.levels = {}
        self.master_level = 0.0
        if self._stream is not None:
            self._stream.stop()

    def toggle(self) -> None:
        self.pause() if self.playing else self.play()

    def stop(self) -> None:
        self.playing = False
        self._close_stream()
        self.position = 0

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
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

    def _callback(self, outdata, frames, _time, _status):
        with self._lock:
            if not self.playing:
                outdata.fill(0)
                self.levels = {}
                self.master_level = 0.0
                return
            outdata[:] = self.mix(self.position, frames)
            self.position += frames
            if self.position >= self.length:
                self.position = self.length
                self.playing = False
                raise sd.CallbackStop()
