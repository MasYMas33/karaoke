"""0.10: ganancia de entrada, filtro de graves, limitadores, medidor en dB, asistente del micro,
volumen micro/música en la pantalla de karaoke, igualar el volumen (LUFS) y prueba de latencia."""
import os
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import libdir, make_song  # noqa: E402,F401
from test_mic import _song_with_melody, tone  # noqa: E402

SR = 48000


def blocks(chain_or_lim, x, n=256):
    return np.concatenate([chain_or_lim.process(x[i:i + n]) for i in range(0, len(x), n)])


# ---- limitador ------------------------------------------------------------------------------
def test_limiter_never_passes_the_ceiling_and_is_transparent_below():
    from karaoke_app.mic_fx import Limiter

    lim = Limiter(SR, 2)
    loud = np.random.default_rng(0).standard_normal((SR, 2)) * 0.9  # picos de 3-4: muy por encima
    out = blocks(lim, loud, 333)
    assert np.abs(out).max() <= 10 ** (-1 / 20) + 1e-9
    assert lim.reduction_db > 3
    # Por debajo del techo no cambia nada (solo retrasa la pre-escucha)
    lim = Limiter(SR, 1)
    quiet = 0.3 * np.sin(np.arange(4000) * 0.03)
    out = blocks(lim, quiet, 100)
    d = lim.latency
    assert d == int(round(SR * 0.002))
    assert np.allclose(out[d:], quiet[:-d], atol=1e-12)


def test_limiter_gain_recovers_after_a_peak():
    from karaoke_app.mic_fx import Limiter

    lim = Limiter(SR, 1, release_ms=50)
    x = np.full(SR, 0.2)
    x[1000:1100] = 3.0  # un grito
    out = blocks(lim, x, 512)
    d = lim.latency
    assert np.abs(out).max() <= 10 ** (-1 / 20) + 1e-9
    assert abs(out[-1] - 0.2) < 1e-3          # vuelve a ganancia 1
    assert out[1100 + d + 50] < 0.2           # justo después aún está bajando el volumen


