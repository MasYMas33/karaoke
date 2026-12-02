"""0.8.2: dos salidas (sala y cascos), varios micros, auto-tune y tonalidad."""
import os
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import libdir  # noqa: E402,F401
from test_mic import SR, _song_with_melody, melody_audio, tone  # noqa: E402


def _midi_of(x, sr=SR):
    from karaoke_app.pitch import hz_to_midi, yin

    f0, _ = yin(np.asarray(x)[None, -4096:], sr)
    return float(hz_to_midi(f0[0]))


# ---- auto-tune y tonalidad ------------------------------------------------------------------
def test_nearest_in_scale():
    from karaoke_app.mic_fx import nearest_in_scale

    assert nearest_in_scale(61.3, 0, "mayor") == 62   # Do# no está en Do mayor: Re
    assert nearest_in_scale(60.6, 0, "mayor") == 60
    assert nearest_in_scale(63.2, 9, "menor") == 64   # La menor: Mi (no hay Re#)
    assert nearest_in_scale(60.6, 9, "menor") == 60   # Do sí está en La menor
    assert nearest_in_scale(61.4, 0, "cromatica") == 61


def test_autotune_pulls_to_scale():
    from karaoke_app.mic_fx import FxParams, MicChain

    base = dict(gate_on=False, eq_on=False, comp_on=False, reverb_on=False, tune_on=True, tune_key=0,
                tune_scale="mayor", tune_speed=20.0)
    for sung, want in ((60.4, 60.0), (61.3, 62.0), (64.45, 64.0), (57.2, 57.0)):
        c = MicChain(SR, FxParams(tune_strength=1.0, **base))
        x = tone(sung, 1.0)
        out = np.vstack([c.process(x[i:i + 256]) for i in range(0, len(x), 256)])[:, 0]
        assert abs(_midi_of(out) - want) < 0.08, (sung, _midi_of(out))
    # Fuerza al 50 %: a medio camino
    c = MicChain(SR, FxParams(tune_strength=0.5, **base))
    x = tone(60.4, 1.0)
    out = np.vstack([c.process(x[i:i + 256]) for i in range(0, len(x), 256)])[:, 0]
    assert abs(_midi_of(out) - 60.2) < 0.08
    # «La de la canción»: usa la tónica que le pasa el reproductor (Re mayor: Do# sí está)
    c = MicChain(SR, FxParams(tune_strength=1.0, **dict(base, tune_key=-1)))
    c.song_key = 2
    x = tone(61.3, 1.0)
    out = np.vstack([c.process(x[i:i + 256]) for i in range(0, len(x), 256)])[:, 0]
    assert abs(_midi_of(out) - 61.0) < 0.08


def test_detect_key():
    from karaoke_app.pitch import detect_key

    do_mayor = np.repeat([60, 62, 64, 65, 67, 69, 71, 72, 67, 64, 60, 60, 67, 67, 64], 30).astype(float)
    la_menor = np.repeat([57, 59, 60, 62, 64, 65, 67, 69, 64, 60, 57, 57, 64, 64, 57], 30).astype(float)
    assert detect_key(do_mayor).label == "Do mayor"
    assert detect_key(la_menor).label == "La menor"
    assert detect_key(np.full(10, np.nan)) is None


# ---- dos salidas ------------------------------------------------------------------------------
def _player(seconds=1.0):
    from karaoke_app.player import MultitrackPlayer

    p = MultitrackPlayer()
    n = int(seconds * SR)
    p.tracks = {"vocals": np.full((n, 2), 0.1, np.float32), "drums": np.full((n, 2), 0.2, np.float32)}
    p.length, p.samplerate = n, SR
    p.limiter_on = False  # estas pruebas miran la mezcla muestra a muestra (el limitador la retrasa 2 ms)
    return p


