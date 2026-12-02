"""Fase 3: pantalla de karaoke, mezclador y turnos."""
import os
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import libdir, make_song  # noqa: E402,F401


def _lyrics(spec):
    """spec: lista de líneas; cada línea, lista de (palabra, inicio, fin)."""
    from karaoke_app.lyrics import Line, Lyrics, Word

    lines = []
    for words in spec:
        line = Line(" ".join(w for w, _, _ in words), [Word(w, s, e) for w, s, e in words])
        line.update_bounds()
        lines.append(line)
    return Lyrics(lines, "es", "manual")


SPEC = [
    [("Hola", 5.0, 5.5), ("mundo", 5.5, 6.5)],          # 0
    [("esta", 7.0, 7.4), ("es", 7.4, 7.6), ("otra", 7.6, 8.5)],  # 1
    [("tercera", 9.0, 10.0)],                         # 2
    [("tras", 25.0, 25.5), ("el", 25.5, 25.7), ("solo", 25.7, 27.0)],  # 3 (hueco de 15 s)
]


def test_timeline_phases_and_slots():
    from karaoke_app import karaoke_timeline as kt

    tl = kt.Timeline(_lyrics(SPEC))
    assert tl.synced and tl.first_start == 5.0
    # Al principio: portada
    st = tl.state(0.0)
    assert st.phase == kt.INTRO and st.next_line == 0
    # 2 s antes de la primera línea: se ve con la cuenta atrás
    st = tl.state(3.0)
    assert st.phase == kt.LINES and st.slots == [0, 1] and st.active == 0
    assert 1.9 < st.countdown <= 2.0
    # Cantando la primera: la segunda espera abajo
    st = tl.state(5.6)
    assert st.slots == [0, 1] and st.active == 0 and st.countdown is None
    # Tras la línea 0, su hueco de arriba pasa a la línea 2
    st = tl.state(7.1)
    assert st.slots == [2, 1] and st.active == 1
    # Hueco largo (10 → 25 s): parte instrumental con la línea que viene
    st = tl.state(14.0)
    assert st.phase == kt.INSTRUMENTAL and st.next_line == 3
    assert 0 < st.gap_progress < 1 and abs(st.gap_left - 11.0) < 1e-6
    # A 3 s de volver: se ve la línea con su cuenta atrás
    st = tl.state(22.5)
    assert st.phase == kt.LINES and st.active == 3 and st.slots[1] == 3 and st.countdown is not None
    # Final
    assert tl.state(26.0).active == 3
    assert tl.state(40.0).phase == kt.OUTRO
    assert abs(tl.time_to_end(20.0) - 7.0) < 1e-6


def test_word_fill_is_progressive():
    from karaoke_app import karaoke_timeline as kt

    tl = kt.Timeline(_lyrics(SPEC))
    assert tl.fill(0, 4.0) == [0.0, 0.0]
    assert tl.fill(0, 5.25) == [0.5, 0.0]
    f = tl.fill(0, 6.0)
    assert f[0] == 1.0 and abs(f[1] - 0.5) < 1e-6
    assert tl.fill(0, 7.0) == [1.0, 1.0]


def test_timeline_without_word_times_spreads_words():
    from karaoke_app import karaoke_timeline as kt
    from karaoke_app.lyrics import Line, Lyrics, Word

    # Letra LRC con tiempo por línea pero sin tiempo por palabra
    lyr = Lyrics([Line("uno dos", [Word("uno"), Word("dos")], 2.0, None),
                  Line("tres", [Word("tres")], 4.0, None)], "es")
    tl = kt.Timeline(lyr)
    assert tl.synced
    (a0, a1), (b0, b1) = tl.times[0]
    assert a0 == 2.0 and a1 == b0 and abs(b1 - 4.0) < 1e-6
    assert kt.Timeline(Lyrics([Line("sin tiempos", [Word("sin"), Word("tiempos")])])).state(1).phase == kt.UNSYNCED
    assert kt.Timeline(None).state(1).phase == kt.NO_LYRICS


def test_turn_queue_persists(tmp_path):
    from karaoke_app.turns import TurnQueue

    q = TurnQueue(tmp_path / "turnos.json")
    q.add(1, "Ana")
    q.add(2, "Beto")
    q.add(3, "ana")
    q.add(4, "Caro", first=True)
    assert [t.song_id for t in q.turns] == [4, 1, 2, 3]
    assert q.singers[:3] == ["Caro", "ana", "Beto"]  # sin repetir Ana/ana
    q.move(3, 1)
    assert [t.song_id for t in q.turns] == [4, 3, 1, 2]
    q2 = TurnQueue(tmp_path / "turnos.json")
    assert [(t.song_id, t.singer) for t in q2.turns] == [(4, "Caro"), (3, "ana"), (1, "Ana"), (2, "Beto")]
    assert q2.pop_next().singer == "Caro" and len(q2) == 3
    q2.drop_songs([1])
    assert [t.song_id for t in TurnQueue(tmp_path / "turnos.json").turns] == [3, 2]


