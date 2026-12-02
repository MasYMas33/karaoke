"""Lectura de audio y etiquetas (MP3 y FLAC)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf


@dataclass
class Metadata:
    title: str
    artist: str
    album: str
    duration: float


def _first(tags, *keys) -> str:
    if not tags:
        return ""
    for key in keys:
        try:
            value = tags.get(key)
        except (KeyError, ValueError):
            value = None
        if isinstance(value, (list, tuple)):
            value = value[0] if value else ""
        text = str(value or "").strip()
        if text:
            return text
    return ""


def read_metadata(path: Path) -> Metadata:
    """Lee título, artista, álbum y duración. Si no hay etiquetas usa el nombre del archivo."""
    path = Path(path)
    title = artist = album = ""
    duration = 0.0
    try:
        import mutagen

        f = mutagen.File(str(path), easy=True)
        if f is not None:
            title = _first(f.tags, "title")
            artist = _first(f.tags, "artist", "albumartist")
            album = _first(f.tags, "album")
            if f.info is not None:
                duration = float(getattr(f.info, "length", 0.0) or 0.0)
    except Exception:  # etiquetas corruptas: seguimos con el nombre del archivo
        pass

    if not duration:
        try:
            info = sf.info(str(path))
            duration = info.frames / float(info.samplerate)
        except Exception:
            pass

    if not title:
        stem = path.stem
        if " - " in stem and not artist:
            artist, title = (s.strip() for s in stem.split(" - ", 1))
        else:
            title = stem
    return Metadata(title=title, artist=artist, album=album, duration=duration)


def load_audio(path: Path, track: str = "vocals") -> tuple[np.ndarray, int]:
    """Devuelve (audio float32 con forma [muestras, canales], frecuencia).

    De un .stem.mp4 se lee la pista `track` (la voz si no se dice otra).
    """
    from . import stemfile

    if stemfile.is_stem_file(path):
        return stemfile.read_track(Path(path), track)
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    return data, sr


def to_stereo(data: np.ndarray) -> np.ndarray:
    if data.shape[1] == 1:
        return np.repeat(data, 2, axis=1)
    if data.shape[1] > 2:
        return data[:, :2]
    return data
