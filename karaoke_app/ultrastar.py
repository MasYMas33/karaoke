"""Canciones UltraStar (.txt con #BPM y notas): letra palabra a palabra ya sincronizada a mano.

Es la mejor fuente posible (alguien puso cada sílaba para esa grabación), así que la app la usa
tal cual en vez de buscar o transcribir. Los tiempos van en «beats», con ±25 ms de redondeo.
"""
from __future__ import annotations

import re
from pathlib import Path

AUDIO_EXT = (".mp3", ".flac", ".ogg", ".wav", ".m4a")
LANGS = {"spanish": "es", "español": "es", "espanol": "es", "english": "en", "inglés": "en",
         "ingles": "en", "german": "de", "french": "fr", "italian": "it", "portuguese": "pt"}


def _num(text: str) -> float:
    return float(text.strip().replace(",", "."))


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252"):  # muchos .txt de UltraStar están en ANSI (Windows-1252)
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def parse_ultrastar(text: str) -> dict:
    """Devuelve {"headers": {...}, "lines": [[(inicio_s, fin_s, palabra), ...], ...]}.

    Las sílabas se juntan en palabras: empieza palabra nueva al empezar línea o cuando el texto
    de la sílaba empieza (o la anterior acaba) con un espacio. «~» alarga la sílaba anterior.
    """
    headers: dict[str, str] = {}
    notes: list[tuple[int, int, str]] = []  # (beat, duración, texto) con «\n» como salto de línea
    offset = 0  # #RELATIVE:YES: los beats cuentan desde el último salto de línea
    for raw in text.splitlines():
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if line.startswith("#"):
            key, _, value = line[1:].partition(":")
            headers[key.strip().upper()] = value.strip()
            continue
        tag = line[0]
        if tag == "E":
            break
        if tag == "-":
            parts = line[1:].split()
            notes.append((0, 0, "\n"))
            if headers.get("RELATIVE", "").upper() == "YES" and parts:
                offset += int(parts[-1])
            continue
        if tag in ":*FRG":
            m = re.match(r"[:*FRG]\s*(-?\d+)\s+(\d+)\s+(-?\d+)\s?(.*)$", line)
            if m:
                notes.append((int(m.group(1)) + offset, int(m.group(2)), m.group(4)))
    bpm = _num(headers.get("BPM", "0") or "0")
    if bpm <= 0:
        raise ValueError("UltraStar sin #BPM")
    gap = _num(headers.get("GAP", "0") or "0") / 1000.0
    beat = 60.0 / (bpm * 4)
    lines: list[list[list]] = [[]]
    new_word = True
    for start, length, txt in notes:
        if txt == "\n":
            if lines[-1]:
                lines.append([])
            new_word = True
            continue
        t0, t1 = gap + start * beat, gap + (start + length) * beat
        piece = txt.replace("~", "")
        if txt.startswith(" "):
            new_word = True
        if new_word or not lines[-1]:
            if piece.strip():
                lines[-1].append([t0, t1, piece.strip()])
                new_word = False
        else:
            lines[-1][-1][1] = t1
            lines[-1][-1][2] += piece.strip()
        if txt.endswith(" "):
            new_word = True
    lines = [[(a, b, w) for a, b, w in ln if re.search(r"\w", w)] for ln in lines]
    return {"headers": headers, "lines": [ln for ln in lines if ln]}




def looks_like(text: str) -> bool:
    head = text[:2000].upper()
    return "#BPM" in head and ("#MP3" in head or "#AUDIO" in head or "#TITLE" in head)


def find_audio(folder: Path, headers: dict) -> Path | None:
    for key in ("AUDIO", "MP3"):
        name = headers.get(key)
        if name and (folder / name).exists():
            return folder / name
    found = sorted(p for p in folder.iterdir() if p.suffix.lower() in AUDIO_EXT)
    return found[0] if found else None


def to_lyrics(lines, language: str, with_line_times: bool = True, with_word_times: bool = False):
    from .lyrics import Line, Lyrics, Word

    out = []
    for ln in lines:
        words = [Word(w, a, b) if with_word_times else Word(w) for a, b, w in ln]
        line = Line(" ".join(w for _a, _b, w in ln), words)
        if with_line_times:
            line.start, line.end = ln[0][0], ln[-1][1]
        out.append(line)
    return Lyrics(out, language=language, source="ultrastar")


def for_audio(audio: Path) -> "Lyrics | None":  # noqa: F821
    """Letra del UltraStar de la carpeta de `audio` cuyo #MP3/#AUDIO es ese archivo (o, si solo
    hay un .txt UltraStar y un audio, ese). Devuelve None si no hay o no se puede leer."""
    audio = Path(audio)
    cands = []
    try:
        for txt in sorted(audio.parent.glob("*.txt")):
            text = read_text(txt)
            if looks_like(text):
                cands.append((txt, text))
    except OSError:
        return None
    for txt, text in cands:
        try:
            us = parse_ultrastar(text)
        except ValueError:
            continue
        named = {us["headers"].get(k, "").lower() for k in ("AUDIO", "MP3")}
        alone = len(cands) == 1 and sum(p.suffix.lower() in AUDIO_EXT for p in audio.parent.iterdir()) == 1
        if (audio.name.lower() in named or txt.stem == audio.stem or alone) and us["lines"]:
            lang = LANGS.get(us["headers"].get("LANGUAGE", "").strip().lower(), "")
            return to_lyrics(us["lines"], lang, with_word_times=True)
    return None
