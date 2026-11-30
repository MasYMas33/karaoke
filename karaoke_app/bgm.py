"""Música entre turnos: temas de fondo con fundido mientras no canta nadie.

Elige al azar canciones de la biblioteca (el archivo original, con voz) o de una carpeta que
elijas, las carga en segundo plano y se las pasa al reproductor, que hace los fundidos.
Cuando empieza una canción de karaoke, el reproductor baja la música de fondo solo.
"""
from __future__ import annotations

import random
import threading
from pathlib import Path

import numpy as np

BGM_EXTENSIONS = {".mp3", ".flac", ".wav", ".ogg"}
MAX_SECONDS = 240.0     # de cada tema se carga como mucho esto (memoria)
SKIP_INTRO = 0.12       # se empieza un poco después del principio, donde ya hay música
RECENT = 8              # no repetir los últimos temas


def folder_tracks(folder: str | Path) -> list[Path]:
    root = Path(folder)
    if not folder or not root.is_dir():
        return []
    try:
        return sorted(p for p in root.rglob("*") if p.suffix.lower() in BGM_EXTENSIONS and p.is_file())
    except OSError:
        return []


def read_excerpt(path: Path, max_seconds: float = MAX_SECONDS, skip: float = SKIP_INTRO,
                 rate_hint: int | None = None) -> tuple[np.ndarray, int]:
    """Lee un trozo del tema (sin cargar el archivo entero) y lo pasa a `rate_hint` si se da."""
    import soundfile as sf

    from .player import resample

    info = sf.info(str(path))
    total = int(info.frames)
    want = int(max_seconds * info.samplerate)
    start = int(total * skip) if total > want else 0
    start = min(start, max(0, total - want))
    data, sr = sf.read(str(path), start=start, frames=min(want, total - start) if total > 0 else -1,
                       dtype="float32", always_2d=True)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    elif data.shape[1] > 2:
        data = data[:, :2]
    if rate_hint and int(sr) != int(rate_hint):
        data, sr = resample(data, sr, int(rate_hint)), int(rate_hint)
    return np.ascontiguousarray(data, np.float32), int(sr)


class BackgroundMusic:
    """Decide cuándo suena la música de fondo y prepara el siguiente tema."""

    def __init__(self, player, settings, sources=None):
        self.player = player
        self.settings = settings
        # Función que devuelve las rutas de las canciones de la biblioteca
        self.sources = sources or (lambda: [])
        self.title = ""                   # lo que suena ahora (para la pantalla)
        self._ready: tuple | None = None  # (datos, frecuencia, título) cargado en segundo plano
        self._loading = False
        self._gen = 0                     # sube al cancelar: lo que llegue tarde se tira
        self._recent: list[str] = []
        self.error = ""
        self._failed = False  # la salida de audio no se pudo abrir: no insistir

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "bgm_enabled", True)) and not self._failed

    @property
    def volume(self) -> float:
        return max(0.0, min(1.0, float(getattr(self.settings, "bgm_volume", 0.35))))

    def tracks(self) -> list[Path]:
        folder = getattr(self.settings, "bgm_folder", "")
        found = folder_tracks(folder) if folder else []
        if not found:
            found = [Path(p) for p in self.sources() if p and Path(p).exists()]
        return found

    def _pick(self) -> Path | None:
        tracks = self.tracks()
        if not tracks:
            return None
        fresh = [t for t in tracks if str(t) not in self._recent] or tracks
        choice = random.choice(fresh)
        self._recent = ([str(choice)] + [r for r in self._recent if r != str(choice)])[:min(RECENT, len(tracks) - 1)]
        return choice

    def _rate_hint(self) -> int | None:
        p = self.player
        stream = getattr(p, "_stream", None)
        if stream is not None:
            try:
                return int(stream.samplerate)
            except Exception:
                return None
        return int(p.samplerate) if p.tracks else None

    def _load(self, gen: int) -> None:
        path = self._pick()
        if path is None:
            self.error = "No hay canciones para la música de fondo"
            self._loading = False
            return
        hint = self._rate_hint()

        def work():
            try:
                data, sr = read_excerpt(path, rate_hint=hint)
                result = (data, sr, path.stem)
            except Exception as exc:  # archivo roto: se prueba con otro la próxima vez
                self.error = f"No se pudo leer {path.name}: {exc}"
                result = None
            if gen == self._gen:
                self._ready = result
            self._loading = False

        self._loading = True
        threading.Thread(target=work, name="musica-fondo", daemon=True).start()

    def update(self, wanted: bool) -> None:
        """Se llama a menudo (cada 100 ms). `wanted`: ahora no suena ninguna canción de karaoke."""
        p = self.player
        wanted = wanted and self.enabled
        if not wanted:
            if self._loading or self._ready is not None:
                self._gen += 1
                self._ready = None
            if p.bgm is not None and p.bgm_target > 0:
                p.fade_bgm(0.0)
            if p.bgm is None:
                self.title = ""
            return
        if p.bgm is not None and not p.bgm_done:
            if p.bgm_target != self.volume:
                p.fade_bgm(self.volume)  # volvía a apagarse o se cambió el volumen
            return
        if self._ready is not None:
            data, sr, title = self._ready
            self._ready = None
            try:
                if p.start_bgm(data, sr, self.volume):
                    self.title = title
            except Exception as exc:  # sin salida de audio: no insistir cada 100 ms
                self.error = str(exc)
                self._failed = True
            return
        if not self._loading:
            self._load(self._gen)

    def skip(self) -> None:
        """Pasa al siguiente tema (con fundido)."""
        p = self.player
        if p.bgm is not None:
            p.bgm_done = True
            p.fade_bgm(0.0)

    def stop(self) -> None:
        self._gen += 1
        self._ready = None
        self.player.stop_bgm()
        self.title = ""
