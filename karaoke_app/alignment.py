"""Sincronización palabra a palabra con IA local, sobre la pista de voz separada.

Es la misma técnica que usa WhisperX, pero sin depender de ese paquete (que arrastra versiones
fijas de PyTorch y librerías que no caben bien en el instalador):

1. Si no hay letra, Whisper (large-v3-turbo) transcribe la voz y da frases con tiempos.
2. Un modelo wav2vec2 del idioma calcula, cada 20 ms, la probabilidad de cada letra.
3. Alineado forzado CTC (Viterbi): coloca cada letra de la letra conocida en el instante
   más probable. De ahí sale el inicio y el fin de cada palabra.

Si la letra trae tiempos por línea (LRC de LRCLIB), cada línea se alinea solo dentro de su
ventana de tiempo, lo que hace el resultado mucho más robusto.
"""
from __future__ import annotations

import json
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from . import model_store
from .lyrics import CHAR_LANGUAGES, Line, Lyrics, Word, detect_language, split_words

ProgressFn = Callable[[float, str], None]
SAMPLE_RATE = 16000

# Modelos de alineado (wav2vec2 con CTC) por idioma; los mismos que usa WhisperX.
ALIGN_MODELS = {
    "en": "facebook/wav2vec2-base-960h",
    "es": "jonatasgrosman/wav2vec2-large-xlsr-53-spanish",
    "fr": "jonatasgrosman/wav2vec2-large-xlsr-53-french",
    "de": "jonatasgrosman/wav2vec2-large-xlsr-53-german",
    "it": "jonatasgrosman/wav2vec2-large-xlsr-53-italian",
    "pt": "jonatasgrosman/wav2vec2-large-xlsr-53-portuguese",
    "nl": "jonatasgrosman/wav2vec2-large-xlsr-53-dutch",
    "ja": "jonatasgrosman/wav2vec2-large-xlsr-53-japanese",
    "zh": "jonatasgrosman/wav2vec2-large-xlsr-53-chinese-zh-cn",
    "ru": "jonatasgrosman/wav2vec2-large-xlsr-53-russian",
    "pl": "jonatasgrosman/wav2vec2-large-xlsr-53-polish",
    "hu": "jonatasgrosman/wav2vec2-large-xlsr-53-hungarian",
    "fi": "jonatasgrosman/wav2vec2-large-xlsr-53-finnish",
    "el": "jonatasgrosman/wav2vec2-large-xlsr-53-greek",
    "ar": "jonatasgrosman/wav2vec2-large-xlsr-53-arabic",
    "uk": "Yehor/wav2vec2-xls-r-300m-uk-with-small-lm",
    "cs": "comodoro/wav2vec2-xls-r-300m-cs-250",
    "tr": "mpoyraz/wav2vec2-xls-r-300m-cv7-turkish",
    "da": "saattrupdan/wav2vec2-xls-r-300m-ftspeech",
    "he": "imvladikon/wav2vec2-xls-r-300m-hebrew",
    "vi": "nguyenvulebinh/wav2vec2-base-vi",
    "ko": "kresnik/wav2vec2-large-xlsr-korean",
    "ca": "softcatala/wav2vec2-large-xlsr-catala",
}
# Si un idioma no tiene modelo propio, probamos con uno de un idioma cercano
ALIGN_FALLBACK = {"gl": "pt", "eu": "es", "ca": "es"}

# Modelo de Meta MMS para alineado forzado (300 millones de parámetros, entrenado con más de
# 1.100 idiomas). Aguanta mejor la voz cantada que el modelo inglés pequeño de audiolibros, y
# sirve para cualquier idioma escrito con letras latinas (las tildes se quitan, como en uroman).
MMS_MODEL = "MahmoudAshraf/mms-300m-1130-forced-aligner"
LATIN_LANGUAGES = {
    "es", "en", "fr", "de", "it", "pt", "nl", "ca", "gl", "eu", "pl", "cs", "sk", "hu", "fi", "da",
    "sv", "no", "nb", "ro", "hr", "sl", "tr", "vi", "id", "ms", "tl", "sw", "lt", "lv", "et", "is",
    "ga", "cy", "sq", "af", "la",
}
# auto: el modelo propio de cada idioma; MMS para los de letras latinas sin modelo propio.
#   0.20.4: también en inglés (antes MMS): medido el 04-12 con 16 UltraStar y 12 JamendoLyrics,
#   menos palabras a más de 2 s (13,4 → 12,4 %), la mitad de error medio en Jamendo y la letra
#   correcta puntúa más (mín 0,37 → 0,56) para elegirla. MMS en español era peor en los tres bancos.
# idioma: siempre el modelo propio del idioma (lo de antes de la 0.11)
# mms: MMS para todos los idiomas con letras latinas (también español)
ALIGN_MODES = {
    "auto": "Automático (el propio de cada idioma; MMS para los que no tienen)",
    "mms": "MMS para todos los idiomas con letras latinas",
    "idioma": "Modelo propio de cada idioma (como antes de la 0.11)",
}
MMS_FIRST: set[str] = set()
WHISPER_MODELS = {
    "turbo": "openai/whisper-large-v3-turbo",  # 1,6 GB, rápido
    "large-v3": "openai/whisper-large-v3",     # 3,1 GB, algo más preciso con voz cantada
}
WHISPER_LABELS = {
    "turbo": "Rápido (Whisper large-v3-turbo, 1,6 GB)",
    "large-v3": "Máxima precisión (Whisper large-v3, 3,1 GB, unas 3 veces más lento)",
}
WHISPER_MODEL = WHISPER_MODELS["turbo"]


class Cancelled(Exception):
    pass


@dataclass
class Segment:
    """Trozo a alinear: unas líneas de letra y la ventana de audio (segundos) donde suenan."""
    lines: list[Line]
    start: float
    end: float
    timed: bool = False  # la ventana sale de los tiempos por línea de la letra (LRC)


# ---- audio ---------------------------------------------------------------------
_vocals_cache: dict = {}  # la última voz leída: {"key": (ruta, fecha, tamaño), "audio": array}
_vocals_lock = threading.Lock()


def _file_key(path: Path):
    st = Path(path).stat()
    return (str(Path(path).resolve()), st.st_mtime_ns, st.st_size)


def _to_16k(data: np.ndarray, sr: int) -> np.ndarray:
    import torch
    import julius

    mono = data.mean(axis=1) if data.ndim == 2 else data
    wav = torch.from_numpy(np.ascontiguousarray(mono, dtype=np.float32))
    if sr != SAMPLE_RATE:
        wav = julius.resample_frac(wav, sr, SAMPLE_RATE)
    return wav.numpy().astype(np.float32)


def load_vocals_16k(path: Path) -> np.ndarray:
    """Lee la pista de voz, la pasa a mono y a 16 kHz (lo que esperan los modelos).

    Se recuerda la última: comprobar la letra con Whisper y sincronizarla leen la misma pista
    seguida, y la separación la deja ya preparada (ver `prime_vocals_16k`).
    """
    from .audio_io import load_audio

    try:
        key = _file_key(path)
    except OSError:
        key = None
    with _vocals_lock:
        if key is not None and _vocals_cache.get("key") == key:
            return _vocals_cache["audio"]
    data, sr = load_audio(path)
    audio = _to_16k(data, sr)
    if key is not None:
        with _vocals_lock:
            _vocals_cache.update(key=key, audio=audio)
    return audio


def load_backing_16k(path: Path | None) -> np.ndarray | None:
    """La pista de coros a 16 kHz, o None si no hay o está en silencio (0.17)."""
    from .audio_io import load_audio

    if path is None or not Path(path).exists():
        return None
    try:
        data, sr = load_audio(Path(path), "backing")
    except Exception as exc:  # noqa: BLE001 - .stem.mp4 sin pista de coros, archivo dañado…
        print("Coros: no se pudo leer la pista:", exc)
        return None
    audio = _to_16k(data, sr)
    if audio.size == 0 or float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))) < 1e-3:
        return None  # el modo de separación no saca los coros aparte
    return audio


def prime_vocals_16k(path: Path, data: np.ndarray, sr: int) -> None:
    """Guarda la voz recién separada (aún en memoria) como si se hubiera leído de `path`."""
    audio = _to_16k(np.asarray(data, dtype=np.float32), sr)
    key = _file_key(path)
    with _vocals_lock:
        _vocals_cache.update(key=key, audio=audio)


def vocal_activity(audio: np.ndarray, hop: float = 0.1, threshold_db: float = -42.0) -> np.ndarray:
    """Para cada tramo de `hop` segundos, True si se oye voz (energía por encima del umbral)."""
    n = int(hop * SAMPLE_RATE)
    frames = len(audio) // n
    if frames == 0:
        return np.zeros(0, dtype=bool)
    rms = np.sqrt(np.mean(audio[: frames * n].reshape(frames, n) ** 2, axis=1) + 1e-12)
    ref = np.percentile(rms, 95) + 1e-9
    return 20 * np.log10(rms / ref + 1e-12) > threshold_db


# ---- texto → símbolos del modelo -------------------------------------------------
def numbers_to_words(text: str, language: str) -> str:
    """Cambia las cifras por cómo se cantan, para que el alineado las encuentre.

    Solo afecta a lo que busca la IA: la letra en pantalla sigue mostrando "24".
    Sin el paquete num2words (o con un idioma que no conoce) se deja igual.
    """
    import re

    try:
        from num2words import num2words
    except ImportError:
        return text

    def repl(m: re.Match) -> str:
        try:
            return " " + num2words(int(m.group(0)), lang=language) + " "
        except (NotImplementedError, OverflowError, ValueError, KeyError):
            return m.group(0)

    return re.sub(r"\d+", repl, text).strip()


