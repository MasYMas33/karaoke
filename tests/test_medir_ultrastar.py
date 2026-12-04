"""Lector de UltraStar de herramientas/medir_ultrastar.py."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "medir_ultrastar", Path(__file__).resolve().parent.parent / "herramientas" / "medir_ultrastar.py")
mu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mu)

TXT = """#TITLE:Prueba
#ARTIST:Nadie
#MP3:prueba.mp3
#BPM:300
#GAP:1000,5
: 0 4 60 Can
: 4 2 62 ción
: 8 4 60  de
* 12 4 64  pa
: 16 4 62 ~
- 24
: 30 4 60 Otra
F 36 2 0  lí
: 38 2 0 nea
E
"""


def test_palabras_y_tiempos():
    us = mu.parse_ultrastar(TXT)
    beat = 60 / (300 * 4)
    words = [[w for *_x, w in ln] for ln in us["lines"]]
    assert words == [["Canción", "de", "pa"], ["Otra", "línea"]]
    first = us["lines"][0][0]
    assert first[0] == pytest.approx(1.0005)
    assert us["lines"][0][2][1] == pytest.approx(1.0005 + 20 * beat)  # «~» alarga «pa»
    assert us["lines"][1][1][0] == pytest.approx(1.0005 + 36 * beat)


def test_relativo_y_ansi(tmp_path):
    txt = "#BPM:240\n#GAP:0\n#RELATIVE:YES\n#MP3:a.mp3\n: 0 2 0 uno\n- 4 8\n: 0 2 0 dos\nE\n"
    us = mu.parse_ultrastar(txt)
    assert us["lines"][1][0][0] == pytest.approx(8 * 60 / (240 * 4))
    p = tmp_path / "c.txt"
    p.write_bytes("#TITLE:Canción\n".encode("cp1252"))
    assert "Canción" in mu.read_text(p)
