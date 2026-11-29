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


# ---- audio ---------------------------------------------------------------------
def load_vocals_16k(path: Path) -> np.ndarray:
    """Lee la pista de voz, la pasa a mono y a 16 kHz (lo que esperan los modelos)."""
    import torch
    import julius

    from .audio_io import load_audio

    data, sr = load_audio(path)
    mono = data.mean(axis=1) if data.ndim == 2 else data
    wav = torch.from_numpy(np.ascontiguousarray(mono, dtype=np.float32))
    if sr != SAMPLE_RATE:
        wav = julius.resample_frac(wav, sr, SAMPLE_RATE)
    return wav.numpy().astype(np.float32)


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
class Vocab:
    """Vocabulario de caracteres de un modelo wav2vec2 (vocab.json)."""

    def __init__(self, mapping: dict[str, int]):
        self.map = mapping
        self.blank = mapping.get("<pad>", mapping.get("[PAD]", mapping.get("<blank>", 0)))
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

    def encode_word(self, word: str) -> list[int]:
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
def ctc_align(log_probs: np.ndarray, tokens: list[int], blank: int) -> list[tuple[int, int, float]] | None:
    """Viterbi CTC: para cada token devuelve (primer frame, frame final exclusivo, confianza).

    `log_probs` es [frames, vocabulario] (log-softmax). None si el audio es demasiado corto.
    """
    T = log_probs.shape[0]
    N = len(tokens)
    if N == 0:
        return []
    ext = np.full(2 * N + 1, blank, dtype=np.int64)
    ext[1::2] = tokens
    S = len(ext)
    repeats = sum(1 for a, b in zip(tokens, tokens[1:]) if a == b)
    if T < N + repeats:
        return None
    skip_ok = np.zeros(S, dtype=bool)
    skip_ok[2:] = (ext[2:] != blank) & (ext[2:] != ext[:-2])

    neg = -1e30
    emit = log_probs[:, ext].astype(np.float32)  # [T, S]
    alpha = np.full(S, neg, dtype=np.float32)
    alpha[0] = emit[0, 0]
    alpha[1] = emit[0, 1]
    back = np.zeros((T, S), dtype=np.int8)
    cand = np.empty((3, S), dtype=np.float32)
    for t in range(1, T):
        cand[0] = alpha
        cand[1, 0] = neg
        cand[1, 1:] = alpha[:-1]
        cand[2, :2] = neg
        cand[2, 2:] = np.where(skip_ok[2:], alpha[:-2], neg)
        choice = np.argmax(cand, axis=0)
        alpha = cand[choice, np.arange(S)] + emit[t]
        back[t] = choice
    s = S - 1 if alpha[S - 1] >= alpha[S - 2] else S - 2
    if alpha[s] <= neg / 2:
        return None
    path = np.empty(T, dtype=np.int64)
    for t in range(T - 1, -1, -1):
        path[t] = s
        s -= int(back[t, s])

    spans: list[list] = [[None, None, []] for _ in range(N)]
    for t, st in enumerate(path):
        if st % 2 == 1:
            k = st // 2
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


def align_model_for(language: str) -> str | None:
    if language in ALIGN_MODELS:
        return ALIGN_MODELS[language]
    if language in ALIGN_FALLBACK:
        return ALIGN_MODELS[ALIGN_FALLBACK[language]]
    return None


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


def get_emitter(language: str, device: str, progress=None, cancel_event=None) -> Wav2Vec2Emitter:
    repo = align_model_for(language)
    if repo is None:
        raise RuntimeError(f"No hay modelo de alineado para el idioma «{language}»")
    name = f"modelo de alineado ({language})"
    folder = model_store.download(repo, name, progress, cancel_event)
    return _get_cached(f"align:{repo}:{device}", lambda: Wav2Vec2Emitter(folder, device))


class WhisperTranscriber:
    def __init__(self, folder: Path, device: str):
        import torch
        from transformers import pipeline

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
            batch_size=4,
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
            segs.append(Segment([line], max(0.0, line.start - 0.6), min(duration, end + 0.6)))
        return segs
    start, end = 0.0, duration
    if active is not None and active.any():
        idx = np.flatnonzero(active)
        start = max(0.0, idx[0] * 0.1 - 1.0)
        end = min(duration, (idx[-1] + 1) * 0.1 + 1.0)
    return [Segment(lines, start, end)]


def align_lyrics(lyrics: Lyrics, log_probs: np.ndarray, sec_per_frame: float, vocab: Vocab,
                 duration: float, active: np.ndarray | None = None,
                 progress=None, check_cancel=None) -> Lyrics:
    """Pone inicio y fin a cada palabra de `lyrics` (modifica y devuelve el mismo objeto)."""
    segments = make_segments(lyrics, duration, active)
    for si, seg in enumerate(segments):
        if check_cancel:
            check_cancel()
        f0 = int(seg.start / sec_per_frame)
        f1 = min(log_probs.shape[0], int(np.ceil(seg.end / sec_per_frame)))
        words = [w for line in seg.lines for w in line.words]
        tokens, owners = [], []
        for wi, w in enumerate(words):
            ids = vocab.encode_word(w.text)
            tokens += ids
            owners += [wi] * len(ids)
        spans = ctc_align(log_probs[f0:f1], tokens, vocab.blank) if f1 > f0 else None
        for w in words:
            w.start = w.end = w.score = None
        if spans:
            scores: dict[int, list[float]] = {}
            for (a, b, conf), wi in zip(spans, owners):
                t0, t1 = (f0 + a) * sec_per_frame, (f0 + b) * sec_per_frame
                w = words[wi]
                w.start = t0 if w.start is None else min(w.start, t0)
                w.end = t1 if w.end is None else max(w.end, t1)
                scores.setdefault(wi, []).append(conf)
            for wi, sc in scores.items():
                words[wi].score = round(float(np.mean(sc)), 3)
        fill_missing(words, seg.start, seg.end)
        for line in seg.lines:
            line.update_bounds()
        if progress:
            progress((si + 1) / len(segments))
    polish(lyrics, duration)
    return lyrics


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
    if align_model_for(language) is None and _emitter is None:
        report(0.9, "No hay modelo de alineado para este idioma: reparto aproximado")
        return even_spread(lyrics, duration, active)

    loaded = base + (1 - base) * 0.3
    emitter = _emitter or get_emitter(language, device, sub(base, loaded), cancel_event)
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
