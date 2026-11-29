"""Búsqueda de letras en internet (fuentes gratuitas, sin clave).

1. LRCLIB (lrclib.net): letra normal y sincronizada por líneas (LRC).
2. lyrics.ovh: solo letra normal, como segunda opción.
"""
from __future__ import annotations

import json
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import __version__

USER_AGENT = f"KaraokeIA/{__version__} (app de karaoke de escritorio)"
TIMEOUT = 12
LRCLIB = "https://lrclib.net/api"
LYRICS_OVH = "https://api.lyrics.ovh/v1"


@dataclass
class LyricsResult:
    source: str
    title: str
    artist: str
    album: str = ""
    duration: float = 0.0
    plain: str = ""
    synced: str = ""  # LRC
    instrumental: bool = False

    @property
    def label(self) -> str:
        mins = f"{int(self.duration // 60)}:{int(self.duration % 60):02d}" if self.duration else "?"
        kind = "sincronizada" if self.synced else ("instrumental" if self.instrumental else "solo texto")
        album = f" · {self.album}" if self.album else ""
        return f"{self.artist} – {self.title}{album} ({mins}, {kind}) · {self.source}"


class SearchError(Exception):
    pass


def _http_json(url: str, opener=None):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise SearchError(f"El servidor respondió con error {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SearchError("No hay conexión con el servidor de letras. Revisa tu internet.") from exc
    except ValueError as exc:
        raise SearchError("Respuesta no válida del servidor de letras") from exc


def _from_lrclib(item: dict) -> LyricsResult:
    return LyricsResult(
        source="LRCLIB",
        title=item.get("trackName") or item.get("name") or "",
        artist=item.get("artistName") or "",
        album=item.get("albumName") or "",
        duration=float(item.get("duration") or 0),
        plain=item.get("plainLyrics") or "",
        synced=item.get("syncedLyrics") or "",
        instrumental=bool(item.get("instrumental")),
    )


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", text)  # (Remastered 2011), [Live]...
    text = re.sub(r"\b(feat|ft)\b.*", " ", text)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def clean_title(title: str) -> str:
    """Quita añadidos típicos del título que estropean la búsqueda."""
    title = re.sub(r"\s*[\(\[][^)\]]*(remaster|live|version|versión|edit|mix|directo|official|audio|video)"
                   r"[^)\]]*[\)\]]", "", title, flags=re.I)
    title = re.sub(r"\s+-\s+(\d{4}\s+)?remaster.*$", "", title, flags=re.I)
    return title.strip() or title


def score(result: LyricsResult, title: str, artist: str, duration: float) -> float:
    """Puntúa un resultado: título y artista parecidos, duración cercana y letra sincronizada."""
    s = 0.0
    t1, t2 = _norm(title), _norm(result.title)
    a1, a2 = _norm(artist), _norm(result.artist)
    if t1 and t1 == t2:
        s += 4
    elif t1 and (t1 in t2 or t2 in t1):
        s += 2
    if a1 and a1 == a2:
        s += 3
    elif a1 and a2 and (a1 in a2 or a2 in a1):
        s += 1.5
    if duration and result.duration:
        diff = abs(duration - result.duration)
        s += 2 if diff <= 2 else (1 if diff <= 6 else (-2 if diff > 20 else 0))
    if result.synced:
        s += 1.5
    if result.plain or result.synced:
        s += 1
    return s


def lrclib_get(title: str, artist: str, album: str = "", duration: float = 0, opener=None) -> LyricsResult | None:
    params = {"track_name": title, "artist_name": artist}
    if album:
        params["album_name"] = album
    if duration:
        params["duration"] = str(int(round(duration)))
    data = _http_json(f"{LRCLIB}/get?{urllib.parse.urlencode(params)}", opener)
    return _from_lrclib(data) if isinstance(data, dict) and data else None


def lrclib_search(query: str = "", title: str = "", artist: str = "", opener=None) -> list[LyricsResult]:
    params = {"q": query} if query else {"track_name": title, **({"artist_name": artist} if artist else {})}
    data = _http_json(f"{LRCLIB}/search?{urllib.parse.urlencode(params)}", opener)
    return [_from_lrclib(d) for d in data] if isinstance(data, list) else []


def lyrics_ovh(title: str, artist: str, opener=None) -> LyricsResult | None:
    if not artist or not title:
        return None
    url = f"{LYRICS_OVH}/{urllib.parse.quote(artist)}/{urllib.parse.quote(title)}"
    data = _http_json(url, opener)
    text = (data or {}).get("lyrics", "") if isinstance(data, dict) else ""
    text = re.sub(r"^Paroles de la chanson.*\n", "", text).strip()
    return LyricsResult("lyrics.ovh", title, artist, plain=text) if text else None


def search_all(title: str, artist: str = "", album: str = "", duration: float = 0,
               query: str = "", opener=None) -> list[LyricsResult]:
    """Busca en todas las fuentes y devuelve los resultados ordenados de mejor a peor."""
    title = clean_title(title)
    results: list[LyricsResult] = []
    errors: list[str] = []
    if not query:
        try:
            exact = lrclib_get(title, artist, album, duration, opener)
            if exact:
                results.append(exact)
        except SearchError as exc:
            errors.append(str(exc))
    try:
        results += lrclib_search(query=query, title=title, artist=artist, opener=opener)
        if not results and artist and not query:
            results += lrclib_search(query=f"{artist} {title}", opener=opener)
    except SearchError as exc:
        errors.append(str(exc))
    if not query and not any(r.plain or r.synced for r in results):
        try:
            ovh = lyrics_ovh(title, artist, opener)
            if ovh:
                results.append(ovh)
        except SearchError as exc:
            errors.append(str(exc))
    if not results and errors:
        raise SearchError(errors[0])
    # Quitar duplicados (misma letra)
    seen, unique = set(), []
    for r in results:
        key = (r.source, _norm(r.title), _norm(r.artist), round(r.duration), r.synced[:80], r.plain[:80])
        if key not in seen:
            seen.add(key)
            unique.append(r)
    ref_title = title if not query else query
    unique.sort(key=lambda r: score(r, ref_title, artist, duration), reverse=True)
    return unique


def best_match(title: str, artist: str = "", album: str = "", duration: float = 0,
               opener=None) -> LyricsResult | None:
    """El resultado más fiable para buscar la letra automáticamente, o None si no convence."""
    for r in search_all(title, artist, album, duration, opener=opener):
        if r.instrumental or not (r.plain or r.synced):
            continue
        if score(r, clean_title(title), artist, duration) >= 6:
            return r
        break
    return None


def candidates(title: str, artist: str = "", album: str = "", duration: float = 0,
               limit: int = 5, min_score: float = 3, opener=None) -> list[LyricsResult]:
    """Varias letras posibles (para comprobarlas luego contra lo que se canta)."""
    ref = clean_title(title)
    out = []
    for r in search_all(title, artist, album, duration, opener=opener):
        if r.instrumental or not (r.plain or r.synced):
            continue
        if score(r, ref, artist, duration) >= min_score:
            out.append(r)
        if len(out) >= limit:
            break
    return out
