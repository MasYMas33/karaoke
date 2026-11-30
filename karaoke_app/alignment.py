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
from dataclasses import dataclass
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
# auto: MMS para inglés y para los idiomas con letras latinas sin modelo propio; el resto, el suyo
# idioma: siempre el modelo propio del idioma (lo de antes de la 0.11)
# mms: MMS para todos los idiomas con letras latinas (también español)
ALIGN_MODES = {
    "auto": "Automático (MMS para inglés y otros idiomas, el propio para español)",
    "mms": "MMS para todos los idiomas con letras latinas",
    "idioma": "Modelo propio de cada idioma (como antes de la 0.11)",
}
MMS_FIRST = {"en"}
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
              star_penalty: float | None = None) -> list[tuple[int, int, float]] | None:
    """Viterbi CTC: para cada token devuelve (primer frame, frame final exclusivo, confianza).

    `log_probs` es [frames, vocabulario] (log-softmax). None si el audio es demasiado corto.

    Con `word_starts` (índice del primer token de cada palabra) y `star_penalty`, entre palabras,
    al principio y al final se puede pasar por un comodín que absorbe lo que se canta y no está
    en la letra, en vez de estirar las palabras de alrededor hasta cubrirlo.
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

    neg = np.float32(-1e30)
    cols = np.where(kind_arr >= 0, np.array(tokens + [0])[np.clip(kind_arr, 0, None)], blank)
    emit = log_probs[:, cols].astype(np.float32)  # [T, S]
    if use_star:
        star = _star_emission(log_probs, blank, star_penalty).astype(np.float32)
        emit[:, kind_arr == -2] = star[:, None]
    alpha = np.full(S, neg, dtype=np.float32)
    alpha[starts_ok] = emit[0, starts_ok]
    back = np.zeros((T, S), dtype=np.int8)
    # Bucle principal (es lo que más tarda): sin crear arrays nuevos en cada frame
    cand = np.full((max_off + 1, S), neg, dtype=np.float32)
    blocked = ~allow
    for o in range(1, max_off + 1):
        blocked[o, :o] = True
    choice = np.empty(S, dtype=np.int8)
    same = np.empty((max_off + 1, S), dtype=bool)
    for t in range(1, T):
        cand[0] = alpha
        for o in range(1, max_off + 1):
            cand[o, o:] = alpha[:-o]
        np.copyto(cand, neg, where=blocked)
        alpha = cand.max(axis=0)
        # El primer salto que da el máximo (como np.argmax, pero mucho más rápido en este eje)
        np.equal(cand, alpha, out=same)
        for o in range(max_off, -1, -1):
            np.copyto(choice, o, where=same[o])
        alpha += emit[t]
        back[t] = choice
    s = max(ends_ok, key=lambda e: alpha[e])
    if alpha[s] <= neg / 2:
        return None
    path = np.empty(T, dtype=np.int64)
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= int(back[t, s])

    spans: list[list] = [[None, None, []] for _ in range(N)]
    for t, st in enumerate(path):
        k = kind[st]
        if k >= 0:
            if spans[k][0] is None:
                spans[k][0] = t
            spans[k][1] = t + 1
            spans[k][2].append(log_probs[t, tokens[k]])
    out = []
    for k, (a, b, lps) in enumerate(spans):
        if a is None:  # no debería pasar con un camino válido
            a = b = out[-1][1] if out else 0
        out.append((a, b, float(np.exp(np.mean(lps))) if lps else 0.0))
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


class Wav2Vec2Emitter:
    """Calcula las probabilidades por letra (log-softmax) de un audio a 16 kHz."""

    frame_rate_hint = 50.0  # frames por segundo (20 ms)

    def __init__(self, folder: Path, device: str):
        import torch
        from transformers import Wav2Vec2ForCTC

        self.device = device
        dtype = torch.float16 if device == "cuda" else torch.float32
        self.model = Wav2Vec2ForCTC.from_pretrained(str(folder), dtype=dtype).to(device).eval()
        self.dtype = dtype
        self.vocab = Vocab.from_file(Path(folder) / "vocab.json")

    def __call__(self, audio: np.ndarray, progress=None, check_cancel=None,
                 chunk_s: float = 20.0, context_s: float = 1.0) -> tuple[np.ndarray, float]:
        """Devuelve (log_probs [frames, vocab], segundos por frame)."""
        import torch

        n = len(audio)
        chunk, ctx = int(chunk_s * SAMPLE_RATE), int(context_s * SAMPLE_RATE)
        pieces = []
        starts = list(range(0, max(n, 1), chunk))
        for i, a in enumerate(starts):
            if check_cancel:
                check_cancel()
            b = min(n, a + chunk)
            ca, cb = max(0, a - ctx), min(n, b + ctx)
            x = audio[ca:cb]
            x = (x - x.mean()) / (x.std() + 1e-7)
            with torch.inference_mode():
                inp = torch.from_numpy(x[None].astype(np.float32)).to(self.device, self.dtype)
                logits = self.model(inp).logits[0].float()
                lp = torch.log_softmax(logits, dim=-1).cpu().numpy()
            fps = lp.shape[0] / max(1, cb - ca)
            f0 = int(round((a - ca) * fps))
            f1 = f0 + max(1, int(round((b - a) * fps)))
            pieces.append(lp[f0:min(f1, lp.shape[0])])
            if progress:
                progress((i + 1) / len(starts))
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
        out = self.pipe(
            {"raw": audio, "sampling_rate": SAMPLE_RATE},
            chunk_length_s=30,
            batch_size=self.batch_size if self.device == "cuda" else 4,
            return_timestamps=True,
            generate_kwargs=kwargs,
        )
        segs = []
        for ch in out.get("chunks", []):
            a, b = ch.get("timestamp") or (None, None)
            text = (ch.get("text") or "").strip()
            if text and a is not None:
                segs.append((float(a), float(b if b is not None else a + 3.0), text))
        return segs


def get_transcriber(device: str, progress=None, cancel_event=None, model: str = "turbo") -> WhisperTranscriber:
    repo = WHISPER_MODELS.get(model, WHISPER_MODEL)
    folder = model_store.download(repo, "Whisper (transcripción)", progress, cancel_event)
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


def _align_words(words: list[Word], log_probs: np.ndarray, f0: int, f1: int, sec_per_frame: float,
                 vocab: Vocab, language: str = "", star_penalty: float | None = STAR_PENALTY,
                 t0: float = 0.0) -> float | None:
    """Alinea `words` dentro de los frames [f0, f1). Devuelve la confianza media (None si no se pudo)."""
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
    spans = ctc_align(log_probs[f0:f1], tokens, vocab.blank, starts, star_penalty) if f1 > f0 else None
    if not spans:
        return None
    scores: dict[int, list[float]] = {}
    for (a, b, conf), wi in zip(spans, owners):
        ta, tb = t0 + (f0 + a) * sec_per_frame, t0 + (f0 + b) * sec_per_frame
        w = words[wi]
        w.start = ta if w.start is None else min(w.start, ta)
        w.end = tb if w.end is None else max(w.end, tb)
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


def align_lyrics(lyrics: Lyrics, log_probs: np.ndarray, sec_per_frame: float, vocab: Vocab,
                 duration: float, active: np.ndarray | None = None,
                 progress=None, check_cancel=None, star_penalty: float | None = STAR_PENALTY) -> Lyrics:
    """Pone inicio y fin a cada palabra de `lyrics` (modifica y devuelve el mismo objeto).

    Si una línea con tiempo propio (LRC) sale con poca confianza, se vuelve a buscar en una
    ventana más ancha y se queda la mejor de las dos: así se arreglan líneas que en la letra de
    internet están adelantadas o atrasadas uno o dos segundos.
    """
    segments = make_segments(lyrics, duration, active)
    language = lyrics.language
    prev_end = 0.0
    for si, seg in enumerate(segments):
        if check_cancel:
            check_cancel()
        words = [w for line in seg.lines for w in line.words]
        to_f = lambda t: int(t / sec_per_frame)  # noqa: E731
        score = _align_words(words, log_probs, to_f(seg.start), int(np.ceil(seg.end / sec_per_frame)),
                             sec_per_frame, vocab, language, star_penalty)
        if seg.timed and (score is None or score < RETRY_BELOW):
            first = _snapshot(words)
            wide_a = max(0.0, prev_end - 0.1, seg.start - RETRY_MARGIN)
            wide_b = min(duration, seg.end + RETRY_MARGIN)
            wide = _align_words(words, log_probs, to_f(wide_a), int(np.ceil(wide_b / sec_per_frame)),
                                sec_per_frame, vocab, language, star_penalty)
            if wide is None or (score is not None and wide <= score + 0.05):
                _restore(words, first)  # la primera era igual o mejor
        fill_missing(words, seg.start, seg.end)
        for line in seg.lines:
            line.update_bounds()
        ends = [w.end for w in words if w.end is not None]
        if ends:
            prev_end = max(prev_end, max(ends))
        if progress:
            progress((si + 1) / len(segments))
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
    for i in line_indices:
        lyrics.lines[i].update_bounds()
    return score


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
) -> Lyrics:
    """Proceso completo: (transcribir si no hay letra) + alinear palabra a palabra."""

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
    log_probs, spf = emitter(audio, progress=lambda f: analyse(f, "Analizando la voz…"),
                             check_cancel=check_cancel)
    report(0.9, "Colocando cada palabra…")
    align_lyrics(lyrics, log_probs, spf, emitter.vocab, duration, active,
                 progress=lambda f: report(0.9 + 0.09 * f, "Colocando cada palabra…"),
                 check_cancel=check_cancel)
    report(1.0, "Letra sincronizada")
    return lyrics