class Vocab:
    """Vocabulario de caracteres de un modelo wav2vec2 (vocab.json)."""

    def __init__(self, mapping: dict[str, int]):
        self.map = mapping
        self.blank = mapping.get("<blank>", mapping.get("<pad>", mapping.get("[PAD]", 0)))
        letters = [k for k in mapping if len(k) == 1 and k.isalpha()]
        self.upper = bool(letters) and sum(k.isupper() for k in letters) > len(letters) / 2

    @classmethod
    def from_file(cls, path: Path) -> "Vocab":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if data and all(isinstance(v, dict) for v in data.values()):  # vocab de varios idiomas
            data = next(iter(data.values()))
        return cls(data)

    def encode_char(self, ch: str) -> int | None:
        ch = ch.upper() if self.upper else ch.lower()
        if ch in self.map:
            return self.map[ch]
        # Sin tilde, si el modelo no la conoce (p. ej. "á" → "a" en el modelo inglés)
        base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
        if base and all(c in self.map for c in base) and len(base) == 1:
            return self.map[base]
        return None

    def encode_word(self, word: str, language: str = "") -> list[int]:
        """Símbolos del modelo para una palabra. Los números se leen en palabras ("24" → veinticuatro)."""
        if language and any(c.isdigit() for c in word):
            word = numbers_to_words(word, language)
        out = []
        for ch in word:
            if ch == "'" and "'" in self.map:
                out.append(self.map["'"])
                continue
            if not ch.isalnum():
                continue
            idx = self.encode_char(ch)
            if idx is not None:
                out.append(idx)
        return out


# ---- alineado forzado CTC ----------------------------------------------------------
STAR_PENALTY = 1.0  # cuánto "cuesta" (en log-probabilidad por frame) dar sonido al comodín


def _star_emission(log_probs: np.ndarray, blank: int, penalty: float) -> np.ndarray:
    """Probabilidad del comodín en cada frame: la mejor letra cualquiera, con una penalización.

    Así el comodín solo gana donde se canta algo que no está en la letra (un "uh, yeah", un coro
    repetido que no se escribió…): donde suena la palabra esperada, su letra tiene más probabilidad.
    """
    masked = log_probs.copy()
    masked[:, blank] = -1e30
    return masked.max(axis=1) - penalty


def ctc_align(log_probs: np.ndarray, tokens: list[int], blank: int,
              word_starts: list[int] | None = None,
              star_penalty: float | None = None,
              token_bounds: tuple[np.ndarray, np.ndarray] | None = None,
              token_prefer: tuple[np.ndarray, np.ndarray] | None = None,
              prior_weight: float = 0.0,
              stats: dict | None = None) -> list[tuple[int, int, float]] | None:
    """Viterbi CTC: para cada token devuelve (primer frame, frame final exclusivo, confianza).

    `log_probs` es [frames, vocabulario] (log-softmax). None si el audio es demasiado corto.

    Con `word_starts` (índice del primer token de cada palabra) y `star_penalty`, entre palabras,
    al principio y al final se puede pasar por un comodín que absorbe lo que se canta y no está
    en la letra, en vez de estirar las palabras de alrededor hasta cubrirlo.

    0.17 – guía por tiempos:
    - `token_bounds` (frame mínimo y máximo de cada token): fuera de ahí el token no puede sonar.
      Solo se calculan los estados que caben en cada frame, así que con ventanas estrechas el
      alineado de una canción entera es mucho más rápido.
    - `token_prefer` + `prior_weight`: zona preferida de cada token; empezar una palabra fuera de
      ella cuesta `prior_weight` por frame de distancia, una sola vez (la voz manda; la hora del
      LRC desempata, por ejemplo entre dos estribillos iguales).
    - `stats`: si se pasa un dict, se le suman datos del camino ("path_ll", "free_ll",
      "sound_frames", "star_frames", "token_frames"); ver `audio_match`.
    """
    T = log_probs.shape[0]
    N = len(tokens)
    if N == 0:
        return []
    repeats = sum(1 for a, b in zip(tokens, tokens[1:]) if a == b)
    if T < N + repeats:
        return None
    use_star = star_penalty is not None and word_starts is not None
    boundaries = set(word_starts or []) if use_star else set()

    # Estados: blank / token k / comodín, y qué saltos hacia atrás puede dar cada uno
    kind: list[int] = []      # -1 blank, -2 comodín, >=0 índice del token
    preds: list[list[int]] = []

    def add(k: int, offsets: list[int]):
        kind.append(k)
        preds.append([o for o in offsets if len(kind) - 1 - o >= 0])

    starts_ok: list[int] = []
    add(-1, [0])                                  # blank inicial
    starts_ok.append(0)
    if use_star:
        add(-2, [0, 1])                           # comodín inicial
        add(-1, [0, 1, 2])                        # blank tras el comodín
        starts_ok += [1, 2]
    for k, tok in enumerate(tokens):
        offsets = [0, 1]
        if use_star and (k in boundaries or k == 0):
            # Llega desde: blank (1), comodín (2), blank antes del comodín (3), token anterior (4)
            offsets += [2, 3]
            if k > 0 and tokens[k - 1] != tok:
                offsets.append(4)
        elif k > 0 and tokens[k - 1] != tok:
            offsets.append(2)                     # salto del blank entre dos letras distintas
        add(k, offsets)
        if k == 0:
            starts_ok.append(len(kind) - 1)
        nxt_boundary = use_star and (k + 1 in boundaries or k + 1 == N)
        add(-1, [0, 1])                           # blank después del token
        if nxt_boundary:
            add(-2, [0, 1, 2])                    # comodín (desde el blank o directamente del token)
            add(-1, [0, 1, 2])                    # blank tras el comodín (o saltándolo)
    S = len(kind)
    kind_arr = np.array(kind)
    # Estados finales válidos: el último token y lo que puede seguirle
    last_tok = int(np.flatnonzero(kind_arr == N - 1)[0])
    ends_ok = list(range(last_tok, S))

    max_off = 4
    allow = np.zeros((max_off + 1, S), dtype=bool)
    for s, offs in enumerate(preds):
        for o in offs:
            allow[o, s] = True
    blocked = ~allow
    for o in range(1, max_off + 1):
        blocked[o, :o] = True

    # Token "dueño" de cada estado: el propio token, o el anterior para blancos y comodines
    owner = np.empty(S, dtype=np.int64)
    prev_k = -1
    for s, k in enumerate(kind):
        if k >= 0:
            prev_k = k
        owner[s] = prev_k

    # Ventana de frames de cada estado (siempre crecientes: cada frame calcula un tramo seguido)
    lo = np.zeros(S, dtype=np.int64)
    hi = np.full(S, T - 1, dtype=np.int64)
    if token_bounds is not None:
        tlo = np.clip(np.asarray(token_bounds[0], dtype=np.int64), 0, T - 1)
        thi = np.clip(np.asarray(token_bounds[1], dtype=np.int64), 0, T - 1)
        for s, k in enumerate(kind):
            o = owner[s]
            if k >= 0:
                lo[s], hi[s] = tlo[k], thi[k]
            else:  # blanco o comodín entre el token o y el siguiente
                lo[s] = tlo[o] if o >= 0 else 0
                hi[s] = thi[o + 1] if o + 1 < N else T - 1
        lo = np.maximum.accumulate(lo)
        hi = np.maximum.accumulate(np.maximum(hi, lo))
    frames = np.arange(T)
    band_a = np.searchsorted(hi, frames, side="left")    # primer estado que aún vale en t
    band_b = np.searchsorted(lo, frames, side="right")   # estados que ya pueden sonar en t
    if np.any(band_b <= band_a) or band_a[-1] > ends_ok[-1]:
        return None

    use_prior = token_prefer is not None and prior_weight > 0
    if use_prior:
        # El coste se paga una vez, al entrar en la primera letra de cada palabra, y según lo lejos
        # que esté de su zona preferida: elige dónde va la palabra, no cuánto dura cada letra
        first_tok = set(word_starts or []) | {0}
        entry = np.array([k >= 0 and k in first_tok for k in kind])
        own = np.clip(owner, 0, None)
        plo = np.asarray(token_prefer[0], dtype=np.int64)[own]
        phi = np.asarray(token_prefer[1], dtype=np.int64)[own]
        pw = np.float32(prior_weight)

    neg = np.float32(-1e30)
    cols = np.where(kind_arr >= 0, np.array(tokens + [0])[np.clip(kind_arr, 0, None)], blank)
    star_mask = kind_arr == -2
    star = _star_emission(log_probs, blank, star_penalty).astype(np.float32) if use_star else None

    def emission(t: int, a: int, b: int) -> np.ndarray:
        e = log_probs[t, cols[a:b]].astype(np.float32)
        if use_star:
            m = star_mask[a:b]
            if m.any():
                e[m] = star[t]
        return e

    alpha = np.full(S, neg, dtype=np.float32)
    a0, b0 = int(band_a[0]), int(band_b[0])
    e0 = emission(0, a0, b0)
    for s in starts_ok:
        if a0 <= s < b0:
            alpha[s] = e0[s - a0]
    back = np.zeros((T, S), dtype=np.int8)
    width = int((band_b - band_a).max())
    cand_buf = np.full((max_off + 1, width), neg, dtype=np.float32)
    same_buf = np.empty((max_off + 1, width), dtype=bool)
    choice_buf = np.empty(width, dtype=np.int8)
    prev_a = a0
    # Bucle principal (es lo que más tarda): sin crear arrays grandes en cada frame
    for t in range(1, T):
        a, b = int(band_a[t]), int(band_b[t])
        w = b - a
        cand = cand_buf[:, :w]
        cand[0] = alpha[a:b]
        for o in range(1, max_off + 1):
            src = a - o
            if src >= 0:
                cand[o] = alpha[src:b - o]
            elif -src >= w:
                cand[o] = neg
            else:
                cand[o, :-src] = neg
                cand[o, -src:] = alpha[0:b - o]
        np.copyto(cand, neg, where=blocked[:, a:b])
        if use_prior:
            idx = np.flatnonzero(entry[a:b])
            if idx.size:
                d = np.maximum(plo[a + idx] - t, 0) + np.maximum(t - phi[a + idx], 0)
                cand[1:, idx] -= pw * d.astype(np.float32)
        best = cand.max(axis=0)
        # El primer salto que da el máximo (como np.argmax, pero mucho más rápido en este eje)
        same = same_buf[:, :w]
        np.equal(cand, best, out=same)
        choice = choice_buf[:w]
        for o in range(max_off, -1, -1):
            np.copyto(choice, o, where=same[o])
        best += emission(t, a, b)
        if a > prev_a:
            alpha[prev_a:a] = neg
        alpha[a:b] = best
        back[t, a:b] = choice
        prev_a = a
    a_end = int(band_a[-1])
    valid_ends = [e for e in ends_ok if e >= a_end]
    s = max(valid_ends, key=lambda e: alpha[e])
    if alpha[s] <= neg / 2:
        return None
    path = np.empty(T, dtype=np.int64)
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= int(back[t, s])

    spans: list[list] = [[None, None, []] for _ in range(N)]
    star_frames = 0
    for t, st in enumerate(path):
        k = kind[st]
        if k >= 0:
            if spans[k][0] is None:
                spans[k][0] = t
            spans[k][1] = t + 1
            spans[k][2].append(log_probs[t, tokens[k]])
        elif k == -2:
            star_frames += 1
    out = []
    for k, (a, b, lps) in enumerate(spans):
        if a is None:  # no debería pasar con un camino válido
            a = b = out[-1][1] if out else 0
        out.append((a, b, float(np.exp(np.mean(lps))) if lps else 0.0))
    if stats is not None:
        # Lo que "explica" la letra frente a lo mejor que podría explicar el modelo cualquier cosa:
        # sirve para saber si la letra encaja con la voz (ver `audio_match`)
        rows = np.arange(T)
        path_cols = cols[path]
        ll = log_probs[rows, path_cols].astype(np.float64)
        if use_star:
            on_star = star_mask[path]
            ll[on_star] = star[on_star]
        best_any = log_probs.max(axis=1)
        sound = log_probs.argmax(axis=1) != blank
        stats["star_frames"] = stats.get("star_frames", 0) + star_frames
        stats["token_frames"] = stats.get("token_frames", 0) + sum(len(x[2]) for x in spans)
        stats["path_ll"] = stats.get("path_ll", 0.0) + float(ll.sum())
        stats["free_ll"] = stats.get("free_ll", 0.0) + float(best_any.sum())
        stats["sound_frames"] = stats.get("sound_frames", 0) + int(sound.sum())
        # Por token: cuánto peor es su letra que la mejor letra cualquiera en sus frames (0 = la mejor)
        masked = log_probs.copy()
        masked[:, blank] = -np.inf
        best_letter = masked.max(axis=1)
        gop, voiced = [], []
        for k in range(N):
            fr = [t for t in range(out[k][0], out[k][1]) if kind[path[t]] == k]
            gop.append(float(np.mean(log_probs[fr, tokens[k]] - best_letter[fr])) if fr else -10.0)
            voiced.append(float(np.mean(sound[fr])) if fr else 0.0)
        stats["_token_gop"] = gop
        stats["_token_voiced"] = voiced
    return out


