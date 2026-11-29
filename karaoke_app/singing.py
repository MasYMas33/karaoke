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


class SingSession:
    def __init__(self, player, settings: config.Settings, scores_path=None):
        self.player = player
        self.settings = settings
        self.loader = ReferenceLoader()
        self.book = ScoreBook(scores_path or (config.LIBRARY_DIR / "puntuaciones.json"))
        self.song_id: int | None = None
        self.singer = ""
        self.scorer: Scorer | None = None
        self.trail: collections.deque = collections.deque(maxlen=int(TRAIL_SECONDS / 0.01) + 50)
        self.result: Result | None = None
        self._last_t = 0.0
        self._saved = False
        self._shifted = None  # (referencia original, semitonos, referencia transpuesta)

    # ---- canción ----------------------------------------------------------
    def set_song(self, song, singer: str = "") -> None:
        """Canción cargada en el reproductor (o None). Pide el tono de su voz en segundo plano."""
        sid = song.id if song is not None else None
        self.singer = singer
        if sid == self.song_id:
            return
        self.song_id = sid
        self.scorer = None
        self.result = None
        self._saved = False
        self.trail.clear()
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

    def restart(self) -> None:
        """Volver a empezar la puntuación (la canción vuelve al principio)."""
        if self.scorer is not None:
            self.scorer.reset()
        self.trail.clear()
        self.result = None
        self._saved = False

    # ---- cada fotograma ---------------------------------------------------
    def update(self) -> None:
        p = self.player
        ref = self.reference
        if ref is not None and (self.scorer is None or self.scorer.ref is not ref):
            old = self.scorer
            self.scorer = Scorer(ref, self.settings.score_difficulty)
            if old is not None:  # cambio de tono a mitad: se conservan los aciertos que llevaba
                self.scorer.carry_over(old)
        an = p.mic_analyzer if p.mic_enabled else None
        items = an.process() if an is not None else []
        t_now = p.heard_time
        # La canción volvió al principio tras cantar un rato: puntuación nueva
        if p.playing and t_now < 1.0 and self._last_t > 5.0:
            self.restart()
        if items:
            if self.trail and items[0][0] < self.trail[-1][0] - 0.5:  # salto atrás
                self.trail.clear()
            for t, midi in items:
                hit = None
                if self.scorer is not None and self.settings.scoring:
                    self.scorer.add(t, midi)
                    hit = self.scorer.last_hit
                self.trail.append((t, midi, hit))
        if p.playing:
            self._last_t = t_now
        self._check_finished()

    def _check_finished(self) -> None:
        p = self.player
        finished = bool(p.length) and p.position >= p.length and not p.playing
        if not finished or self._saved or self.scorer is None or not self.settings.scoring:
            return
        if self.scorer.chances < 200:  # menos de 2 s cantados: no se apunta
            return
        self._saved = True
        rating = self.scorer.rating
        best = self.book.best(self.song_id) if self.song_id is not None else None
        if self.song_id is not None:
            self.book.add(self.song_id, self.singer, rating.score)
        self.result = Result(self.song_id, self.singer, rating, best,
                             new_record=best is None or rating.score > best.get("score", 0))

    # ---- lo que se pinta ---------------------------------------------------
    @property
    def live_score(self) -> Rating | None:
        if self.scorer is None or not self.settings.scoring or not self.player.mic_enabled:
            return None
        return rating_for(self.scorer.score)

    def current_pitch(self) -> float:
        an = self.player.mic_analyzer
        return an.last_midi if an is not None and self.player.mic_enabled else math.nan

    def trail_since(self, t0: float) -> list[tuple[float, float, bool | None]]:
        return [x for x in self.trail if x[0] >= t0]