def test_player_levels_and_master():
    from karaoke_app.player import MultitrackPlayer

    p = MultitrackPlayer()
    n = 4410
    p.tracks = {"vocals": np.full((n, 2), 0.5, np.float32), "drums": np.full((n, 2), 0.2, np.float32)}
    p.length = n
    p.set_gain("vocals", 0.5)
    p.set_master(0.5)
    out = p.mix(0, 512)
    assert abs(out[0, 0] - (0.25 + 0.2) * 0.5) < 1e-6
    assert abs(p.levels["vocals"] - 0.125) < 1e-6 and abs(p.master_level - 0.225) < 1e-6
    p.set_mute("vocals", True)
    p.mix(0, 512)
    assert p.levels["vocals"] == 0.0
    assert p.heard_time == 0.0


def _ready_song(L, libdir, name="Ana - Uno.flac", seconds=30.0, original=1.0):
    from karaoke_app import library as lib

    song = L.import_file(make_song(libdir / name, seconds=original))
    song.stems_dir.mkdir(parents=True, exist_ok=True)
    sr = 22050
    for i, stem in enumerate(("vocals", "drums", "bass", "other")):
        t = np.arange(int(seconds * sr)) / sr
        data = 0.1 * np.sin(2 * np.pi * (220 + 110 * i) * t)
        sf.write(str(song.stem_path(stem)), np.stack([data, data], 1).astype(np.float32), sr)
    L.set_status(song.id, lib.SEPARATED)
    L.save_lyrics(song.id, _lyrics(SPEC))
    L.set_lyrics_status(song.id, lib.LYR_SYNCED)
    return L.get(song.id)


def test_karaoke_window_and_turns(libdir, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app import karaoke_timeline as kt
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui import main_window as mw

    app = QApplication.instance() or QApplication([])
    L = Library()
    song = _ready_song(L, libdir)
    other = _ready_song(L, libdir, "Beto - Dos.flac", original=1.5)
    assert other.id != song.id
    settings = config.Settings()
    jobs = JobQueue(L, settings)
    w = mw.MainWindow(L, settings, jobs)
    # Sin tarjeta de sonido en el contenedor: "reproducir" solo marca que suena
    monkeypatch.setattr(w.player, "play", lambda: setattr(w.player, "playing", True))
    w.show()
    w.current_song = song
    # Turnos: Beto canta "Dos" y luego Ana
    monkeypatch.setattr(w, "ask_singer", lambda _t: ("Beto", True))
    w.table.clearSelection()
    w.current_song = other
    w.add_turns_selected()
    assert [(t.song_id, t.singer) for t in w.turns.turns] == [(other.id, "Beto")]
    w.turns.add(song.id, "Ana")
    w._turns_changed()
    assert w.nav_turns.text().split() == ["Turnos", "2"]

    w.start_next_turn()
    k = w.karaoke
    assert k is not None and k.isVisible()
    assert w.loaded_id == other.id and w.now_singer == "Beto" and w.player.playing
    assert len(w.turns) == 1
    # La voz guía empieza con el volumen guardado (15 %) y G la apaga
    assert abs(w.player.gains["vocals"] - 0.15) < 1e-6
    k.toggle_guide()
    assert w.player.mutes["vocals"] and w.strips["vocals"].mute.isChecked()
    k.toggle_guide()
    k.change_guide(+0.05)
    assert abs(w.player.gains["vocals"] - 0.2) < 1e-6 and w.strips["vocals"].slider.value() == 20
    assert w.voice_slider.value() == 20 and abs(settings.stem_volumes["vocals"] - 0.2) < 1e-6
    # El mezclador de la ventana principal también llega al de la pantalla de karaoke
    w.strips["drums"].slider.setValue(70)
    assert k.mixer.strips["drums"].slider.value() == 70
    w.mixer_box.apply_preset("Sin voz")
    assert w.player.gains["vocals"] == 0.0 and k.mixer.strips["vocals"].slider.value() == 0

    # Mientras suena, elegir otra canción en la biblioteca no corta la música
    w.table.selectRow(0)
    app.processEvents()
    assert w.player.tracks and w.loaded_id == other.id

    k.resize(1280, 720)
    out = Path(os.environ.get("KARAOKE_SHOTS", libdir))
    for name, t in (("intro", 1.0), ("cuenta_atras", 3.2), ("cantando", 7.9), ("instrumental", 15.0)):
        w.player.seek(t)
        k.tick()
        assert k.canvas.state is not None
        k.canvas.show_hints = name == "cantando"
        k.canvas.grab().save(str(out / f"karaoke_{name}.png"))
    w.player.seek(7.9)
    k.tick()
    assert k.canvas.state.phase == kt.LINES and k.canvas.singer == "Beto"
    # Al terminar la canción se anuncia el siguiente turno
    w.player.position = w.player.length
    w.player.playing = False
    k.tick()
    assert k.canvas.finished and k.canvas.next_turn[0] == "Ana" and k.canvas.next_in is not None
    k.canvas.show_hints = False
    k.canvas.grab().save(str(out / "karaoke_siguiente.png"))
    k.next_turn()
    assert w.loaded_id == song.id and w.now_singer == "Ana" and len(w.turns) == 0
    w.show_page(w.PAGE_TURNS)
    w.show_page(w.PAGE_SONG)
    w.tabs.setCurrentWidget(w.mixer_box)
    app.processEvents()
    w.grab().save(str(out / "mezclador.png"))
    k.close()
    w.close()
    L.close()