def fill_missing(words: list[Word], start: float, end: float) -> None:
    """Pone tiempos a las palabras que no se pudieron alinear, repartiendo el hueco."""
    i = 0
    n = len(words)
    while i < n:
        if words[i].start is not None:
            i += 1
            continue
        j = i
        while j < n and words[j].start is None:
            j += 1
        left = words[i - 1].end if i > 0 else start
        right = words[j].start if j < n else end
        if left is None:
            left = start
        if right is None or right < left:
            right = left + 0.4 * (j - i)
        step = (right - left) / (j - i)
        for k in range(i, j):
            words[k].start = left + step * (k - i)
            words[k].end = left + step * (k - i + 1)
            words[k].score = 0.0
        i = j


def polish(lyrics: Lyrics, song_end: float) -> None:
    """Retoques: tiempos crecientes, duración mínima y final de palabra hasta la siguiente."""
    words = lyrics.words
    for k, w in enumerate(words):
        nxt = words[k + 1].start if k + 1 < len(words) else song_end
        if w.start is None:
            continue
        if k > 0 and words[k - 1].end is not None and w.start < words[k - 1].start:
            w.start = words[k - 1].start
        w.end = max(w.end or w.start, w.start + 0.08)
        if nxt is not None:
            # Une palabras casi pegadas para que el relleno no "parpadee"
            if 0 < nxt - w.end < 0.25:
                w.end = nxt
            w.end = min(w.end, max(nxt, w.start + 0.05))
    for line in lyrics.lines:
        line.update_bounds()


# ---- modelos -------------------------------------------------------------------
def pick_device(preference: str = "auto") -> str:
    from .separation import pick_device as _pick

    return _pick(preference)


def _own_model(language: str) -> str | None:
    if language in ALIGN_MODELS:
        return ALIGN_MODELS[language]
    if language in ALIGN_FALLBACK:
        return ALIGN_MODELS[ALIGN_FALLBACK[language]]
    return None


def align_models_for(language: str, mode: str = "auto") -> list[str]:
    """Modelos a probar para un idioma, del preferido al de reserva (si falla la descarga)."""
    own = _own_model(language)
    latin = language in LATIN_LANGUAGES
    if mode == "idioma":
        order = [own, MMS_MODEL if latin else None]
    elif mode == "mms" or language in MMS_FIRST or (latin and own is None):
        order = [MMS_MODEL if latin else None, own]
    else:
        order = [own, MMS_MODEL if latin else None]
    out = []
    for repo in order:
        if repo and repo not in out:
            out.append(repo)
    return out


def align_model_for(language: str, mode: str = "auto") -> str | None:
    models = align_models_for(language, mode)
    return models[0] if models else None


_cache: dict[str, object] = {}
_lock = threading.Lock()
_uid_counter = __import__("itertools").count(1)


def _new_uid() -> int:
    return next(_uid_counter)


class Wav2Vec2Emitter:
    """Calcula las probabilidades por letra (log-softmax) de un audio a 16 kHz."""

    frame_rate_hint = 50.0  # frames por segundo (20 ms)

    def __init__(self, folder: Path, device: str):
        import torch
        from transformers import Wav2Vec2ForCTC

        # 0.17.2: identificador único para la caché de probabilidades. Antes se usaba id(), que
        # Python reutiliza al cambiar de modelo: la caché podía devolver lo calculado con OTRO
        # modelo (otro idioma) y descolocar toda la letra.
        self.uid = _new_uid()
        self.device = device
        dtype = torch.float16 if device == "cuda" else torch.float32
        self.model = Wav2Vec2ForCTC.from_pretrained(str(folder), dtype=dtype).to(device).eval()
        self.dtype = dtype
        self.vocab = Vocab.from_file(Path(folder) / "vocab.json")

    # 0.19.2: trozos que van juntos a la GPU. Solo se juntan trozos de la misma longitud (todos
    # menos el primero y el último), así que no hace falta relleno y cada trozo da lo mismo que
    # solo: el modelo normaliza cada audio por separado.
    batch_size = 4

    def __call__(self, audio: np.ndarray, progress=None, check_cancel=None,
                 chunk_s: float = 20.0, context_s: float = 1.0) -> tuple[np.ndarray, float]:
        """Devuelve (log_probs [frames, vocab], segundos por frame)."""
        import torch

        n = len(audio)
        chunk, ctx = int(chunk_s * SAMPLE_RATE), int(context_s * SAMPLE_RATE)
        starts = list(range(0, max(n, 1), chunk))
        windows = []  # (a, b, ca, cb) por trozo
        for a in starts:
            b = min(n, a + chunk)
            windows.append((a, b, max(0, a - ctx), min(n, b + ctx)))
        batch = self.batch_size if self.device == "cuda" else 1
        groups: list[list[int]] = []
        for i, (_a, _b, ca, cb) in enumerate(windows):
            last = groups[-1] if groups else None
            if (last and len(last) < batch
                    and windows[last[0]][3] - windows[last[0]][2] == cb - ca):
                last.append(i)
            else:
                groups.append([i])
        pieces: list = [None] * len(windows)
        one_by_one = False
        done = 0
        for group in groups:
            if check_cancel:
                check_cancel()
            xs = []
            for i in group:
                _a, _b, ca, cb = windows[i]
                x = audio[ca:cb]
                xs.append((x - x.mean()) / (x.std() + 1e-7))
            def run(batch_xs):
                with torch.inference_mode():
                    inp = torch.from_numpy(np.stack(batch_xs).astype(np.float32)).to(self.device, self.dtype)
                    logits = self.model(inp).logits.float()
                    return list(torch.log_softmax(logits, dim=-1).cpu().numpy())

            lps = None
            if not one_by_one:
                try:
                    lps = run(xs)
                except Exception as exc:  # noqa: BLE001
                    from . import gpu_memory

                    # 0.20.1: sin memoria en la GPU: de uno en uno el resto de esta canción
                    # (mismo resultado). Se reintenta fuera del except para liberar lo que falló.
                    if len(xs) == 1 or not gpu_memory.is_oom(exc):
                        raise
                    one_by_one = True
                if one_by_one:
                    from . import gpu_memory

                    gpu_memory.release_separation()
            if lps is None:
                lps = [run([x])[0] for x in xs]
            for lp, i in zip(lps, group):
                a, b, ca, cb = windows[i]
                fps = lp.shape[0] / max(1, cb - ca)
                f0 = int(round((a - ca) * fps))
                f1 = f0 + max(1, int(round((b - a) * fps)))
                pieces[i] = lp[f0:min(f1, lp.shape[0])]
            done += len(group)
            if progress:
                progress(done / len(windows))
        lp = np.concatenate(pieces) if pieces else np.zeros((0, len(self.vocab.map)), np.float32)
        return lp, n / SAMPLE_RATE / max(1, lp.shape[0])


