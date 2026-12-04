"""Comprobar una letra contra lo que se oye en la pista de voz.

La letra publicada (LRCLIB, etiquetas del archivo…) suele tener las palabras bien escritas, y
la transcripción de Whisper sabe *cuándo* y *qué* se canta, pero se equivoca en palabras sueltas.
Combinando las dos:

- Se elige, entre varias letras candidatas, la que más se parece a lo que se canta
  (así se descartan letras de otra canción, de otra versión o en directo).
- Se colocan las líneas de la letra elegida en el tiempo, siguiendo a la transcripción, para que
  el alineado palabra a palabra busque cada línea solo en su trozo de canción.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .lyrics import Lyrics, expand_repeats  # noqa: F401 (se usa desde fuera)

def norm_word(w: str) -> str:
    w = unicodedata.normalize("NFKD", w.lower())
    w = "".join(c for c in w if not unicodedata.combining(c))
    return re.sub(r"[^\w']", "", w).strip("'")


def tokens(text: str) -> list[str]:
    return [t for t in (norm_word(w) for w in text.split()) if t]


def edit_alignment(ref: list[str], hyp: list[str]) -> tuple[int, list[int | None]]:
    """Distancia de edición por palabras y, para cada palabra de `ref`, la de `hyp` que le toca."""
    n, m = len(ref), len(hyp)
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = i
    for j in range(m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        ri = ref[i - 1]
        row, prev = d[i], d[i - 1]
        for j in range(1, m + 1):
            cost = 0 if ri == hyp[j - 1] else 1
            row[j] = min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + cost)
    mapping: list[int | None] = [None] * n
    i, j = n, m
    while i > 0 and j > 0:
        cost = 0 if ref[i - 1] == hyp[j - 1] else 1
        if d[i][j] == d[i - 1][j - 1] + cost:
            if cost == 0:
                mapping[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif d[i][j] == d[i - 1][j] + 1:
            i -= 1
        else:
            j -= 1
    return d[n][m], mapping


@dataclass
class Match:
    similarity: float  # 0..1: 1 = la letra y lo que se oye coinciden palabra por palabra
    mapping: list[int | None]


def compare(candidate: Lyrics, transcript: Lyrics) -> Match:
    ref = [norm_word(w.text) for w in candidate.words]
    hyp = [norm_word(w.text) for w in transcript.words]
    if not ref or not hyp:
        return Match(0.0, [None] * len(ref))
    dist, mapping = edit_alignment(ref, hyp)
    matched = sum(1 for x in mapping if x is not None)
    # Coincidencias respecto a la más larga de las dos: penaliza tanto letras que sobran
    # (otra versión) como trozos cantados que faltan en la letra.
    sim = matched / max(len(ref), len(hyp))
    return Match(round(sim, 3), mapping)


def word_times(transcript: Lyrics) -> list[float]:
    """Instante aproximado de cada palabra transcrita (Whisper da tiempos por frase)."""
    out = []
    for line in transcript.lines:
        n = len(line.words)
        a = line.start or 0.0
        b = line.end if line.end is not None else a + 0.4 * n
        for k in range(n):
            out.append(a + (b - a) * k / max(1, n))
    return out


FIRM_RATIO = 0.8     # parte de las palabras de la línea que Whisper ha de reconocer para fiarse
FIRM_MIN_WORDS = 1
FIRM_UNIQUE = False  # True: las líneas repetidas nunca son fiables (medido: peor)
GUIDE_MIN_SIMILARITY = 0.3  # si Whisper entiende menos de esto de la letra, sus tiempos no guían


def place_lines(candidate: Lyrics, transcript: Lyrics, match: Match, margin: float = 1.5) -> bool:
    """Pone a cada línea de la letra un inicio aproximado según la transcripción.

    Devuelve False si no hay suficientes coincidencias para fiarse (se alineará la canción entera).
    """
    if match.similarity < GUIDE_MIN_SIMILARITY:
        return False
    times = word_times(transcript)
    starts: list[float | None] = []
    firm: list[bool] = []
    seen: dict[str, int] = {}
    for line in candidate.lines:
        key = " ".join(tokens(line.text))
        seen[key] = seen.get(key, 0) + 1
    k = 0
    for line in candidate.lines:
        mapped = [times[match.mapping[k + i]] for i in range(len(line.words))
                  if match.mapping[k + i] is not None]
        k += len(line.words)
        starts.append(min(mapped) if len(mapped) >= max(1, len(line.words) // 3) else None)
        # 0.20.4: una línea repetida («ooh», el estribillo) Whisper la puede emparejar con otra
        # repetición; esas y las poco reconocidas solo se guían por sus vecinas fiables
        firm.append(bool(line.words) and len(mapped) >= FIRM_RATIO * len(line.words)
                    and len(line.words) >= FIRM_MIN_WORDS
                    and not (FIRM_UNIQUE and seen[" ".join(tokens(line.text))] > 1))
    known = [s for s in starts if s is not None]
    if len(known) < max(2, len(starts) // 3):
        return False
    # Rellenar las líneas sin coincidencias entre sus vecinas y mantener el orden
    for i, s in enumerate(starts):
        if s is None:
            prev = next((starts[j] for j in range(i - 1, -1, -1) if starts[j] is not None), 0.0)
            nxt = next((starts[j] for j in range(i + 1, len(starts)) if starts[j] is not None), None)
            starts[i] = prev if nxt is None else (prev + nxt) / 2
    for i in range(1, len(starts)):
        starts[i] = max(starts[i], starts[i - 1])
    for i, line in enumerate(candidate.lines):
        line.loose = not firm[i]
        line.start = max(0.0, starts[i] - margin)
        # Fin aproximado: hasta un poco después de que empiece la siguiente línea
        line.end = starts[i + 1] + margin if i + 1 < len(starts) else None
    return True


def line_offset(candidate: Lyrics, transcript: Lyrics, match: Match, min_lines: int = 4) -> float:
    """Desfase (segundos) entre los tiempos por línea de una letra LRC y lo que se oye.

    Las letras de internet a veces son de otra edición de la canción (intro más larga, versión
    de radio…) y todas las líneas llegan adelantadas o atrasadas lo mismo. Se compara el inicio
    de cada línea con cuándo canta Whisper su primera palabra reconocida. Devuelve 0 si no hay
    datos suficientes o si las líneas no coinciden en un mismo desfase.
    """
    times = word_times(transcript)
    diffs: list[float] = []
    k = 0
    for line in candidate.lines:
        n = len(line.words)
        if line.start is not None:
            # Solo la primera o la segunda palabra: más adentro el tiempo de Whisper es aproximado
            for i in range(min(2, n)):
                j = match.mapping[k + i] if k + i < len(match.mapping) else None
                if j is not None:
                    diffs.append(times[j] - line.start)
                    break
        k += n
    if len(diffs) < min_lines:
        return 0.0
    diffs.sort()
    med = diffs[len(diffs) // 2]
    spread = sorted(abs(d - med) for d in diffs)[len(diffs) // 2]
    if abs(med) < 0.75 or spread > 1.0:
        return 0.0
    return round(med, 2)


def shift_lines(lyrics: Lyrics, offset: float) -> None:
    """Mueve todos los tiempos por línea (y por palabra, si los hay) `offset` segundos."""
    for line in lyrics.lines:
        if line.start is not None:
            line.start = max(0.0, line.start + offset)
        if line.end is not None:
            line.end = max(0.0, line.end + offset)
        for w in line.words:
            if w.start is not None:
                w.start = max(0.0, w.start + offset)
            if w.end is not None:
                w.end = max(0.0, w.end + offset)


def choose(candidates: list[Lyrics], transcript: Lyrics, bonus: list[float] | None = None
           ) -> tuple[int, Match | None]:
    """La candidata que más se parece a lo que se canta: (índice, coincidencia). -1 si no hay."""
    best, best_m, best_s = -1, None, -1.0
    for i, cand in enumerate(candidates):
        m = compare(cand, transcript)
        s = m.similarity + (bonus[i] if bonus else 0.0)
        if s > best_s:
            best, best_m, best_s = i, m, s
    return best, best_m
