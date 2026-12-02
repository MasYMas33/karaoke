"""0.16.1: la prueba de latencia ajusta sola el retardo de la puntuación, y botón para saltar."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent))
from test_core import libdir  # noqa: E402,F401


def test_score_offset_from_latency():
    from karaoke_app.latency import score_offset_ms

    assert score_offset_ms(18.0, 10.0) == -10       # 8 ms que el controlador no cuenta → −10 (de 5 en 5)
    assert score_offset_ms(10.0, 10.0) == 0
    assert score_offset_ms(9.0, 0.0) == -10         # sin dato del controlador: todo lo medido
    assert score_offset_ms(6.0, 12.0) == 5          # el controlador exagera: se adelanta
    assert score_offset_ms(900.0, 0.0) == -300      # dentro del margen del mando


def _window(libdir, monkeypatch):
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui import main_window as mw
    from test_karaoke import _ready_song

    app = QApplication.instance() or QApplication([])
    L = Library()
    song = _ready_song(L, libdir)
    settings = config.Settings(party_port=18841, bgm_enabled=False)
    w = mw.MainWindow(L, settings, JobQueue(L, settings))
    monkeypatch.setattr(w.player, "play", lambda: setattr(w.player, "playing", True))
    w.resize(1280, 800)
    w.show()
    return app, w, settings, song


def test_latency_test_sets_score_offset(libdir, monkeypatch):
    from karaoke_app import latency
    from karaoke_app.ui.mic_panel import LatencyDialog

    app, w, settings, _song = _window(libdir, monkeypatch)
    settings.mic_offset_ms = 40
    monkeypatch.setattr(latency, "run", lambda *a, **k: latency.LatencyResult(23.0, 10.0, 0.9, True))
    dlg = LatencyDialog(w.player, settings, w)
    dlg._measure()
    dlg._thread.join(5)
    dlg._poll()
    assert settings.latency_ms == 23.0
    assert settings.mic_offset_ms == -15 and abs(w.player.mic_offset + 0.015) < 1e-9
    assert "-15 ms" in dlg.detail.text() and "+40 ms" in dlg.detail.text()
    # El mando «Retardo» de la página del micro enseña el valor nuevo
    w.mic_panel.offset.set_value(settings.mic_offset_ms)
    assert w.mic_panel.offset.value() == -15

    # Si no se oye el pitido, no se toca nada
    monkeypatch.setattr(latency, "run", lambda *a, **k: latency.LatencyResult(0.0, 0.0, 0.0, False))
    dlg._measure()
    dlg._thread.join(5)
    dlg._poll()
    assert settings.mic_offset_ms == -15 and settings.latency_ms == 23.0


def test_skip_button_in_player_bar_and_on_screen(libdir, monkeypatch):
    from PySide6.QtCore import QPointF

    app, w, settings, song = _window(libdir, monkeypatch)
    assert not w.btn_skip.isEnabled()                      # nada sonando
    w.current_song = song
    w.toggle_play()
    assert w.player.playing and w.loaded_id == song.id
    # Parte instrumental de 10 a 25 s: el botón se activa y salta hasta 3 s antes de la letra
    w.player.seek(11.0)
    w._update_skip_button()
    assert w.btn_skip.isEnabled() and w.btn_skip.toolTip().startswith("Saltar la parte instrumental")
    w.btn_skip.click()
    assert abs(w.player.time - 22.0) < 0.05
    w._update_skip_button()
    assert not w.btn_skip.isEnabled()                      # ya casi empieza: nada que saltar
    # Si cambia la letra, la línea de tiempo se rehace
    key = w._skip_timeline[0]
    w.lyrics_version += 1
    w._update_skip_button()
    assert w._skip_timeline[0] != key

    # En la pantalla de karaoke el aviso de abajo se puede pulsar
    w.open_karaoke()
    k = w.karaoke
    w.player.seek(11.0)
    k.tick()
    c = k.canvas
    c.grab()
    assert c.skip_hint and c.skip_rect is not None
    assert c.skip_hit(c.skip_rect.center()) and not c.skip_hit(QPointF(2, 2))
    k.skip()
    assert abs(w.player.time - 22.0) < 0.05
    # Con la pantalla abierta, el botón de abajo hace lo mismo que la tecla S (con su aviso)
    w.player.seek(11.0)
    w._update_skip_button()
    w.skip_part()
    assert abs(w.player.time - 22.0) < 0.05 and "Saltada" in (c.osd or "")
    k.close()
