"""Vídeo en la pantalla de karaoke: el vídeo propio de la canción o vídeos de fondo en bucle.

Se descodifica con PyAV (FFmpeg) en un hilo aparte. La pantalla le dice en cada fotograma qué
instante quiere ver (`want(t)`) y lee la última imagen lista (`image`). El vídeo de la canción va
siempre detrás del audio: si te saltas un trozo, cambias la velocidad o pausas, el vídeo le sigue.
El sonido del vídeo no se usa (suena la mezcla de pistas).
"""
from __future__ import annotations

import random
import threading
import time
from pathlib import Path

from . import config

MAX_WIDTH = 1280        # se reduce al descodificar: sobra para el fondo y ahorra CPU
SEEK_BACK = 0.30        # si piden un instante tan anterior a lo que hay, se salta
SEEK_AHEAD = 1.50       # si piden uno tan posterior, se salta en vez de descodificar todo


def available() -> bool:
    try:
        import av  # noqa: F401
    except Exception:
        return False
    return True


def list_videos(folder: str | Path) -> list[Path]:
    if not folder:
        return []
    try:
        return sorted(p for p in Path(folder).rglob("*")
                      if p.suffix.lower() in config.VIDEO_EXTENSIONS and p.is_file())
    except OSError:
        return []


def pick_background(folder: str | Path, avoid: Path | None = None) -> Path | None:
    vids = list_videos(folder)
    if avoid is not None and len(vids) > 1:
        vids = [v for v in vids if v != avoid]
    return random.choice(vids) if vids else None


