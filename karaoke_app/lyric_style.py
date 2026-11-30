"""Aspecto de la letra en la pantalla de karaoke (0.13): tipo de letra, colores, contorno,
posición y tamaño. Se guarda en `Settings.lyrics_style` como un diccionario."""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields

VPOS = {"arriba": "Arriba", "centro": "En el centro", "abajo": "Abajo"}
HALIGN = {"izquierda": "A la izquierda", "centro": "Centrada", "derecha": "A la derecha"}

# Altura (fracción de la pantalla) de las dos líneas según dónde vaya la letra
LINE_Y = {"arriba": (0.30, 0.47), "centro": (0.47, 0.66), "abajo": (0.60, 0.77)}
# Guía de tono: arriba, salvo que la letra vaya arriba (entonces va debajo de la letra)
GUIDE_TOP = {"arriba": 0.56, "centro": 0.145, "abajo": 0.145}
GUIDE_H = 0.175
SIDE_PAD = 0.05   # margen a los lados cuando la letra no va centrada


@dataclass
class LyricStyle:
    font: str = ""                 # familia; vacío = la de la app (Segoe UI)
    bold: bool = True
    uppercase: bool = False
    text: str = "#ffffff"          # letra por cantar
    sung: str = "#ff6ec7"          # parte ya cantada
    outline: float = 0.0           # grosor del contorno (fracción del tamaño de letra); 0 = sin contorno
    outline_color: str = "#000000"
    shadow: bool = True
    vpos: str = "centro"
    halign: str = "centro"
    guide_size: float = 1.0        # alto de la guía de tono (0.5..2)

    @classmethod
    def from_dict(cls, data: dict | None) -> "LyricStyle":
        st = cls()
        for f in fields(cls):
            if isinstance(data, dict) and f.name in data:
                try:
                    setattr(st, f.name, type(getattr(st, f.name))(data[f.name]))
                except (TypeError, ValueError):
                    pass
        return st.clamped()

    def clamped(self) -> "LyricStyle":
        if self.vpos not in VPOS:
            self.vpos = "centro"
        if self.halign not in HALIGN:
            self.halign = "centro"
        self.outline = max(0.0, min(0.2, float(self.outline)))
        self.guide_size = max(0.5, min(2.0, float(self.guide_size)))
        for name in ("text", "sung", "outline_color"):
            value = str(getattr(self, name))
            if not (value.startswith("#") and len(value) in (7, 9)):
                setattr(self, name, getattr(LyricStyle, name))
        return self

    def as_dict(self) -> dict:
        return asdict(self)

    # ---- dónde va cada cosa ------------------------------------------------
    def line_ys(self, h: float) -> tuple[float, float]:
        a, b = LINE_Y[self.vpos]
        return h * a, h * b

    def guide_rect(self, w: float, h: float) -> tuple[float, float, float, float]:
        """(x, y, ancho, alto) del carril de la guía de tono."""
        gh = GUIDE_H * self.guide_size
        top = GUIDE_TOP[self.vpos]
        if self.vpos == "arriba":
            gh = min(gh, 0.8 - top)    # que no tape la puntuación de abajo
        else:
            gh = min(gh, LINE_Y[self.vpos][0] - 0.08 - top)  # que no pise la letra
        return w * 0.04, h * top, w * 0.92, h * gh

    def line_x(self, w: float, text_w: float) -> float:
        if self.halign == "izquierda":
            return w * SIDE_PAD
        if self.halign == "derecha":
            return w * (1 - SIDE_PAD) - text_w
        return (w - text_w) / 2


PRESETS: dict[str, LyricStyle] = {
    "Clásico": LyricStyle(),
    "Contorno negro": LyricStyle(outline=0.07, shadow=False),
    "Alto contraste": LyricStyle(text="#ffffff", sung="#ffd400", outline=0.1, shadow=False),
    "Neón": LyricStyle(text="#bff7ff", sung="#39ff88", outline=0.05, outline_color="#1a0033"),
    "Tele lejos (mayúsculas)": LyricStyle(uppercase=True, outline=0.08, shadow=False, vpos="abajo"),
    "Sobre la imagen (abajo)": LyricStyle(outline=0.06, vpos="abajo"),
}
