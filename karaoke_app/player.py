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
from .mic_fx import FxParams, Limiter, MicChain  # noqa: E402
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


SAME_DEVICE = "__misma__"   # cascos en otros canales de la misma tarjeta que la sala
ROUTES = ("both", "pa", "iem")
ROUTE_LABELS = {"both": "Sala y cascos", "pa": "Solo sala", "iem": "Solo cascos"}
MAX_MICS = 4


class MicSlot:
    """Un micrófono: un canal de la entrada, con su volumen, su cadena de efectos y su análisis."""

    def __init__(self, channel: int = 0, gain: float = 1.0):
        self.channel = int(channel)
        self.gain = float(gain)
        self.chain: MicChain | None = None
        self.analyzer: MicAnalyzer | None = None
        self.level = 0.0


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
        self.master = 1.0            # volumen de la música (el micro se suma después)
        self.norm_gain = 1.0         # igualar el volumen de la canción (LUFS); 1 = sin tocar
        self.limiter_on = True       # limitador de la salida general (en lugar de recortar)
        self._pa_limiter: Limiter | None = None
        self._iem_limiter: Limiter | None = None
        self.out_limit_db = 0.0      # cuánto está reduciendo ahora el limitador de la sala
        self.out_level = 0.0         # pico de lo que sale por la sala (música + micros)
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
        self.mics: list[MicSlot] = [MicSlot(0)]  # varios micros = varios canales de la misma entrada
        self.mic_offset = 0.0        # ajuste fino del retardo del micro para la puntuación (s)
        self.mic_params = FxParams()
        self.song_key: int | None = None  # tónica de la canción (para el auto-tune)
        self.mic_error = ""          # por qué no se pudo abrir el micro
        # Dos salidas: sala (PA) y cascos (IEM)
        self.pa_channel = 0          # primer canal del par de la sala (0 = canales 1-2)
        self.iem_label = ""          # "" = sin cascos; SAME_DEVICE o el nombre de otra salida
        self.iem_channel = 2         # primer canal del par de los cascos en la misma tarjeta
        self.iem_volume = 1.0
        self.routes: dict[str, str] = {}  # pista (o "mic") -> both | pa | iem
        self.iem_level = 0.0
        self.iem_error = ""
        self._iem_stream = None
        self._iem_fifo: collections.deque = collections.deque(maxlen=32)
        self._iem_same = False       # los cascos van en el mismo stream que la sala
        self.duplex = False          # entrada y salida en el mismo stream (lo normal con ASIO)
        self._in_stream = None       # entrada aparte cuando no se puede abrir en el mismo stream
        self._mic_fifo: collections.deque = collections.deque(maxlen=64)
        # Música entre turnos (0.12): suena cuando no hay canción, con fundido de entrada y salida
        self.bgm: np.ndarray | None = None
        self.bgm_pos = 0
        self.bgm_rate = 0
        self.bgm_gain = 0.0          # volumen actual (sube o baja poco a poco hacia bgm_target)
        self.bgm_target = 0.0
        self.bgm_fade = 2.5          # segundos que tarda el fundido completo
        self.bgm_done = False        # se acabó el tema: toca cargar otro

    # ---- tiempo que se oye -------------------------------------------------
    @property
    def output_latency(self) -> float:
        """Retraso entre lo que se mezcla y lo que sale por el altavoz (segundos)."""
        try:
            lat = self._stream.latency if self._stream is not None else 0.0
            lat = float(lat[1] if isinstance(lat, (tuple, list)) else lat)
        except Exception:
            return 0.0
        lim = self._pa_limiter
        return lat + (lim.latency / lim.sr if lim is not None and self.limiter_on else 0.0)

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

    # ---- micrófonos (el primero, con los nombres de antes) -----------------------
    def _slot0(self) -> MicSlot:
        if not self.mics:
            self.mics = [MicSlot(0)]
        return self.mics[0]

    @property
    def input_channel(self) -> int:
        return self._slot0().channel

    @input_channel.setter
    def input_channel(self, ch: int) -> None:
        self._slot0().channel = max(0, int(ch))

    @property
    def mic_chain(self) -> MicChain | None:
        return self._slot0().chain

    @mic_chain.setter
    def mic_chain(self, chain) -> None:
        self._slot0().chain = chain

    @property
    def mic_analyzer(self) -> MicAnalyzer | None:
        return self._slot0().analyzer

    @mic_analyzer.setter
    def mic_analyzer(self, an) -> None:
        self._slot0().analyzer = an

    @property
    def mic_level(self) -> float:
        return max((m.level for m in self.mics), default=0.0)

    @mic_level.setter
    def mic_level(self, v: float) -> None:
        for m in self.mics:
            m.level = float(v)

    def set_mics(self, channels: list[int], gains: list[float] | None = None) -> None:
        """Micros que se usan (un canal de la entrada para cada uno, hasta 4)."""
        channels = [max(0, int(c)) for c in channels[:MAX_MICS]] or [0]
        gains = list(gains or [])
        changed = [m.channel for m in self.mics] != channels
        old = self.mics
        self.mics = []
        for i, ch in enumerate(channels):
            slot = old[i] if i < len(old) and not changed else MicSlot(ch)
            slot.channel = ch
            slot.gain = float(gains[i]) if i < len(gains) else slot.gain
            self.mics.append(slot)
        if changed and self.mic_enabled:
            self.restart()

    def set_mic_gain(self, index: int, gain: float) -> None:
        if 0 <= index < len(self.mics):
            self.mics[index].gain = max(0.0, float(gain))

    def set_song_key(self, tonic: int | None) -> None:
        self.song_key = tonic
        for m in self.mics:
            if m.chain is not None:
                m.chain.song_key = tonic

    # ---- salidas ------------------------------------------------------------------
    @property
    def iem_active(self) -> bool:
        return bool(self.iem_label) and (self._iem_same or self._iem_stream is not None)

    def route(self, name: str) -> str:
        return self.routes.get(name, "both") if self.iem_active else "pa"

    def set_route(self, name: str, route: str) -> None:
        self.routes[name] = route if route in ROUTES else "both"

    def set_outputs(self, *, pa_channel: int | None = None, iem_label: str | None = None,
                    iem_channel: int | None = None) -> None:
        if pa_channel is not None:
            self.pa_channel = max(0, int(pa_channel))
        if iem_label is not None:
            self.iem_label = iem_label
        if iem_channel is not None:
            self.iem_channel = max(0, int(iem_channel))
        self.restart()

    # ---- carga -----------------------------------------------------------
    def load(self, paths: dict[str, Path]) -> None:
        self.stop()
        from . import stemfile

        tracks: dict[str, np.ndarray] = {}
        sr = None
        # Las pistas de un .stem.mp4 se leen de una sola pasada
        bundled: dict[str, dict] = {}
        for name, path in paths.items():
            if stemfile.is_stem_file(path):
                bundled.setdefault(str(path), {})[name] = None
        for file, wanted in bundled.items():
            got, rate = stemfile.read(Path(file), list(wanted))
            for name in wanted:
                if name not in got:
                    raise RuntimeError(f"Falta la pista {name} en {Path(file).name}")
                wanted[name] = (got[name], rate)
        for name, path in paths.items():
            if stemfile.is_stem_file(path):
                data, rate = bundled[str(path)][name]
            else:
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

    def set_norm_gain(self, gain: float) -> None:
        self.norm_gain = max(0.0, float(gain))

    # ---- volumen del micro (todos a la vez) -------------------------------------
    @property
    def mic_volume(self) -> float:
        return float(self.mic_params.volume)

    def set_mic_volume(self, volume: float) -> None:
        self.mic_params.volume = max(0.0, min(2.0, float(volume)))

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
        for m in self.mics:
            if m.chain is not None:
                m.chain.params = params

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
        if self._stream is not None and not self.mic_enabled and self.bgm is None:
            self._stream.stop()

    def toggle(self) -> None:
        self.pause() if self.playing else self.play()

    def stop(self) -> None:
        self.playing = False
        self._close_stream()
        self.position = 0

    # ---- música entre turnos --------------------------------------------------
    @property
    def bgm_active(self) -> bool:
        return self.bgm is not None

    def start_bgm(self, data: np.ndarray, rate: int, volume: float) -> bool:
        """Empieza un tema de fondo desde silencio (fundido de entrada hasta `volume`)."""
        if sd is None or data is None or not len(data):
            return False
        if self._stream is None:
            self._open_stream()
        out_rate = int(self._stream.samplerate)
        data = to_stereo(np.asarray(data, np.float32))
        if int(rate) != out_rate:
            data = resample(data, int(rate), out_rate)
        with self._lock:
            self.bgm = np.ascontiguousarray(data, np.float32)
            self.bgm_pos = 0
            self.bgm_rate = out_rate
            self.bgm_gain = 0.0
            self.bgm_target = max(0.0, float(volume))
            self.bgm_done = False
        if not self._stream.active:
            if not self._stream.stopped:
                self._stream.stop()  # quedó inactivo al acabar la canción
            self._stream.start()
        return True

    def fade_bgm(self, volume: float) -> None:
        """Cambia el volumen de la música de fondo con fundido (0 = se apaga y se suelta)."""
        self.bgm_target = max(0.0, float(volume))

    def stop_bgm(self) -> None:
        with self._lock:
            self.bgm = None
            self.bgm_gain = self.bgm_target = 0.0

    def _mix_bgm(self, pa: np.ndarray, iem: np.ndarray | None, frames: int) -> None:
        data = self.bgm
        if data is None:
            return
        if self.bgm_rate != int(self.samplerate):  # el audio se abrió con otra frecuencia
            self.bgm = None
            return
        if self.playing:  # empieza una canción: la música de fondo se va
            self.bgm_target = 0.0
        n = min(frames, len(data) - self.bgm_pos)
        if n <= 0:
            self.bgm_done = True
            return
        g0, target = self.bgm_gain, self.bgm_target
        step = n / max(1.0, self.bgm_fade * self.samplerate)
        g1 = min(target, g0 + step) if target > g0 else max(target, g0 - step)
        # Fundido de salida en los últimos segundos del tema
        left = (len(data) - self.bgm_pos) / max(1.0, self.bgm_fade * self.samplerate)
        tail0, tail1 = min(1.0, left), min(1.0, max(0.0, left - step))
        ramp = np.linspace(g0 * tail0, g1 * tail1, n, endpoint=False, dtype=np.float32)
        chunk = data[self.bgm_pos:self.bgm_pos + n] * ramp[:, None] * self.master
        pa[:n] += chunk
        if iem is not None:
            iem[:n] += chunk * self.iem_volume
        self.bgm_pos += n
        self.bgm_gain = g1
        if self.bgm_pos >= len(data):
            self.bgm_done = True
        if g1 <= 0.0 and target <= 0.0:
            self.bgm = None  # apagada del todo: se suelta la memoria

    def _open_stream(self) -> None:
        """Abre la salida (sala y, si hay, cascos) y, con el micro activado, la entrada.

        Primero se intenta un único stream de entrada y salida (dúplex: la menor latencia, y lo
        único posible con ASIO). Si no se puede (dispositivos de distinta API o tarjeta), se abre
        la entrada aparte y sus muestras se pasan a la salida por una cola. Los cascos van en
        otros canales del mismo stream (misma tarjeta) o en un stream aparte (otra salida).
        """
        rate = int(self.samplerate if self.tracks or not self.forced_rate else self.forced_rate)
        if not self.tracks and not self.forced_rate:
            info = device_info(self.device_label)
            rate = int(info.default_samplerate) if info else 48000
            self.samplerate = rate
        out_dev = find_device(self.device_label)
        out_info = device_info(self.device_label) if self.device_label else None
        max_out = out_info.max_output if out_info else 2
        self._iem_same = self.iem_label == SAME_DEVICE
        if self._iem_same and max(self.pa_channel, self.iem_channel) + 2 > max(2, max_out):
            self._iem_same = False
            self.iem_error = (f"La salida solo tiene {max_out} canales: no caben los cascos en los canales "
                              f"{self.iem_channel + 1}-{self.iem_channel + 2}")
        else:
            self.iem_error = ""
        top = max(self.pa_channel, self.iem_channel if self._iem_same else 0) + 2
        self.out_channels = max(2, min(top, max_out)) if out_info else 2
        if self.pa_channel + 2 > self.out_channels:
            self.pa_channel = 0
        common = dict(samplerate=rate, dtype="float32", latency="low", blocksize=self.blocksize or 0)
        self.duplex = False
        self.mic_error = ""
        if self.mic_enabled:
            in_dev = find_device(self.input_label)
            info = device_info(self.input_label) if self.input_label else None
            if self.input_label and info is None:
                self.mic_error = f"No se encuentra la entrada «{self.input_label}»"
            want = max(m.channel for m in self.mics) + 1
            in_channels = max(1, min(want, info.max_input if info else want))
            if info and want > info.max_input:
                self.mic_error = (f"La entrada tiene {info.max_input} canales: el micro del canal {want} "
                                  "no se puede usar")
            for m in self.mics:
                m.chain = MicChain(rate, self.mic_params)
                m.chain.song_key = self.song_key
                m.analyzer = MicAnalyzer(rate)
            self._mic_fifo.clear()
            duplex_error = None
            if not self.mic_error or self.mic_error.startswith("La entrada tiene"):
                try:
                    self._stream = sd.Stream(device=(in_dev, out_dev), channels=(in_channels, self.out_channels),
                                             callback=self._duplex_callback, **common)
                    self.duplex = True
                except Exception as exc:  # p. ej. entrada y salida en APIs distintas
                    duplex_error = exc
                if not self.duplex:
                    try:
                        self._in_stream = sd.InputStream(device=in_dev, channels=in_channels,
                                                         callback=self._input_callback, **common)
                        self._in_stream.start()
                    except Exception as exc:
                        self._in_stream = None
                        self.mic_error = f"No se pudo abrir el micrófono: {exc or duplex_error}"
        if self._stream is None:
            self._stream = sd.OutputStream(device=out_dev, channels=self.out_channels,
                                           callback=self._callback, **common)
        self._iem_fifo.clear()
        if self.iem_label and not self._iem_same and self.iem_label != SAME_DEVICE:
            try:
                self._iem_stream = sd.OutputStream(device=find_device(self.iem_label), channels=2,
                                                   callback=self._iem_callback, **common)
                self._iem_stream.start()
            except Exception as exc:
                self._iem_stream = None
                self.iem_error = f"No se pudo abrir la salida de los cascos: {exc}"

    def close_audio(self) -> None:
        """Suelta la tarjeta (para la prueba de latencia). `ensure_monitor` o `play` la vuelven a abrir."""
        self.playing = False
        self._close_stream()

    def _close_stream(self) -> None:
        for attr in ("_stream", "_in_stream", "_iem_stream"):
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

    def mix_routes(self, start: int, frames: int) -> tuple[np.ndarray, np.ndarray | None]:
        """Mezcla para la sala y, si hay cascos, para los cascos (cada pista según su ruta)."""
        iem_on = self.iem_active
        pa = np.zeros((frames, 2), np.float32)
        iem = np.zeros((frames, 2), np.float32) if iem_on else None
        end = min(start + frames, self.length)
        n = max(0, end - start)
        levels = {}
        if n:
            for name, gain in self.effective_gains().items():
                if gain > 0:
                    chunk = self.tracks[name][start:end] * gain
                    r = self.route(name)
                    if r in ("both", "pa"):
                        pa[:n] += chunk
                    if iem is not None and r in ("both", "iem"):
                        iem[:n] += chunk
                    levels[name] = float(np.abs(chunk).max()) * self.master * self.norm_gain
                else:
                    levels[name] = 0.0
            pa *= self.master * self.norm_gain
            if iem is not None:
                iem *= self.master * self.norm_gain * self.iem_volume
        self.levels = levels
        self.master_level = float(np.abs(pa).max()) if n else 0.0
        return pa, iem

    def mix(self, start: int, frames: int) -> np.ndarray:
        """Mezcla de la sala."""
        return self.mix_routes(start, frames)[0]

    def _render(self, frames: int, mic_in: np.ndarray | None) -> tuple[np.ndarray, np.ndarray | None]:
        """Un bloque completo: canción (si suena) + micros, para la sala y los cascos."""
        t = self._mic_song_time()
        if self.playing and self.tracks:
            pa, iem = self.mix_routes(self.position, frames)
            self.position += frames
            if self.position >= self.length:
                self.position = self.length
                self.playing = False
        else:
            pa = np.zeros((frames, 2), np.float32)
            iem = np.zeros((frames, 2), np.float32) if self.iem_active else None
            self.levels = {}
            self.master_level = 0.0
        if self.bgm is not None:
            self._mix_bgm(pa, iem, frames)
            if not self.playing:
                self.master_level = float(np.abs(pa).max()) if len(pa) else 0.0
        if self.mic_enabled and mic_in is not None and len(mic_in):
            r = self.route("mic")
            cols = mic_in.shape[1] if mic_in.ndim == 2 else 1
            for m in self.mics:
                if m.chain is None:
                    continue
                mono = mic_in[:, min(m.channel, cols - 1)] if mic_in.ndim == 2 else mic_in
                wet = m.chain.process(mono)
                m.level = m.chain.level
                if self.mic_monitor and m.gain > 0:
                    wet *= m.gain
                    k = len(wet)
                    if r in ("both", "pa"):
                        pa[:k] += wet
                    if iem is not None and r in ("both", "iem"):
                        iem[:k] += wet
                if m.analyzer is not None:
                    m.analyzer.rate = self.tempo
                    m.analyzer.push(mono, t)
        pa = self._limit(pa, "_pa_limiter")
        self.out_limit_db = self._pa_limiter.reduction_db if self._pa_limiter is not None else 0.0
        self.out_level = float(np.abs(pa).max()) if len(pa) else 0.0
        if iem is not None:
            iem = self._limit(iem, "_iem_limiter")
            self.iem_level = float(np.abs(iem).max())
        return pa, iem

    def _limit(self, block: np.ndarray, attr: str) -> np.ndarray:
        """Limitador de la salida (techo −1 dBFS): subir el micro o la música ya no distorsiona."""
        if not self.limiter_on:
            return np.clip(block, -1.0, 1.0)
        lim = getattr(self, attr)
        if lim is None or lim.sr != int(self.samplerate):
            lim = Limiter(int(self.samplerate), 2)
            setattr(self, attr, lim)
        return lim.process(block).astype(np.float32)

    def _write(self, outdata, pa: np.ndarray, iem: np.ndarray | None) -> None:
        if outdata.shape[1] == 2 and not self._iem_same:
            outdata[:] = pa
        else:
            outdata.fill(0)
            c = min(self.pa_channel, outdata.shape[1] - 2)
            outdata[:, c:c + 2] = pa
            if iem is not None and self._iem_same:
                ic = min(self.iem_channel, outdata.shape[1] - 2)
                outdata[:, ic:ic + 2] += iem
        if iem is not None and self._iem_stream is not None:
            self._iem_fifo.append(iem)

    def _mic_song_time(self) -> float | None:
        """Instante de la canción que oía quien canta cuando entró al micro este bloque."""
        if not self.playing or not self.tracks:
            return None
        lag = self.output_latency + self.input_latency
        return (self.position / self.samplerate - lag) * self.tempo + self.mic_offset

    def _duplex_callback(self, indata, outdata, frames, _time, _status):
        with self._lock:
            pa, iem = self._render(frames, indata if self.mic_enabled else None)
            self._write(outdata, pa, iem)

    def _input_callback(self, indata, frames, _time, _status):
        self._mic_fifo.append(indata.copy())

    def _callback(self, outdata, frames, _time, _status):
        with self._lock:
            mic = self._take(self._mic_fifo, frames) if (self.mic_enabled and self._in_stream is not None) else None
            pa, iem = self._render(frames, mic)
            self._write(outdata, pa, iem)
            if not self.playing and not self.mic_enabled and self.bgm is None:
                raise sd.CallbackStop()

    def _iem_callback(self, outdata, frames, _time, _status):
        block = self._take(self._iem_fifo, frames, pad=True)
        if block is None:
            outdata.fill(0)
        else:
            outdata[:] = block

    @staticmethod
    def _take(fifo: collections.deque, frames: int, pad: bool = False) -> np.ndarray | None:
        """Saca de la cola hasta `frames` muestras (lo que sobra vuelve a la cola)."""
        if not fifo:
            return None
        while len(fifo) > 6:  # la otra parte va por delante: no acumular retraso
            fifo.popleft()
        parts, n = [], 0
        while fifo and n < frames:
            part = fifo.popleft()
            if n + len(part) > frames:
                fifo.appendleft(part[frames - n:])
                part = part[: frames - n]
            parts.append(part)
            n += len(part)
        out = np.concatenate(parts)
        if pad and n < frames:
            out = np.concatenate([out, np.zeros((frames - n,) + out.shape[1:], out.dtype)])
        return out
