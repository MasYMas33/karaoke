"""Puntuación por afinación: compara el tono del micrófono con el de la voz original.

Cada 10 ms con voz en la original es una oportunidad. Si quien canta está a menos de la
tolerancia (en semitonos, sin importar la octava: un hombre puede cantar una octava por debajo de
una cantante) en ese instante o muy cerca (±`window` s, por si entra un poco antes o después),
cuenta como acierto. Solo cuentan los instantes que se han cantado de verdad con la canción en
marcha, así que saltar hacia delante o atrás no estropea la nota.
"""
from __future__ import annotations

import datetime as _dt
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .pitch import Reference

DIFFICULTY = {  # semitonos de margen
    "facil": 1.5,
    "normal": 1.0,
    "dificil": 0.6,
}
DIFFICULTY_LABELS = {"facil": "Fácil", "normal": "Normal", "dificil": "Difícil"}
MAX_SCORE = 10000
COVERAGE = 0.85  # con acertar el 85 % de los instantes con voz ya se tiene la nota máxima (consonantes y respiraciones no cuentan en contra)


def fold(diff: np.ndarray | float):
    """Diferencia en semitonos llevada a −6..+6 (ignora la octava)."""
    return (np.asarray(diff, dtype=float) + 6.0) % 12.0 - 6.0


@dataclass
class Rating:
    score: int
    stars: float       # 0..5 en medias estrellas
    label: str


def rating_for(score: int) -> Rating:
    stars = round(min(5.0, score / MAX_SCORE * 5.0) * 2) / 2
    if score >= 9000:
        label = "¡Estrella del karaoke!"
    elif score >= 7500:
        label = "¡Muy bien cantado!"
    elif score >= 5500:
        label = "¡Bien!"
    elif score >= 3000:
        label = "No está mal"
    elif score > 0:
        label = "¡A seguir practicando!"
    else:
        label = "Sin puntuación"
    return Rating(int(score), stars, label)


class Scorer:
    def __init__(self, reference: Reference, difficulty: str = "normal", window: float = 0.12):
        self.ref = reference
        self.tol = DIFFICULTY.get(difficulty, 1.0)
        self.win = max(0, int(round(window / reference.hop)))
        n = len(reference.midi)
        self.visited = np.zeros(n, bool)
        self.hit = np.zeros(n, bool)
        self.last_hit: bool | None = None   # el último instante cantado acertó (para pintar en verde)
        self.last_diff: float = float("nan")  # diferencia del último instante (semitonos, con octava fuera)

    def reset(self) -> None:
        self.visited[:] = False
        self.hit[:] = False
        self.last_hit = None

    def carry_over(self, other: "Scorer") -> None:
        """Seguir con lo cantado por otra puntuación (misma canción, p. ej. tras cambiar el tono)."""
        if len(other.visited) == len(self.visited):
            self.visited[:] = other.visited
            self.hit[:] = other.hit

    def add(self, t: float, midi: float) -> None:
        ref = self.ref
        i = int(round(t / ref.hop))
        if i < 0 or i >= len(ref.midi):
            return
        self.visited[i] = True
        lo, hi = max(0, i - self.win), min(len(ref.midi), i + self.win + 1)
        near = ref.midi[lo:hi]
        if np.isnan(midi) or np.isnan(near).all():
            self.last_hit = None
            return
        diffs = fold(midi - near)
        ok = np.abs(diffs) <= self.tol
        j = int(np.nanargmin(np.abs(diffs)))
        self.last_diff = float(diffs[j])
        self.last_hit = bool(ok.any())
        if ok.any() and ref.voiced[i]:
            self.hit[i] = True
        elif ok.any():  # la original tenía voz justo al lado: se apunta allí
            k = lo + int(np.nonzero(ok)[0][0])
            self.hit[k] = True
            self.visited[k] = True

    def add_many(self, items) -> None:
        for t, m in items:
            self.add(t, m)

    @property
    def chances(self) -> int:
        return int((self.visited & self.ref.voiced).sum())

    @property
    def hits(self) -> int:
        return int((self.hit & self.ref.voiced).sum())

    @property
    def score(self) -> int:
        c = self.chances
        if c < 20:
            return 0
        return int(round(min(1.0, self.hits / (c * COVERAGE)) * MAX_SCORE))

    @property
    def rating(self) -> Rating:
        return rating_for(self.score)


class ScoreBook:
    """Puntuaciones guardadas (puntuaciones.json en la carpeta de la biblioteca)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            self.items: list[dict] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.items = []

    def add(self, song_id: int, singer: str, score: int) -> dict:
        item = {"song_id": int(song_id), "singer": singer or "", "score": int(score),
                "date": _dt.datetime.now().isoformat(timespec="seconds")}
        self.items.append(item)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass
        return item

    def best(self, song_id: int) -> dict | None:
        mine = [i for i in self.items if i.get("song_id") == song_id]
        return max(mine, key=lambda i: i.get("score", 0)) if mine else None

    def best_for(self, song_id: int, singer: str) -> dict | None:
        """Récord personal de `singer` en una canción (sin mirar mayúsculas ni tildes)."""
        from .profiles import fold

        key = fold(singer)
        if not key:
            return None
        mine = [i for i in self.items if i.get("song_id") == song_id and fold(i.get("singer", "")) == key]
        return max(mine, key=lambda i: i.get("score", 0)) if mine else None

    def top(self, n: int = 10) -> list[dict]:
        return sorted(self.items, key=lambda i: -i.get("score", 0))[:n]
