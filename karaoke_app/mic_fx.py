"""Efectos del micrófono en tiempo real: ganancia de entrada, filtro de graves, puerta de ruido,
ecualizador, compresor, eco, reverb y limitador.

Todo se procesa por bloques con numpy/scipy dentro del callback de audio, así que cada efecto
guarda su estado entre bloques (filtros, líneas de retardo). Los retardos con realimentación se
calculan en trozos más cortos que el propio retardo: así cada trozo solo depende de muestras
que ya están en el búfer y se puede vectorizar.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields

import numpy as np
from scipy.signal import lfilter


# ---------------------------------------------------------------------------------------------
# Ajustes
# ---------------------------------------------------------------------------------------------
TRIM_RANGE = (-12.0, 24.0)       # dB de la ganancia de entrada
LIMIT_CEILING_DB = -1.0          # techo de los limitadores (micro y salida general)


@dataclass
class FxParams:
    volume: float = 1.0          # volumen del micro en la mezcla (0..2)
    trim_db: float = 0.0         # ganancia de entrada, antes de todos los efectos (−12..+24 dB)
    hpf_on: bool = True          # filtro de graves (paso alto): golpes, manipulación, exceso de graves
    hpf_hz: float = 80.0
    gate_on: bool = True
    gate_db: float = -55.0       # por debajo de esto se corta (ruido de fondo, respiración)
    eq_on: bool = True
    eq_low: float = 0.0          # dB, graves (200 Hz)
    eq_mid: float = 0.0          # dB, medios (1,5 kHz)
    eq_high: float = 2.0         # dB, agudos (6 kHz)
    comp_on: bool = True
    comp_db: float = -24.0       # umbral del compresor
    comp_ratio: float = 3.0
    comp_makeup: bool = True     # ganancia de compensación automática
    limit_on: bool = True        # limitador final (techo −1 dBFS) en lugar de recortar
    echo_on: bool = False
    echo_ms: float = 320.0
    echo_feedback: float = 0.3
    echo_mix: float = 0.2
    reverb_on: bool = True
    reverb_size: float = 0.6     # 0..1 (habitación pequeña … catedral)
    reverb_damp: float = 0.4     # 0..1 (brillante … apagada)
    reverb_mix: float = 0.22
    tune_on: bool = False        # auto-tune
    tune_key: int = -1           # tónica 0..11 (Do..Si); -1 = la tonalidad detectada de la canción
    tune_scale: str = "mayor"    # mayor | menor | cromatica
    tune_strength: float = 0.8   # 0..1: cuánto se corrige
    tune_speed: float = 60.0     # ms hasta llegar a la nota (bajo = efecto robótico)

    @classmethod
    def from_dict(cls, data: dict | None) -> "FxParams":
        p = cls()
        for f in fields(cls):
            if data and f.name in data:
                try:
                    setattr(p, f.name, type(getattr(p, f.name))(data[f.name]))
                except (TypeError, ValueError):
                    pass
        return p

    def to_dict(self) -> dict:
        return asdict(self)


# Ajustes que dependen del micro y de la tarjeta, no del efecto: al cambiar de preset se conservan,
# salvo que el preset los fije (como el perfil de la Scarlett).
DEVICE_FIELDS = ("volume", "trim_db", "gate_db", "hpf_hz")

SCARLETT_SM57 = "Scarlett Solo + SM57"

# Presets de serie. Los propios del usuario se guardan en ajustes (mic_presets).
FX_PRESETS: dict[str, dict] = {
    "Natural": {},
    SCARLETT_SM57: {"trim_db": 12.0, "hpf_on": True, "hpf_hz": 80.0, "gate_db": -50.0, "eq_low": 0.0,
                    "eq_mid": 1.0, "eq_high": 3.0, "comp_db": -24.0, "comp_ratio": 3.0,
                    "reverb_size": 0.45, "reverb_mix": 0.16},
    "Sin efectos": {"hpf_on": False, "gate_on": False, "eq_on": False, "comp_on": False, "echo_on": False,
                    "reverb_on": False},
    "Estudio": {"reverb_size": 0.35, "reverb_mix": 0.14, "comp_db": -24.0, "comp_ratio": 4.0, "eq_high": 3.0},
    "Sala de conciertos": {"reverb_size": 0.82, "reverb_damp": 0.3, "reverb_mix": 0.3},
    "Eco de bar": {"echo_on": True, "echo_ms": 280.0, "echo_feedback": 0.35, "echo_mix": 0.22,
                   "reverb_size": 0.5, "reverb_mix": 0.18},
    "Estadio": {"echo_on": True, "echo_ms": 450.0, "echo_feedback": 0.45, "echo_mix": 0.25,
                "reverb_size": 0.95, "reverb_damp": 0.25, "reverb_mix": 0.35},
    "Auto-tune suave": {"tune_on": True, "tune_strength": 0.6, "tune_speed": 90.0, "reverb_size": 0.45,
                        "reverb_mix": 0.18},
    "Auto-tune robot": {"tune_on": True, "tune_strength": 1.0, "tune_speed": 5.0, "tune_scale": "cromatica",
                        "reverb_mix": 0.12},
    "Radio": {"eq_low": -12.0, "eq_mid": 6.0, "eq_high": -6.0, "reverb_on": False, "comp_ratio": 6.0},
}


def preset_params(name: str, user_presets: dict | None = None) -> FxParams | None:
    if user_presets and name in user_presets:
        return FxParams.from_dict(user_presets[name])
    if name in FX_PRESETS:
        return FxParams.from_dict(FX_PRESETS[name])
    return None


def preset_data(name: str, user_presets: dict | None = None) -> dict | None:
    if user_presets and name in user_presets:
        return dict(user_presets[name])
    if name in FX_PRESETS:
        return dict(FX_PRESETS[name])
    return None


def apply_preset(current: FxParams, name: str, user_presets: dict | None = None) -> FxParams | None:
    """Los efectos del preset, conservando la ganancia, la puerta y el volumen del micro actual
    (salvo que el preset los traiga)."""
    data = preset_data(name, user_presets)
    if data is None:
        return None
    builtin = not (user_presets and name in user_presets)
    params = FxParams.from_dict(data)
    for f in DEVICE_FIELDS:
        if f == "volume" or not (builtin and f in data):
            setattr(params, f, getattr(current, f))
    return params


def same_effects(a: FxParams, b: FxParams) -> bool:
    """Si dos ajustes tienen los mismos efectos (sin contar los del micro y la tarjeta)."""
    da, db = a.to_dict(), b.to_dict()
    return all(da[k] == db[k] for k in da if k not in DEVICE_FIELDS)


# ---------------------------------------------------------------------------------------------
# Piezas
# ---------------------------------------------------------------------------------------------
def _db(x: float) -> float:
    return 10 ** (x / 20.0)


def to_db(x: float, floor: float = -120.0) -> float:
    """Amplitud lineal a dBFS."""
    return 20.0 * math.log10(x) if x > 10 ** (floor / 20.0) else floor


def highpass(f0: float, sr: int, q: float = 0.707) -> tuple[np.ndarray, np.ndarray]:
    """Paso alto de 2.º orden (12 dB/octava), receta de RBJ."""
    w0 = 2 * math.pi * min(max(10.0, f0), sr * 0.45) / sr
    cw, sw = math.cos(w0), math.sin(w0)
    alpha = sw / (2 * q)
    b = np.array([(1 + cw) / 2, -(1 + cw), (1 + cw) / 2])
    a = np.array([1 + alpha, -2 * cw, 1 - alpha])
    return b / a[0], a / a[0]


def _one_pole(tau_s: float, sr: int) -> float:
    return math.exp(-1.0 / max(1.0, tau_s * sr))


def biquad(kind: str, f0: float, gain_db: float, sr: int, q: float = 0.707) -> tuple[np.ndarray, np.ndarray]:
    """Coeficientes (b, a) del libro de recetas de RBJ: low/high shelf y peaking."""
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * math.pi * min(f0, sr * 0.45) / sr
    cw, sw = math.cos(w0), math.sin(w0)
    alpha = sw / (2 * q)
    if kind == "peak":
        b = [1 + alpha * A, -2 * cw, 1 - alpha * A]
        a = [1 + alpha / A, -2 * cw, 1 - alpha / A]
    else:
        sq = 2 * math.sqrt(A) * alpha
        if kind == "low":
            b = [A * ((A + 1) - (A - 1) * cw + sq), 2 * A * ((A - 1) - (A + 1) * cw), A * ((A + 1) - (A - 1) * cw - sq)]
            a = [(A + 1) + (A - 1) * cw + sq, -2 * ((A - 1) + (A + 1) * cw), (A + 1) + (A - 1) * cw - sq]
        else:  # high
            b = [A * ((A + 1) + (A - 1) * cw + sq), -2 * A * ((A - 1) + (A + 1) * cw), A * ((A + 1) + (A - 1) * cw - sq)]
            a = [(A + 1) - (A - 1) * cw + sq, 2 * ((A - 1) - (A + 1) * cw), (A + 1) - (A - 1) * cw - sq]
    b, a = np.array(b), np.array(a)
    return b / a[0], a / a[0]


class Filter:
    """Filtro IIR con estado entre bloques."""

    def __init__(self, b, a):
        self.set(b, a)

    def set(self, b, a) -> None:
        b, a = np.asarray(b, float), np.asarray(a, float)
        if getattr(self, "b", None) is None or len(b) != len(self.b):
            self.zi = np.zeros(max(len(a), len(b)) - 1)
        self.b, self.a = b, a

    def __call__(self, x: np.ndarray) -> np.ndarray:
        y, self.zi = lfilter(self.b, self.a, x, zi=self.zi)
        return y


class Limiter:
    """Limitador con pre-escucha: ninguna muestra pasa del techo y no suena a recorte.

    La señal sale retrasada `lookahead` muestras. Para cada muestra se calcula la ganancia que
    haría falta (techo / pico); se toma el mínimo de las próximas `lookahead` muestras y se
    suaviza con una media de la misma longitud: así la ganancia ya ha bajado del todo cuando
    llega el pico (sin sobrepasar nunca el techo). La vuelta a 1 es exponencial (`release`).
    Todo vectorizado por bloques; el estado (historia y última reducción) pasa entre bloques.
    """

    def __init__(self, sr: int, channels: int = 2, ceiling_db: float = LIMIT_CEILING_DB,
                 lookahead_ms: float = 2.0, release_ms: float = 120.0):
        self.sr = int(sr)
        self.channels = int(channels)
        self.ceiling = _db(ceiling_db)
        self.lookahead = max(1, int(round(sr * lookahead_ms / 1000.0)))
        self.release = math.exp(-1.0 / max(1.0, release_ms / 1000.0 * sr))
        h = 2 * self.lookahead
        self._x = np.zeros((h, self.channels))
        self._t = np.ones(h)
        self._r = 0.0            # reducción (1 − ganancia) de la última muestra
        self.reduction_db = 0.0  # cuánto se ha reducido en el último bloque (para el indicador)
        self.hits = 0            # bloques en los que ha tenido que actuar

    @property
    def latency(self) -> int:
        return self.lookahead

    def process(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=np.float64)
        mono = x.ndim == 1
        if mono:
            x = x[:, None]
        n = len(x)
        if n == 0:
            return x[:, 0] if mono else x
        L, H = self.lookahead, 2 * self.lookahead
        X = np.concatenate([self._x, x])
        peak = np.abs(X[H:]).max(axis=1)
        t_new = np.minimum(1.0, self.ceiling / np.maximum(peak, 1e-12))
        T = np.concatenate([self._t, t_new])
        # M[j] = mínimo de T[j .. j+L-1]
        M = np.lib.stride_tricks.sliding_window_view(T, L).min(axis=1)
        # Ganancia para las muestras que salen ahora: posiciones q = H-L .. H-L+n-1
        q = np.arange(H - L, H - L + n)
        c = np.concatenate([[0.0], np.cumsum(M)])
        A = (c[q + 1] - c[q - L + 1]) / L
        r = 1.0 - A
        # Vuelta suave: y[i] = max(r[i], k·y[i-1]) (subida instantánea, bajada exponencial).
        out_r = np.empty(n)
        lk = math.log(self.release)
        for s0 in range(0, n, 4096):
            seg = r[s0:s0 + 4096]
            m = len(seg)
            j = np.arange(1, m + 1)
            # en el dominio logarítmico es un máximo acumulado
            vals = np.log(np.maximum(seg, 1e-12)) - j * lk
            start = math.log(max(self._r, 1e-12))
            acc = np.maximum.accumulate(np.maximum(vals, start))
            y = np.exp(acc + j * lk)
            y = np.maximum(y, seg)
            out_r[s0:s0 + m] = y
            self._r = float(y[-1])
        g = 1.0 - out_r
        y = X[q] * g[:, None]
        np.clip(y, -self.ceiling, self.ceiling, out=y)  # red de seguridad (no debería actuar)
        self._x = X[-H:]
        self._t = T[-H:]
        gmin = float(g.min())
        self.reduction_db = -to_db(gmin) if gmin < 0.9999 else 0.0
        if gmin < 0.98:
            self.hits += 1
        return y[:, 0] if mono else y


class DelayLine:
    """Línea de retardo circular. `read(n)` da las n muestras de hace `delay` (n ≤ delay)."""

    def __init__(self, delay: int):
        self.delay = max(1, int(delay))
        self.buf = np.zeros(self.delay)
        self.pos = 0

    def _idx(self, n: int) -> np.ndarray:
        return (self.pos + np.arange(n)) % self.delay

    def read(self, n: int) -> np.ndarray:
        return self.buf[self._idx(n)]

    def write(self, x: np.ndarray) -> None:
        idx = self._idx(len(x))
        self.buf[idx] = x
        self.pos = (self.pos + len(x)) % self.delay


def _chunks(n: int, size: int):
    size = max(1, size)
    for s in range(0, n, size):
        yield s, min(n, s + size)


class Echo:
    def __init__(self, sr: int):
        self.sr = sr
        self.line = DelayLine(int(0.32 * sr))

    def process(self, x: np.ndarray, ms: float, feedback: float) -> np.ndarray:
        d = max(16, int(ms / 1000.0 * self.sr))
        if d != self.line.delay:
            self.line = DelayLine(d)
        fb = max(0.0, min(0.9, feedback))
        out = np.empty_like(x)
        for s, e in _chunks(len(x), d):
            delayed = self.line.read(e - s)
            out[s:e] = delayed
            self.line.write(x[s:e] + fb * delayed)
        return out


class DelayBank:
    """Varias líneas de retardo de distinta longitud que avanzan a la vez (una por fila)."""

    def __init__(self, delays):
        self.delays = np.maximum(1, np.asarray(delays, dtype=int))
        self.buf = np.zeros((len(self.delays), int(self.delays.max())))
        self.rows = np.arange(len(self.delays))[:, None]
        self.pos = np.zeros(len(self.delays), dtype=int)
        self.min_delay = int(self.delays.min())

    def _idx(self, n: int) -> np.ndarray:
        return (self.pos[:, None] + np.arange(n)) % self.delays[:, None]

    def read(self, n: int) -> np.ndarray:
        return self.buf[self.rows, self._idx(n)]

    def write(self, x: np.ndarray) -> None:
        n = x.shape[1]
        self.buf[self.rows, self._idx(n)] = x
        self.pos = (self.pos + n) % self.delays


class Reverb:
    """Reverb tipo Freeverb: 8 peines en paralelo y 4 pasatodo en serie, en cada canal.

    Los 16 peines (8 por canal) se calculan juntos como un banco; los pasatodo, por etapas
    (cada etapa con sus dos canales a la vez).
    """

    COMBS = (1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617)
    ALLPASSES = (556, 441, 341, 225)
    SPREAD = 23

    def __init__(self, sr: int):
        k = sr / 44100.0
        self.combs = DelayBank([int((d + s) * k) for s in (0, self.SPREAD) for d in self.COMBS])
        self.comb_zi = np.zeros((len(self.combs.delays), 1))
        self.alls = [DelayBank([int(d * k), int((d + self.SPREAD) * k)]) for d in self.ALLPASSES]

    def process(self, x: np.ndarray, size: float, damp: float) -> np.ndarray:
        feedback = 0.7 + 0.28 * max(0.0, min(1.0, size))
        damp = 0.05 + 0.6 * max(0.0, min(1.0, damp))
        n = len(x)
        inp = x * 0.015
        nc = len(self.COMBS)
        acc = np.empty((2, n))
        for s, e in _chunks(n, self.combs.min_delay):
            delayed = self.combs.read(e - s)
            acc[0, s:e] = delayed[:nc].sum(axis=0)
            acc[1, s:e] = delayed[nc:].sum(axis=0)
            filt, self.comb_zi = lfilter([1 - damp], [1, -damp], delayed, axis=1, zi=self.comb_zi)
            self.combs.write(inp[s:e][None, :] + feedback * filt)
        for bank in self.alls:
            out = np.empty_like(acc)
            for s, e in _chunks(n, bank.min_delay):
                delayed = bank.read(e - s)
                out[:, s:e] = delayed - acc[:, s:e]
                bank.write(acc[:, s:e] + 0.5 * delayed)
            acc = out
        return acc.T * 3.0


SCALES = {
    "mayor": (0, 2, 4, 5, 7, 9, 11),
    "menor": (0, 2, 3, 5, 7, 8, 10),
    "cromatica": tuple(range(12)),
}
SCALE_LABELS = {"mayor": "Mayor", "menor": "Menor", "cromatica": "Cromática (todas las notas)"}


def nearest_in_scale(midi: float, tonic: int, scale: str) -> float:
    """La nota de la escala más cercana a `midi`."""
    steps = SCALES.get(scale, SCALES["cromatica"])
    base = math.floor(midi) - 12
    best, dist = round(midi), 99.0
    for octave_note in range(base, base + 26):
        if (octave_note - tonic) % 12 in steps and abs(octave_note - midi) < dist:
            best, dist = octave_note, abs(octave_note - midi)
    return float(best)


class PitchShifter:
    """Cambio de tono en tiempo real con dos cabezas de lectura que se cruzan (tipo «cinta giratoria»).

    Suena natural para correcciones pequeñas (las del auto-tune, ±2 semitonos). Añade ~20 ms de retraso.
    """

    def __init__(self, sr: int, window_ms: float = 40.0):
        self.sr = sr
        self.win = max(64, int(sr * window_ms / 1000.0))
        self.size = 1 << int(math.ceil(math.log2(self.win * 4 + 8192)))
        self.buf = np.zeros(self.size)
        self.wpos = 0          # muestras escritas en total
        self.phase = 0.0

    def process(self, x: np.ndarray, ratio: float) -> np.ndarray:
        n = len(x)
        if n == 0:
            return x
        idx = (self.wpos + np.arange(n)) % self.size
        self.buf[idx] = x
        inc = (1.0 - ratio) / self.win
        ph1 = (self.phase + inc * np.arange(1, n + 1)) % 1.0
        self.phase = float(ph1[-1])
        ph2 = (ph1 + 0.5) % 1.0
        now = self.wpos + np.arange(n)
        out = np.zeros(n)
        for ph in (ph1, ph2):
            delay = 2.0 + ph * self.win
            pos = now - delay
            i0 = np.floor(pos).astype(np.int64)
            frac = pos - i0
            a = self.buf[i0 % self.size]
            b = self.buf[(i0 + 1) % self.size]
            out += (a + (b - a) * frac) * np.sin(np.pi * ph) ** 2
        self.wpos += n
        return out


class AutoTune:
    """Lleva la voz a la nota más cercana de la escala, con la fuerza y la velocidad elegidas."""

    def __init__(self, sr: int):
        self.sr = sr
        self.shifter = PitchShifter(sr)
        self.frame = int(sr * 0.04)
        self.hist = np.zeros(self.frame)
        self.shift = 0.0          # semitonos que se están corrigiendo ahora
        self.detected = float("nan")
        self.target = float("nan")

    def process(self, x: np.ndarray, p: FxParams, song_key: int | None) -> np.ndarray:
        from .pitch import hz_to_midi, yin

        n = len(x)
        if n >= self.frame:
            self.hist = x[-self.frame:].copy()
        else:
            self.hist = np.concatenate([self.hist[n:], x])
        want = 0.0
        self.detected = self.target = float("nan")
        if np.sqrt(np.mean(self.hist ** 2)) > 0.01:
            f0, _ = yin(self.hist[None, :], self.sr, fmin=80.0, fmax=1000.0)
            if f0[0] == f0[0]:
                m = float(hz_to_midi(f0[0]))  # la nota que canta (antes de corregir)
                tonic = p.tune_key if p.tune_key >= 0 else (song_key if song_key is not None else 0)
                t = nearest_in_scale(m, tonic, p.tune_scale)
                self.detected, self.target = m, t
                want = (t - m) * max(0.0, min(1.0, p.tune_strength))
        speed = max(1.0, p.tune_speed) / 1000.0
        alpha = 1.0 - math.exp(-(n / self.sr) / speed)
        self.shift += (want - self.shift) * alpha
        self.shift = max(-3.0, min(3.0, self.shift))
        if abs(self.shift) < 0.01:
            # sin corrección: igualmente se pasa por el desplazador para no cambiar el retraso
            return self.shifter.process(x, 1.0)
        return self.shifter.process(x, 2.0 ** (self.shift / 12.0))


class MicChain:
    """Cadena completa, en el orden de la señal:

    ganancia de entrada → filtro de graves → puerta → auto-tune → EQ → compresor (con
    compensación) → (seco + eco + reverb) → volumen → limitador. Sale en estéreo.
    """

    def __init__(self, sr: int, params: FxParams | None = None):
        self.sr = int(sr)
        self.params = params or FxParams()
        self._eq_key = None
        self.eq = [Filter([1], [1]) for _ in range(3)]
        self._hpf_key = None
        self.hpf = Filter([1], [1])
        self.env_zi = np.zeros(1)
        self.gate_zi = np.zeros(1)
        self.comp_zi = None
        self.echo = Echo(self.sr)
        self.reverb = Reverb(self.sr)
        self.autotune = AutoTune(self.sr)
        self.limiter = Limiter(self.sr, 2)
        self.song_key: int | None = None   # tónica detectada de la canción (para el auto-tune)
        self.level = 0.0         # pico tras la ganancia de entrada (el medidor)
        self.raw_level = 0.0     # pico tal como llega de la tarjeta (para saber si satura la entrada)
        self.gate_open = False
        self.comp_gr_db = 0.0    # cuánto reduce el compresor ahora (dB)
        self.limit_db = 0.0      # cuánto reduce el limitador ahora (dB)
        self.reset_stats()

    def reset(self) -> None:
        self.__init__(self.sr, self.params)

    # ---- estadísticas para el asistente y el medidor -------------------------------
    def reset_stats(self) -> None:
        self.stat_raw_peak = 0.0
        self.stat_sq = 0.0
        self.stat_n = 0
        self.stat_blocks: list[float] = []   # RMS bruto de cada bloque

    def take_stats(self) -> dict:
        """Pico, RMS y RMS por bloque (entrada bruta) desde la última vez; y vuelve a empezar."""
        n = max(1, self.stat_n)
        out = {"peak": self.stat_raw_peak, "rms": math.sqrt(self.stat_sq / n), "blocks": list(self.stat_blocks),
               "samples": self.stat_n}
        self.reset_stats()
        return out

    def _update_eq(self) -> None:
        p = self.params
        key = (p.eq_low, p.eq_mid, p.eq_high)
        if key == self._eq_key:
            return
        self._eq_key = key
        for f, spec in zip(self.eq, (("low", 200.0, p.eq_low, 0.707), ("peak", 1500.0, p.eq_mid, 0.9),
                                     ("high", 6000.0, p.eq_high, 0.707))):
            kind, f0, g, q = spec
            f.set(*biquad(kind, f0, g, self.sr, q))

    def _update_hpf(self) -> None:
        key = float(self.params.hpf_hz)
        if key != self._hpf_key:
            self._hpf_key = key
            self.hpf.set(*highpass(key, self.sr))

    def process(self, x: np.ndarray) -> np.ndarray:
        """x: micro en mono (float). Devuelve [n, 2] float32."""
        p = self.params
        x = np.asarray(x, dtype=np.float64)
        n = len(x)
        if n == 0:
            return np.zeros((0, 2), np.float32)
        raw_peak = float(np.abs(x).max())
        self.raw_level = raw_peak
        sq = float(np.dot(x, x))
        self.stat_raw_peak = max(self.stat_raw_peak, raw_peak)
        self.stat_sq += sq
        self.stat_n += n
        if len(self.stat_blocks) < 4000:
            self.stat_blocks.append(math.sqrt(sq / n))

        # 1. Ganancia de entrada: todo lo que sigue mide la señal ya a buen nivel
        trim = max(TRIM_RANGE[0], min(TRIM_RANGE[1], float(p.trim_db)))
        if trim:
            x = x * _db(trim)
        # 2. Filtro de graves
        if p.hpf_on:
            self._update_hpf()
            x = self.hpf(x)
        self.level = float(np.abs(x).max())

        # Envolvente (para la puerta y el compresor)
        a_env = _one_pole(0.005, self.sr)
        env, self.env_zi = lfilter([1 - a_env], [1, -a_env], np.abs(x), zi=self.env_zi)
        # 3. Puerta
        if p.gate_on:
            target = (env > _db(p.gate_db)).astype(float)
            a = _one_pole(0.015, self.sr)
            g, self.gate_zi = lfilter([1 - a], [1, -a], target, zi=self.gate_zi)
            self.gate_open = bool(target[-1])
            x = x * g
        else:
            self.gate_open = True

        if p.tune_on:
            x = self.autotune.process(x, p, self.song_key)

        # 4. Ecualizador
        if p.eq_on:
            self._update_eq()
            for f in self.eq:
                x = f(x)

        # 5. Compresor con ganancia de compensación
        self.comp_gr_db = 0.0
        if p.comp_on:
            thr = _db(p.comp_db)
            ratio = max(1.0, p.comp_ratio)
            over = np.maximum(env / thr, 1.0)
            gain = over ** (1.0 / ratio - 1.0)
            a = _one_pole(0.12, self.sr)  # relajación ~120 ms (el ataque lo marca la envolvente, 5 ms)
            if self.comp_zi is None:
                self.comp_zi = np.array([a])  # arranca sin reducir (ganancia 1)
            gain, self.comp_zi = lfilter([1 - a], [1, -a], gain, zi=self.comp_zi)
            gain = np.minimum(gain, 1.0)
            self.comp_gr_db = -to_db(float(gain.min()))
            makeup = comp_makeup(p.comp_db, ratio) if p.comp_makeup else 1.0
            x = x * gain * makeup

        out = np.repeat(x[:, None], 2, axis=1)
        if p.echo_on and p.echo_mix > 0:
            out += (p.echo_mix * self.echo.process(x, p.echo_ms, p.echo_feedback))[:, None]
        if p.reverb_on and p.reverb_mix > 0:
            out += p.reverb_mix * self.reverb.process(x, p.reverb_size, p.reverb_damp)
        out *= max(0.0, min(2.0, p.volume))
        if p.limit_on:
            out = self.limiter.process(out)
            self.limit_db = self.limiter.reduction_db
        else:
            np.clip(out, -1.0, 1.0, out=out)
            self.limit_db = 0.0
        return out.astype(np.float32)


def comp_makeup(threshold_db: float, ratio: float) -> float:
    """Compensación automática: devuelve la mitad de lo que el compresor quita a 0 dBFS
    (como mucho +12 dB), para que comprimir no baje el volumen."""
    ratio = max(1.0, ratio)
    db = -threshold_db * (1 - 1 / ratio) * 0.5
    return _db(max(0.0, min(12.0, db)))


# ---------------------------------------------------------------------------------------------
# Asistente «Ajustar mi micro»
# ---------------------------------------------------------------------------------------------
TARGET_PEAK_DB = -12.0     # los picos al cantar fuerte deben quedar aquí tras la ganancia
CLIP_DB = -0.5             # la entrada de la tarjeta está saturando
LOW_INPUT_DB = -30.0       # cantando, por debajo de esto la ganancia de la tarjeta está baja


@dataclass
class MicSuggestion:
    trim_db: float
    gate_db: float
    noise_db: float
    peak_db: float
    advice: str          # qué hacer con el mando de la tarjeta (vacío si está bien)
    ok: bool             # si se puede aplicar


def suggest_mic(noise: dict, sing: dict) -> MicSuggestion:
    """A partir de 3 s de silencio y 8 s cantando (estadísticas de `take_stats`), la ganancia de
    entrada para que los picos queden en −12 dBFS y la puerta por encima del ruido."""
    noise_db = to_db(float(noise.get("rms", 0.0)))
    blocks = sorted(b for b in sing.get("blocks", []) if b > 0)
    # el pico real del canto, ignorando un golpe suelto: percentil alto del RMS por bloque + factor de cresta
    peak_db = to_db(float(sing.get("peak", 0.0)))
    if blocks:
        loud_rms = blocks[int(len(blocks) * 0.95) - 1 if len(blocks) > 1 else 0]
        peak_db = min(peak_db, to_db(loud_rms) + 12.0)
    if peak_db < -80 or peak_db - noise_db < 6:
        return MicSuggestion(0.0, -55.0, noise_db, peak_db,
                             "No se ha oído cantar. Comprueba el canal, el cable y que el mando de "
                             "ganancia de la tarjeta no esté al mínimo.", False)
    want = TARGET_PEAK_DB - peak_db
    trim = max(TRIM_RANGE[0], min(TRIM_RANGE[1], round(want)))
    advice = ""
    if to_db(float(sing.get("peak", 0.0))) >= CLIP_DB:
        advice = "La entrada satura: baja un poco el mando de ganancia de la Scarlett (aro rojo) y repite."
    elif want > TRIM_RANGE[1]:
        advice = ("Llega muy poca señal: sube el mando de ganancia de la Scarlett (con el SM57 suele ir casi al "
                  "final) y repite.")
    elif peak_db < LOW_INPUT_DB and trim >= 18:
        advice = "Funciona, pero irías mejor subiendo el mando de ganancia de la Scarlett y repitiendo."
    # puerta: 6 dB por encima del ruido (ya con la ganancia), y al menos 20 dB por debajo de la voz
    gate = noise_db + trim + 6.0
    gate = min(gate, peak_db + trim - 20.0)
    gate = max(-80.0, min(-20.0, round(gate)))
    return MicSuggestion(float(trim), float(gate), noise_db, peak_db, advice, True)