# ---- cadena del micro -----------------------------------------------------------------------
def test_trim_goes_before_the_gate_and_the_compressor():
    from karaoke_app.mic_fx import FxParams, MicChain

    voice = tone(60, 0.5, amp=0.01)   # un SM57 a ganancia media: ~ −40 dBFS
    p = FxParams(gate_db=-35, eq_on=False, comp_on=False, reverb_on=False, hpf_on=False)
    closed = blocks(MicChain(SR, p), voice)
    assert np.abs(closed[SR // 10:]).max() < 1e-3       # sin ganancia, la puerta no abre
    p.trim_db = 18
    c = MicChain(SR, p)
    opened = blocks(c, voice)
    assert np.abs(opened[SR // 10:]).max() > 0.05        # con +18 dB sí
    assert c.gate_open and c.level > c.raw_level * 7
    # el compresor también mide después de la ganancia
    p = FxParams(trim_db=24, comp_db=-36, comp_ratio=4, gate_on=False, eq_on=False, reverb_on=False,
                 hpf_on=False, limit_on=False)
    c = MicChain(SR, p)
    blocks(c, voice)
    assert c.comp_gr_db > 3


def test_highpass_removes_rumble_and_keeps_the_voice():
    from karaoke_app.mic_fx import FxParams, MicChain

    t = np.arange(SR) / SR
    rumble = 0.3 * np.sin(2 * np.pi * 30 * t)
    voice = 0.3 * np.sin(2 * np.pi * 400 * t)
    p = FxParams(gate_on=False, eq_on=False, comp_on=False, reverb_on=False, hpf_hz=80, limit_on=False)
    r = blocks(MicChain(SR, p), rumble)[SR // 4:, 0]
    v = blocks(MicChain(SR, p), voice)[SR // 4:, 0]
    assert np.abs(r).max() < 0.06 and np.abs(v).max() > 0.28


def test_mic_volume_goes_up_to_200_and_the_limiter_holds():
    from karaoke_app.mic_fx import FxParams, MicChain

    p = FxParams(gate_on=False, eq_on=False, comp_on=False, reverb_on=False, hpf_on=False, volume=2.0)
    out = blocks(MicChain(SR, p), tone(60, 0.3, amp=0.3))
    assert np.abs(out).max() <= 10 ** (-1 / 20) + 1e-6


def test_presets_keep_the_gain_and_gate_of_the_mic():
    from karaoke_app.mic_fx import SCARLETT_SM57, FxParams, apply_preset, same_effects

    mine = FxParams(trim_db=15, gate_db=-47, volume=1.4)
    stad = apply_preset(mine, "Estadio")
    assert stad.echo_on and stad.trim_db == 15 and stad.gate_db == -47 and stad.volume == 1.4
    sc = apply_preset(mine, SCARLETT_SM57)
    assert sc.trim_db == 12 and sc.hpf_hz == 80 and sc.eq_high == 3 and sc.volume == 1.4
    assert same_effects(apply_preset(FxParams(trim_db=3), "Natural"), FxParams())
    # los de antes (sin los campos nuevos) se cargan con filtro y limitador puestos
    old = FxParams.from_dict({"gate_db": -50, "comp_db": -20})
    assert old.hpf_on and old.limit_on and old.trim_db == 0 and old.comp_db == -20


# ---- asistente ------------------------------------------------------------------------------
def test_wizard_sets_gain_and_gate():
    from karaoke_app.mic_fx import FxParams, MicChain, suggest_mic

    rng = np.random.default_rng(3)
    c = MicChain(SR, FxParams())
    blocks(c, 0.0005 * rng.standard_normal(SR * 3))
    noise = c.take_stats()
    blocks(c, tone(62, 8, amp=0.05))
    sing = c.take_stats()
    s = suggest_mic(noise, sing)
    assert s.ok and not s.advice
    assert 5 <= s.trim_db <= 20
    peak_after = 20 * np.log10(sing["peak"]) + s.trim_db
    assert -16 < peak_after < -8
    noise_after = 20 * np.log10(noise["rms"]) + s.trim_db
    assert s.gate_db > noise_after + 3 and s.gate_db < peak_after - 15


def test_wizard_advice_for_the_scarlett_knob():
    from karaoke_app.mic_fx import suggest_mic

    quiet = suggest_mic({"rms": 1e-5}, {"peak": 0.002, "blocks": [0.0006] * 200})
    assert quiet.ok and quiet.trim_db == 24 and "sube" in quiet.advice.lower()
    clip = suggest_mic({"rms": 1e-4}, {"peak": 1.0, "blocks": [0.3] * 200})
    assert "baja" in clip.advice.lower() and clip.trim_db < 0
    nothing = suggest_mic({"rms": 1e-4}, {"peak": 1.2e-4, "blocks": [1e-4] * 200})
    assert not nothing.ok


# ---- medidor --------------------------------------------------------------------------------
def test_meter_peak_hold_clip_lamp_and_advice():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from karaoke_app.ui.meters import MeterState, db_frac

    now = [100.0]
    m = MeterState(clock=lambda: now[0])
    m.update(0.25, 0.1, True)               # −12 dBFS
    assert abs(m.peak_db + 12.04) < 0.1 and not m.clipping
    now[0] += 0.5
    m.update(0.01)
    assert abs(m.peak_db + 12.04) < 0.1      # el pico se retiene
    now[0] += 1.2
    m.update(0.01)
    assert m.peak_db < -30                   # y a los 1,5 s se suelta
    m.update(0.5, 1.0, True)                 # la tarjeta satura
    assert m.clipping and "tarjeta" in m.advice()
    now[0] += 2.1
    m.update(0.01)
    assert not m.clipping
    # cantando bajo durante 3 s: aconseja subir la ganancia
    for _ in range(40):
        now[0] += 0.08
        m.update(0.01, 0.01, True)          # −40 dBFS
    assert "sube" in m.advice().lower()
    assert db_frac(-60) == 0 and db_frac(0) == 1 and abs(db_frac(-30) - 0.5) < 1e-9


# ---- salida general --------------------------------------------------------------------------
def test_output_limiter_and_loudness_gain_in_the_player():
    from karaoke_app.player import MultitrackPlayer

    p = MultitrackPlayer()
    n = SR
    p.tracks = {"drums": np.full((n, 2), 0.6, np.float32), "bass": np.full((n, 2), 0.6, np.float32)}
    p.length, p.samplerate = n, SR
    p.playing = True
    out = np.zeros((512, 2), np.float32)
    for _ in range(6):
        p._callback(out, 512, None, None)
    assert np.abs(out).max() <= 10 ** (-1 / 20) + 1e-6   # 1,2 sin limitar: antes se recortaba a 1
    assert p.out_limit_db > 2
    # igualar el volumen: la ganancia se aplica a la música
    p2 = MultitrackPlayer()
    p2.tracks = {"drums": np.full((n, 2), 0.1, np.float32)}
    p2.length, p2.samplerate = n, SR
    p2.set_norm_gain(0.5)
    pa, _ = p2.mix_routes(0, 256)
    assert np.allclose(pa, 0.05)
    assert p2.output_latency == 0.0
    p2.set_mic_volume(5)
    assert p2.mic_volume == 2.0


# ---- sonoridad (LUFS) ------------------------------------------------------------------------
def test_integrated_loudness_and_gain():
    from karaoke_app import loudness

    t = np.arange(SR * 5) / SR
    s = 0.1 * np.sin(2 * np.pi * 1000 * t)
    assert abs(loudness.integrated_loudness(np.stack([s, s], 1), SR) - (-20.0)) < 0.1
    assert abs(loudness.integrated_loudness(s, 44100) - (-23.0)) < 0.25
    assert loudness.integrated_loudness(np.zeros((SR * 2, 2)), SR) == -70.0
    # el silencio del principio no cuenta (puerta absoluta y relativa)
    with_silence = np.concatenate([np.zeros(SR * 5), s])
    assert abs(loudness.integrated_loudness(with_silence, SR) - (-23.0)) < 0.2
    assert abs(20 * np.log10(loudness.gain_for(-20.0)) - 6.0) < 1e-9
    assert abs(20 * np.log10(loudness.gain_for(-8.0)) + 6.0) < 1e-9
    assert loudness.gain_for(-40.0) == 10 ** (6 / 20)   # como mucho +6 dB
    assert loudness.gain_for(0.0) == 1.0                 # sin medir


def test_loudness_is_saved_and_applied_on_load(libdir):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config, loudness
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui import main_window as mw

    app = QApplication.instance() or QApplication([])
    L = Library()
    song = _song_with_melody(L, libdir)
    assert song.loudness == 0.0                         # columna nueva, sin medir
    value = loudness.measure_song(song)
    assert -40 < value < -5
    settings = config.Settings()
    jobs = JobQueue(L, settings)
    w = mw.MainWindow(L, settings, jobs)
    w.current_song = song
    assert w._load_current()
    # sin medir: suena tal cual y se mide en segundo plano
    import time

    deadline = time.monotonic() + 20
    while not L.get(song.id).loudness and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.05)
    for _ in range(15):
        app.processEvents()
        time.sleep(0.05)
    measured = L.get(song.id).loudness
    assert abs(measured - value) < 0.05
    assert abs(w.player.norm_gain - loudness.gain_for(measured)) < 1e-9
    settings.normalize_loudness = False
    w.apply_loudness()
    assert w.player.norm_gain == 1.0
    w.close()
    jobs.shutdown()
    L.close()


# ---- latencia --------------------------------------------------------------------------------
def test_latency_estimate_finds_the_delay():
    from karaoke_app import latency

    for sr in (44100, 48000):
        sig = latency.probe_signal(sr)
        for delay in (96, 333, 720):
            rec = np.zeros(len(sig))
            rec[delay:] = 0.2 * sig[:-delay]
            rec += 0.002 * np.random.default_rng(delay).standard_normal(len(sig))
            d, conf = latency.estimate_delay(sig, rec, sr)
            assert abs(d * sr - delay) < 1.0 and conf > 0.5
    d, conf = latency.estimate_delay(sig, np.zeros(len(sig)), 48000)
    assert conf == 0.0
    r = latency.LatencyResult(9.0, 8.0, 0.9, True)
    assert r.good and not latency.LatencyResult(22.0, 8.0, 0.9, True).good


# ---- interfaz --------------------------------------------------------------------------------
def test_karaoke_keys_and_wheel_change_mic_and_music(libdir, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QKeyEvent, QWheelEvent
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
    jobs = JobQueue(L, settings)
    w = mw.MainWindow(L, settings, jobs)
    p = w.player
    monkeypatch.setattr(p, "play", lambda: setattr(p, "playing", True))
    w.current_song = song
    w._load_current()
    w.open_karaoke()
    k = w.karaoke
    k.resize(1280, 720)

    def press(key, mods=Qt.NoModifier):
        k.keyPressEvent(QKeyEvent(QKeyEvent.KeyPress, key, mods))

    vol0 = p.mic_volume
    press(Qt.Key_PageUp)
    press(Qt.Key_PageUp)
    assert abs(p.mic_volume - (vol0 + 0.1)) < 1e-6
    assert abs(w.mic_panel.volume.value() - p.mic_volume) < 1e-6   # el panel del micro se entera
    assert settings.mic_fx["volume"] == p.mic_volume
    press(Qt.Key_PageDown)
    assert abs(p.mic_volume - (vol0 + 0.05)) < 1e-6
    m0 = p.master
    press(Qt.Key_Down, Qt.ShiftModifier)
    assert abs(p.master - (m0 - 0.05)) < 1e-6 and abs(p.mic_volume - (vol0 + 0.05)) < 1e-6
    assert k.canvas.volume_focus == "music" and k.canvas.volume_until > 0

    def wheel(dy, mods=Qt.NoModifier):
        ev = QWheelEvent(QPointF(640, 360), QPointF(640, 360), QPoint(0, 0), QPoint(0, dy),
                         Qt.NoButton, mods, Qt.NoScrollPhase, False)
        k.wheelEvent(ev)

    wheel(-120)
    assert abs(p.mic_volume - vol0) < 1e-6
    wheel(240, Qt.ShiftModifier)
    assert abs(p.master - (m0 + 0.05)) < 1e-6
    for _ in range(60):
        press(Qt.Key_PageUp)
    assert p.mic_volume == 2.0
    # medidor pequeño con el micro encendido
    monkeypatch.setattr(p, "set_mic_enabled", lambda on: setattr(p, "mic_enabled", on))
    from karaoke_app.mic_fx import MicChain

    p.mic_enabled = True
    p.mic_chain = MicChain(p.samplerate, p.mic_params)
    p.mic_analyzer = MicAnalyzer(p.samplerate)
    p.mic_chain.process(np.full(256, 0.05))
    p.seek(6.0)
    k.tick()
    assert k.canvas.mic_meter.db > -60
    k.change_mic(-1.0)
    k.tick()
    app.processEvents()
    if os.environ.get("KARAOKE_SHOTS"):
        k.change_mic(+0.85)
        k.tick()
        k.canvas.grab().save(os.environ["KARAOKE_SHOTS"] + "/captura_volumen_micro_musica.png")
    k.close()
    w.close()
    jobs.shutdown()
    L.close()


def test_mic_panel_meter_wizard_and_scarlett_profile(libdir, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.mic_fx import SCARLETT_SM57, MicChain, MicSuggestion
    from karaoke_app.pitch import MicAnalyzer
    from karaoke_app.ui import main_window as mw
    from karaoke_app.ui import mic_panel as mpm

    app = QApplication.instance() or QApplication([])
    if os.environ.get("KARAOKE_SHOTS"):
        from karaoke_app.app import STYLE, dark_palette

        app.setStyle("Fusion")
        app.setPalette(dark_palette())
        app.setStyleSheet(STYLE)
    L = Library()
    settings = config.Settings()
    jobs = JobQueue(L, settings)
    w = mw.MainWindow(L, settings, jobs)
    p = w.player

    def fake_mic(on):
        p.mic_enabled = on
        p.mic_chain = MicChain(p.samplerate, p.mic_params) if on else None
        p.mic_analyzer = MicAnalyzer(p.samplerate) if on else None
    monkeypatch.setattr(p, "set_mic_enabled", fake_mic)
    monkeypatch.setattr(p, "configure", lambda **kw: None)
    w.resize(1280, 860)
    w.show()
    w.show_page(w.PAGE_MIC)
    mp = w.mic_panel
    # Asistente: se simula que el diálogo devuelve una sugerencia
    sug = MicSuggestion(14.0, -42.0, -62.0, -26.0, "", True)

    class FakeWizard:
        def __init__(self, *a, **k):
            self.result_ = sug

        def exec(self):
            return QDialog.Accepted
    RealWizard = mpm.MicWizard
    monkeypatch.setattr(mpm, "MicWizard", FakeWizard)
    mp.run_wizard()
    assert p.mic_enabled
    assert p.mic_params.trim_db == 14 and p.mic_params.gate_db == -42 and mp.trim.value() == 14
    assert settings.mic_fx["trim_db"] == 14
    # Medidor: un pico que satura enciende el piloto y el consejo
    ch = p.mic_chain
    ch.params = p.mic_params
    ch.process(np.full(512, 0.999))
    mp.tick()
    assert mp.rows[0].meter.state.clipping and "satura" in mp.hint.text().lower()
    assert "Puerta" in mp.dyn.text()
    # Perfil Scarlett sin la tarjeta conectada: pone el resto y lo dice
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: shown.append(a[2]))
    mp.apply_scarlett_profile()
    assert settings.mic_preset == SCARLETT_SM57 and settings.audio_samplerate == 48000
    assert settings.audio_blocksize == 128 and settings.input_channel == 0
    assert p.mic_params.trim_db == 12 and p.mic_params.hpf_on and p.mic_params.hpf_hz == 80
    assert "No encuentro la Scarlett" in shown[0] and "Direct Monitor" in shown[0]
    # El diálogo del asistente de verdad se crea y avanza
    dlg = RealWizard(p, mp)
    dlg._start()
    assert dlg._phase == "silence"
    dlg._noise = {"rms": 1e-4}
    dlg._phase = "sing"
    ch.process(0.05 * np.sin(np.arange(SR) * 0.06))
    dlg._finish(ch.take_stats())
    assert dlg.result_ is not None and dlg.btn_apply.isEnabled()
    dlg.close()
    # Prueba de latencia: el diálogo se abre (sin tarjeta no se mide)
    ld = mpm.LatencyDialog(p, settings, mp)
    assert "pitido" in ld.text.text()
    ld.close()
    if os.environ.get("KARAOKE_SHOTS"):
        ch.process(np.full(512, 0.2))
        for _ in range(3):
            mp.tick()
        app.processEvents()
        w.grab().save(os.environ["KARAOKE_SHOTS"] + "/captura_micro_ganancia.png")
    w.close()
    jobs.shutdown()
    L.close()
