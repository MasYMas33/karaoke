"""Pantalla de karaoke: la letra en grande, rellenándose palabra a palabra mientras suena.

Es una ventana aparte para poder llevarla a la tele o a un segundo monitor y ponerla a pantalla
completa, mientras la ventana principal sigue en el portátil. Se maneja con el teclado:

    Espacio  pausa / sigue           G      voz guía sí / no
    + / −    volumen de la voz guía  ↑ / ↓  volumen de la música (también Mayús ↑ / ↓)
    Re Pág / Av Pág  volumen del micro  rueda del ratón: micro (con Mayús: música)
    ← / →    5 s atrás / adelante    Inicio volver al principio
    M        mezclador               N      siguiente turno
    T        guía de tono sí / no    E      siguiente efecto del micro
    Ctrl M   micrófono sí / no
    Ctrl ↑ / Ctrl ↓  subir / bajar medio tono     Ctrl ← / Ctrl →  más despacio / más deprisa
    Ctrl 0   tono y velocidad originales
    V        vídeo sí / no           B      otro vídeo de fondo
    [ / ]    retrasar / adelantar el vídeo de la canción
    Q        código QR del modo fiesta durante la canción
    Ctrl B   música entre turnos sí / no (Mayús B: siguiente tema)
    F11 / F  pantalla completa       P      llevar a la otra pantalla
    Ctrl + / Ctrl −  tamaño de la letra       Esc  salir de pantalla completa / cerrar
    R        oírte por los altavoces sí / no (0.13)
    S        saltar la intro, la parte instrumental o el final
    L        volver a cantar esta línea   Mayús ← / Mayús →  línea anterior / siguiente
    A        aspecto de la letra (tipo, colores, contorno, posición)
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QFrame, QMenu, QVBoxLayout, QWidget

from ..karaoke_timeline import (
    INSTRUMENTAL,
    INTRO,
    LINES,
    NO_LYRICS,
    OUTRO,
    UNSYNCED,
    ScreenState,
    Timeline,
)
from ..lyric_style import SIDE_PAD, LyricStyle
from ..lyrics import CHAR_LANGUAGES
from ..pitch import note_name
from ..scoring import fold
from .. import transform
from ..party import url_without_token
from ..video import VideoBackground
from .meters import AMBER_TOP, GREEN_TOP, MeterState, db_frac, zone_color
from .mixer import MixerPanel

ACCENT = QColor(255, 110, 199)       # parte ya cantada
ACCENT_DARK = QColor(200, 70, 160)
TEXT = QColor(255, 255, 255)
TEXT_NEXT = QColor(255, 255, 255, 165)
MUTED = QColor(190, 180, 200)
SHADOW = QColor(0, 0, 0, 170)
NEXT_TURN_DELAY = 10.0  # segundos entre una canción y el siguiente turno
HINTS = ("Espacio pausa · Re Pág/Av Pág micro · ↑/↓ música · G voz guía · ←/→ 5 s · L repetir línea · "
         "S saltar · R oírte · N siguiente turno · Ctrl+↑/↓ tono · F11 pantalla completa · clic derecho: todo")
EMOJI_FAMILIES = ["Segoe UI Emoji", "Apple Color Emoji", "Noto Color Emoji", "Segoe UI Symbol"]
QR_DARK = QColor(20, 18, 28)
QR_CARD = QColor(255, 255, 255)
VOLUME_OSD_S = 2.0   # lo que se ve el indicador grande de volumen
HIT = QColor(110, 235, 150)          # tono acertado (micro 1)
MIC_COLORS = [HIT, QColor(90, 200, 255), QColor(255, 175, 80), QColor(200, 150, 255)]  # un color por micro
MISS = QColor(255, 255, 255, 200)    # tono fuera
NOTE_BAR = QColor(255, 255, 255, 85)
NOTE_NOW = QColor(255, 110, 199, 190)
GUIDE_PAST = 1.6   # segundos de guía que se ven ya pasados
GUIDE_AHEAD = 4.4  # y por venir


FONT_FAMILIES = ["Segoe UI", "Nunito", "Noto Sans", "DejaVu Sans", "Arial"]


def _font(px: float, bold: bool = True, family: str = "") -> QFont:
    f = QFont()
    f.setFamilies(([family] if family else []) + FONT_FAMILIES)
    f.setPixelSize(max(8, int(px)))
    f.setWeight(QFont.Bold if bold else QFont.Normal)
    return f


def fmt_secs(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    return f"{s // 60}:{s % 60:02d}"


class KaraokeCanvas(QWidget):
    """Dibuja la pantalla. Recibe el estado ya calculado; no sabe nada del reproductor."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setMinimumSize(480, 270)
        self.setMouseTracking(True)
        # Lo que hay que dibujar (lo rellena la ventana en cada fotograma)
        self.timeline: Timeline | None = None
        self.state: ScreenState | None = None
        self.t = 0.0
        self.duration = 0.0
        self.title = ""
        self.artist = ""
        self.singer = ""
        self.language = ""
        self.paused = False
        self.has_song = False
        self.finished = False
        self.next_turn: tuple[str, str] | None = None  # (cantante, canción) del siguiente turno
        self.upcoming: list[tuple[str, str]] = []      # turnos que vienen (pantalla de espera)
        self.next_in: float | None = None               # segundos para que empiece el siguiente turno
        self.text_scale = 1.0
        self.osd = ""
        self.osd_until = 0.0
        self.show_hints = True
        self.session = None        # SingSession (micrófono, tono y puntuación)
        self.show_guide = True
        self.mic_on = False
        # Fondo (fase 5)
        self.video_image = None    # QImage del vídeo para este fotograma (None: fondo animado)
        self.video_dim = 0.45
        self.level = 0.0           # volumen de la música (el fondo animado late con él)
        self.tone_text = ""        # «Tono +2 · Velocidad 90 %» si no es el original
        self.tone_status = ""      # «Preparando…» mientras se procesa
        self._glow = 0.0
        # Volumen del micro y de la música (indicador grande al cambiarlos) y medidor pequeño del micro
        self.mic_volume = 1.0
        self.music_volume = 1.0
        self.volume_until = 0.0
        self.volume_focus = "mic"  # cuál se acaba de tocar (se resalta)
        self.mic_meter = MeterState()
        # Modo fiesta (0.12): código QR para apuntarse desde el móvil y música entre turnos
        self.party_qr: list[list[bool]] | None = None  # módulos del QR (None: modo fiesta apagado)
        self.party_url = ""
        self.qr_in_song = False    # QR pequeño también mientras se canta (tecla Q)
        self.bgm_title = ""        # tema que suena entre turnos
        # Personalización (0.13)
        self.lyric_style = LyricStyle()  # aspecto de la letra
        self.avatar_for = lambda _name: None  # nombre -> (emoji, color, QImage o None)
        self.skip_hint = ""        # «Saltar la intro» si la tecla S puede saltar algo
        self.skip_rect: QRectF | None = None  # dónde se dibujó el botón de saltar (se puede pulsar)
        self._paths: dict = {}     # contornos de las líneas ya calculados (no se rehacen cada fotograma)

    # ---- utilidades de dibujo ---------------------------------------------
    # Qt no guarda en caché las letras grandes (más de 64 px): cada drawText de la letra del
    # karaoke se dibujaba trazo a trazo, unos 2 ms cada vez y ~30 ms por fotograma a 1080p.
    # Cada texto se dibuja una vez en una imagen y luego solo se copia.
    _TEXT_CACHE_MAX = 64

    def _text_image(self, rect: QRectF, text: str, font: QFont, color: QColor, align, shadow: bool):
        """(imagen, x, y) con el texto tal cual lo dibujaría drawText en `rect` (con su sombra)."""
        dpr = max(1.0, self.devicePixelRatioF())
        # Esquina en píxeles reales enteros: la imagen se copia sin reescalar ni emborronar
        x0 = math.floor(rect.x() * dpr) / dpr
        y0 = math.floor(rect.y() * dpr) / dpr
        fx, fy = rect.x() - x0, rect.y() - y0
        off = max(1.5, font.pixelSize() / 22) if shadow else 0.0
        key = (text, font.key(), color.rgba(), int(align), round(rect.width(), 2), round(rect.height(), 2),
               shadow, round(fx * dpr * 4), round(fy * dpr * 4), dpr)
        cache = self.__dict__.setdefault("_text_cache", {})
        hit = cache.pop(key, None)
        if hit is None:
            wpx = max(1, int(math.ceil((fx + rect.width() + off + 1) * dpr)))
            hpx = max(1, int(math.ceil((fy + rect.height() + off * 1.3 + 1) * dpr)))
            img = QImage(wpx, hpx, QImage.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(dpr)
            img.fill(0)
            q = QPainter(img)
            q.setRenderHint(QPainter.Antialiasing)
            q.setRenderHint(QPainter.TextAntialiasing)
            q.setFont(font)
            local = QRectF(fx, fy, rect.width(), rect.height())
            if shadow:
                q.setPen(SHADOW)
                q.drawText(local.translated(off, off * 1.3), align, text)
            q.setPen(color)
            q.drawText(local, align, text)
            q.end()
            hit = img
            while len(cache) >= self._TEXT_CACHE_MAX:
                cache.pop(next(iter(cache)))
        cache[key] = hit  # el más reciente al final
        return hit, x0, y0

    def _text(self, p: QPainter, rect: QRectF, text: str, font: QFont, color: QColor,
              align=Qt.AlignCenter, shadow: bool = True) -> None:
        if "\n" not in text and rect.width() > 0:  # que no se salga del hueco (p. ej. junto al QR)
            text = QFontMetricsF(font).elidedText(text, Qt.ElideRight, rect.width())
        if not text:
            return
        img, x0, y0 = self._text_image(rect, text, font, color, align, shadow)
        p.drawImage(QPointF(x0, y0), img)

    def _pill(self, p: QPainter, center: QPointF, text: str, font: QFont, bg: QColor, fg: QColor) -> QRectF:
        fm = QFontMetricsF(font)
        w, h = fm.horizontalAdvance(text) + fm.height() * 1.2, fm.height() * 1.5
        rect = QRectF(center.x() - w / 2, center.y() - h / 2, w, h)
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(rect, h / 2, h / 2)
        p.setFont(font)
        p.setPen(fg)
        p.drawText(rect, Qt.AlignCenter, text)
        return rect

    def _bar(self, p: QPainter, rect: QRectF, frac: float, color: QColor = ACCENT) -> None:
        r = rect.height() / 2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawRoundedRect(rect, r, r)
        if frac > 0:
            done = QRectF(rect.x(), rect.y(), rect.width() * min(1.0, frac), rect.height())
            p.setBrush(color)
            p.drawRoundedRect(done, r, r)

    def _background(self, p: QPainter) -> None:
        w, h = self.width(), self.height()
        img = self.video_image
        if img is not None and not img.isNull():
            self._video_background(p, img, w, h)
            return
        # Fondo animado: luces que se mueven despacio y laten con la música. Son degradados muy
        # suaves: se pintan a un cuarto de resolución y se amplían (16 veces menos píxeles que
        # rellenar en cada fotograma, y a la vista es igual).
        self._glow = self._glow * 0.85 + min(1.0, self.level * 1.4) * 0.15
        k = self.BG_SCALE
        small = QImage(max(1, math.ceil(w / k)), max(1, math.ceil(h / k)), QImage.Format_RGB32)
        q = QPainter(small)
        q.scale(1 / k, 1 / k)
        self._paint_lights(q, w, h)
        q.end()
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(QRectF(0, 0, small.width() * k, small.height() * k), small)
        p.restore()

    BG_SCALE = 4

    def _paint_lights(self, p: QPainter, w: float, h: float) -> None:
        rect = QRectF(0, 0, w, h)
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0, QColor(22, 14, 34))
        g.setColorAt(1, QColor(10, 8, 16))
        p.fillRect(rect, g)
        now = time.monotonic()
        lights = ((QColor(150, 50, 140), 0.11, 0.0, 0.62), (QColor(70, 60, 180), 0.07, 2.1, 0.5),
                  (QColor(200, 70, 110), 0.05, 4.2, 0.42))
        for color, speed, phase, size in lights:
            x = w * (0.5 + 0.32 * math.sin(now * speed * 2 * math.pi / 3 + phase))
            y = h * (0.55 + 0.22 * math.cos(now * speed * 2 * math.pi / 4 + phase * 1.3))
            glow = QRadialGradient(QPointF(x, y), max(w, h) * size * (0.9 + 0.25 * self._glow))
            c = QColor(color)
            c.setAlpha(int(45 + 70 * self._glow))
            glow.setColorAt(0, c)
            glow.setColorAt(1, QColor(0, 0, 0, 0))
            p.fillRect(rect, glow)

    def _video_background(self, p: QPainter, img, w: float, h: float) -> None:
        """El vídeo llenando la pantalla (recortando lo que sobre) y oscurecido para leer la letra."""
        p.fillRect(self.rect(), QColor(0, 0, 0))
        iw, ih = img.width(), img.height()
        scale = max(w / iw, h / ih)
        sw, sh = w / scale, h / scale
        src = QRectF((iw - sw) / 2, (ih - sh) / 2, sw, sh)
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(QRectF(0, 0, w, h), img, src)
        p.restore()
        p.fillRect(self.rect(), QColor(0, 0, 0, int(255 * max(0.0, min(0.85, self.video_dim)))))
        # Más oscuro donde va la letra (parte de abajo) para que siempre se lea
        g = QLinearGradient(0, h * 0.35, 0, h)
        g.setColorAt(0, QColor(0, 0, 0, 0))
        g.setColorAt(1, QColor(0, 0, 0, 120))
        p.fillRect(self.rect(), g)

    # ---- dibujo ----------------------------------------------------------
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        self._background(p)
        w, h = float(self.width()), float(self.height())
        self.skip_rect = None

        if not self.has_song:
            self._paint_idle(p, self._paint_qr_side(p, w, h), h)
            self._paint_bgm(p, w, h)
        else:
            self._paint_header(p, w, h)
            st = self.state
            if self.finished:
                self._paint_finished(p, self._paint_qr_side(p, w, h), h)
                self._paint_bgm(p, w, h)
            elif st is None or st.phase == NO_LYRICS:
                self._paint_message(p, w, h, "Canción sin letra", "Disfruta de la música")
            elif st.phase == UNSYNCED:
                self._paint_message(p, w, h, "La letra aún no está sincronizada",
                                    "Sincronízala en la pestaña Letra de la ventana principal")
            elif st.phase == INTRO:
                self._paint_intro(p, w, h, st)
            elif st.phase == INSTRUMENTAL:
                self._paint_guide(p, w, h)
                self._paint_instrumental(p, w, h, st)
            elif st.phase == OUTRO:
                self._paint_message(p, w, h, "♪", "Fin de la letra")
            if st is not None and st.phase in (INTRO, INSTRUMENTAL, OUTRO) and self.skip_hint \
                    and not self.finished:
                self._paint_skip_hint(p, w, h)
            else:
                self._paint_guide(p, w, h)
                self._paint_lines(p, w, h, st)
            if not self.finished:
                self._paint_score(p, w, h)
                if self.qr_in_song and self.party_qr is not None:
                    self._paint_qr_corner(p, w, h)
            self._paint_next_badge(p, w, h)
            if self.paused and not self.finished and time.monotonic() >= self.volume_until:
                self._pill(p, QPointF(w / 2, h * 0.2), "En pausa · pulsa Espacio", _font(h * 0.03),
                           QColor(0, 0, 0, 150), TEXT)
        if self.mic_on:
            self._paint_mini_meter(p, w, h)
        if time.monotonic() < self.volume_until:
            self._paint_volumes(p, w, h)
        elif self.osd and time.monotonic() < self.osd_until:
            self._pill(p, QPointF(w / 2, h * 0.12), self.osd, _font(h * 0.032), QColor(200, 70, 160, 220), TEXT)
        if self.show_hints:
            self._text(p, QRectF(12, h - h * 0.06, w - 24, h * 0.05), HINTS, _font(max(11, h * 0.019), False),
                       QColor(255, 255, 255, 140), shadow=False)
        p.end()

    # ---- volumen y medidor del micro -----------------------------------------
    def _paint_volumes(self, p: QPainter, w: float, h: float) -> None:
        """«Micro 85 % · Música 70 %» en grande, con una barra para cada uno."""
        pw, ph = min(w * 0.62, h * 1.25), h * 0.2
        box = QRectF((w - pw) / 2, h * 0.06, pw, ph)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(15, 10, 30, 235))
        p.drawRoundedRect(box, ph * 0.12, ph * 0.12)
        items = (("mic", "🎤 Micro", self.mic_volume, 2.0, HIT), ("music", "♪ Música", self.music_volume, 1.5, ACCENT))
        half = box.width() / 2
        for i, (key, label, value, top, color) in enumerate(items):
            col = QRectF(box.x() + i * half + half * 0.08, box.y() + ph * 0.1, half * 0.84, ph * 0.8)
            strong = key == self.volume_focus
            self._text(p, QRectF(col.x(), col.y(), col.width(), col.height() * 0.32), label,
                       _font(ph * 0.17, False), TEXT if strong else MUTED, shadow=False)
            self._text(p, QRectF(col.x(), col.y() + col.height() * 0.28, col.width(), col.height() * 0.45),
                       f"{int(round(value * 100))} %", _font(ph * (0.3 if strong else 0.24)),
                       TEXT if strong else MUTED, shadow=False)
            bar = QRectF(col.x(), col.y() + col.height() * 0.8, col.width(), col.height() * 0.11)
            p.setBrush(QColor(255, 255, 255, 40))
            p.drawRoundedRect(bar, bar.height() / 2, bar.height() / 2)
            frac = max(0.0, min(1.0, value / top))
            c = QColor(color)
            if not strong:
                c.setAlpha(150)
            p.setBrush(c)
            p.drawRoundedRect(QRectF(bar.x(), bar.y(), bar.width() * frac, bar.height()), bar.height() / 2,
                              bar.height() / 2)
            # marca del 100 %
            x100 = bar.x() + bar.width() * (1.0 / top)
            p.setBrush(QColor(255, 255, 255, 160))
            p.drawRect(QRectF(x100 - 1, bar.y() - bar.height() * 0.4, 2, bar.height() * 1.8))

    def _paint_mini_meter(self, p: QPainter, w: float, h: float) -> None:
        """Medidor pequeño del micro en la esquina; se pone rojo y dice SATURA si te pasas."""
        st = self.mic_meter
        mw, mh = max(90.0, w * 0.11), max(8.0, h * 0.012)
        x, y = w - mw - w * 0.02, h - h * 0.085
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 120))
        p.drawRoundedRect(QRectF(x - 8, y - mh * 2.2, mw + 16, mh * 3.6), 6, 6)
        f = _font(max(10, h * 0.016))
        clip = st.clipping
        self._text(p, QRectF(x, y - mh * 2.1, mw, mh * 1.8), "SATURA" if clip else "🎤",
                   f, QColor(255, 80, 80) if clip else MUTED, Qt.AlignLeft | Qt.AlignVCenter, shadow=False)
        self._text(p, QRectF(x, y - mh * 2.1, mw, mh * 1.8), f"{int(round(self.mic_volume * 100))} %",
                   f, MUTED, Qt.AlignRight | Qt.AlignVCenter, shadow=False)
        bar = QRectF(x, y, mw, mh)
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawRoundedRect(bar, 3, 3)
        lvl = db_frac(st.db)
        if lvl > 0:
            p.setBrush(QColor(255, 70, 70) if clip else zone_color(st.db))
            p.drawRoundedRect(QRectF(x, y, mw * lvl, mh), 3, 3)
        for mark in (GREEN_TOP, AMBER_TOP):
            p.setBrush(QColor(255, 255, 255, 90))
            p.drawRect(QRectF(x + mw * db_frac(mark) - 0.5, y, 1, mh))

    # ---- guía de tono y puntuación -------------------------------------------
    def _paint_guide(self, p: QPainter, w: float, h: float) -> None:
        """Las notas de la voz original pasan de derecha a izquierda; el punto es quien canta."""
        ses = self.session
        if not self.show_guide or ses is None:
            return
        ref = ses.reference
        lane = QRectF(*self.lyric_style.guide_rect(w, h))
        if ref is None:
            if ses.analyzing:
                self._text(p, lane, "Preparando la guía de tono…", _font(h * 0.022, False),
                           QColor(255, 255, 255, 110), shadow=False)
            return
        p.save()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 95))
        p.drawRoundedRect(lane, h * 0.012, h * 0.012)
        span = GUIDE_PAST + GUIDE_AHEAD
        x_now = lane.x() + lane.width() * GUIDE_PAST / span
        t = self.t
        lo = min(ref.low, ref.high - 10) - 2.5
        hi = max(ref.high, lo + 13) + 2.5

        def x_of(tt: float) -> float:
            return lane.x() + (tt - (t - GUIDE_PAST)) / span * lane.width()

        def y_of(m: float) -> float:
            return lane.bottom() - (m - lo) / (hi - lo) * lane.height()

        bar_h = max(4.0, lane.height() / (hi - lo) * 0.8)
        notes = ref.notes_between(t - GUIDE_PAST, t + GUIDE_AHEAD)
        for n in notes:
            x0, x1 = max(lane.x(), x_of(n.start)), min(lane.right(), x_of(n.end))
            if x1 <= x0:
                continue
            y = y_of(n.midi)
            p.setBrush(NOTE_NOW if n.start <= t <= n.end else NOTE_BAR)
            p.drawRoundedRect(QRectF(x0, y - bar_h / 2, x1 - x0, bar_h), bar_h / 2, bar_h / 2)
        # Rastro de quien canta (llevado a la octava de la guía)
        if self.mic_on:
            r = max(2.5, bar_h * 0.42)
            n_mics = len(ses.trails)
            for i in range(n_mics):
                color = MIC_COLORS[i % len(MIC_COLORS)]
                miss = MISS if n_mics == 1 else QColor(color.red(), color.green(), color.blue(), 90)
                for tt, m, hit in ses.trail_since(t - GUIDE_PAST, i):
                    if m != m or tt > t + 0.05:  # NaN: sin voz
                        continue
                    target = ref.at(tt)
                    if target != target:
                        target = (lo + hi) / 2
                    shown = target + fold(m - target)
                    p.setBrush(color if hit else miss)
                    p.drawEllipse(QPointF(x_of(tt), y_of(min(hi, max(lo, float(shown))))), r, r)
        # Línea de "ahora"
        p.setPen(QPen(QColor(255, 255, 255, 120), max(1.0, h * 0.002)))
        p.drawLine(QPointF(x_now, lane.y() + 4), QPointF(x_now, lane.bottom() - 4))
        cur = ses.current_pitch() if self.mic_on else float("nan")
        if cur == cur:
            self._text(p, QRectF(lane.x() + 8, lane.y() + 2, w * 0.2, h * 0.03), note_name(cur),
                       _font(h * 0.02), QColor(255, 255, 255, 170), Qt.AlignLeft | Qt.AlignTop, shadow=False)
        elif not self.mic_on:
            self._text(p, QRectF(lane.x() + 8, lane.y() + 2, lane.width() - 16, h * 0.03),
                       "Activa el micrófono (Ctrl+M) para puntuar", _font(h * 0.019, False),
                       QColor(255, 255, 255, 140), Qt.AlignLeft | Qt.AlignTop, shadow=False)
        p.restore()

    def _stars(self, p: QPainter, center: QPointF, size: float, stars: float) -> None:
        f = _font(size)
        fm = QFontMetricsF(f)
        step = fm.horizontalAdvance("★") * 1.05
        x = center.x() - step * 2.5
        rect_h = fm.height()
        for i in range(5):
            r = QRectF(x + i * step, center.y() - rect_h / 2, step, rect_h)
            self._text(p, r, "★", f, QColor(255, 255, 255, 60), shadow=False)
            part = max(0.0, min(1.0, stars - i))
            if part > 0:
                p.save()
                p.setClipRect(QRectF(r.x(), r.y(), r.width() * part, r.height()))
                self._text(p, r, "★", f, QColor(255, 200, 70), shadow=False)
                p.restore()

    def _paint_score(self, p: QPainter, w: float, h: float) -> None:
        ses = self.session
        scores = ses.live_scores if ses is not None else []
        if not scores:
            return
        pad = w * 0.025
        size = h * 0.024
        step = QFontMetricsF(_font(size)).horizontalAdvance("★") * 1.05
        if len(scores) == 1:
            rating = scores[0][2]
            text = f"{rating.score:,}".replace(",", ".")
            self._text(p, QRectF(pad, h * 0.83, w * 0.3, h * 0.05), text, _font(h * 0.034), TEXT,
                       Qt.AlignLeft | Qt.AlignVCenter)
            self._stars(p, QPointF(pad + step * 2.5, h * 0.885), size, rating.stars)
            return
        # Varios micros: una fila por micro, con su color
        row = h * 0.045
        y0 = h * 0.9 - row * len(scores)
        f = _font(h * 0.026)
        for k, (i, name, rating) in enumerate(scores):
            y = y0 + k * row
            color = MIC_COLORS[i % len(MIC_COLORS)]
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawEllipse(QPointF(pad + h * 0.01, y + row / 2), h * 0.009, h * 0.009)
            label = f"{name or f'Micro {i + 1}'}  {rating.score:,}".replace(",", ".")
            self._text(p, QRectF(pad + h * 0.028, y, w * 0.3, row), label, f, TEXT, Qt.AlignLeft | Qt.AlignVCenter)

    def _paint_result(self, p: QPainter, w: float, h: float, y: float) -> float:
        """Nota final de la canción. Devuelve dónde acaba (para colocar lo de debajo)."""
        results = self.session.results if self.session is not None else []
        if not results:
            return y
        if len(results) > 1:
            return self._paint_results_table(p, w, h, y, results)
        res = results[0]
        r = res.rating
        who = f"{res.singer}: " if res.singer else ""
        self._text(p, QRectF(0, y, w, h * 0.05), f"{who}{r.label}", _font(h * 0.036), TEXT)
        self._text(p, QRectF(0, y + h * 0.05, w, h * 0.09), f"{r.score:,}".replace(",", "."),
                   _font(h * 0.08), ACCENT)
        self._stars(p, QPointF(w / 2, y + h * 0.17), h * 0.045, r.stars)
        extra = ""
        mine = res.personal_best
        if res.new_record and res.best is not None:
            extra = "¡Nuevo récord de la canción!"
        elif res.best is not None:
            best = res.best
            extra = f"Récord: {best.get('score', 0):,}".replace(",", ".") + (
                f" ({best['singer']})" if best.get("singer") else "")
        if res.singer and mine is not None and not res.new_record:
            mine_score = mine.get("score", 0)
            extra += ("  ·  " if extra else "") + (
                "¡Tu mejor nota en esta canción!" if r.score > mine_score
                else f"Tu récord: {mine_score:,}".replace(",", "."))
        if extra:
            self._text(p, QRectF(0, y + h * 0.215, w, h * 0.04), extra, _font(h * 0.026, False), MUTED)
        return y + h * 0.27

    def _paint_results_table(self, p: QPainter, w: float, h: float, y: float, results) -> float:
        """Duelo: la nota de cada micro, la mejor primero."""
        ranked = sorted(enumerate(results), key=lambda x: -x[1].rating.score)
        win = ranked[0][1]
        tie = len(ranked) > 1 and ranked[1][1].rating.score == win.rating.score
        title = "¡Empate!" if tie else f"¡Gana {win.singer}!"
        self._text(p, QRectF(0, y, w, h * 0.07), title, _font(h * 0.055), ACCENT)
        row = h * 0.075
        size = h * 0.03
        step = QFontMetricsF(_font(size)).horizontalAdvance("★") * 1.05
        for k, (i, res) in enumerate(ranked):
            yy = y + h * 0.09 + k * row
            color = MIC_COLORS[i % len(MIC_COLORS)]
            self._text(p, QRectF(w * 0.18, yy, w * 0.3, row), res.singer, _font(h * 0.04), color,
                       Qt.AlignLeft | Qt.AlignVCenter)
            self._text(p, QRectF(w * 0.42, yy, w * 0.17, row), f"{res.rating.score:,}".replace(",", "."),
                       _font(h * 0.045), TEXT, Qt.AlignRight | Qt.AlignVCenter)
            self._stars(p, QPointF(w * 0.62 + step * 2.5, yy + row / 2), size, res.rating.stars)
        return y + h * 0.09 + row * len(ranked) + h * 0.02

    # ---- avatares (0.13) ---------------------------------------------------------
    def _avatar(self, p: QPainter, center: QPointF, radius: float, name: str) -> bool:
        """Círculo con la foto o el emoji del perfil de `name`. False si no tiene perfil."""
        info = self.avatar_for(name) if name else None
        if not info:
            return False
        emoji, color, photo = info
        rect = QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2)
        p.save()
        p.setPen(QPen(QColor(255, 255, 255, 220), max(1.5, radius * 0.08)))
        p.setBrush(QColor(color))
        p.drawEllipse(rect)
        if isinstance(photo, QImage) and not photo.isNull():
            clip = QPainterPath()
            clip.addEllipse(rect.adjusted(2, 2, -2, -2))
            p.setClipPath(clip)
            p.drawImage(rect, photo)
        else:
            f = QFont()
            f.setFamilies(EMOJI_FAMILIES)
            f.setPixelSize(max(8, int(radius * 1.15)))
            p.setFont(f)
            p.setPen(TEXT)
            p.drawText(rect, Qt.AlignCenter, emoji)
        p.restore()
        return True

    def _name_line(self, p: QPainter, rect: QRectF, name: str, fallback: str, font: QFont) -> None:
        """Nombre en grande y centrado, con su avatar delante si tiene perfil."""
        text = name or fallback
        if not name or not self.avatar_for(name):
            self._text(p, rect, text, font, ACCENT)
            return
        fm = QFontMetricsF(font)
        r = fm.height() * 0.5
        tw = min(fm.horizontalAdvance(text), rect.width() * 0.8)
        total = r * 2 + r * 0.5 + tw
        x = rect.center().x() - total / 2
        self._avatar(p, QPointF(x + r, rect.center().y()), r, name)
        self._text(p, QRectF(x + r * 2.5, rect.y(), tw + 8, rect.height()), text, font, ACCENT,
                   Qt.AlignLeft | Qt.AlignVCenter)

    def _paint_header(self, p: QPainter, w: float, h: float) -> None:
        if self.duration > 0:
            self._bar(p, QRectF(0, 0, w, max(3, h * 0.005)), self.t / self.duration)
        pad = w * 0.025
        title_f, small_f = _font(h * 0.032), _font(h * 0.024, False)
        fm = QFontMetricsF(title_f)
        title = fm.elidedText(self.title, Qt.ElideRight, w * 0.55)
        self._text(p, QRectF(pad, h * 0.03, w * 0.6, fm.height()), title, title_f, TEXT,
                   Qt.AlignLeft | Qt.AlignVCenter)
        if self.artist:
            self._text(p, QRectF(pad, h * 0.03 + fm.height(), w * 0.6, fm.height()), self.artist, small_f,
                       MUTED, Qt.AlignLeft | Qt.AlignVCenter)
        right = f"{fmt_secs(self.t)} / {fmt_secs(self.duration)}"
        self._text(p, QRectF(w * 0.6, h * 0.03, w * 0.4 - pad, fm.height()), right, small_f, MUTED,
                   Qt.AlignRight | Qt.AlignVCenter)
        if self.tone_text or self.tone_status:
            f = _font(h * 0.022)
            text = self.tone_status or self.tone_text
            self._pill(p, QPointF(w / 2, h * 0.03 + fm.height() * 0.5), text, f,
                       QColor(70, 60, 180, 190) if not self.tone_status else QColor(0, 0, 0, 150), TEXT)
        if self.singer:
            f = _font(h * 0.026)
            tw = QFontMetricsF(f).horizontalAdvance(f"Canta: {self.singer}")
            rect = self._pill(p, QPointF(w - pad - tw / 2 - h * 0.02, h * 0.03 + fm.height() * 1.55),
                              f"Canta: {self.singer}", f, QColor(200, 70, 160, 200), TEXT)
            self._avatar(p, QPointF(rect.left() - rect.height() * 0.65, rect.center().y()),
                         rect.height() * 0.55, self.singer)

    # ---- modo fiesta: código QR ----------------------------------------------------
    def _paint_qr(self, p: QPainter, rect: QRectF) -> None:
        """Dibuja el QR (cuadrado) en `rect`, módulo a módulo, sobre blanco."""
        m = self.party_qr
        if not m:
            return
        n = len(m)
        cell = min(rect.width(), rect.height()) / n
        p.setPen(Qt.NoPen)
        p.setBrush(QR_CARD)
        p.drawRect(QRectF(rect.x(), rect.y(), cell * n, cell * n))
        p.setBrush(QR_DARK)
        for r, row in enumerate(m):
            for c, dark in enumerate(row):
                if dark:  # un poco más grande para que no queden rayas entre módulos
                    p.drawRect(QRectF(rect.x() + c * cell, rect.y() + r * cell, cell + 0.6, cell + 0.6))

    def _paint_qr_side(self, p: QPainter, w: float, h: float) -> float:
        """Tarjeta con el QR a la derecha. Devuelve el ancho que queda para el resto."""
        if self.party_qr is None:
            return w
        pad = w * 0.03
        size = min(h * 0.42, w * 0.26)
        cap_f, url_f = _font(h * 0.03), _font(h * 0.022, False)
        cap_h = QFontMetricsF(cap_f).height() * 1.3
        url_h = QFontMetricsF(url_f).height() * 1.5
        card_w = size + h * 0.04
        card = QRectF(w - pad - card_w, (h - (size + cap_h + url_h + h * 0.04)) / 2, card_w,
                      size + cap_h + url_h + h * 0.04)
        p.setPen(Qt.NoPen)
        p.setBrush(QR_CARD)
        p.drawRoundedRect(card, h * 0.02, h * 0.02)
        p.setFont(cap_f)
        p.setPen(QR_DARK)
        p.drawText(QRectF(card.x(), card.y() + h * 0.012, card.width(), cap_h), Qt.AlignCenter, "Apúntate a cantar")
        self._paint_qr(p, QRectF(card.x() + h * 0.02, card.y() + h * 0.012 + cap_h, size, size))
        p.setFont(url_f)
        p.setPen(QColor(90, 80, 110))
        # Por internet no hace falta enseñar la dirección; en la wifi sí ayuda (sin el código secreto)
        shown = ("Sin conectarse a la wifi" if self.party_url.startswith("https://")
                 else "Misma wifi · " + url_without_token(self.party_url))
        url = QFontMetricsF(url_f).elidedText(shown,
                                               Qt.ElideMiddle, card.width() - h * 0.02)
        p.drawText(QRectF(card.x(), card.y() + h * 0.012 + cap_h + size, card.width(), url_h), Qt.AlignCenter, url)
        return card.x() - pad

    def _paint_qr_corner(self, p: QPainter, w: float, h: float) -> None:
        """QR pequeño mientras se canta (arriba a la izquierda, bajo el título)."""
        size = h * 0.15
        x, y = w * 0.025, h * 0.13
        p.setPen(Qt.NoPen)
        p.setBrush(QR_CARD)
        p.drawRoundedRect(QRectF(x - h * 0.008, y - h * 0.008, size + h * 0.016, size + h * 0.016), h * 0.01, h * 0.01)
        self._paint_qr(p, QRectF(x, y, size, size))

    def _paint_bgm(self, p: QPainter, w: float, h: float) -> None:
        if self.bgm_title:
            self._text(p, QRectF(w * 0.1, h * 0.92, w * 0.8, h * 0.04), f"♪  {self.bgm_title}",
                       _font(h * 0.022, False), MUTED)

    def _paint_idle(self, p: QPainter, w: float, h: float) -> None:
        self._text(p, QRectF(0, h * 0.14, w, h * 0.12), "Karaoke IA", _font(h * 0.09), ACCENT)
        sub = ("Escanea el código con el móvil y apúntate a cantar" if self.party_qr is not None
               else "Elige una canción y pulsa «Cantar»")
        self._text(p, QRectF(0, h * 0.27, w, h * 0.06), sub, _font(h * 0.035, False), MUTED)
        if self.upcoming and self.party_qr is not None:
            singer, song = self.upcoming[0]
            self._text(p, QRectF(0, h * 0.38, w, h * 0.05), "Siguiente", _font(h * 0.032, False), MUTED)
            self._name_line(p, QRectF(0, h * 0.43, w, h * 0.1), singer, song, _font(h * 0.075))
            if singer:
                self._text(p, QRectF(0, h * 0.53, w, h * 0.06), song, _font(h * 0.04), TEXT)
            f = _font(h * 0.027, False)
            for i, (who, title) in enumerate(self.upcoming[1:4]):
                line = f"{i + 2}.  {who + ' · ' if who else ''}{title}"
                self._text(p, QRectF(0, h * (0.63 + i * 0.05), w, h * 0.045), line, f, MUTED)
            self._text(p, QRectF(0, h * 0.84, w, h * 0.05), "Pulsa N para empezar",
                       _font(h * 0.028, False), TEXT)
        elif self.upcoming:
            self._text(p, QRectF(0, h * 0.45, w, h * 0.05), "Próximos turnos", _font(h * 0.032), TEXT)
            f = _font(h * 0.03, False)
            for i, (singer, song) in enumerate(self.upcoming[:5]):
                line = f"{i + 1}.  {singer + ' · ' if singer else ''}{song}"
                self._text(p, QRectF(0, h * (0.52 + i * 0.055), w, h * 0.05), line, f, MUTED)
            self._text(p, QRectF(0, h * 0.84, w, h * 0.05), "Pulsa N para empezar el primer turno",
                       _font(h * 0.028, False), TEXT)

    def _paint_message(self, p: QPainter, w: float, h: float, big: str, small: str) -> None:
        self._text(p, QRectF(0, h * 0.4, w, h * 0.1), big, _font(h * 0.06), TEXT)
        self._text(p, QRectF(0, h * 0.52, w, h * 0.06), small, _font(h * 0.032, False), MUTED)

    def _paint_intro(self, p: QPainter, w: float, h: float, st: ScreenState) -> None:
        title_f = _font(h * 0.08 * min(1.0, self.text_scale + 0.1))
        fm = QFontMetricsF(title_f)
        title = fm.elidedText(self.title, Qt.ElideRight, w * 0.9)
        self._text(p, QRectF(0, h * 0.3, w, h * 0.12), title, title_f, TEXT)
        if self.artist:
            self._text(p, QRectF(0, h * 0.42, w, h * 0.07), self.artist, _font(h * 0.045, False), MUTED)
        if self.singer:
            rect = self._pill(p, QPointF(w / 2, h * 0.56), f"Canta: {self.singer}", _font(h * 0.036),
                              ACCENT_DARK, TEXT)
            self._avatar(p, QPointF(rect.left() - rect.height() * 0.75, rect.center().y()),
                         rect.height() * 0.62, self.singer)
        left = st.gap_left or 0
        first = self.timeline.first_start if self.timeline else None
        self._text(p, QRectF(0, h * 0.64, w, h * 0.05), f"La letra empieza en {int(left) + 1} s",
                   _font(h * 0.03, False), MUTED)
        if first:
            self._bar(p, QRectF(w * 0.35, h * 0.71, w * 0.3, h * 0.008), 1 - left / max(0.01, first))
        if st.next_line is not None and self.timeline:
            self._paint_line(p, w, h * 0.82, st.next_line, None, small=True)

    def _paint_instrumental(self, p: QPainter, w: float, h: float, st: ScreenState) -> None:
        self._text(p, QRectF(0, h * 0.36, w, h * 0.1), "♪   Instrumental   ♪", _font(h * 0.06), MUTED)
        self._bar(p, QRectF(w * 0.3, h * 0.5, w * 0.4, h * 0.012), st.gap_progress or 0)
        self._text(p, QRectF(0, h * 0.54, w, h * 0.05), f"La letra vuelve en {int(st.gap_left or 0)} s",
                   _font(h * 0.03, False), MUTED)
        if st.next_line is not None:
            self._paint_line(p, w, h * 0.74, st.next_line, None, small=True)

    def _paint_lines(self, p: QPainter, w: float, h: float, st: ScreenState) -> None:
        ys = self.lyric_style.line_ys(h)
        for slot, index in enumerate(st.slots):
            if index is None:
                continue
            active = index == st.active
            self._paint_line(p, w, ys[slot], index, self.t if active else None)
            if active and st.countdown is not None:
                self._paint_countdown(p, w, ys[slot], st.countdown)
        if self.skip_hint:
            self._paint_skip_hint(p, w, h)

    def _line_font(self, w: float, h: float, text: str, small: bool) -> QFont:
        st = self.lyric_style
        px = h * (0.05 if small else 0.075) * self.text_scale
        font = _font(px, st.bold, st.font)
        width = QFontMetricsF(font).horizontalAdvance(text)
        limit = w * (0.92 if st.halign == "centro" else 1 - 2 * SIDE_PAD)
        if width > limit:  # la línea no cabe: se encoge hasta que quepa
            font = _font(px * limit / width, st.bold, st.font)
        return font

    def _text_path(self, text: str, font: QFont) -> QPainterPath:
        """Contorno de una línea (con la línea base en y = 0). Se guarda: dibujarlo es rápido,
        calcularlo no tanto, y la misma línea se pinta unas 60 veces por segundo."""
        key = (text, font.family(), font.pixelSize(), font.weight())
        path = self._paths.get(key)
        if path is None:
            if len(self._paths) > 48:
                self._paths.clear()
            path = QPainterPath()
            path.addText(0, 0, font, text)
            self._paths[key] = path
        return path

    def _paint_skip_hint(self, p: QPainter, w: float, h: float) -> None:
        self.skip_rect = self._pill(p, QPointF(w / 2, h * 0.92), f"⏭  {self.skip_hint}  ·  S",
                                    _font(h * 0.022), QColor(0, 0, 0, 160), TEXT)

    def skip_hit(self, pos) -> bool:
        """¿Está `pos` (coordenadas del lienzo) sobre el botón de saltar?"""
        r = self.skip_rect
        return bool(self.skip_hint) and r is not None and r.adjusted(-8, -8, 8, 8).contains(QPointF(pos))

    def mouseMoveEvent(self, event):
        if self.skip_hit(event.position()):
            self.setCursor(Qt.PointingHandCursor)
        else:
            self.unsetCursor()  # el de la ventana (que se esconde solo a los 3 s)
        super().mouseMoveEvent(event)

    def _paint_line(self, p: QPainter, w: float, y: float, index: int, t: float | None, small: bool = False) -> None:
        tl = self.timeline
        st = self.lyric_style
        line = tl.lines[index]
        sep = "" if self.language in CHAR_LANGUAGES else " "
        words = [wd.text for wd in line.words] or [line.text]
        if st.uppercase:
            words = [wd.upper() for wd in words]
        text = sep.join(words)
        font = self._line_font(w, self.height(), text, small)
        fm = QFontMetricsF(font)
        tw = fm.horizontalAdvance(text)
        x0 = st.line_x(w, tw)
        rect = QRectF(x0 - 4, y - fm.height() / 2, tw + 8, fm.height())
        base = QColor(st.text)
        if t is None:
            base.setAlpha(165 if not small else 120)
        sung = QColor(st.sung)
        fill_x = self._fill_x(tl, index, t, words, text, sep, fm) if t is not None else 0.0
        if st.outline > 0:
            self._paint_outlined(p, text, font, fm, x0, y, base, sung, fill_x)
            return
        align = Qt.AlignLeft | Qt.AlignVCenter
        img, ix, iy = self._text_image(rect, text, font, base, align, bool(st.shadow))
        p.drawImage(QPointF(ix, iy), img)
        if fill_x <= 0:
            return
        p.save()
        p.setClipRect(QRectF(rect.x(), rect.y() - 4, fill_x + 4, rect.height() + 8))
        img, ix, iy = self._text_image(rect, text, font, sung, align, False)
        p.drawImage(QPointF(ix, iy), img)
        p.restore()

    def _fill_x(self, tl: Timeline, index: int, t: float, words: list, text: str, sep: str,
                fm: QFontMetricsF) -> float:
        # Hasta dónde llega el relleno: palabra a palabra, avanzando dentro de la palabra que suena
        fills = tl.fill(index, t)
        fill_x = 0.0
        offset = 0
        for i, word in enumerate(words):
            start_x = fm.horizontalAdvance(text[:offset])
            ww = fm.horizontalAdvance(word)
            frac = fills[i] if i < len(fills) else 0.0
            if frac <= 0:
                break
            fill_x = start_x + ww * frac
            offset += len(word) + len(sep)
        return fill_x

    def _paint_outlined(self, p: QPainter, text: str, font: QFont, fm: QFontMetricsF, x0: float, y: float,
                        base: QColor, sung: QColor, fill_x: float) -> None:
        """Letra con contorno: el trazo va por fuera y el relleno encima."""
        st = self.lyric_style
        px = font.pixelSize()
        baseline = y - fm.height() / 2 + fm.ascent()
        outline = QColor(st.outline_color)
        outline.setAlpha(base.alpha())
        stroke = max(1.0, 2 * st.outline * px)
        off = max(1.5, px / 22) if st.shadow else 0.0
        # Rellenar y perfilar el contorno de letras tan grandes cuesta varios ms: se hace una vez
        # en una imagen (letra base y letra cantada) y en cada fotograma solo se copia.
        base_img, sung_img, ix, iy = self._outlined_images(text, font, x0, baseline, base, sung, outline,
                                                           stroke, off)
        p.drawImage(QPointF(ix, iy), base_img)
        if fill_x > 0:
            p.save()
            p.setClipRect(QRectF(x0 - 4, baseline - fm.ascent() - 4, fill_x + 4, fm.height() + 8))
            p.drawImage(QPointF(ix, iy), sung_img)
            p.restore()

    def _outlined_images(self, text: str, font: QFont, x0: float, baseline: float, base: QColor, sung: QColor,
                         outline: QColor, stroke: float, off: float):
        dpr = max(1.0, self.devicePixelRatioF())
        path = self._text_path(text, font)
        box = path.boundingRect().adjusted(-stroke, -stroke, stroke + off, stroke + off * 1.3)
        gx, gy = x0 + box.x(), baseline + box.y()
        ix, iy = math.floor(gx * dpr) / dpr, math.floor(gy * dpr) / dpr
        fx, fy = gx - ix, gy - iy
        key = ("contorno", text, font.key(), base.rgba(), sung.rgba(), outline.rgba(), round(stroke, 2),
               round(off, 2), round(fx * dpr * 4), round(fy * dpr * 4), dpr)
        cache = self.__dict__.setdefault("_text_cache", {})
        hit = cache.pop(key, None)
        if hit is None:
            wpx = max(1, int(math.ceil((box.width() + fx + 1) * dpr)))
            hpx = max(1, int(math.ceil((box.height() + fy + 1) * dpr)))
            imgs = []
            for which in ("base", "sung"):
                img = QImage(wpx, hpx, QImage.Format_ARGB32_Premultiplied)
                img.setDevicePixelRatio(dpr)
                img.fill(0)
                q = QPainter(img)
                q.setRenderHint(QPainter.Antialiasing)
                q.translate(fx - box.x(), fy - box.y())
                if which == "base":
                    if off:
                        q.fillPath(path.translated(off, off * 1.3), SHADOW)
                    q.strokePath(path, QPen(outline, stroke, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                    q.fillPath(path, base)
                else:
                    q.fillPath(path, sung)
                q.end()
                imgs.append(img)
            hit = tuple(imgs)
            while len(cache) >= self._TEXT_CACHE_MAX:
                cache.pop(next(iter(cache)))
        cache[key] = hit
        return hit[0], hit[1], ix, iy

    def _paint_countdown(self, p: QPainter, w: float, y: float, left: float) -> None:
        """Tres puntos que se van apagando: 3, 2, 1… ¡a cantar!"""
        h = self.height()
        r = h * 0.014
        gap = r * 3.2
        lit = min(3, int(left) + 1)
        cy = y - h * 0.075 * self.text_scale
        mid = {"izquierda": w * SIDE_PAD + gap, "derecha": w * (1 - SIDE_PAD) - gap}.get(self.lyric_style.halign, w / 2)
        for i in range(3):
            cx = mid + (i - 1) * gap
            on = i < lit
            p.setPen(Qt.NoPen)
            p.setBrush(ACCENT if on else QColor(255, 255, 255, 50))
            p.drawEllipse(QPointF(cx, cy), r, r)

    def _paint_next_badge(self, p: QPainter, w: float, h: float) -> None:
        if not self.next_turn or self.finished or not self.timeline:
            return
        left = self.timeline.time_to_end(self.t)
        st = self.state
        if left is None or left > 30 and not (st and st.phase == OUTRO):
            return
        singer, song = self.next_turn
        text = f"Después: {singer + ' · ' if singer else ''}{song}"
        f = _font(h * 0.024)
        fm = QFontMetricsF(f)
        text = fm.elidedText(text, Qt.ElideRight, w * 0.5)
        tw = fm.horizontalAdvance(text)
        self._pill(p, QPointF(w - w * 0.025 - tw / 2 - fm.height() * 0.6, h * 0.86), text, f,
                   QColor(0, 0, 0, 140), TEXT)

    def _paint_finished(self, p: QPainter, w: float, h: float) -> None:
        if self.session is not None and self.session.results:
            if not self.next_turn:
                y = self._paint_result(p, w, h, h * 0.27)
                self._text(p, QRectF(0, y + h * 0.04, w, h * 0.05),
                           "Escanea el código y apúntate para seguir cantando" if self.party_qr is not None
                           else "Añade canciones a los turnos para seguir cantando", _font(h * 0.03, False), MUTED)
                return
            self._paint_result(p, w, h, h * 0.13)
            if self.next_turn:
                singer, song = self.next_turn
                self._text(p, QRectF(0, h * 0.45, w, h * 0.05), "Siguiente", _font(h * 0.03, False), MUTED)
                self._name_line(p, QRectF(0, h * 0.5, w, h * 0.09), singer, "Siguiente canción", _font(h * 0.07))
                self._text(p, QRectF(0, h * 0.6, w, h * 0.06), song, _font(h * 0.04), TEXT)
                if self.next_in is not None:
                    self._text(p, QRectF(0, h * 0.68, w, h * 0.05),
                               f"Empieza en {int(self.next_in) + 1} s · N para empezar ya · Esc para parar",
                               _font(h * 0.026, False), MUTED)
                    self._bar(p, QRectF(w * 0.35, h * 0.745, w * 0.3, h * 0.008),
                              1 - self.next_in / NEXT_TURN_DELAY)
            return
        if self.next_turn:
            singer, song = self.next_turn
            self._text(p, QRectF(0, h * 0.28, w, h * 0.06), "Siguiente", _font(h * 0.036, False), MUTED)
            self._name_line(p, QRectF(0, h * 0.36, w, h * 0.12), singer, "Siguiente canción", _font(h * 0.09))
            self._text(p, QRectF(0, h * 0.49, w, h * 0.07), song, _font(h * 0.045), TEXT)
            if self.next_in is not None:
                self._text(p, QRectF(0, h * 0.62, w, h * 0.05),
                           f"Empieza en {int(self.next_in) + 1} s · N para empezar ya · Esc para parar",
                           _font(h * 0.028, False), MUTED)
                self._bar(p, QRectF(w * 0.35, h * 0.69, w * 0.3, h * 0.008),
                          1 - self.next_in / NEXT_TURN_DELAY)
            else:
                self._text(p, QRectF(0, h * 0.62, w, h * 0.05), "Pulsa N para empezar",
                           _font(h * 0.028, False), MUTED)
        else:
            self._text(p, QRectF(0, h * 0.38, w, h * 0.1), "¡Bravo!", _font(h * 0.09), ACCENT)
            self._text(p, QRectF(0, h * 0.5, w, h * 0.06),
                       "Escanea el código y apúntate para seguir cantando" if self.party_qr is not None
                       else "Añade canciones a los turnos para seguir cantando",
                       _font(h * 0.032, False), MUTED)


class KaraokeWindow(QWidget):
    """Ventana de karaoke. `host` es la ventana principal (reproductor, turnos y mezclador)."""

    closed = Signal()

    def __init__(self, host, parent=None):
        super().__init__(parent, Qt.Window)
        self.host = host
        self.setWindowTitle("Karaoke IA · Pantalla de karaoke")
        self.resize(1280, 720)
        self.setMinimumSize(640, 360)
        self.setFocusPolicy(Qt.StrongFocus)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.canvas = KaraokeCanvas(self)
        self.canvas.setContextMenuPolicy(Qt.CustomContextMenu)
        self.canvas.customContextMenuRequested.connect(self._menu)
        layout.addWidget(self.canvas, 1)

        self.mixer_frame = QFrame()
        self.mixer_frame.setObjectName("karaokeMixer")
        mv = QVBoxLayout(self.mixer_frame)
        mv.setContentsMargins(8, 4, 8, 4)
        self.mixer = MixerPanel(host.player, host.settings, compact=True)
        self.mixer.changed.connect(lambda: host.mixer_changed(self.mixer))
        mv.addWidget(self.mixer)
        self.mixer_frame.hide()
        layout.addWidget(self.mixer_frame)

        self.canvas.text_scale = float(host.settings.karaoke_text_size or 1.0)
        self.canvas.lyric_style = LyricStyle.from_dict(getattr(host.settings, "lyrics_style", None))
        avatar = getattr(host, "avatar", None)
        if callable(avatar):
            self.canvas.avatar_for = avatar
        self._style_dialog = None
        self._song_id: int | None = None
        self._lyrics_key = None
        self._labels: dict[int, str] = {}
        self.timeline: Timeline | None = None
        self._next_deadline: float | None = None
        self._last_mouse = time.monotonic()
        self._opened = time.monotonic()

        self.video = VideoBackground(host.settings)
        self._song = None
        self._song_checked = 0.0

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.tick)

    # ---- abrir, cerrar, pantallas ----------------------------------------
    def open(self) -> None:
        """Muestra la ventana; con dos pantallas, a pantalla completa en la que no tiene la app."""
        if not self.isVisible():
            screen = self._target_screen()
            if screen is not None and screen is not self.host.screen():
                self.setGeometry(screen.availableGeometry())
                self.showFullScreen()
            else:
                self.show()
        self.raise_()
        self.activateWindow()
        self._opened = time.monotonic()
        self.timer.start()
        self.tick()

    def _target_screen(self):
        screens = QGuiApplication.screens()
        saved = self.host.settings.karaoke_screen
        for s in screens:
            if saved and s.name() == saved:
                return s
        main = self.host.screen()
        others = [s for s in screens if s is not main]
        return others[0] if others else main

    def move_to_next_screen(self) -> None:
        screens = QGuiApplication.screens()
        if len(screens) < 2:
            self.show_osd("Solo hay una pantalla conectada")
            return
        cur = self.screen()
        nxt = screens[(screens.index(cur) + 1) % len(screens)] if cur in screens else screens[0]
        if self.isFullScreen():
            self.showNormal()
        self.setGeometry(nxt.availableGeometry())
        self.showFullScreen()
        self.host.settings.karaoke_screen = nxt.name()
        self.host.settings.save()
        self.show_osd(f"Pantalla: {nxt.name()}")

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()
        self.host.settings.karaoke_screen = self.screen().name() if self.screen() else ""
        self.host.settings.save()

    def closeEvent(self, event):
        self.timer.stop()
        self.video.reset()  # se vuelve a elegir al abrir otra vez
        self._next_deadline = None
        self.setCursor(Qt.ArrowCursor)
        self.closed.emit()
        super().closeEvent(event)

    # ---- mensajes en pantalla ------------------------------------------------
    def show_osd(self, text: str, seconds: float = 1.6) -> None:
        self.canvas.osd = text
        self.canvas.osd_until = time.monotonic() + seconds
        self.canvas.update()

    # ---- cada fotograma ------------------------------------------------------
    def _refresh_song(self) -> None:
        song = self.host.loaded_song()
        sid = song.id if song else None
        key = (sid, self.host.lyrics_version)
        if key == self._lyrics_key:
            return
        self._lyrics_key = key
        self._labels = {}
        if sid != self._song_id:
            self._song_id = sid
            self._next_deadline = None
        c = self.canvas
        c.has_song = song is not None
        if song is None:
            self.timeline = c.timeline = None
            return
        lyrics = song.load_lyrics()
        self.timeline = c.timeline = Timeline(lyrics)
        c.title = song.title
        c.artist = song.artist or ""
        c.language = (lyrics.language if lyrics else "") or song.language or ""
        self.mixer.set_available(self.host.player.tracks.keys())
        self.mixer.sync_from_player()

    def _label(self, song_id: int) -> str:
        """Nombre de la canción (guardado para no consultar la biblioteca 60 veces por segundo)."""
        if len(self._labels) > 200:
            self._labels.clear()
        if song_id not in self._labels:
            self._labels[song_id] = self.host.song_label(song_id)
        return self._labels[song_id]

    def tick(self) -> None:
        self._refresh_song()
        host, c = self.host, self.canvas
        player = host.player
        c.singer = host.now_singer if c.has_song else ""
        nxt = host.turns.peek()
        c.next_turn = (nxt.singer, self._label(nxt.song_id)) if nxt else None
        c.upcoming = [(t.singer, self._label(t.song_id)) for t in host.turns.turns[:5]]
        c.t = player.heard_time
        c.duration = player.duration
        self._update_background(c)
        c.paused = not player.playing
        c.finished = bool(player.length) and player.position >= player.length and not player.playing
        c.state = self.timeline.state(c.t) if self.timeline else None
        c.skip_hint = (self.timeline.skip_label(c.t, c.duration)
                       if self.timeline and player.playing and not c.finished else "")
        if not c.skip_hint and c.testAttribute(Qt.WA_SetCursor):
            c.unsetCursor()  # el botón de saltar ya no está: deja que el cursor se esconda
        ses = getattr(host, "singing", None)
        if ses is not None:
            ses.update()
        c.session = ses
        c.mic_on = player.mic_enabled
        c.music_volume = player.master
        c.mic_volume = player.mic_volume
        if player.mic_enabled and player.mics and player.mics[0].chain is not None:
            ch = player.mics[0].chain
            level = max((m.chain.level for m in player.mics if m.chain is not None), default=0.0)
            c.mic_meter.update(level, ch.raw_level, ch.gate_open)
        c.show_guide = bool(host.settings.pitch_guide)
        party = getattr(host, "party_qr", None)
        c.party_qr, c.party_url = (party() if callable(party) else (None, ""))
        bgm = getattr(host, "bgm", None)
        c.bgm_title = bgm.title if bgm is not None and host.player.bgm is not None else ""
        # Al acabar la canción: cuenta atrás y siguiente turno
        if c.finished and nxt is not None:
            if self._next_deadline is None:
                self._next_deadline = time.monotonic() + NEXT_TURN_DELAY
            c.next_in = max(0.0, self._next_deadline - time.monotonic())
            if c.next_in <= 0:
                self._next_deadline = None
                host.start_next_turn()
        else:
            if not c.finished:
                self._next_deadline = None
            c.next_in = None
        idle = time.monotonic() - max(self._last_mouse, self._opened)
        c.show_hints = idle < 4.0 or not c.has_song
        if self.isFullScreen():
            self.setCursor(Qt.BlankCursor if idle > 3.0 and not self.mixer_frame.isVisible() else Qt.ArrowCursor)
        if self.mixer_frame.isVisible():
            self.mixer.update_meters()
        c.update()

    def _update_background(self, c: KaraokeCanvas) -> None:
        now = time.monotonic()
        if now - self._song_checked > 0.5:  # la ficha puede cambiar (vídeo, sincronía)
            self._song_checked = now
            self._song = self.host.loaded_song()
            self.video.set_song(self._song)
        song = self._song
        offset = float(song.video_offset or 0.0) if song is not None else 0.0
        c.video_image = self.video.frame(c.t, offset)
        c.video_dim = float(self.host.settings.video_dim)
        c.level = self.host.player.master_level if self.host.player.playing else 0.0
        player = self.host.player
        c.tone_text = "" if transform.is_neutral(player.tempo, player.semitones) else \
            transform.describe(player.tempo, player.semitones)
        c.tone_status = self.host.tone_status() if hasattr(self.host, "tone_status") else ""

    # ---- ratón y teclado -----------------------------------------------------
    def mouseMoveEvent(self, event):
        self._last_mouse = time.monotonic()
        super().mouseMoveEvent(event)

    def event(self, ev):
        if ev.type() in (ev.Type.HoverMove, ev.Type.MouseMove):
            self._last_mouse = time.monotonic()
        return super().event(ev)

    def _on_skip_button(self, event) -> bool:
        c = self.canvas
        pos = c.mapFrom(self, event.position().toPoint())
        return event.button() == Qt.LeftButton and c.skip_hit(pos)

    def mousePressEvent(self, event):
        if self._on_skip_button(event):  # el botón «Saltar la intro» de abajo
            self.skip()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._on_skip_button(event):  # dos clics seguidos en el botón no cambian la pantalla completa
            event.accept()
            return
        self.toggle_fullscreen()

    def _actions(self) -> list:
        h = self.host
        return [
            ("Pausa / seguir", "Espacio", h.toggle_play),
            ("Voz guía sí / no", "G", self.toggle_guide),
            ("Mezclador", "M", self.toggle_mixer),
            ("Micrófono sí / no", "Ctrl+M", self.toggle_mic),
            ("Subir el micro", "Re Pág", lambda: self.change_mic(+0.05)),
            ("Bajar el micro", "Av Pág", lambda: self.change_mic(-0.05)),
            ("Subir la música", "↑", lambda: self.change_master(+0.05)),
            ("Bajar la música", "↓", lambda: self.change_master(-0.05)),
            ("Siguiente efecto del micrófono", "E", self.next_effect),
            ("Guía de tono sí / no", "T", self.toggle_pitch_guide),
            ("Siguiente turno", "N", self.next_turn),
            ("Código QR durante la canción", "Q", self.toggle_qr),
            ("Música entre turnos sí / no", "Ctrl+B", self.toggle_bgm),
            ("Siguiente tema de la música entre turnos", "Mayús+B", self.skip_bgm),
            ("Volver al principio", "Inicio", lambda: h.seek_to(0)),
            None,
            ("Oírte por los altavoces sí / no", "R", self.toggle_monitor),
            ("Saltar la intro, la parte instrumental o el final", "S", self.skip),
            ("Volver a cantar esta línea", "L", self.repeat_line),
            ("Línea anterior", "Mayús+←", lambda: self.step_line(-1)),
            ("Línea siguiente", "Mayús+→", lambda: self.step_line(+1)),
            None,
            ("Subir medio tono", "Ctrl+↑", lambda: self.change_tone(0, +1)),
            ("Bajar medio tono", "Ctrl+↓", lambda: self.change_tone(0, -1)),
            ("Más deprisa", "Ctrl+→", lambda: self.change_tone(+1, 0)),
            ("Más despacio", "Ctrl+←", lambda: self.change_tone(-1, 0)),
            ("Tono y velocidad originales", "Ctrl+0", self.reset_tone),
            None,
            ("Vídeo sí / no", "V", self.toggle_video),
            ("Otro vídeo de fondo", "B", self.next_background),
            ("Adelantar el vídeo 0,1 s", "]", lambda: self.nudge_video(+0.1)),
            ("Retrasar el vídeo 0,1 s", "[", lambda: self.nudge_video(-0.1)),
            None,
            ("Pantalla completa", "F11", self.toggle_fullscreen),
            ("Llevar a la otra pantalla", "P", self.move_to_next_screen),
            ("Letra más grande", "Ctrl++", lambda: self.change_text_size(+0.1)),
            ("Letra más pequeña", "Ctrl+-", lambda: self.change_text_size(-0.1)),
            ("Aspecto de la letra…", "A", self.edit_style),
            None,
            ("Cerrar la pantalla de karaoke", "", self.close),
        ]

    def _menu(self, pos) -> None:
        menu = QMenu(self)
        for item in self._actions():
            if item is None:
                menu.addSeparator()
                continue
            text, key, slot = item
            act = QAction(f"{text}\t{key}" if key else text, menu)
            act.triggered.connect(slot)
            menu.addAction(act)
        menu.exec(self.canvas.mapToGlobal(pos))

    def keyPressEvent(self, event):
        key, mods = event.key(), event.modifiers()
        h = self.host
        ctrl = bool(mods & Qt.ControlModifier)
        if key == Qt.Key_Space:
            h.toggle_play()
        elif key == Qt.Key_G:
            self.toggle_guide()
        elif ctrl and key in (Qt.Key_Plus, Qt.Key_Equal):
            self.change_text_size(+0.1)
        elif ctrl and key == Qt.Key_Minus:
            self.change_text_size(-0.1)
        elif key in (Qt.Key_Plus, Qt.Key_Equal):
            self.change_guide(+0.05)
        elif key == Qt.Key_Minus:
            self.change_guide(-0.05)
        elif ctrl and key == Qt.Key_Up:
            self.change_tone(0, +1)
        elif ctrl and key == Qt.Key_Down:
            self.change_tone(0, -1)
        elif ctrl and key == Qt.Key_Right:
            self.change_tone(+1, 0)
        elif ctrl and key == Qt.Key_Left:
            self.change_tone(-1, 0)
        elif ctrl and key == Qt.Key_0:
            self.reset_tone()
        elif key == Qt.Key_V:
            self.toggle_video()
        elif ctrl and key == Qt.Key_B:
            self.toggle_bgm()
        elif key == Qt.Key_B and mods & Qt.ShiftModifier:
            self.skip_bgm()
        elif key == Qt.Key_Q:
            self.toggle_qr()
        elif key == Qt.Key_B:
            self.next_background()
        elif key == Qt.Key_BracketRight:
            self.nudge_video(+0.1)
        elif key == Qt.Key_BracketLeft:
            self.nudge_video(-0.1)
        elif key == Qt.Key_PageUp:
            self.change_mic(+0.05)
        elif key == Qt.Key_PageDown:
            self.change_mic(-0.05)
        elif key == Qt.Key_Up:
            self.change_master(+0.05)
        elif key == Qt.Key_Down:
            self.change_master(-0.05)
        elif key == Qt.Key_Left and mods & Qt.ShiftModifier:
            self.step_line(-1)
        elif key == Qt.Key_Right and mods & Qt.ShiftModifier:
            self.step_line(+1)
        elif key == Qt.Key_Left:
            h.seek_to(h.player.time - 5)
        elif key == Qt.Key_Right:
            h.seek_to(h.player.time + 5)
        elif key == Qt.Key_R:
            self.toggle_monitor()
        elif key == Qt.Key_S:
            self.skip()
        elif key == Qt.Key_L:
            self.repeat_line()
        elif key == Qt.Key_A:
            self.edit_style()
        elif key == Qt.Key_Home:
            h.seek_to(0)
        elif ctrl and key == Qt.Key_M:
            self.toggle_mic()
        elif key == Qt.Key_M:
            self.toggle_mixer()
        elif key == Qt.Key_T:
            self.toggle_pitch_guide()
        elif key == Qt.Key_E:
            self.next_effect()
        elif key == Qt.Key_N:
            self.next_turn()
        elif key in (Qt.Key_F11, Qt.Key_F):
            self.toggle_fullscreen()
        elif key == Qt.Key_P:
            self.move_to_next_screen()
        elif key == Qt.Key_Escape:
            if self._next_deadline is not None:
                self._next_deadline = None
                self.canvas.next_in = None
                self.show_osd("Siguiente turno en espera: pulsa N para empezar")
            elif self.isFullScreen():
                self.showNormal()
            else:
                self.close()
        else:
            super().keyPressEvent(event)
            return
        self._last_mouse = time.monotonic()
        self.tick()

    # ---- acciones ------------------------------------------------------------
    def next_turn(self) -> None:
        if self.host.turns.peek() is None:
            self.show_osd("No hay más turnos")
            return
        self._next_deadline = None
        self.host.start_next_turn()

    def toggle_qr(self) -> None:
        if self.canvas.party_qr is None:
            self.show_osd("Activa el modo fiesta en Turnos para ver el código QR")
            return
        self.canvas.qr_in_song = not self.canvas.qr_in_song
        self.show_osd("Código QR durante la canción: " + ("sí" if self.canvas.qr_in_song else "no"))

    def toggle_bgm(self) -> None:
        s = self.host.settings
        s.bgm_enabled = not s.bgm_enabled
        s.save()
        self.show_osd("Música entre turnos: " + ("sí" if s.bgm_enabled else "no"))

    def skip_bgm(self) -> None:
        bgm = getattr(self.host, "bgm", None)
        if bgm is not None and self.host.player.bgm is not None:
            bgm.skip()
            self.show_osd("Siguiente tema")

    def toggle_guide(self) -> None:
        p = self.host.player
        if "vocals" not in p.tracks:
            self.show_osd("Esta canción no tiene las pistas separadas")
            return
        p.set_mute("vocals", not p.mutes.get("vocals", False))
        self.host.mixer_changed(None)
        self.show_osd("Voz guía apagada" if p.mutes.get("vocals") else
                      f"Voz guía al {int(round(p.gains.get('vocals', 1.0) * 100))} %")

    def change_guide(self, delta: float) -> None:
        p = self.host.player
        if "vocals" not in p.tracks:
            self.show_osd("Esta canción no tiene las pistas separadas")
            return
        gain = max(0.0, min(1.5, round(p.gains.get("vocals", 1.0) + delta, 2)))
        p.set_gain("vocals", gain)
        p.set_mute("vocals", False)
        self.host.mixer_changed(None)
        self.show_osd(f"Voz guía al {int(round(gain * 100))} %")

    def change_master(self, delta: float) -> None:
        """Volumen de la música (los micros no cambian)."""
        self.host.change_music_volume(delta)
        self._show_volumes("music")

    def change_mic(self, delta: float) -> None:
        """Volumen de los micros (no hace falta que estén encendidos para dejarlo preparado)."""
        self.host.change_mic_volume(delta)
        self._show_volumes("mic")

    def _show_volumes(self, focus: str) -> None:
        c = self.canvas
        c.music_volume = self.host.player.master
        c.mic_volume = self.host.player.mic_volume
        c.volume_focus = focus
        c.volume_until = time.monotonic() + VOLUME_OSD_S
        c.osd_until = 0.0
        c.update()

    def wheelEvent(self, event):
        """Rueda: volumen del micro; con Mayús (o rueda horizontal), el de la música."""
        d = event.angleDelta()
        steps = (d.y() or d.x()) / 120.0
        if not steps:
            return
        music = bool(event.modifiers() & Qt.ShiftModifier) or (d.x() and not d.y())
        delta = round(0.05 * steps, 2)
        if music:
            self.change_master(delta)
        else:
            self.change_mic(delta)
        self._last_mouse = time.monotonic()
        event.accept()

    def change_text_size(self, delta: float) -> None:
        s = max(0.6, min(1.8, round(self.canvas.text_scale + delta, 2)))
        self.canvas.text_scale = s
        self.host.settings.karaoke_text_size = s
        self.host.settings.save()
        self.show_osd(f"Tamaño de la letra {int(round(s * 100))} %")

    def toggle_mic(self) -> None:
        on = self.host.set_mic_enabled(not self.host.player.mic_enabled)
        err = self.host.player.mic_error
        self.show_osd(err if err else ("Micrófono activado" if on else "Micrófono apagado"), 3.0 if err else 1.6)

    def next_effect(self) -> None:
        name = self.host.cycle_mic_preset()
        self.show_osd(f"Efecto del micro: {name}")

    def toggle_pitch_guide(self) -> None:
        s = self.host.settings
        s.pitch_guide = not s.pitch_guide
        s.save()
        self.show_osd("Guía de tono activada" if s.pitch_guide else "Guía de tono oculta")

    # ---- tono, velocidad y vídeo (fase 5) ------------------------------------------
    def change_tone(self, tempo_steps: int, key_steps: int) -> None:
        tempo, semis = self.host.tone_target()
        tempo = transform.clamp_tempo(tempo + tempo_steps * transform.TEMPO_STEP)
        semis = transform.clamp_semitones(semis + key_steps)
        self.show_osd(self.host.set_tone(tempo, semis))

    def reset_tone(self) -> None:
        self.show_osd(self.host.set_tone(1.0, 0))

    def toggle_video(self) -> None:
        self.video.enabled = not self.video.enabled
        self.video.set_song(self._song, force=True)
        if not self.video.enabled:
            self.show_osd("Vídeo quitado: fondo animado")
        elif self.video.reader is None:
            self.show_osd("No hay vídeo: elige una carpeta de vídeos de fondo en Ajustes")
        else:
            self.show_osd("Vídeo de la canción" if self.video.kind == "cancion" else "Vídeo de fondo")

    def next_background(self) -> None:
        if self.video.kind == "cancion":
            self.show_osd("Esta canción tiene su propio vídeo")
        elif not self.video.next_background():
            self.show_osd("No hay vídeos de fondo: elige una carpeta en Ajustes")

    def nudge_video(self, delta: float) -> None:
        song = self._song
        if song is None or self.video.kind != "cancion":
            self.show_osd("Esta canción no tiene vídeo propio")
            return
        offset = round(float(song.video_offset or 0.0) + delta, 2)
        song.video_offset = offset
        self.host.library.update(song.id, video_offset=offset)
        self.show_osd(f"Vídeo {offset:+.1f} s".replace(".", ","))

    # ---- personalización y ensayo (0.13) ------------------------------------------
    def toggle_monitor(self) -> None:
        """Tecla R: oírse o no por los altavoces (el tono y la puntuación siguen funcionando)."""
        on = not self.host.player.mic_monitor
        set_monitor = getattr(self.host, "set_mic_monitor", None)
        if callable(set_monitor):
            set_monitor(on)
        else:
            self.host.player.mic_monitor = on
        msg = "Te oyes por los altavoces" if on else "Ya no te oyes por los altavoces (se sigue puntuando)"
        if on and not self.host.player.mic_enabled:
            msg += " · enciende el micro con Ctrl+M"
        self.show_osd(msg, 2.2)

    def _seek_song(self, target: float | None, what: str) -> None:
        if target is None:
            self.show_osd(what)
            return
        self.host.seek_to(target)
        if not self.host.player.playing and target < self.host.player.duration:
            self.host.toggle_play()

    def skip(self) -> None:
        tl, p = self.timeline, self.host.player
        if tl is None or not tl.synced:
            self.show_osd("Esta canción no tiene la letra sincronizada")
            return
        label = tl.skip_label(p.time, p.duration) or "Saltar"
        target = tl.skip_target(p.time, p.duration)
        self._seek_song(target, "No hay nada que saltar ahora")
        if target is not None:
            self.show_osd(label.replace("Saltar", "Saltada", 1) if label != "Saltar" else "Saltado")

    def repeat_line(self) -> None:
        tl = self.timeline
        if tl is None or not tl.synced:
            self.show_osd("Esta canción no tiene la letra sincronizada")
            return
        self._seek_song(tl.repeat_target(self.host.player.time), "No hay línea que repetir")
        self.show_osd("Otra vez esta línea")

    def step_line(self, delta: int) -> None:
        tl = self.timeline
        if tl is None or not tl.synced:
            self.show_osd("Esta canción no tiene la letra sincronizada")
            return
        self._seek_song(tl.step_target(self.host.player.time, delta), "")
        self.show_osd("Línea anterior" if delta < 0 else "Línea siguiente")

    def apply_style(self, style: LyricStyle) -> None:
        self.canvas.lyric_style = style
        self.canvas._paths.clear()
        self.canvas.__dict__.pop("_text_cache", None)  # imágenes de texto del estilo anterior
        self.canvas.update()

    def edit_style(self) -> None:
        from .lyrics_style_dialog import LyricsStyleDialog

        before = LyricStyle.from_dict(self.host.settings.lyrics_style)
        dlg = LyricsStyleDialog(self.host.settings, self, on_change=self.apply_style)
        if dlg.exec():
            dlg.apply()
            self.host.settings.save()
            self.canvas.text_scale = float(self.host.settings.karaoke_text_size or 1.0)
            self.apply_style(LyricStyle.from_dict(self.host.settings.lyrics_style))
        else:
            self.apply_style(before)
        self.setFocus()

    def toggle_mixer(self) -> None:
        show = not self.mixer_frame.isVisible()
        self.mixer_frame.setVisible(show)
        if show:
            self.mixer.set_available(self.host.player.tracks.keys())
            self.mixer.sync_from_player()
        self.setFocus()