def test_routes_same_device_channels():
    from karaoke_app.player import SAME_DEVICE

    p = _player()
    p.set_route("vocals", "iem")  # voz guía solo en los cascos
    # Sin cascos configurados, todo va a la sala (la voz guía no desaparece)
    pa, iem = p.mix_routes(0, 256)
    assert iem is None and np.allclose(pa, 0.3)
    p.iem_label = SAME_DEVICE
    p._iem_same = True
    p.iem_channel = 2
    p.iem_volume = 0.5
    pa, iem = p.mix_routes(0, 256)
    assert np.allclose(pa, 0.2) and np.allclose(iem, 0.15)
    out = np.zeros((256, 4), np.float32)
    p._write(out, pa, iem)
    assert np.allclose(out[:, :2], 0.2) and np.allclose(out[:, 2:], 0.15)
    # La sala en los canales 3-4 y los cascos en 1-2
    p.pa_channel, p.iem_channel = 2, 0
    p._write(out, pa, iem)
    assert np.allclose(out[:, 2:], 0.2) and np.allclose(out[:, :2], 0.15)


def test_iem_on_another_device_goes_through_fifo():
    p = _player()
    p.iem_label = "Otra :: Cascos USB"
    p._iem_stream = object()  # sin stream real
    p.set_route("drums", "pa")
    p.playing = True
    out = np.zeros((300, 2), np.float32)
    p._callback(out, 300, None, None)
    assert np.allclose(out, 0.3)
    iem = np.zeros((200, 2), np.float32)
    p._iem_callback(iem, 200, None, None)
    assert np.allclose(iem, 0.1)  # solo la voz
    p._iem_callback(iem, 200, None, None)
    assert np.allclose(iem[:100], 0.1) and np.allclose(iem[100:], 0.0)  # se acaba lo que había


# ---- varios micros ----------------------------------------------------------------------------
def test_two_mics_on_different_channels():
    from karaoke_app.mic_fx import FX_PRESETS, FxParams, MicChain
    from karaoke_app.pitch import MicAnalyzer

    p = _player()
    p.mic_enabled = True
    p.set_mic_params(FxParams.from_dict(dict(FX_PRESETS["Sin efectos"], limit_on=False)))
    p.set_mics([0, 2], [1.0, 0.5])
    for m in p.mics:
        m.chain = MicChain(SR, p.mic_params)
        m.analyzer = MicAnalyzer(SR)
    indata = np.zeros((256, 3), np.float32)
    indata[:, 0] = 0.1
    indata[:, 1] = 0.9  # canal sin micro: no se oye
    indata[:, 2] = 0.2
    out = np.zeros((256, 2), np.float32)
    p.playing = True
    p._duplex_callback(indata, out, 256, None, None)
    assert np.allclose(out, 0.3 + 0.1 + 0.1)  # música + micro 1 + micro 2 al 50 %
    assert p.mics[0].level == np.float32(0.1) and abs(p.mics[1].level - 0.2) < 1e-6
    assert np.allclose(p.mics[1].analyzer.queue[-1][0], 0.2)
    # Los micros solo en los cascos
    p.iem_label = "x"
    p._iem_same = True
    p.set_route("mic", "iem")
    pa, iem = p._render(256, indata)
    assert np.allclose(pa, 0.3) and np.allclose(iem, 0.5)


