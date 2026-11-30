"""Medidor del micro en dBFS: zonas de color, pico retenido, piloto «SATURA» y consejos.

`MeterState` guarda la lógica (sin Qt) para usarla en el panel del micro y en el medidor
pequeño de la pantalla de karaoke; `DbMeter` es el widget que la dibuja.
"""
from __future__ import annotations

import collections
import math
import time

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

FLOOR_DB = -60.0
GREEN_TOP = -18.0        # verde hasta aquí
AMBER_TOP = -6.0         # ámbar hasta aquí, rojo por encima
PEAK_HOLD_S = 1.5
CLIP_HOLD_S = 2.0
CLIP_DB = -0.5           # a partir de aquí cuenta como saturar
LOW_SINGING_DB = -30.0   # cantando, por debajo de esto la ganancia está baja

GREEN = QColor(80, 210, 120)
AMBER = QColor(255, 185, 60)
RED = QColor(255, 70, 70)


def lin_to_db(x: float) -> float:
    return 20.0 * math.log10(x) if x > 10 ** (FLOOR_DB / 20.0) else FLOOR_DB


def db_frac(db: float) -> float:
    """Posición 0..1 en la escala del medidor."""
    return max(0.0, min(1.0, (db - FLOOR_DB) / -FLOOR_DB))


def zone_color(db: float) -> QColor:
    return GREEN if db < GREEN_TOP else (AMBER if db < AMBER_TOP else RED)


class MeterState:
    """Nivel actual, pico retenido, saturación y un consejo sobre la ganancia."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.db = FLOOR_DB
        self.peak_db = FLOOR_DB
        self._peak_t = 0.0
        self.clip_until = 0.0
        self.input_clip_until = 0.0     # satura la entrada de la tarjeta (no la ganancia de la app)
        self._singing = collections.deque(maxlen=200)   # (instante, pico) con la puerta abierta

    def update(self, level: float, raw_level: float = 0.0, gate_open: bool = False) -> None:
        now = self.clock()
        db = lin_to_db(level)
        # caída suave, como un medidor de verdad
        self.db = db if db > self.db else max(db, self.db - 1.2)
        if db >= self.peak_db or now - self._peak_t > PEAK_HOLD_S:
            self.peak_db, self._peak_t = db, now
        if lin_to_db(raw_level) >= CLIP_DB:
            self.input_clip_until = now + CLIP_HOLD_S
            self.clip_until = now + CLIP_HOLD_S
        elif db >= CLIP_DB:
            self.clip_until = now + CLIP_HOLD_S
        if gate_open and db > FLOOR_DB:
            self._singing.append((now, db))
        while self._singing and now - self._singing[0][0] > 4.0:
            self._singing.popleft()

    @property
    def clipping(self) -> bool:
        return self.clock() < self.clip_until

    def advice(self) -> str:
        now = self.clock()
        if now < self.input_clip_until:
            return "La entrada satura: baja el mando de ganancia de la tarjeta (en la Scarlett, que el aro no se ponga rojo)"
        if now < self.clip_until:
            return "Satura: baja la ganancia de entrada"
        if len(self._singing) >= 20 and now - self._singing[0][0] > 2.0:
            top = max(d for _t, d in self._singing)
            if top < LOW_SINGING_DB:
                return "Llega poca voz: sube el mando de ganancia de la Scarlett o la ganancia de entrada"
        return ""


class DbMeter(QWidget):
    """Barra horizontal de −60 a 0 dBFS con zonas, pico retenido y piloto SATURA."""

    def __init__(self, parent=None, show_scale: bool = True):
        super().__init__(parent)
        self.state = MeterState()
        self.show_scale = show_scale
        self.active = False
        self.setMinimumHeight(26 if show_scale else 14)
        self.setMinimumWidth(200)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setToolTip("Nivel del micro tras la ganancia de entrada (dBFS).\n"
                        "Verde hasta −18, ámbar hasta −6, rojo por encima. Al cantar fuerte, los picos\n"
                        "deberían rondar −12. SATURA se enciende 2 s si te pasas.")

    # compatibilidad con el QProgressBar de antes
    def setValue(self, _v) -> None:
        pass

    def set_level(self, level: float, raw_level: float = 0.0, gate_open: bool = False, active: bool = True) -> None:
        self.active = active
        if active:
            self.state.update(level, raw_level, gate_open)
        else:
            self.state.update(0.0)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        lamp_w = 62.0
        bar_h = 10.0 if self.show_scale else h - 2
        bar = QRectF(0, 1, w - lamp_w - 6, bar_h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 25))
        p.drawRoundedRect(bar, 3, 3)
        st = self.state
        # zonas de fondo tenues
        for lo, hi, col in ((FLOOR_DB, GREEN_TOP, GREEN), (GREEN_TOP, AMBER_TOP, AMBER), (AMBER_TOP, 0.0, RED)):
            c = QColor(col)
            c.setAlpha(40)
            p.setBrush(c)
            p.drawRect(QRectF(bar.x() + bar.width() * db_frac(lo), bar.y(),
                              bar.width() * (db_frac(hi) - db_frac(lo)), bar.height()))
        if self.active:
            lvl = db_frac(st.db)
            for lo, hi, col in ((FLOOR_DB, GREEN_TOP, GREEN), (GREEN_TOP, AMBER_TOP, AMBER), (AMBER_TOP, 0.0, RED)):
                a, b = db_frac(lo), min(db_frac(hi), lvl)
                if b > a:
                    p.setBrush(col)
                    p.drawRect(QRectF(bar.x() + bar.width() * a, bar.y(), bar.width() * (b - a), bar.height()))
            if st.peak_db > FLOOR_DB:
                x = bar.x() + bar.width() * db_frac(st.peak_db)
                p.setBrush(zone_color(st.peak_db))
                p.drawRect(QRectF(x - 1.5, bar.y() - 1, 3, bar.height() + 2))
        if self.show_scale:
            f = QFont()
            f.setPixelSize(10)
            p.setFont(f)
            p.setPen(QColor(255, 255, 255, 130))
            marks = (-60, -48, -36, -24, -18, -12, -6, 0) if bar.width() > 330 else (-48, -24, -12, 0)
            for db in marks:
                x = bar.x() + bar.width() * db_frac(db)
                p.drawLine(int(x), int(bar.bottom() + 1), int(x), int(bar.bottom() + 4))
                p.drawText(QRectF(x - 14, bar.bottom() + 3, 28, 12), Qt.AlignCenter, str(db))
        # piloto SATURA
        lamp = QRectF(w - lamp_w, 0, lamp_w, min(h, 18.0))
        on = self.active and st.clipping
        p.setPen(Qt.NoPen)
        p.setBrush(RED if on else QColor(255, 255, 255, 22))
        p.drawRoundedRect(lamp, 4, 4)
        f = QFont()
        f.setPixelSize(10)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(255, 255, 255) if on else QColor(255, 255, 255, 90))
        p.drawText(lamp, Qt.AlignCenter, "SATURA")
        p.end()