def _get_cached(key: str, factory):
    with _lock:
        if key not in _cache:
            # Solo un modelo de cada tipo en memoria de vídeo
            kind = key.split(":", 1)[0]
            for k in [k for k in _cache if k.startswith(kind + ":")]:
                del _cache[k]
            _cache[key] = factory()
        return _cache[key]


def get_emitter(language: str, device: str, progress=None, cancel_event=None,
                mode: str = "auto") -> Wav2Vec2Emitter:
    """Carga (y descarga la primera vez) el modelo de alineado; si uno falla, prueba el siguiente."""
    models = align_models_for(language, mode)
    if not models:
        raise RuntimeError(f"No hay modelo de alineado para el idioma «{language}»")
    last_exc: Exception | None = None
    for repo in models:
        name = "modelo de alineado MMS" if repo == MMS_MODEL else f"modelo de alineado ({language})"
        try:
            folder = model_store.download(repo, name, progress, cancel_event)
            return _get_cached(f"align:{repo}:{device}", lambda: Wav2Vec2Emitter(folder, device))
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - sin internet, repositorio cambiado…
            if cancel_event is not None and cancel_event.is_set():
                raise Cancelled() from exc
            print(f"Alineado: no se pudo usar {repo}: {exc}")
            last_exc = exc
    raise RuntimeError(f"No se pudo cargar el modelo de alineado: {last_exc}") from last_exc


# Trozos de 30 s que Whisper escucha a la vez. Cada trozo se transcribe por separado, así que el
# texto no cambia; con más a la vez la GPU espera menos (una canción de 4 min son ~10 trozos).
WHISPER_BATCH = 8


