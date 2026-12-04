"""Letra de una canción: modelo de datos, lectura/escritura de LRC y utilidades de texto.

Formato guardado en la carpeta de la canción (`lyrics.json`):

    {"version": 1, "language": "es", "source": "lrclib", "lines": [
        {"text": "Hola mundo", "start": 12.3, "end": 14.0, "stanza": false,
         "words": [{"text": "Hola", "start": 12.3, "end": 12.8}, ...]}
    ]}

`stanza: true` marca que antes de esa línea había una línea en blanco (cambio de estrofa).
Los tiempos son segundos desde el principio de la canción; `None` = sin sincronizar.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

LYRICS_FILE = "lyrics.json"

# Idiomas que ofrecemos en la interfaz (código ISO 639-1 → nombre)
LANGUAGES = {
    "es": "Español",
    "en": "Inglés",
    "ca": "Catalán",
    "gl": "Gallego",
    "eu": "Euskera",
    "pt": "Portugués",
    "fr": "Francés",
    "it": "Italiano",
    "de": "Alemán",
    "nl": "Neerlandés",
    "pl": "Polaco",
    "ru": "Ruso",
    "uk": "Ucraniano",
    "cs": "Checo",
    "el": "Griego",
    "tr": "Turco",
    "ar": "Árabe",
    "he": "Hebreo",
    "hu": "Húngaro",
    "fi": "Finés",
    "da": "Danés",
    "ja": "Japonés",
    "zh": "Chino",
    "ko": "Coreano",
    "vi": "Vietnamita",
}

# Idiomas que se escriben sin espacios: cada carácter cuenta como una "palabra"
CHAR_LANGUAGES = {"ja", "zh"}


@dataclass
class Word:
    text: str
    start: float | None = None
    end: float | None = None
    score: float | None = None  # confianza del alineado (0..1); None = puesto a mano o sin dato
    manual: bool = False  # 0.19.2: tiempos corregidos a mano en el editor (se respetan al re-sincronizar)


@dataclass
class Line:
    text: str
    words: list[Word] = field(default_factory=list)
    start: float | None = None
    end: float | None = None
    stanza: bool = False  # hay un cambio de estrofa antes de esta línea
    loose: bool = False   # 0.20.4: hora poco fiable (puesta por Whisper en una línea repetida o dudosa)

    def update_bounds(self) -> None:
        starts = [w.start for w in self.words if w.start is not None]
        ends = [w.end for w in self.words if w.end is not None]
        if starts:
            self.start = min(starts)
        if ends:
            self.end = max(ends)


@dataclass
class Lyrics:
    lines: list[Line] = field(default_factory=list)
    language: str = ""
    source: str = ""  # manual | lrclib | lyrics.ovh | lrc | etiquetas | transcripcion
    match: float | None = None  # parecido con lo que se oye en la voz (0..1); None = sin comprobar

    # ---- consultas -------------------------------------------------------
    @property
    def words(self) -> list[Word]:
        return [w for line in self.lines for w in line.words]

    @property
    def text(self) -> str:
        out = []
        for i, line in enumerate(self.lines):
            if line.stanza and i > 0:
                out.append("")
            out.append(line.text)
        return "\n".join(out)

    def is_synced(self) -> bool:
        words = self.words
        return bool(words) and all(w.start is not None and w.end is not None for w in words)

    def has_line_times(self) -> bool:
        return bool(self.lines) and all(line.start is not None for line in self.lines)

    def word_at(self, t: float) -> tuple[int, int] | None:
        """Índices (línea, palabra) de la palabra que suena en el instante t, o None."""
        for li, line in enumerate(self.lines):
            if line.start is None or line.end is None or not (line.start <= t < line.end + 0.3):
                continue
            for wi, w in enumerate(line.words):
                if w.start is not None and w.end is not None and w.start <= t < w.end:
                    return li, wi
            # en una pausa dentro de la línea: la última palabra ya cantada
            done = [wi for wi, w in enumerate(line.words) if w.end is not None and w.end <= t]
            if done:
                return li, done[-1]
        return None

    def line_at(self, t: float) -> int | None:
        """Línea actual (o la última empezada) en el instante t."""
        current = None
        for li, line in enumerate(self.lines):
            if line.start is not None and line.start <= t:
                current = li
        return current

    # ---- cambios ---------------------------------------------------------
    def shift(self, delta: float, from_line: int = 0) -> None:
        """Desplaza todos los tiempos desde la línea `from_line` (para corregir un retraso)."""
        for line in self.lines[from_line:]:
            for w in line.words:
                if w.start is not None:
                    w.start = max(0.0, w.start + delta)
                if w.end is not None:
                    w.end = max(0.0, w.end + delta)
            if line.start is not None:
                line.start = max(0.0, line.start + delta)
            if line.end is not None:
                line.end = max(0.0, line.end + delta)

    def clear_times(self) -> None:
        for line in self.lines:
            line.start = line.end = None
            for w in line.words:
                w.start = w.end = None

    # ---- (de)serialización ----------------------------------------------
    def to_dict(self) -> dict:
        return {"version": 1, "language": self.language, "source": self.source, "match": self.match,
                "lines": [asdict(line) for line in self.lines]}

    @classmethod
    def from_dict(cls, data: dict) -> "Lyrics":
        lines = []
        for ld in data.get("lines", []):
            words = [Word(w.get("text", ""), w.get("start"), w.get("end"), w.get("score"), bool(w.get("manual")))
                     for w in ld.get("words", [])]
            lines.append(Line(ld.get("text", ""), words, ld.get("start"), ld.get("end"), bool(ld.get("stanza"))))
        return cls(lines, data.get("language", ""), data.get("source", ""), data.get("match"))

    def save(self, folder: Path) -> Path:
        path = Path(folder) / LYRICS_FILE
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
        return path

    @classmethod
    def load(cls, folder: Path) -> "Lyrics | None":
        path = Path(folder) / LYRICS_FILE
        try:
            return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None


# ---- texto -----------------------------------------------------------------
_SECTION_RE = re.compile(r"^\s*[\[(](coro|estribillo|chorus|verse|verso|estrofa|intro|outro|bridge|puente|"
                         r"pre-?coro|pre-?chorus|hook|instrumental|solo|refrain)[^\])]*[\])]\s*$", re.I)


def split_words(text: str, language: str = "") -> list[str]:
    if language in CHAR_LANGUAGES:
        return [c for c in text if not c.isspace() and unicodedata.category(c)[0] not in "PZ"]
    return text.split()


_REPEAT = re.compile(r"\s*[\(\[]?\s*(?:x|×)\s*(\d)\s*[\)\]]?\s*$"
                     r"|\s*[\(\[]\s*(\d)\s*(?:x|×|veces|times)\s*[\)\]]\s*$", re.I)


def expand_repeats(text: str) -> str:
    """Convierte «Te quiero (x2)» en la línea repetida dos veces (porque se canta dos veces)."""
    out = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        m = _REPEAT.search(line)
        if m and line[: m.start()].strip():
            n = int(m.group(1) or m.group(2))
            out += [line[: m.start()].rstrip()] * max(1, min(n, 8))
        else:
            out.append(line)
    return "\n".join(out)


def from_text(text: str, language: str = "", source: str = "manual") -> Lyrics:
    """Convierte letra pegada (una línea por verso, líneas en blanco entre estrofas)."""
    lines: list[Line] = []
    pending_stanza = False
    for raw in expand_repeats(text).split("\n"):
        stripped = raw.strip()
        if not stripped or _SECTION_RE.match(stripped):
            pending_stanza = bool(lines)
            continue
        words = [Word(w) for w in split_words(stripped, language)]
        if words:
            lines.append(Line(stripped, words, stanza=pending_stanza))
        pending_stanza = False
    return Lyrics(lines, language, source)


# ---- LRC ---------------------------------------------------------------------
_TIME_TAG = re.compile(r"\[(\d+):(\d{1,2}(?:[.:]\d{1,3})?)\]")
_WORD_TAG = re.compile(r"<(\d+):(\d{1,2}(?:[.:]\d{1,3})?)>")
_META_TAG = re.compile(r"^\[(ar|ti|al|by|offset|length|re|ve|au|#):(.*)\]$", re.I)


def _secs(m: str, s: str) -> float:
    return int(m) * 60 + float(s.replace(":", "."))


def parse_lrc(text: str, language: str = "", source: str = "lrc") -> Lyrics:
    """Lee LRC normal (tiempo por línea) y LRC mejorado (`<mm:ss.xx>` por palabra)."""
    offset = 0.0
    entries: list[tuple[float, str]] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        raw = raw.strip()
        meta = _META_TAG.match(raw)
        if meta:
            if meta.group(1).lower() == "offset":
                try:
                    offset = float(meta.group(2).strip()) / 1000.0  # ms; positivo = antes
                except ValueError:
                    pass
            continue
        times = []
        while True:
            m = _TIME_TAG.match(raw)
            if not m:
                break
            times.append(_secs(m.group(1), m.group(2)))
            raw = raw[m.end():]
        for t in times:
            entries.append((t, raw.strip()))
    entries.sort(key=lambda e: e[0])

    lines: list[Line] = []
    pending_stanza = False
    for i, (t, body) in enumerate(entries):
        t = max(0.0, t - offset)
        next_t = max(0.0, entries[i + 1][0] - offset) if i + 1 < len(entries) else None
        if not _WORD_TAG.sub("", body).strip():
            pending_stanza = bool(lines)  # línea vacía con tiempo = pausa / cambio de estrofa
            if lines and lines[-1].end is None:
                lines[-1].end = t
            continue
        words: list[Word] = []
        if _WORD_TAG.search(body):
            # LRC mejorado: <t1> pal1 <t2> pal2 ... <tfin>
            parts = _WORD_TAG.split(body)
            prefix = parts[0].strip()
            if prefix:
                words.append(Word(prefix, t, None))
            stamps = []
            for j in range(1, len(parts), 3):
                stamps.append((max(0.0, _secs(parts[j], parts[j + 1]) - offset), parts[j + 2]))
            for k, (ts, chunk) in enumerate(stamps):
                for w in chunk.split():
                    words.append(Word(w, ts, None))
                if not chunk.strip() and words and words[-1].end is None:
                    words[-1].end = ts
            # fin de cada palabra = inicio de la siguiente (si no hay fin explícito)
            for k, w in enumerate(words):
                if w.end is None:
                    w.end = words[k + 1].start if k + 1 < len(words) else next_t
            text_line = " ".join(w.text for w in words)
        else:
            text_line = body
            words = [Word(w) for w in split_words(body, language)]
        line = Line(text_line, words, start=t, end=None, stanza=pending_stanza)
        pending_stanza = False
        if lines and lines[-1].end is None:
            lines[-1].end = t
        lines.append(line)
    if lines and lines[-1].end is None:
        last = lines[-1]
        last.end = max((w.end or 0) for w in last.words) if any(w.end for w in last.words) else None
    for line in lines:
        if line.words and all(w.start is not None for w in line.words):
            line.update_bounds()
    return Lyrics(lines, language, source)


def _fmt(t: float) -> str:
    t = max(0.0, t)
    m = int(t // 60)
    return f"{m:02d}:{t - 60 * m:05.2f}"


def to_lrc(lyrics: Lyrics, title: str = "", artist: str = "", enhanced: bool = True) -> str:
    """Exporta a LRC. Con `enhanced`, incluye el tiempo de cada palabra (`<mm:ss.xx>`)."""
    out = []
    if artist:
        out.append(f"[ar:{artist}]")
    if title:
        out.append(f"[ti:{title}]")
    out.append("[re:Karaoke IA]")
    for line in lyrics.lines:
        if line.start is None:
            continue
        if enhanced and line.words and all(w.start is not None for w in line.words):
            body = " ".join(f"<{_fmt(w.start)}>{w.text}" for w in line.words)
            if line.words[-1].end is not None:
                body += f" <{_fmt(line.words[-1].end)}>"
            out.append(f"[{_fmt(line.start)}]{body}")
        else:
            out.append(f"[{_fmt(line.start)}]{line.text}")
    return "\n".join(out) + "\n"


# ---- detección de idioma por el texto ---------------------------------------
_STOPWORDS = {
    "es": "el la los las de que y en un una es no por con para lo me mi te tu se yo como pero más mas ya "
          "si sí del al quiero amor corazón cuando donde porque todo nada eres soy estoy",
    "en": "the and you i to a of in is it my me that on your for be love what all don't i'm can't so "
          "with we this but are when baby oh yeah know",
    "pt": "o a os as de que e em um uma é não nao por com para eu você voce meu minha se te mais amor "
          "coração quando onde tudo nada sou estou",
    "fr": "le la les de et un une est je tu il elle pas que qui dans pour avec mon ma mes ne moi toi "
          "c'est j'ai amour quand",
    "it": "il lo la gli le di che e un una è non per con io tu mio mia sei sono ti mi ma più amore "
          "cuore quando",
    "de": "der die das und ich du nicht ist ein eine mit mich dich mein dein sie wir auf für liebe "
          "wenn ja nein",
    "ca": "el la els les de que i en un una és no per amb jo tu meu meva em et però més amor cor quan "
          "tot res sóc estic",
}
_STOP = {lang: set(words.split()) for lang, words in _STOPWORDS.items()}


def detect_language(text: str) -> str:
    """Adivina el idioma de la letra por sus palabras más comunes. '' si no está claro."""
    if not text.strip():
        return ""
    # Escrituras que no son latinas
    counts = {"ja": 0, "zh": 0, "ko": 0, "ru": 0, "el": 0, "ar": 0, "he": 0}
    letters = 0
    for ch in text:
        if not ch.isalpha():
            continue
        letters += 1
        o = ord(ch)
        if 0x3040 <= o <= 0x30FF:
            counts["ja"] += 1
        elif 0x4E00 <= o <= 0x9FFF:
            counts["zh"] += 1
        elif 0xAC00 <= o <= 0xD7AF:
            counts["ko"] += 1
        elif 0x0400 <= o <= 0x04FF:
            counts["ru"] += 1
        elif 0x0370 <= o <= 0x03FF:
            counts["el"] += 1
        elif 0x0600 <= o <= 0x06FF:
            counts["ar"] += 1
        elif 0x0590 <= o <= 0x05FF:
            counts["he"] += 1
    if letters:
        if counts["ja"] and counts["ja"] + counts["zh"] > 0.3 * letters:
            return "ja"
        best = max(counts, key=counts.get)
        if counts[best] > 0.3 * letters:
            if best == "ru" and any(c in text for c in "іїєґ"):
                return "uk"
            return best
    tokens = re.findall(r"[\w']+", text.lower())
    if not tokens:
        return ""
    scores = {lang: sum(1 for t in tokens if t in stop) for lang, stop in _STOP.items()}
    best = max(scores, key=scores.get)
    ranked = sorted(scores.values(), reverse=True)
    if ranked[0] < max(2, 0.08 * len(tokens)) or ranked[0] < 1.2 * ranked[1]:
        return ""
    return best
