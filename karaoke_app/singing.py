"""Sesión de canto: une el micrófono, la guía de tono de la canción y la puntuación.

La ventana principal tiene una sola sesión; tanto ella como la pantalla de karaoke llaman a
`update()` en cada fotograma y leen de aquí lo que pintan (tono actual, rastro, puntuación).
"""
from __future__ import annotations

import collections
import math
from dataclasses import dataclass

from . import config
from .pitch import Reference, ReferenceLoader
from .scoring import Rating, ScoreBook, Scorer, rating_for

TRAIL_SECONDS = 4.0


@dataclass
class Result:
    song_id: int
    singer: str
    rating: Rating
    best: dict | None       # récord anterior de la canción (antes de esta vez)
    new_record: bool
    personal_best: dict | None = None  # récord anterior de quien canta en esta canción (0.13)


def _trail() -> collections.deque:
    return collections.deque(maxlen=int(TRAIL_SECONDS / 0.01) + 50)


class SingSession:
    """Una puntuación y un rastro por cada micrófono."""

    def __init__(self, player, settings: config.Settings, scores_path=None):
        self.player = player
        self.settings = settings
        self.loader = ReferenceLoader()
        self.book = ScoreBook(scores_path or (config.LIBRARY_DIR / "puntuaciones.json"))
        self.song_id: int | None = None
        self.singer = ""
        self.scorers: list[Scorer | None] = []
        self.trails: list[collections.deque] = [_trail()]
        self.results: list[Result] = []
        self._last_t = 0.0
        self._saved = False
        self._shifted = None  # (referencia original, semitonos, referencia transpuesta)
        self._key_ref = None

    # ---- compatibilidad: el primer micro ------------------------------------
    @property
    def scorer(self) -> Scorer | None:
        return self.scorers[0] if self.scorers else None

    @property
    def trail(self) -> collections.deque:
        return self.trails[0]

    @property
    def result(self) -> Result | None:
        return self.results[0] if self.results else None

    def mic_name(self, i: int) -> str:
        names = list(self.settings.mic_names or [])
        name = names[i].strip() if i < len(names) and names[i] else ""
        if name:
            return name
        if i == 0:
            return self.singer or ("Micro 1" if len(self.player.mics) > 1 else "")
        return f"Micro {i + 1}"

    # ---- canción ----------------------------------------------------------
    def set_song(self, song, singer: str = "") -> None:
        """Canción cargada en el reproductor (o None). Pide el tono de su voz en segundo plano."""
        sid = song.id if song is not None else None
        self.singer = singer
        if sid == self.song_id:
            return
        self.song_id = sid
        self.scorers = []
        self.results = []
        self._saved = False
        for t in self.trails:
            t.clear()
        vocals = None
        key = None
        if song is not None and "vocals" in song.available_stems():
            vocals = song.stem_path("vocals")
            try:
                key = (sid, vocals.stat().st_mtime)
            except OSError:
                key = (sid, 0)
        self.loader.request(key, vocals)

    @property
    def reference(self) -> Reference | None:
        """Tono de la voz original, subido o bajado con el cambio de tono de la canción."""
        ref = self.loader.result
        if ref is None or not ref.has_voice:
            return None
        semis = int(getattr(self.player, "semitones", 0) or 0)
        if not semis:
            return ref
        cached = self._shifted
        if cached is None or cached[0] is not ref or cached[1] != semis:
            cached = (ref, semis, Reference(ref.midi + semis, ref.hop))
            self._shifted = cached
        return cached[2]

    @property
    def analyzing(self) -> bool:
        return self.loader.busy

    @property
    def song_key(self):
        ref = self.reference
        return ref.key if ref is not None else None

    def restart(self) -> None:
        """Volver a empezar la puntuación (la canción vuelve al principio)."""
        for sc in self.scorers:
            if sc is not None:
                sc.reset()
        for t in self.trails:
            t.clear()
        self.results = []
        self._saved = False

    # ---- cada fotograma ---------------------------------------------------
    def update(self) -> None:
        p = self.player
        ref = self.reference
        n = len(p.mics)
        while len(self.trails) < n:
            self.trails.append(_trail())
        if ref is not None:
            for i in range(len(self.scorers)):
                old = self.scorers[i]
                if old is not None and old.ref is not ref:  # cambio de tono: se conserva lo cantado
                    self.scorers[i] = Scorer(ref, self.settings.score_difficulty)
                    self.scorers[i].carry_over(old)
            while len(self.scorers) < n:
                self.scorers.append(Scorer(ref, self.settings.score_difficulty))
            if self._key_ref is not ref:  # tonalidad de la canción para el auto-tune
                self._key_ref = ref
                p.set_song_key(ref.key.tonic if ref.key else None)
        t_now = p.heard_time
        # La canción volvió al principio tras cantar un rato: puntuación nueva
        if p.playing and t_now < 1.0 and self._last_t > 5.0:
            self.restart()
        for i, slot in enumerate(p.mics):
            an = slot.analyzer if p.mic_enabled else None
            items = an.process() if an is not None else []
            if not items:
                continue
            trail = self.trails[i]
            sc = self.scorers[i] if i < len(self.scorers) else None
            if trail and items[0][0] < trail[-1][0] - 0.5:  # salto atrás
                trail.clear()
            for t, midi in items:
                hit = None
                if sc is not None and self.settings.scoring:
                    sc.add(t, midi)
                    hit = sc.last_hit
                trail.append((t, midi, hit))
        if p.playing:
            self._last_t = t_now
        self._check_finished()

    def _check_finished(self) -> None:
        p = self.player
        finished = bool(p.length) and p.position >= p.length and not p.playing
        if not finished or self._saved or not self.scorers or not self.settings.scoring:
            return
        results = []
        for i, sc in enumerate(self.scorers[:len(p.mics)]):
            if sc is None or sc.chances < 200:  # menos de 2 s cantados: no se apunta
                continue
            rating = sc.rating
            name = self.mic_name(i)
            best = self.book.best(self.song_id) if self.song_id is not None else None
            mine = self.book.best_for(self.song_id, name) if self.song_id is not None else None
            results.append(Result(self.song_id, name, rating, best,
                                  new_record=best is None or rating.score > best.get("score", 0),
                                  personal_best=mine))
        if not results:
            return
        self._saved = True
        for r in results:
            if self.song_id is not None:
                self.book.add(self.song_id, r.singer, r.rating.score)
        self.results = results

    # ---- lo que se pinta ---------------------------------------------------
    @property
    def live_scores(self) -> list[tuple[int, str, Rating]]:
        """(micro, nombre, nota) de cada micro que ya puntúa."""
        if not self.settings.scoring or not self.player.mic_enabled:
            return []
        out = []
        for i, sc in enumerate(self.scorers[:len(self.player.mics)]):
            if sc is not None and (i == 0 or sc.chances > 0):
                out.append((i, self.mic_name(i), rating_for(sc.score)))
        return out

    @property
    def live_score(self) -> Rating | None:
        scores = self.live_scores
        return scores[0][2] if scores else None

    def current_pitch(self, i: int = 0) -> float:
        mics = self.player.mics
        an = mics[i].analyzer if i < len(mics) else None
        return an.last_midi if an is not None and self.player.mic_enabled else math.nan

    def trail_since(self, t0: float, i: int = 0) -> list[tuple[float, float, bool | None]]:
        if i >= len(self.trails):
            return []
        return [x for x in self.trails[i] if x[0] >= t0]