class VideoReader:
    """Lee un vídeo y tiene siempre lista la imagen del instante pedido.

    loop=True: el instante se toma módulo la duración (vídeos de fondo).
    """

    def __init__(self, path: Path, loop: bool = False, max_width: int = MAX_WIDTH):
        self.path = Path(path)
        self.loop = loop
        self.max_width = max_width
        self.image = None           # QImage del último fotograma mostrado
        self.image_time = -1.0      # instante del vídeo de esa imagen
        self.duration = 0.0
        self.error = ""
        self.ended = False
        self._want: float | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="video")
        self._thread.start()

    # ---- desde la interfaz ----------------------------------------------------
    def want(self, t: float) -> None:
        self._want = float(t)
        self._wake.set()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()

    def wait_ready(self, timeout: float = 5.0) -> bool:
        """Espera a que haya imagen (para las pruebas)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.image is not None or self.error:
                return self.image is not None
            time.sleep(0.01)
        return False

    # ---- hilo -------------------------------------------------------------
    def _run(self) -> None:
        try:
            import av
        except Exception:
            self.error = "Falta el componente de vídeo (PyAV)."
            return
        try:
            container = av.open(str(self.path))
            vs = container.streams.video[0]
        except Exception as exc:
            self.error = f"No se pudo abrir el vídeo: {exc}"
            return
        try:
            self._decode_loop(container, vs)
        except Exception as exc:  # vídeo dañado a medias: se queda la última imagen
            self.error = str(exc)
        finally:
            try:
                container.close()
            except Exception:
                pass

    def _decode_loop(self, container, vs) -> None:
        vs.thread_type = "AUTO"
        tb = float(vs.time_base or 0) or 1 / 90000
        if container.duration:
            self.duration = container.duration / 1_000_000
        elif vs.duration:
            self.duration = float(vs.duration * tb)
        rate = float(vs.average_rate or 25)
        frame_dt = 1.0 / rate if rate > 0 else 0.04
        w, h = vs.codec_context.width or 640, vs.codec_context.height or 360
        if w > self.max_width:
            h = int(round(h * self.max_width / w / 2) * 2)
            w = self.max_width
        size = (int(w), max(2, int(h)))

        frames = None
        pending = None
        cur_t: float | None = None

        def seek(t: float):
            nonlocal frames, pending, cur_t
            try:
                container.seek(max(0, int(t / tb)), stream=vs, backward=True)
            except Exception:
                container.seek(0, stream=vs)
            frames = container.decode(vs)
            pending = None
            cur_t = None
            self.ended = False

        while not self._stop.is_set():
            want = self._want
            if want is None:
                self._wake.wait(0.05)
                self._wake.clear()
                continue
            if self.loop and self.duration > 0:
                want %= self.duration
            want = max(0.0, want)
            if frames is None or (cur_t is not None and (want < cur_t - SEEK_BACK or want > cur_t + SEEK_AHEAD)):
                seek(want)
            if pending is None:
                try:
                    pending = next(frames)
                except StopIteration:
                    if self.loop:
                        if self.duration <= 0 or (cur_t is not None and cur_t + frame_dt < self.duration - 1):
                            self.duration = (cur_t or 0) + frame_dt  # la duración real del archivo
                        seek(0)
                        continue
                    self.ended = True
                    self._wake.wait(0.05)
                    self._wake.clear()
                    if self._want is not None and self._want < (cur_t or 0) - SEEK_BACK:
                        seek(self._want)
                    continue
                if pending.time is None:
                    pending = None
                    continue
            pt = float(pending.time)
            if pt <= want + 0.005:
                cur_t = pt
                if want - pt < frame_dt * 1.5:  # el que toca ahora (los atrasados no se convierten)
                    self._publish(pending, size, pt)
                pending = None
                continue
            # El siguiente fotograma aún no toca: esperar un poco
            self._wake.wait(min(0.01, pt - want))
            self._wake.clear()

    def _publish(self, frame, size, t: float) -> None:
        from PySide6.QtGui import QImage

        arr = frame.to_ndarray(format="rgb24", width=size[0], height=size[1])
        h, w = arr.shape[:2]
        img = QImage(arr.data, w, h, arr.strides[0], QImage.Format_RGB888).copy()
        self.image = img
        self.image_time = t


class VideoBackground:
    """Decide qué vídeo va detrás de la letra y lo mantiene al ritmo de la canción."""

    def __init__(self, settings):
        self.settings = settings
        self.reader: VideoReader | None = None
        self.kind = ""            # "cancion" | "fondo" | ""
        self._song_key = None
        self._bg_start = time.monotonic()
        self.enabled = True       # atajo V: quitar/poner el vídeo sin tocar los ajustes

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()
        self.reader = None
        self.kind = ""

    def reset(self) -> None:
        self.close()
        self._song_key = None

    def _open(self, path: Path, kind: str) -> None:
        self.close()
        self.reader = VideoReader(path, loop=(kind == "fondo"))
        self.kind = kind
        self._bg_start = time.monotonic()

    def set_song(self, song, force: bool = False) -> None:
        """Elige el vídeo para la canción cargada (o ninguno)."""
        mode = self.settings.video_mode
        video = song.video_path if song is not None else None
        key = (song.id if song is not None else None, str(video or ""), mode,
               self.settings.video_folder, self.enabled)
        if key == self._song_key and not force:
            return
        self._song_key = key
        if not self.enabled or mode == "animado" or not available():
            self.close()
            return
        if mode == "cancion" and video is not None:
            if self.kind != "cancion" or self.reader is None or self.reader.path != video:
                self._open(video, "cancion")
            return
        if self.kind == "fondo" and self.reader is not None and not force:
            return  # el fondo sigue con el mismo vídeo entre canciones… salvo que se pida otro
        bg = pick_background(self.settings.video_folder,
                             self.reader.path if self.reader is not None else None)
        if bg is None:
            self.close()
        else:
            self._open(bg, "fondo")

    def next_background(self) -> bool:
        """Cambiar a otro vídeo de fondo al azar."""
        bg = pick_background(self.settings.video_folder, self.reader.path if self.reader else None)
        if bg is None:
            return False
        self._open(bg, "fondo")
        return True

    def frame(self, song_time: float, offset: float = 0.0):
        """Imagen para este fotograma (o None para el fondo animado)."""
        r = self.reader
        if r is None:
            return None
        if self.kind == "cancion":
            r.want(max(0.0, song_time + offset))
        else:
            r.want(time.monotonic() - self._bg_start)
        return r.image