def test_duel_two_singers(libdir, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import time

    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.pitch import MicAnalyzer
    from karaoke_app.ui import main_window as mw

    app = QApplication.instance() or QApplication([])
    if os.environ.get("KARAOKE_SHOTS"):
        from karaoke_app.app import STYLE, dark_palette

        app.setStyle("Fusion")
        app.setPalette(dark_palette())
        app.setStyleSheet(STYLE)
    L = Library()
    song = _song_with_melody(L, libdir)
    settings = config.Settings()
    settings.mic_names = ["Ana", "Beto", "", ""]
    jobs = JobQueue(L, settings)
    w = mw.MainWindow(L, settings, jobs)
    p = w.player
    monkeypatch.setattr(p, "play", lambda: setattr(p, "playing", True))

    def fake_mic(on):
        p.mic_enabled = on
        for m in p.mics:
            m.analyzer = MicAnalyzer(p.samplerate) if on else None
    monkeypatch.setattr(p, "set_mic_enabled", fake_mic)
    w.resize(1280, 860)
    w.show()
    out = Path(os.environ.get("KARAOKE_SHOTS", libdir))

    # Página del micro: dos micros, auto-tune
    w.show_page(w.PAGE_MIC)
    mp = w.mic_panel
    mp.count.setCurrentIndex(1)
    mp.rows[1].fill_channels(4, 1)
    mp._mics_changed()
    assert len(p.mics) == 2 and settings.mic_count == 2 and settings.mic_channels[:2] == [0, 1]
    assert mp.rows[1].isVisible() and not mp.rows[2].isVisible()
    mp.toggles["tune_on"].setChecked(True)
    mp.tune_scale.setCurrentIndex(mp.tune_scale.findData("menor"))
    assert p.mic_params.tune_on and p.mic_params.tune_scale == "menor"
    w.set_mic_enabled(True)

    # Duelo: Ana canta bien, Beto falla la mitad de las notas
    w.current_song = song
    w.sing_selected()
    k = w.karaoke
    for _ in range(200):
        w._tick()
        if w.singing.reference is not None:
            break
        time.sleep(0.05)
    ref = w.singing.reference
    assert ref is not None and ref.key is not None
    w._tick()
    assert p.song_key == ref.key.tonic
    mp.set_song_key(w.singing.song_key)
    assert "Tonalidad de la canción" in mp.key_label.text()
    for m in p.mics:
        m.analyzer = MicAnalyzer(p.samplerate)
    good = melody_audio(8.6, p.samplerate)[int(4.5 * p.samplerate):]
    bad = melody_audio(8.6, p.samplerate, wrong=(0, 2, 4))[int(4.5 * p.samplerate):]
    for i in range(0, len(good), 512):
        p.mics[0].analyzer.push(good[i:i + 512].astype(np.float32), 4.5 + i / p.samplerate)
        p.mics[1].analyzer.push(bad[i:i + 512].astype(np.float32), 4.5 + i / p.samplerate)
    p.seek(8.35)
    k.resize(1280, 720)
    k.tick()
    scores = w.singing.live_scores
    assert [s[1] for s in scores] == ["Ana", "Beto"]
    assert scores[0][2].score > scores[1][2].score
    k.canvas.show_hints = False
    k.canvas.grab().save(str(out / "karaoke_duelo.png"))
    p.position, p.playing = p.length, False
    k.tick()
    res = w.singing.results
    assert [r.singer for r in res] == ["Ana", "Beto"]
    k.canvas.grab().save(str(out / "karaoke_duelo_final.png"))
    k.close()

    # Cascos: las rutas aparecen en el mezclador
    p.iem_label = "x"
    w.show_page(w.PAGE_SONG)
    w.tabs.setCurrentWidget(w.mixer_box)
    w.mixer_box.sync_routes()
    strip = w.mixer_box.strips["vocals"]
    assert strip.route.isVisibleTo(w.mixer_box)
    strip.route.setCurrentIndex(strip.route.findData("iem"))
    assert p.routes["vocals"] == "iem" and settings.routes["vocals"] == "iem"
    app.processEvents()
    w.grab().save(str(out / "mezclador_cascos.png"))
    w.show_page(w.PAGE_MIC)
    app.processEvents()
    w.grab().save(str(out / "microfonos.png"))
    w.close()
    L.close()


def test_settings_dialog_outputs(libdir):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.player import SAME_DEVICE
    from karaoke_app.ui.settings_window import SettingsWindow as SettingsDialog

    app = QApplication.instance() or QApplication([])  # noqa: F841
    s = config.Settings()
    d = SettingsDialog(s)
    assert not d.iem_pair.isEnabled()
    d.iem.setCurrentIndex(d.iem.findData(SAME_DEVICE))
    assert d.iem_pair.isEnabled()
    d.iem_pair.setCurrentIndex(d.iem_pair.findData(4))
    d.apply()
    s2 = config.Settings.load()
    assert s2.iem_device == SAME_DEVICE and s2.iem_channel == 4 and s2.pa_channel == 0
    d.close()
