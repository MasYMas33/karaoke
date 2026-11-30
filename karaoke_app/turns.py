"""Turnos de canto: quién canta qué y en qué orden (se guarda en la biblioteca)."""
from __future__ import annotations

import json
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config

TURNS_FILE = "turnos.json"


@dataclass
class Turn:
    song_id: int
    singer: str = ""
    uid: str = field(default_factory=lambda: secrets.token_hex(4))  # para quitarlo desde el móvil
    guest: str = ""  # móvil que lo apuntó (modo fiesta); vacío si se apuntó en la app


class TurnQueue:
    """Lista ordenada de turnos. Se guarda al cambiar, para no perderla si se cierra la app."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else config.LIBRARY_DIR / TURNS_FILE
        self.turns: list[Turn] = []
        self.singers: list[str] = []  # nombres usados, el más reciente primero
        self.load()

    # ---- guardar ---------------------------------------------------------
    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.turns = [Turn(int(t["song_id"]), str(t.get("singer", "")),
                           str(t.get("uid") or secrets.token_hex(4)), str(t.get("guest", "")))
                      for t in data.get("turns", []) if isinstance(t, dict) and "song_id" in t]
        self.singers = [str(s) for s in data.get("singers", [])][:30]

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"turns": [asdict(t) for t in self.turns], "singers": self.singers},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    # ---- cambios ---------------------------------------------------------
    def add(self, song_id: int, singer: str = "", first: bool = False, guest: str = "") -> Turn:
        singer = singer.strip()
        turn = Turn(int(song_id), singer, guest=guest)
        if first:
            self.turns.insert(0, turn)
        else:
            self.turns.append(turn)
        if singer:
            self.singers = [singer] + [s for s in self.singers if s.lower() != singer.lower()]
            self.singers = self.singers[:30]
        self.save()
        return turn

    def remove(self, index: int) -> None:
        if 0 <= index < len(self.turns):
            del self.turns[index]
            self.save()

    def remove_uid(self, uid: str, guest: str | None = None) -> bool:
        """Quita un turno por su identificador (si se da `guest`, solo si lo apuntó ese móvil)."""
        for i, t in enumerate(self.turns):
            if t.uid == uid and (guest is None or t.guest == guest):
                del self.turns[i]
                self.save()
                return True
        return False

    def move(self, index: int, to: int) -> None:
        if not (0 <= index < len(self.turns)):
            return
        to = max(0, min(len(self.turns) - 1, to))
        turn = self.turns.pop(index)
        self.turns.insert(to, turn)
        self.save()

    def set_order(self, turns: list[Turn]) -> None:
        self.turns = list(turns)
        self.save()

    def pop_next(self) -> Turn | None:
        if not self.turns:
            return None
        turn = self.turns.pop(0)
        self.save()
        return turn

    def peek(self) -> Turn | None:
        return self.turns[0] if self.turns else None

    def drop_songs(self, song_ids) -> None:
        """Quita los turnos de canciones borradas de la biblioteca."""
        ids = set(song_ids)
        before = len(self.turns)
        self.turns = [t for t in self.turns if t.song_id not in ids]
        if len(self.turns) != before:
            self.save()

    def clear(self) -> None:
        self.turns = []
        self.save()

    def __len__(self) -> int:
        return len(self.turns)
