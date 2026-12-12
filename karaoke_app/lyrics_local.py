"""Letras que ya tienes en el ordenador: dentro del propio archivo o en un .lrc al lado.

Son la mejor fuente (las puso alguien a mano para esa grabación exacta), así que se miran
antes de buscar en internet.
"""
from __future__ import annotations

from pathlib import Path

from . import ultrastar
from .lyrics import Line, Lyrics, Word, from_text, parse_lrc

_TEXT_KEYS = ("lyrics", "unsyncedlyrics", "unsynced lyrics", "lyric", "©lyr")


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", "replace")


def _from_text_or_lrc(text: str, source: str) -> Lyrics | None:
    text = (text or "").strip()
    if not text:
        return None
    if "[" in text and parse_lrc(text).has_line_times():
        lyr = parse_lrc(text, source=source)
    else:
        lyr = from_text(text, source=source)
    return lyr if lyr.words else None


def _from_sylt(frame) -> Lyrics | None:
    """Letra sincronizada de ID3 (SYLT): lista de (texto, milisegundos)."""
    if getattr(frame, "format", 2) != 2:  # 2 = milisegundos
        return None
    entries = [(t, ms / 1000.0) for t, ms in frame.text if str(t).strip("\n ")]
    if not entries:
        return None
    lines: list[Line] = []
    current: list[Word] = []
    for text, t in entries:
        text = str(text)
        new_line = text.startswith("\n") or text.startswith("\r")
        if new_line and current:
            lines.append(Line(" ".join(w.text for w in current), current))
            current = []
        for w in text.split():
            current.append(Word(w, t, None))
    if current:
        lines.append(Line(" ".join(w.text for w in current), current))
    flat = [w for line in lines for w in line.words]
    for k, w in enumerate(flat):
        w.end = flat[k + 1].start if k + 1 < len(flat) else w.start + 0.5
    for line in lines:
        line.update_bounds()
    # Si todas las palabras de una línea tienen el mismo tiempo, solo hay tiempos por línea
    if all(len({w.start for w in line.words}) == 1 for line in lines if len(line.words) > 1):
        for line in lines:
            line.end = None
            for w in line.words:
                w.start = w.end = None
    return Lyrics(lines, "", "etiquetas")


def embedded(path: Path) -> Lyrics | None:
    """Letra guardada en las etiquetas del MP3 (USLT/SYLT), FLAC (LYRICS) o M4A."""
    try:
        import mutagen

        f = mutagen.File(str(path))
    except Exception:  # noqa: BLE001 - audio que mutagen no entiende: se prueban solo las etiquetas
        f = None
    tags = getattr(f, "tags", None)
    if not tags:
        try:  # archivo que mutagen no reconoce como audio pero con etiquetas ID3
            from mutagen.id3 import ID3

            tags = ID3(str(path))
        except Exception:  # noqa: BLE001
            return None
    try:  # ID3 (MP3)
        sylt = tags.getall("SYLT")
        for frame in sylt:
            lyr = _from_sylt(frame)
            if lyr:
                return lyr
        for frame in tags.getall("USLT"):
            lyr = _from_text_or_lrc(str(frame.text), "etiquetas")
            if lyr:
                return lyr
    except AttributeError:
        pass
    for key in _TEXT_KEYS:
        try:
            value = tags.get(key) or tags.get(key.upper())
        except (KeyError, ValueError, TypeError):
            value = None
        if isinstance(value, (list, tuple)):
            value = "\n".join(str(v) for v in value)
        lyr = _from_text_or_lrc(str(value or ""), "etiquetas")
        if lyr:
            return lyr
    return None


def sidecar(path: Path) -> Lyrics | None:
    """Un archivo .lrc (o .txt) con el mismo nombre junto a la canción."""
    path = Path(path)
    for ext in (".lrc", ".LRC", ".txt", ".TXT"):
        side = path.with_suffix(ext)
        if side.is_file():
            try:
                text = _decode(side.read_bytes())
                if ultrastar.looks_like(text):  # no es letra en texto: lo lee ultrastar.for_audio
                    continue
                lyr = _from_text_or_lrc(text, "lrc" if ext.lower() == ".lrc" else "manual")
            except OSError:
                continue
            if lyr:
                return lyr
    return None


def find_local(*paths: Path) -> Lyrics | None:
    """Busca primero un .lrc al lado de cada archivo y luego dentro de sus etiquetas."""
    existing = [Path(p) for p in paths if p and Path(p).is_file()]
    for p in existing:  # 0.20.8: un UltraStar al lado trae cada palabra ya sincronizada
        lyr = ultrastar.for_audio(p)
        if lyr:
            return lyr
    for p in existing:
        lyr = sidecar(p)
        if lyr:
            return lyr
    for p in existing:
        lyr = embedded(p)
        if lyr:
            return lyr
    return None
