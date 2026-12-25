"""Canciones que piden los invitados y no están en la biblioteca (0.22).

Una petición no hace nada por sí sola: espera hasta que el dueño la manda descargar (ver soulseek.py).
"""
from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config
from .party import fold

REQUESTS_FILE = "peticiones.json"
MAX_WAITING = 50        # peticiones sin terminar en total (la página puede estar abierta a internet)
MAX_TEXT = 80           # letras del título y del artista

WAITING, ORDERED, PREPARING, READY, FAILED, REJECTED = ("pedida", "descargando", "preparando", "lista", "error",
                                                        "rechazada")
OPEN = (WAITING, ORDERED, PREPARING)
LABELS = {WAITING: "Esperando tu orden", ORDERED: "Descargando", PREPARING: "Preparando la canción",
          READY: "Lista, ya está en la cola", FAILED: "No se pudo", REJECTED: "Rechazada"}
# Lo que ve el invitado: sin detalles de dónde sale ni de los fallos
GUEST_LABELS = {WAITING: "Pedida: falta que la acepten", ORDERED: "Descargando…",
                PREPARING: "Preparando la canción…", READY: "¡Lista! Ya estás en la cola",
                FAILED: "No se ha podido conseguir", REJECTED: "Esta vez no puede ser"}


def clean_text(text) -> str:
    text = "".join(c if c.isprintable() else " " for c in str(text or ""))
    return " ".join(text.split())[:MAX_TEXT]


def same_song(artist: str, title: str) -> str:
    return "|".join(" ".join(fold(t).split()) for t in (artist, title))


@dataclass
class SongRequest:
    artist: str
    title: str
    singer: str = ""
    guest: str = ""
    uid: str = field(default_factory=lambda: secrets.token_hex(4))
    state: str = WAITING
    detail: str = ""
    song_id: int = 0

    @property
    def label(self) -> str:
        return f"{self.artist} – {self.title}"


class RequestList:
    """Lista de peticiones. Se guarda al cambiar, como los turnos."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else config.LIBRARY_DIR / REQUESTS_FILE
        self.items: list[SongRequest] = []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.items = [SongRequest(**{k: v for k, v in d.items() if k in SongRequest.__dataclass_fields__})
                          for d in data]
        except (OSError, ValueError, TypeError, AttributeError):
            self.items = []
        for r in self.items:
            if r.state == ORDERED:  # se cerró la app a medias: hay que volver a dar la orden
                r.state, r.detail = WAITING, ""

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps([asdict(r) for r in self.items], ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def get(self, uid: str) -> SongRequest | None:
        return next((r for r in self.items if r.uid == uid), None)

    def add(self, artist: str, title: str, singer: str = "", guest: str = "") -> SongRequest | None:
        key = same_song(artist, title)
        if any(r.state in OPEN and same_song(r.artist, r.title) == key for r in self.items) \
                or sum(r.state in OPEN for r in self.items) >= MAX_WAITING:
            return None
        r = SongRequest(artist, title, singer, guest)
        self.items.append(r)
        self.save()
        return r

    def set(self, uid: str, **fields) -> None:
        r = self.get(uid)
        if r is not None:
            for k, v in fields.items():
                setattr(r, k, v)
            self.save()

    def remove(self, uid: str) -> None:
        self.items = [r for r in self.items if r.uid != uid]
        self.save()

    def count(self, state: str) -> int:
        return sum(r.state == state for r in self.items)
