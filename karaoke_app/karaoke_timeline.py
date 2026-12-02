"""Qué se ve en la pantalla de karaoke en cada instante (sin Qt, para poder probarlo).

La pantalla muestra dos líneas a la vez, como los karaokes de siempre: la que se canta y la
siguiente. Cuando una línea termina, su hueco pasa a la línea de después, así que la vista
alterna arriba y abajo y siempre se puede leer por adelantado.

También decide:
- la cuenta atrás (tres puntos) antes de entrar a cantar tras un silencio,
- el aviso de parte instrumental cuando hay un hueco largo sin letra,
- la portada del principio y el final de la canción.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .lyrics import Line, Lyrics

LEAD = 4.0              # segundos antes de una línea en los que ya se muestra (tras un hueco largo)
COUNTDOWN = 3.0         # duración de la cuenta atrás
COUNTDOWN_GAP = 4.0     # hueco mínimo sin cantar para que haya cuenta atrás
INSTRUMENTAL_GAP = 9.0  # hueco mínimo para mostrar "Instrumental"
HOLD = 0.4              # la línea recién cantada sigue un momento en pantalla
OUTRO_AFTER = 2.5       # segundos tras la última línea para pasar a la pantalla final
LINE_LEAD_IN = 1.5      # al repetir o saltar a una línea, se entra este tiempo antes
SKIP_LEAD_IN = 3.0      # al saltar la intro o una parte instrumental, se llega este tiempo antes
STEP_RESTART = 2.0      # «línea anterior» con la actual ya empezada hace más: vuelve a su principio
SKIP_HINT_MIN = 6.0     # solo se avisa de «S para saltar» si se ahorran al menos estos segundos

INTRO, LINES, INSTRUMENTAL, OUTRO, NO_LYRICS, UNSYNCED = (
    "intro", "lines", "instrumental", "outro", "nolyrics", "unsynced")


@dataclass
class ScreenState:
    phase: str
    slots: list = field(default_factory=lambda: [None, None])  # índice de línea arriba y abajo
    active: int | None = None          # línea que se rellena (la que toca cantar)
    countdown: float | None = None     # segundos que faltan para entrar (≤ COUNTDOWN) o None
    gap_progress: float | None = None  # avance de la parte instrumental (0..1)
    gap_left: float | None = None      # segundos que faltan para que vuelva la letra
    next_line: int | None = None       # línea que viene después de la parte instrumental


def word_times(line: Line, fallback_end: float | None = None) -> list[tuple[float, float]]:
    """Inicio y fin de cada palabra. Si faltan, se reparten por longitud dentro de la línea."""
    words = line.words
    if words and all(w.start is not None and w.end is not None for w in words):
        return [(float(w.start), float(max(w.end, w.start))) for w in words]
    if line.start is None or not words:
        return []
    start = float(line.start)
    end = line.end if line.end is not None else fallback_end
    end = float(end) if end is not None and end > start else start + max(1.5, 0.35 * len(words))
    total = sum(len(w.text) + 1 for w in words)
    out, t = [], start
    for w in words:
        d = (end - start) * (len(w.text) + 1) / total
        out.append((t, t + d))
        t += d
    return out


def word_fill(times: list[tuple[float, float]], t: float) -> list[float]:
    """Cuánto de cada palabra está ya cantado (0..1), para rellenarla poco a poco."""
    out = []
    for start, end in times:
        if t <= start:
            out.append(0.0)
        elif t >= end or end <= start:
            out.append(1.0)
        else:
            out.append((t - start) / (end - start))
    return out


class Timeline:
    """Precalcula los tiempos de una letra y responde qué mostrar en el instante t."""

    def __init__(self, lyrics: Lyrics | None):
        self.lyrics = lyrics
        self.lines: list[Line] = list(lyrics.lines) if lyrics else []
        self.times: list[list[tuple[float, float]]] = []
        self.starts: list[float | None] = []
        self.ends: list[float | None] = []
        for i, line in enumerate(self.lines):
            nxt = next((ln.start for ln in self.lines[i + 1:] if ln.start is not None), None)
            times = word_times(line, nxt)
            self.times.append(times)
            self.starts.append(times[0][0] if times else line.start)
            self.ends.append(times[-1][1] if times else line.end)
        self.timed = [i for i, s in enumerate(self.starts) if s is not None and self.ends[i] is not None]

    @property
    def synced(self) -> bool:
        return bool(self.timed)

    @property
    def first_start(self) -> float | None:
        return self.starts[self.timed[0]] if self.timed else None

    def fill(self, index: int, t: float) -> list[float]:
        return word_fill(self.times[index], t)

    def _next_timed(self, index: int) -> int | None:
        for i in self.timed:
            if i > index:
                return i
        return None

    def _pair(self, focus: int) -> list:
        """La línea `focus` y la siguiente, cada una en su hueco (pares arriba, impares abajo)."""
        slots = [None, None]
        slots[focus % 2] = focus
        nxt = self._next_timed(focus)
        if nxt is not None:
            slots[nxt % 2] = nxt
        return slots

    def _countdown(self, focus: int, t: float, prev_end: float | None) -> float | None:
        start = self.starts[focus]
        left = start - t
        if not (0 < left <= COUNTDOWN):
            return None
        gap = start - (prev_end if prev_end is not None else 0.0)
        return left if gap >= COUNTDOWN_GAP else None

    def state(self, t: float) -> ScreenState:
        if not self.lines:
            return ScreenState(NO_LYRICS)
        if not self.timed:
            return ScreenState(UNSYNCED)
        # Última línea que ya ha empezado
        cur = None
        for i in self.timed:
            if self.starts[i] <= t:
                cur = i
            else:
                break
        if cur is None:  # antes de la primera línea
            first = self.timed[0]
            if self.starts[first] - t > LEAD:
                return ScreenState(INTRO, gap_left=self.starts[first] - t, next_line=first)
            return ScreenState(LINES, self._pair(first), first, self._countdown(first, t, None))

        end = self.ends[cur]
        if t < end + HOLD:
            return ScreenState(LINES, self._pair(cur), cur)

        nxt = self._next_timed(cur)
        if nxt is None:
            if t >= end + OUTRO_AFTER:
                return ScreenState(OUTRO)
            return ScreenState(LINES, [cur if cur % 2 == 0 else None, cur if cur % 2 else None], cur)

        gap = self.starts[nxt] - end
        left = self.starts[nxt] - t
        if gap >= INSTRUMENTAL_GAP and left > LEAD:
            span = max(0.001, self.starts[nxt] - LEAD - end)
            return ScreenState(INSTRUMENTAL, gap_progress=min(1.0, (t - end) / span), gap_left=left,
                               next_line=nxt)
        return ScreenState(LINES, self._pair(nxt), nxt, self._countdown(nxt, t, end))

    def time_to_end(self, t: float) -> float | None:
        """Segundos hasta que termina la última línea (para avisar de quién canta después)."""
        if not self.timed:
            return None
        return self.ends[self.timed[-1]] - t

    # ---- saltar y repetir (0.13) ------------------------------------------------
    def current_line(self, t: float) -> int | None:
        """Última línea que ya ha empezado (o la primera, si aún no ha empezado ninguna)."""
        if not self.timed:
            return None
        cur = self.timed[0]
        for i in self.timed:
            if self.starts[i] <= t:
                cur = i
            else:
                break
        return cur

    def line_seek(self, index: int) -> float:
        """Instante al que saltar para cantar la línea `index` (un poco antes, para entrar)."""
        return max(0.0, self.starts[index] - LINE_LEAD_IN)

    def repeat_target(self, t: float) -> float | None:
        """«Volver a cantar esta línea»: la que suena, o la que se acaba de cantar."""
        cur = self.current_line(t)
        return None if cur is None else self.line_seek(cur)

    def step_target(self, t: float, delta: int) -> float | None:
        """Línea anterior (−1) o siguiente (+1). Si la actual lleva un rato, «anterior» es su principio."""
        cur = self.current_line(t)
        if cur is None:
            return None
        pos = self.timed.index(cur)
        if delta < 0 and t > self.starts[cur] and t - self.starts[cur] > STEP_RESTART:
            return self.line_seek(cur)
        if delta > 0 and t < self.starts[cur]:  # antes de la primera línea: la primera
            return self.line_seek(cur)
        pos = max(0, min(len(self.timed) - 1, pos + (1 if delta > 0 else -1)))
        return self.line_seek(self.timed[pos])

    def skip_target(self, t: float, duration: float) -> float | None:
        """Saltar la intro, una parte instrumental larga o el final. None si no hay nada que saltar."""
        if not self.timed:
            return None
        st = self.state(t)
        if st.phase in (INTRO, INSTRUMENTAL) and st.next_line is not None:
            target = self.starts[st.next_line] - SKIP_LEAD_IN
            return target if target > t + 1.0 else None
        last_end = self.ends[self.timed[-1]]
        if t >= last_end + HOLD and duration > t + 1.0:  # tras la última línea: al final
            return duration
        return None

    def skip_label(self, t: float, duration: float) -> str:
        """Qué haría la tecla S ahora («Saltar la intro»…), o vacío si no hay nada que saltar."""
        target = self.skip_target(t, duration)
        if target is None or target - t < SKIP_HINT_MIN:
            return ""
        st = self.state(t)
        if st.phase == INTRO:
            return "Saltar la intro"
        if st.phase == INSTRUMENTAL:
            return "Saltar la parte instrumental"
        return "Saltar el final"