class WhisperTranscriber:
    batch_size = WHISPER_BATCH

    def __init__(self, folder: Path, device: str):
        import torch
        from transformers import pipeline

        self.device = device
        self.pipe = pipeline(
            "automatic-speech-recognition",
            model=str(folder),
            dtype=torch.float16 if device == "cuda" else torch.float32,
            device=device,
        )

    def __call__(self, audio: np.ndarray, language: str = "") -> list[tuple[float, float, str]]:
        kwargs = {"task": "transcribe"}
        if language:
            kwargs["language"] = language
        # 0.20.4: Whisper por frases. Con chunk_length_s=30 (transformers 5) los tiempos salían
        # desplazados decenas de segundos y en frases de hasta 3 min (medido con UltraStar el
        # 04-12); cada trozo con voz, de menos de 30 s, se transcribe aparte y su hora es exacta.
        pieces = voice_pieces(audio)
        batch = self.batch_size if self.device == "cuda" else 4
        while True:
            # Nuevos en cada intento: el pipeline vacía los dict que recibe (si no, el reintento
            # tras quedarse sin memoria fallaba con «the dict needs to contain a "raw" key»)
            inputs = [{"raw": audio[int(a * SAMPLE_RATE):int(b * SAMPLE_RATE)], "sampling_rate": SAMPLE_RATE}
                      for a, b in pieces]
            try:
                out = self.pipe(inputs if len(inputs) > 1 else inputs[0], batch_size=batch,
                                return_timestamps=True, generate_kwargs=kwargs)
                break
            except Exception as exc:  # noqa: BLE001
                # 0.20.1: sin memoria en la GPU (con el límite de gpu_memory da error en vez de
                # irse a la RAM): se sueltan los modelos de separar y se va con menos trozos a la
                # vez. Cada trozo se transcribe por separado: el texto sale igual.
                from . import gpu_memory

                if self.device != "cuda" or batch <= 1 or not gpu_memory.is_oom(exc):
                    raise
                gpu_memory.release_separation()
                batch = max(1, batch // 2)
                print(f"Whisper: sin memoria en la GPU; sigue con {batch} trozo(s) a la vez")
        outs = out if isinstance(out, list) else [out]
        segs = []
        for (p0, p1), res in zip(pieces, outs):
            for ch in res.get("chunks", []):
                a, b = ch.get("timestamp") or (None, None)
                text = (ch.get("text") or "").strip()
                if text and a is not None:
                    a = min(p0 + float(a), p1)
                    b = min(p0 + float(b), p1) if b is not None else min(a + 3.0, p1)
                    segs.append((a, max(a, b), text))
        return segs


PIECE_MAX = 28.0  # s: Whisper escucha 30 s de una vez
PIECE_GAP = 0.3   # s de silencio para poder cortar


def voice_pieces(audio: np.ndarray, hop: float = 0.1) -> list[tuple[float, float]]:
    """Trozos de menos de PIECE_MAX s, cortados en silencios, que cubren toda la voz."""
    total = len(audio) / SAMPLE_RATE
    act = vocal_activity(audio, hop)
    idx = np.flatnonzero(act)
    if idx.size == 0:
        return [(0.0, min(total, PIECE_MAX))] if total > 0 else []
    # tramos con voz (uniendo silencios cortos)
    runs: list[list[float]] = []
    for i in idx:
        t = i * hop
        if runs and t - runs[-1][1] <= PIECE_GAP:
            runs[-1][1] = t + hop
        else:
            runs.append([t, t + hop])
    pieces: list[list[float]] = []
    for a, b in runs:
        while b - a > PIECE_MAX:  # canto seguido de más de 28 s: corte a la fuerza
            pieces.append([a, a + PIECE_MAX])
            a += PIECE_MAX
        if pieces and b - pieces[-1][0] <= PIECE_MAX:
            pieces[-1][1] = b
        else:
            pieces.append([a, b])
    return [(max(0.0, a - 0.2), min(total, b + 0.2)) for a, b in pieces]


def get_transcriber(device: str, progress=None, cancel_event=None, model: str = "turbo") -> WhisperTranscriber:
    repo = WHISPER_MODELS.get(model, WHISPER_MODEL)
    folder = model_store.download(repo, "Whisper (transcripción)", progress, cancel_event)
    if device == "cuda":
        # 0.20.1: medido en la RTX 5060 de 8 GB: Whisper large-v3 con los modelos de separar aún
        # cargados llenaba la GPU y Windows lo pasaba a la RAM (la letra, de 1 min a más de 20)
        try:
            from . import gpu_memory

            gpu_memory.make_room("whisper", device)
        except Exception:  # noqa: BLE001 - solo es una precaución
            pass
    return _get_cached(f"whisper:{repo}:{device}", lambda: WhisperTranscriber(folder, device))


def transcribe_vocals(vocals_path: Path, language: str = "", device_pref: str = "auto", model: str = "turbo",
                      progress: ProgressFn | None = None, cancel_event: threading.Event | None = None,
                      _transcriber=None) -> Lyrics:
    """Lo que se oye en la pista de voz, con tiempos por frase (para comprobar y guiar la letra)."""
    def report(frac: float, msg: str):
        if progress:
            progress(round(max(0.0, min(1.0, frac)), 4), msg)

    device = pick_device(device_pref)
    report(0.0, "Leyendo la pista de voz…")
    audio = load_vocals_16k(vocals_path)
    tr = _transcriber or get_transcriber(device, lambda f, m: report(0.05 + 0.4 * f, m), cancel_event, model)
    if cancel_event is not None and cancel_event.is_set():
        raise Cancelled()
    report(0.5, "Escuchando la voz con Whisper para comprobar la letra…")
    out = transcribe(audio, tr, language)
    report(1.0, "Voz transcrita")
    return out


def free_memory() -> None:
    with _lock:
        _cache.clear()
    with _emission_lock:
        _emission_cache.clear()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except ImportError:
        pass


# ---- proceso completo ------------------------------------------------------------
def transcribe(audio: np.ndarray, transcriber, language: str = "") -> Lyrics:
    """Crea una letra base a partir de la voz (cuando no hay letra en ningún sitio)."""
    active = vocal_activity(audio)
    lines = []
    last_text = None
    for a, b, text in transcriber(audio, language):
        # Whisper a veces se inventa frases en los tramos instrumentales: las quitamos
        i0, i1 = int(a / 0.1), max(int(a / 0.1) + 1, int(b / 0.1))
        if active.size and not active[i0:i1].any():
            continue
        if text == last_text:
            continue
        last_text = text
        lang = language or detect_language(text)
        words = [Word(w) for w in split_words(text, lang)]
        if words:
            lines.append(Line(text, words, start=a, end=b))
    lang = language or detect_language("\n".join(l.text for l in lines))
    for line in lines:
        if lang in CHAR_LANGUAGES and len(line.words) == 1:
            line.words = [Word(w) for w in split_words(line.text, lang)]
    return Lyrics(lines, lang, "transcripcion")


def make_segments(lyrics: Lyrics, duration: float, active: np.ndarray | None = None) -> list[Segment]:
    """Ventanas de audio para alinear: una por línea si hay tiempos por línea; si no, toda la canción."""
    lines = [l for l in lyrics.lines if l.words]
    if not lines:
        return []
    if all(l.start is not None for l in lines):
        segs = []
        for i, line in enumerate(lines):
            nxt = lines[i + 1].start if i + 1 < len(lines) else None
            end = line.end if line.end is not None else (nxt if nxt is not None else duration)
            if nxt is not None:
                end = max(end, nxt)
            segs.append(Segment([line], max(0.0, line.start - 0.6), min(duration, end + 0.6), timed=True))
        return segs
    start, end = 0.0, duration
    if active is not None and active.any():
        idx = np.flatnonzero(active)
        start = max(0.0, idx[0] * 0.1 - 1.0)
        end = min(duration, (idx[-1] + 1) * 0.1 + 1.0)
    return [Segment(lines, start, end)]


RETRY_BELOW = 0.35   # confianza media de una línea por debajo de la cual se busca en más sitio
RETRY_MARGIN = 2.5   # segundos extra a cada lado al repetir la búsqueda de una línea

# 0.17: los tiempos por línea del LRC guían el alineado de toda la canción de una pasada, en vez
# de encerrar cada línea en su ventana. Así una línea con la hora mal puesta se encuentra igual,
# las palabras no se meten en la línea de al lado y la canción sale ordenada de principio a fin.
GUIDE_WINDOW = 8.0   # segundos que una línea puede alejarse de su hora en el LRC
GUIDE_MARGIN = 0.6   # segundos alrededor de la hora del LRC sin ningún coste
GUIDE_WEIGHT = 2.0   # coste (log-probabilidad) por segundo fuera de esa zona, una vez por palabra
OFFSET_MIN = 0.75    # desfase mínimo (s) de todo el LRC para corregirlo (otra edición de la canción)
OFFSET_SPREAD = 1.0  # las líneas deben coincidir en el desfase con esta tolerancia (s)


def _align_words(words: list[Word], log_probs: np.ndarray, f0: int, f1: int, sec_per_frame: float,
                 vocab: Vocab, language: str = "", star_penalty: float | None = STAR_PENALTY,
                 t0: float = 0.0, bounds: list[tuple[float, float]] | None = None,
                 prefer: list[tuple[float, float]] | None = None, prior_weight: float = 0.0,
                 stats: dict | None = None) -> float | None:
    """Alinea `words` dentro de los frames [f0, f1). Devuelve la confianza media (None si no se pudo).

    `bounds` / `prefer` (segundos, uno por palabra): dónde puede ir y dónde se prefiere cada palabra.
    """
    tokens, owners, starts = [], [], []
    for wi, w in enumerate(words):
        ids = vocab.encode_word(w.text, language)
        if ids:
            starts.append(len(tokens))
        tokens += ids
        owners += [wi] * len(ids)
    for w in words:
        w.start = w.end = w.score = None
    f1 = min(f1, log_probs.shape[0])
    if f1 <= f0 or not tokens:
        return None

    def frames(pairs, rounding):
        lo = [int(np.floor((pairs[wi][0] - t0) / sec_per_frame)) - f0 for wi in owners]
        hi = [int(rounding((pairs[wi][1] - t0) / sec_per_frame)) - f0 for wi in owners]
        return np.array(lo), np.array(hi)

    tb = frames(bounds, np.ceil) if bounds is not None else None
    tp = frames(prefer, np.ceil) if prefer is not None else None
    spans = ctc_align(log_probs[f0:f1], tokens, vocab.blank, starts, star_penalty,
                      token_bounds=tb, token_prefer=tp, prior_weight=prior_weight * sec_per_frame,
                      stats=stats)
    if not spans:
        return None
    if stats is not None and "_token_gop" in stats:
        gop = stats.pop("_token_gop")
        voiced = stats.pop("_token_voiced", [1.0] * len(gop))
        per_word: dict[int, list[tuple[float, float]]] = {}
        for g, v, wi in zip(gop, voiced, owners):
            per_word.setdefault(wi, []).append((g, v))
        # Una palabra "se oye" si sus letras son (casi) lo que más suena y además suena algo
        good = sum(1 for v in per_word.values()
                   if np.mean([g for g, _ in v]) > GOOD_WORD_GOP and np.mean([x for _, x in v]) >= 0.5)
        stats["good_words"] = stats.get("good_words", 0) + good
        stats["words"] = stats.get("words", 0) + len(words)
    scores: dict[int, list[float]] = {}
    for (a, b, conf), wi in zip(spans, owners):
        ta, tb_ = t0 + (f0 + a) * sec_per_frame, t0 + (f0 + b) * sec_per_frame
        w = words[wi]
        w.start = ta if w.start is None else min(w.start, ta)
        w.end = tb_ if w.end is None else max(w.end, tb_)
        scores.setdefault(wi, []).append(conf)
    for wi, sc in scores.items():
        words[wi].score = round(float(np.mean(sc)), 3)
    vals = [w.score for w in words if w.score is not None]
    return float(np.mean(vals)) if vals else None


def _snapshot(words: list[Word]) -> list[tuple]:
    return [(w.start, w.end, w.score) for w in words]


def _restore(words: list[Word], snap: list[tuple]) -> None:
    for w, (a, b, c) in zip(words, snap):
        w.start, w.end, w.score = a, b, c


# ---- coros (0.17) ----------------------------------------------------------------
BACKING_MIN = 0.25  # confianza mínima en la pista de coros; si no, se buscan en la voz principal


def backing_flags(line: Line) -> list[bool]:
    """Qué palabras de la línea van entre paréntesis (las canta normalmente el coro)."""
    depth = 0
    out = []
    for w in line.words:
        t = w.text
        opens = t.count("(") + t.count("[")
        closes = t.count(")") + t.count("]")
        out.append(depth > 0 or t.startswith(("(", "[")))
        depth = max(0, depth + opens - closes)
    return out


def _align_backing(lines: list[Line], flags: dict[int, bool], lead_lp: np.ndarray, backing_lp: np.ndarray,
                   spf: float, vocab: Vocab, language: str, duration: float,
                   star_penalty: float | None) -> None:
    """Coloca las palabras entre paréntesis en la pista de coros, entre las palabras de alrededor."""
    seq = [w for line in lines for w in line.words]
    i = 0
    while i < len(seq):
        if not flags.get(id(seq[i])):
            i += 1
            continue
        j = i
        while j < len(seq) and flags.get(id(seq[j])):
            j += 1
        group = seq[i:j]
        prev = next((w for w in reversed(seq[:i]) if not flags.get(id(w)) and w.start is not None), None)
        nxt = next((w for w in seq[j:] if not flags.get(id(w)) and w.start is not None), None)
        left = prev.start if prev is not None else None
        right = nxt.end if nxt is not None else None
        if left is None:
            left = max(0.0, (right if right is not None else duration) - 15.0)
        if right is None:
            right = min(duration, left + 15.0)
        left, right = max(0.0, left - 0.3), min(duration, right + 0.3)
        f0, f1 = int(left / spf), int(np.ceil(right / spf))
        best = None
        for lp in (backing_lp, lead_lp):
            sc = _align_words(group, lp, f0, f1, spf, vocab, language, star_penalty)
            if sc is not None and (best is None or sc > best[0]):
                best = (sc, _snapshot(group))
            if best is not None and best[0] >= BACKING_MIN:
                break  # en los coros se oye bien: no hace falta probar en la voz principal
        if best is not None:
            _restore(group, best[1])
        fill_missing(group, left, right)
        i = j


# ---- seguir a la voz (0.17) ---------------------------------------------------------
ENV_HOP = 0.01      # resolución (s) de la envolvente de la voz
VOICE_DB = -30.0    # nivel (dB respecto a lo más fuerte de la canción) a partir del cual hay voz
ONSET_SEARCH = 0.12  # cuánto (s) se puede mover el inicio de una palabra hacia el ataque real
MAX_HOLD = 4.0      # lo máximo (s) que se alarga una palabra mientras la voz sigue sonando
SNAP_ATTACK = False  # mover el inicio al ataque de la voz: medido el 01-12, no mejora (lo deja igual o peor)


def voice_envelope(audio: np.ndarray, smooth: bool = True) -> np.ndarray:
    """Nivel de la voz cada 10 ms, en dB respecto a lo más fuerte de la canción (percentil 95)."""
    n = int(ENV_HOP * SAMPLE_RATE)
    frames = len(audio) // n
    if frames == 0:
        return np.zeros(0, dtype=np.float32)
    power = np.mean(audio[: frames * n].reshape(frames, n).astype(np.float64) ** 2, axis=1)
    if smooth:
        k = 3  # suavizado de 30 ms para que no tiemble en las notas largas
        power = np.convolve(power, np.ones(k) / k, mode="same")
    rms = np.sqrt(power + 1e-12)
    ref = np.percentile(rms, 95) + 1e-9
    return (20 * np.log10(rms / ref + 1e-12)).astype(np.float32)


def follow_voice(words: list[Word], audio: np.ndarray, duration: float | None = None) -> None:
    """Ajusta lo que el alineado no ve bien en la voz cantada (solo palabras puestas por la IA).

    - Una palabra que empieza tras un silencio empieza cuando arranca la voz (±120 ms).
    - Si la voz sigue sonando al acabar la palabra (una nota larga), la palabra se alarga hasta
      que calla, sin pisar la siguiente: así el relleno de la letra sigue a la nota.
    """
    env = voice_envelope(audio)
    if env.size == 0:
        return
    on = env > VOICE_DB                            # para alargar notas (suavizado)
    attack_on = voice_envelope(audio, smooth=False) > VOICE_DB  # para el ataque (sin adelantarlo)
    total = duration if duration is not None else len(audio) / SAMPLE_RATE
    hop = ENV_HOP
    n = len(on)
    search = int(round(ONSET_SEARCH / hop))
    for k, w in enumerate(words):
        if w.start is None or w.end is None or not w.score:
            continue  # puesta a mano o sin encontrar: no se toca
        prev_end = words[k - 1].end if k > 0 and words[k - 1].end is not None else 0.0
        i = int(round(w.start / hop))
        # 1) Inicio tras un silencio: al ataque de la voz (el arranque más cercano, ±120 ms).
        #    Desactivado: en la medición del 01-12 no mejoró el inicio (ver SNAP_ATTACK)
        attacks = [] if not SNAP_ATTACK else [j for j in range(max(1, i - search), min(n - 4, i + search + 1))
                   if attack_on[j] and not attack_on[j - 1] and attack_on[j:j + 4].all()
                   and not attack_on[max(0, j - 10):j].any()]
        if attacks:
            t = min(attacks, key=lambda j: abs(j - i)) * hop
            if prev_end <= t < w.end - 0.05:
                w.start = t
        # 2) Final: mientras la voz siga sonando (nota larga), hasta la siguiente palabra
        nxt = words[k + 1].start if k + 1 < len(words) and words[k + 1].start is not None else total
        if nxt - w.end > 0.05:
            e = int(round(w.end / hop))
            lim = min(n, int((min(nxt - 0.02, w.end + MAX_HOLD)) / hop))
            j = e
            while j < lim and on[j]:
                j += 1
            if j > e:
                w.end = j * hop


# ---- cuánto encaja una letra con la voz (0.17) ----------------------------------------
AUDIO_MATCH_MIN = 0.40  # por debajo, la letra elegida no se da por buena sin Whisper (medido el 01-12)
# 0.17.1: entre AUDIO_MATCH_MIN y esto la letra rápida se da por dudosa: se repasa con Whisper
# (más lento, se avisa) y se queda la que mejor encaje de las dos.
AUDIO_MATCH_SURE = 0.60
WHISPER_RATE = {"turbo": 0.06, "large-v3": 0.18}  # segundos de Whisper por segundo de canción (RTX 5060)


def slow_pass_seconds(duration: float, whisper_model: str = "turbo") -> int:
    """Lo que tarda de más el repaso con Whisper, más o menos (para avisar)."""
    rate = WHISPER_RATE.get(whisper_model, WHISPER_RATE["turbo"])
    return int(round((5.0 + rate * max(30.0, duration or 240.0)) / 5.0) * 5)


GOOD_WORD_GOP = -1.5  # una palabra "se oye" si su letra va, de media, a menos de esto de la mejor


def audio_fit(stats: dict, star_penalty: float | None = STAR_PENALTY) -> dict:
    """Medidas crudas de encaje (para elegir entre letras y para el banco de pruebas)."""
    sound = stats.get("sound_frames", 0) or 1
    loss = max(0.0, stats.get("free_ll", 0.0) - stats.get("path_ll", 0.0))
    return {"fit": round(1.0 - loss / (sound * (star_penalty or 1.0)), 3),
            "good_words": round(stats.get("good_words", 0) / max(1, stats.get("words", 0)), 3)}


def audio_match(stats: dict, star_penalty: float | None = STAR_PENALTY) -> float:
    """0..1: qué parte de las palabras de la letra se oyen en la voz (sin Whisper).

    Una palabra se oye si, donde la coloca el alineado, sus letras son lo que más suena (o
    casi) y además suena voz. Medido el 01-12 con JamendoLyrics: la letra buena saca 0,36-0,97
    (en inglés con voz procesada, 0,4-0,7) y la de otra canción como mucho 0,27; ordena bien
    las candidatas en 12 de 12 canciones.
    """
    words = stats.get("words", 0)
    if not words:
        return 0.0
    return round(stats.get("good_words", 0) / words, 3)


# ---- alineado de la letra completa --------------------------------------------------
def _line_windows(lines: list[Line], duration: float) -> list[tuple[float, float]]:
    """Desde la hora de cada línea hasta (al menos) la hora de la siguiente."""
    out = []
    for i, line in enumerate(lines):
        nxt = lines[i + 1].start if i + 1 < len(lines) else None
        end = line.end if line.end is not None else (nxt if nxt is not None else duration)
        if nxt is not None:
            end = max(end, nxt)
        out.append((line.start, min(duration, max(end, line.start + 0.5))))
    return out


def _align_guided(units, windows, log_probs, spf, vocab, language, duration, star_penalty,
                  offset: float = 0.0, stats: dict | None = None, window: float = GUIDE_WINDOW,
                  margin: float = GUIDE_MARGIN, weight: float = GUIDE_WEIGHT) -> float | None:
    words, bounds, prefer = [], [], []
    firm = [i for i, (line, _ws) in enumerate(units) if not getattr(line, "loose", False)]
    for i, ((line, ws), (s, e)) in enumerate(zip(units, windows)):
        s, e = s + offset, e + offset
        if getattr(line, "loose", False):
            # 0.20.4: hora dudosa: libre entre las líneas fiables de antes y de después, sin coste
            prev = max((j for j in firm if j < i), default=None)
            nxt = min((j for j in firm if j > i), default=None)
            s = windows[prev][0] + offset if prev is not None else 0.0
            e = windows[nxt][1] + offset if nxt is not None else duration
            own_s, own_e = windows[i][0] + offset, windows[i][1] + offset
            for w in ws:
                words.append(w)
                bounds.append((max(0.0, s - window), min(duration, e + window)))
                prefer.append((s - window, e + window) if LOOSE_MARGIN is None
                              else (own_s - LOOSE_MARGIN, own_e + LOOSE_MARGIN))
            continue
        for w in ws:
            words.append(w)
            bounds.append((max(0.0, s - window), min(duration, e + window)))
            prefer.append((s - margin, e + margin))
    if not words:
        return None
    return _align_words(words, log_probs, 0, log_probs.shape[0], spf, vocab, language, star_penalty,
                        bounds=bounds, prefer=prefer, prior_weight=weight, stats=stats)


LOOSE_MARGIN: float | None = None  # línea suelta: None = libre entre vecinas; s = margen sin coste en su hora

# 0.20.4: una letra sin tiempos por línea se coloca con la ayuda de Whisper aunque ya encaje
# (jobs.guide_text): alineada de una pasada, un estribillo o un «ooh» puede saltar a otra
# repetición a 12-65 s. Medido con UltraStar el 04-12; repartir por el tiempo con voz o fijar
# anclas sin Whisper no mejoraba.
TEXT_WHISPER = True
# 04-12, 32 canciones (UltraStar + JamendoLyrics): cuando la guía de Whisper estropea la letra, la
# letra encaja peor con la voz (Quiero y Puedo 0,911 → 0,844); cuando arregla un salto, encaja
# mejor (Villancico 0,695 → 0,800). La guía solo se acepta si el encaje sube al menos esto.
GUIDE_MIN_GAIN = 0.005


def _guided_offset(units, windows) -> float:
    """Desfase común de todas las líneas respecto al LRC (otra edición de la canción), o 0."""
    diffs = [ws[0].start - s for (_line, ws), (s, _e) in zip(units, windows)
             if ws and ws[0].start is not None and (ws[0].score or 0) >= 0.3]
    if len(diffs) < 4:
        return 0.0
    diffs.sort()
    med = diffs[len(diffs) // 2]
    spread = sorted(abs(d - med) for d in diffs)[len(diffs) // 2]
    if abs(med) < OFFSET_MIN or spread > OFFSET_SPREAD:
        return 0.0
    return round(med, 2)


def _align_segments(lyrics, flags, log_probs, spf, vocab, language, duration, active,
                    star_penalty, progress, check_cancel, stats: dict | None = None) -> None:
    """El método de antes de la 0.17: cada línea en su ventana (LRC) o la canción entera."""
    segments = make_segments(lyrics, duration, active)
    prev_end = 0.0
    for si, seg in enumerate(segments):
        if check_cancel:
            check_cancel()
        words = [w for line in seg.lines for w in line.words if not flags.get(id(w))]
        to_f = lambda t: int(t / spf)  # noqa: E731
        seg_stats: dict = {}
        score = _align_words(words, log_probs, to_f(seg.start), int(np.ceil(seg.end / spf)),
                             spf, vocab, language, star_penalty, stats=seg_stats)
        if seg.timed and (score is None or score < RETRY_BELOW):
            first = _snapshot(words)
            wide_a = max(0.0, prev_end - 0.1, seg.start - RETRY_MARGIN)
            wide_b = min(duration, seg.end + RETRY_MARGIN)
            wide_stats: dict = {}
            wide = _align_words(words, log_probs, to_f(wide_a), int(np.ceil(wide_b / spf)),
                                spf, vocab, language, star_penalty, stats=wide_stats)
            if wide is None or (score is not None and wide <= score + 0.05):
                _restore(words, first)  # la primera era igual o mejor
            else:
                seg_stats = wide_stats
        if stats is not None:
            for k, v in seg_stats.items():
                stats[k] = stats.get(k, 0) + v
        fill_missing(words, seg.start, seg.end)
        ends = [w.end for w in words if w.end is not None]
        if ends:
            prev_end = max(prev_end, max(ends))
        if progress:
            progress((si + 1) / len(segments))


def align_lyrics(lyrics: Lyrics, log_probs: np.ndarray, sec_per_frame: float, vocab: Vocab,
                 duration: float, active: np.ndarray | None = None,
                 progress=None, check_cancel=None, star_penalty: float | None = STAR_PENALTY,
                 backing_log_probs: np.ndarray | None = None, audio: np.ndarray | None = None,
                 guided: bool = True, stats: dict | None = None) -> Lyrics:
    """Pone inicio y fin a cada palabra de `lyrics` (modifica y devuelve el mismo objeto).

    - Con tiempos por línea (LRC), la canción entera de una pasada con esos tiempos como guía
      (`guided`); si todas las líneas llegan desplazadas lo mismo, se corrige y se repite.
    - Sin tiempos, la canción entera de una vez.
    - `backing_log_probs`: las palabras entre paréntesis se buscan en la pista de coros.
    - `audio` (voz a 16 kHz): inicio y final de cada palabra ajustados a la voz (`follow_voice`).
    - `stats["match"]`: cuánto encaja la letra con la voz (ver `audio_match`).
    """
    language = lyrics.language
    spf = sec_per_frame
    lines = [l for l in lyrics.lines if l.words]
    flags: dict[int, bool] = {}
    if backing_log_probs is not None:
        for line in lines:
            for w, f in zip(line.words, backing_flags(line)):
                if f:
                    flags[id(w)] = True
        if flags and len(flags) == sum(len(l.words) for l in lines):
            flags = {}  # todo entre paréntesis: no es un coro, es la letra
    units = [(line, [w for w in line.words if not flags.get(id(w))]) for line in lines]
    lead = [w for _line, ws in units for w in ws]
    timed = bool(lines) and all(l.start is not None for l in lines)

    done = False
    if timed and guided:
        if check_cancel:
            check_cancel()
        windows = _line_windows(lines, duration)
        main_stats: dict = {}
        score = _align_guided(units, windows, log_probs, spf, vocab, language, duration, star_penalty,
                              stats=main_stats)
        if score is not None:
            done = True
            # Con la guía de Whisper cada línea empieza 1,5 s antes de lo oído (place_lines): eso no es
            # un LRC desplazado (04-12: se «corregía» +1,7-2,7 s en 10 de 16 canciones, sin ganar nada)
            offset = 0.0 if getattr(lyrics, "whisper_guided", False) else _guided_offset(units, windows)
            if offset:
                first = _snapshot(lead)
                again_stats: dict = {}
                again = _align_guided(units, windows, log_probs, spf, vocab, language, duration,
                                      star_penalty, offset=offset, stats=again_stats)
                if again is None or again < score:
                    _restore(lead, first)
                else:
                    main_stats = again_stats
                    print(f"Letra: los tiempos del LRC van {offset:+.2f} s desplazados; se corrigen")
            fill_missing(lead, max(0.0, windows[0][0] - GUIDE_WINDOW), duration)
            if progress:
                progress(1.0)
    if not done:
        main_stats = {}
        _align_segments(lyrics, flags, log_probs, spf, vocab, language, duration, active,
                        star_penalty, progress, check_cancel, stats=main_stats)
    if stats is not None:
        stats.update(main_stats)
        stats["match"] = audio_match(main_stats, star_penalty)
        stats.update(audio_fit(main_stats, star_penalty))
    if flags:
        _align_backing(lines, flags, log_probs, backing_log_probs, spf, vocab, language, duration,
                       star_penalty)
    if audio is not None:
        follow_voice(lead, audio, duration)
    for line in lyrics.lines:
        line.update_bounds()
    polish(lyrics, duration)
    return lyrics


def realign_lines(vocals_path: Path, lyrics: Lyrics, line_indices: list[int], start: float, end: float,
                  device_pref: str = "auto", align_mode: str = "auto", progress=None,
                  cancel_event: threading.Event | None = None, _emitter=None) -> float | None:
    """Vuelve a colocar con la IA solo unas líneas, buscándolas entre `start` y `end` (segundos).

    Es lo que usa el editor de tiempos: se marca a mano más o menos dónde empieza una línea y
    la IA pone cada palabra. Devuelve la confianza media, o None si no se pudo (y no toca nada).
    """
    audio = load_vocals_16k(vocals_path)
    total = len(audio) / SAMPLE_RATE
    start, end = max(0.0, start), min(total, end)
    if end - start < 0.2 or not line_indices:
        return None
    language = lyrics.language or detect_language(lyrics.text) or "es"
    emitter = _emitter or get_emitter(language, pick_device(device_pref), progress, cancel_event, align_mode)
    a, b = int(start * SAMPLE_RATE), int(end * SAMPLE_RATE)
    log_probs, spf = emitter(audio[a:b])
    words = [w for i in line_indices for w in lyrics.lines[i].words]
    snap = _snapshot(words)
    score = _align_words(words, log_probs, 0, log_probs.shape[0], spf, emitter.vocab, language,
                         t0=a / SAMPLE_RATE)
    if score is None:
        _restore(words, snap)
        return None
    fill_missing(words, start, end)
    for w in words:
        w.manual = False  # ahora las ha puesto la IA
    for i in line_indices:
        lyrics.lines[i].update_bounds()
    return score


def manual_times(lyrics: Lyrics | None) -> list[tuple[int, str, float, float]] | None:
    """0.19.2: las palabras corregidas a mano: [(posición, texto, inicio, fin)] (None si no hay)."""
    if lyrics is None:
        return None
    words = lyrics.words
    out = [(i, w.text, w.start, w.end) for i, w in enumerate(words)
           if getattr(w, "manual", False) and w.start is not None and w.end is not None]
    return out or None


def keep_manual(lyrics: Lyrics, saved: list[tuple[int, str, float, float]] | None,
                word_texts: list[str] | None = None) -> int:
    """0.19.2: tras volver a sincronizar, devuelve a su sitio las palabras corregidas a mano.

    Solo si la letra sigue siendo la misma (mismas palabras en el mismo orden): si cambió, no se
    puede saber qué palabra era cuál. Las palabras de al lado se recortan para no pisarlas.
    Devuelve cuántas palabras se han respetado.
    """
    if not saved:
        return 0
    words = lyrics.words
    if word_texts is not None and [w.text for w in words] != word_texts:
        print("Letra: cambió el texto; no se pueden mantener las correcciones a mano")
        return 0
    kept = 0
    for i, text, a, b in saved:
        if i >= len(words) or words[i].text != text:
            continue
        w = words[i]
        w.start, w.end, w.score, w.manual = a, b, None, True
        kept += 1
    # Que ninguna palabra puesta por la IA pise a una puesta a mano
    for i, w in enumerate(words):
        if not w.manual or w.start is None:
            continue
        j = i - 1
        while j >= 0 and not words[j].manual and words[j].end is not None and words[j].end > w.start:
            p = words[j]
            p.end = w.start
            if p.start is not None and p.start >= p.end:
                p.start = max(0.0, p.end - 0.05)
            j -= 1
        j = i + 1
        while j < len(words) and not words[j].manual and words[j].start is not None and words[j].start < w.end:
            nx = words[j]
            nx.start = w.end
            if nx.end is not None and nx.end <= nx.start:
                nx.end = nx.start + 0.05
            j += 1
    for line in lyrics.lines:
        line.update_bounds()
    return kept


# ---- qué líneas conviene revisar ---------------------------------------------------
LOW_WORD = 0.25   # palabra con menos confianza que esto: probablemente mal colocada
LOW_LINE = 0.40   # confianza media de la línea por debajo de esto


def line_confidence(line: Line) -> float | None:
    vals = [w.score for w in line.words if w.score is not None]
    return float(np.mean(vals)) if vals else None


def review_lines(lyrics: Lyrics, active: np.ndarray | None = None, hop: float = 0.1) -> dict[int, list[str]]:
    """Líneas que conviene mirar, con el motivo: {índice de línea: [motivos]}.

    Solo cuentan las palabras que puso la IA (las corregidas a mano no tienen confianza).
    `active` es la actividad de la voz (ver vocal_activity) para avisar de palabras en silencio.
    """
    out: dict[int, list[str]] = {}
    for li, line in enumerate(lyrics.lines):
        reasons = []
        auto = [w for w in line.words if w.score is not None and w.start is not None]
        if not auto:
            continue
        conf = line_confidence(line)
        if conf is not None and conf < LOW_LINE:
            reasons.append(f"confianza baja ({int(conf * 100)} %)")
        lost = [w.text for w in auto if w.score == 0.0]
        if lost:
            reasons.append("sin encontrar: " + ", ".join(lost[:4]))
        weak = [w.text for w in auto if 0.0 < w.score < LOW_WORD]
        if weak:
            reasons.append("dudosas: " + ", ".join(weak[:4]))
        long = [w.text for w in auto if w.end is not None and w.end - w.start > 4.0 and w.score < 0.6]
        if long:
            reasons.append("dura demasiado: " + ", ".join(long[:3]))
        # Tres o más palabras metidas en menos de un cuarto de segundo: aplastadas
        starts = [w.start for w in auto]
        if any(starts[i + 2] - starts[i] < 0.25 for i in range(len(starts) - 2)):
            reasons.append("palabras aplastadas")
        if active is not None and active.size:
            silent = []
            for w in auto:
                i0 = int(w.start / hop)
                i1 = max(i0 + 1, int(np.ceil((w.end or w.start + 0.1) / hop)))
                if i0 < active.size and not active[i0:i1].any():
                    silent.append(w.text)
            if silent:
                reasons.append("en un silencio: " + ", ".join(silent[:3]))
        if reasons:
            out[li] = reasons
    return out


LOST_LINE = 0.10    # confianza media de línea por debajo de la cual la IA no oyó la línea
LOST_COVER = 0.6    # si las líneas perdidas ya cubren esta parte de la voz de su hueco, se dejan


def _squeezed(line: Line, rate_max: float | None) -> bool:
    """Línea de 3 palabras o más colocada más deprisa de lo que se puede cantar (palabras/s)."""
    ws = [w for w in line.words if w.start is not None]
    if rate_max is None or len(ws) < 3:
        return False
    span = max(w.end or w.start for w in ws) - ws[0].start
    return len(ws) > rate_max * max(span, 0.05)


def spread_lost_lines(lyrics: Lyrics, active: np.ndarray, hop: float = 0.1,
                      conf_max: float = LOST_LINE, rate_max: float | None = None) -> int:
    """Reparte por la voz los bloques de líneas que la IA no oyó, entre las líneas bien oídas.

    04-12, 16 UltraStar: casi todos los errores de más de 2 s son bloques de líneas con confianza
    0-0,05 (ópera, coros, voz procesada) apiñados lejos de su sitio mientras el comodín se come la
    voz de verdad. Repartirlos por el tiempo con voz entre sus vecinas fiables los acerca.
    `rate_max`: también cuentan como perdidas las líneas apiñadas (más palabras por segundo).
    Devuelve cuántas líneas se movieron.
    """
    lines = [l for l in lyrics.lines if l.words]
    if not lines or active is None or not active.size:
        return 0
    good = [(c := line_confidence(l)) is not None and c >= conf_max and not _squeezed(l, rate_max)
            for l in lines]
    moved, i, n = 0, 0, len(lines)
    while i < n:
        if good[i]:
            i += 1
            continue
        j = i
        while j < n and not good[j]:
            j += 1
        run = [w for l in lines[i:j] for w in l.words]
        left = lines[i - 1].words[-1].end if i > 0 else 0.0
        right = lines[j].words[0].start if j < n else active.size * hop
        a, b = int(np.ceil((left or 0.0) / hop)), int((right or 0.0) / hop)
        voiced = np.flatnonzero(active[max(0, a):max(0, b)]) + max(0, a)
        if voiced.size:
            covered = np.zeros(active.size, dtype=bool)
            for w in run:
                if w.start is not None:
                    covered[int(w.start / hop):int(np.ceil((w.end or w.start) / hop))] = True
            if covered[voiced].mean() < LOST_COVER:
                weights = np.array([len(w.text) + 1.0 for w in run])
                edges = np.concatenate([[0.0], np.cumsum(weights)]) / weights.sum()
                t = voiced * hop  # inicio de cada tramo con voz, en orden
                pos = np.minimum((edges * voiced.size).astype(int), voiced.size - 1)
                for k, w in enumerate(run):
                    w.start = float(t[pos[k]])
                    w.end = max(w.start + 0.08, float(t[min(pos[k + 1], voiced.size - 1)]))
                for l in lines[i:j]:
                    l.update_bounds()
                moved += j - i
        i = j
    return moved


def even_spread(lyrics: Lyrics, duration: float, active: np.ndarray | None = None) -> Lyrics:
    """Último recurso (idioma sin modelo): reparte las palabras en el tiempo con voz."""
    for seg in make_segments(lyrics, duration, active):
        words = [w for line in seg.lines for w in line.words]
        for w in words:
            w.start = w.end = None
            w.score = 0.0
        fill_missing(words, seg.start, seg.end)
        for line in seg.lines:
            line.update_bounds()
    polish(lyrics, duration)
    return lyrics


_emission_cache: dict = {}  # (archivo, emisor) → (log_probs, spf); la voz y los coros de la última
_emission_lock = threading.Lock()


def _emissions(emitter, audio: np.ndarray, key, progress=None, check_cancel=None):
    """Probabilidades por letra de la voz; se recuerdan para no repetirlas en la misma canción."""
    ident = getattr(emitter, "uid", None)
    if ident is None:  # emisores de prueba u otros: se les da uno
        ident = _new_uid()
        try:
            emitter.uid = ident
        except AttributeError:
            ident = None
    full_key = (key, ident) if key is not None and ident is not None else None
    with _emission_lock:
        hit = _emission_cache.get(full_key) if full_key is not None else None
    if hit is not None:
        if progress:
            progress(1.0)
        return hit
    out = emitter(audio, progress=progress, check_cancel=check_cancel)
    if full_key is not None:
        with _emission_lock:
            while len(_emission_cache) >= 2:
                _emission_cache.pop(next(iter(_emission_cache)))
            _emission_cache[full_key] = out
    return out


def _backing_emissions(lyrics: Lyrics, emitter, backing_path, vocals_key, check_cancel=None):
    """Probabilidades de la pista de coros, solo si la letra tiene algo entre paréntesis."""
    if backing_path is None or not any(any(backing_flags(l)) for l in lyrics.lines if l.words):
        return None
    backing = load_backing_16k(backing_path)
    if backing is None:
        return None
    key = ("coros", vocals_key) if vocals_key is not None else None
    lp, _spf = _emissions(emitter, backing, key, check_cancel=check_cancel)
    return lp


def _safe_key(path: Path):
    try:
        return _file_key(path)
    except OSError:
        return None


def synchronize(
    vocals_path: Path,
    lyrics: Lyrics | None,
    language: str = "",
    device_pref: str = "auto",
    progress: ProgressFn | None = None,
    cancel_event: threading.Event | None = None,
    _emitter=None,
    _transcriber=None,
    whisper_model: str = "turbo",
    align_mode: str = "auto",
    backing_path: Path | None = None,
    stats: dict | None = None,
) -> Lyrics:
    """Proceso completo: (transcribir si no hay letra) + alinear palabra a palabra.

    `backing_path`: archivo con la pista de coros (para las palabras entre paréntesis).
    `stats["match"]`: cuánto encaja la letra con la voz según el alineado (0..1).
    """

    def report(frac: float, msg: str):
        if progress:
            progress(round(max(0.0, min(1.0, frac)), 4), msg)

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled()

    def sub(a: float, b: float):
        return lambda f, m: report(a + (b - a) * f, m)

    device = pick_device(device_pref)
    report(0.0, "Leyendo la pista de voz…")
    audio = load_vocals_16k(vocals_path)
    duration = len(audio) / SAMPLE_RATE
    active = vocal_activity(audio)
    check_cancel()

    base = 0.02
    if lyrics is None or not lyrics.words:
        tr = _transcriber or get_transcriber(device, sub(0.02, 0.2), cancel_event, whisper_model)
        check_cancel()
        report(0.2, "Transcribiendo la voz con Whisper (puede tardar un minuto)…")
        lyrics = transcribe(audio, tr, language)
        if not lyrics.words:
            raise RuntimeError("No se ha entendido ninguna letra en la pista de voz.")
        base = 0.45
    check_cancel()

    language = language or lyrics.language or detect_language(lyrics.text) or "es"
    lyrics.language = language
    if align_model_for(language, align_mode) is None and _emitter is None:
        report(0.9, "No hay modelo de alineado para este idioma: reparto aproximado")
        return even_spread(lyrics, duration, active)

    loaded = base + (1 - base) * 0.3
    emitter = _emitter or get_emitter(language, device, sub(base, loaded), cancel_event, align_mode)
    check_cancel()
    analyse = sub(loaded, 0.9)
    analyse(0.0, "Analizando la voz…")
    key = _safe_key(vocals_path)
    log_probs, spf = _emissions(emitter, audio, key, progress=lambda f: analyse(f, "Analizando la voz…"),
                                check_cancel=check_cancel)
    backing_lp = _backing_emissions(lyrics, emitter, backing_path, key, check_cancel)
    report(0.9, "Colocando cada palabra…")
    align_lyrics(lyrics, log_probs, spf, emitter.vocab, duration, active,
                 progress=lambda f: report(0.9 + 0.09 * f, "Colocando cada palabra…"),
                 check_cancel=check_cancel, backing_log_probs=backing_lp, audio=audio, stats=stats)
    report(1.0, "Letra sincronizada")
    return lyrics


@dataclass
class Choice:
    """Resultado de `choose_and_sync`: la letra elegida ya sincronizada (o None) y por qué."""
    index: int
    lyrics: Lyrics | None
    match: float
    matches: list[float]
    fits: list[dict] = field(default_factory=list)  # medidas crudas de cada candidata
    final_match: float = 0.0  # encaje de la elegida ya colocada (con coros aparte), como synchronize


def _candidate_key(lyr: Lyrics) -> tuple:
    words = tuple(unicodedata.normalize("NFKD", w.text).lower() for w in lyr.words)
    times = tuple(round(l.start, 1) for l in lyr.lines if l.words) if lyr.has_line_times() else ()
    return words, times


def choose_and_sync(candidates: list[Lyrics], vocals_path: Path, language: str = "",
                    device_pref: str = "auto", bonus: list[float] | None = None,
                    progress: ProgressFn | None = None, cancel_event: threading.Event | None = None,
                    align_mode: str = "auto", backing_path: Path | None = None,
                    _emitter=None) -> Choice:
    """0.17: elige entre varias letras la que mejor encaja con la voz, sin Whisper.

    El modelo de alineado escucha la voz una sola vez; cada candidata se coloca sobre ella y se
    puntúa con `audio_match`. La ganadora se devuelve ya sincronizada. Si ninguna llega a
    `AUDIO_MATCH_MIN`, quien llama puede comprobarlo con Whisper como antes.
    """
    import copy

    def report(frac: float, msg: str):
        if progress:
            progress(round(max(0.0, min(1.0, frac)), 4), msg)

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled()

    if not candidates:
        return Choice(-1, None, 0.0, [])
    report(0.0, "Leyendo la pista de voz…")
    audio = load_vocals_16k(vocals_path)
    duration = len(audio) / SAMPLE_RATE
    active = vocal_activity(audio)
    longest = max(candidates, key=lambda c: len(c.words))
    language = language or longest.language or detect_language(longest.text) or "es"
    if align_model_for(language, align_mode) is None and _emitter is None:
        return Choice(-1, None, 0.0, [])
    device = pick_device(device_pref)
    emitter = _emitter or get_emitter(language, device, lambda f, m: report(0.3 * f, m),
                                      cancel_event, align_mode)
    check_cancel()
    key = _safe_key(vocals_path)
    log_probs, spf = _emissions(emitter, audio, key,
                                progress=lambda f: report(0.3 + 0.4 * f, "Analizando la voz…"),
                                check_cancel=check_cancel)
    matches: list[float] = []
    fits: list[dict] = []
    seen: dict[tuple, int] = {}
    for i, cand in enumerate(candidates):
        check_cancel()
        report(0.7 + 0.25 * i / len(candidates), "Comprobando qué letra encaja con la voz…")
        k = _candidate_key(cand)
        if k in seen:
            matches.append(matches[seen[k]])
            fits.append(fits[seen[k]])
            continue
        seen[k] = i
        trial = copy.deepcopy(cand)
        trial.language = language
        st: dict = {}
        align_lyrics(trial, log_probs, spf, emitter.vocab, duration, active, check_cancel=check_cancel,
                     stats=st)
        matches.append(st.get("match", 0.0))
        fits.append({"fit": st.get("fit", -9.0), "good_words": st.get("good_words", 0.0)})
    # Gana la que más palabras se oyen; con empate, la que mejor explica la voz (fit)
    total = [m + (bonus[i] if bonus and i < len(bonus) else 0.0) + 1e-3 * np.tanh(fits[i]["fit"])
             for i, m in enumerate(matches)]
    best = int(np.argmax(total))
    chosen = copy.deepcopy(candidates[best])
    chosen.language = language
    report(0.95, "Colocando cada palabra…")
    backing_lp = _backing_emissions(chosen, emitter, backing_path, key, check_cancel)
    st = {}
    align_lyrics(chosen, log_probs, spf, emitter.vocab, duration, active, check_cancel=check_cancel,
                 backing_log_probs=backing_lp, audio=audio, stats=st)
    chosen.match = matches[best]
    report(1.0, "Letra sincronizada")
    return Choice(best, chosen, matches[best], matches, fits, st.get("match", matches[best]))
