"""Fase 4: efectos del micro, detección de tono, puntuación, reproductor con micro y pantallas."""
import os
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import libdir, make_song  # noqa: E402,F401
from test_karaoke import SPEC, _lyrics  # noqa: E402

SR = 48000


def tone(midi, seconds, sr=SR, amp=0.3):
    """Nota con armónicos (parecida a una voz) para probar el detector."""
    f = 440.0 * 2 ** ((midi - 69) / 12)
    t = np.arange(int(seconds * sr)) / sr
    x = sum(np.sin(2 * np.pi * f * k * t) / k for k in range(1, 6))
    return (amp * x / 2).astype(np.float64)


# Melodía de la canción de prueba: (inicio, fin, nota MIDI), cuadrada con la letra de SPEC
MELODY = [(5.0, 5.5, 57), (5.5, 6.5, 60), (7.0, 7.4, 62), (7.4, 7.6, 64), (7.6, 8.5, 62),
          (9.0, 10.0, 60), (25.0, 25.5, 64), (25.5, 25.7, 62), (25.7, 27.0, 60)]


def melody_audio(seconds, sr, shift=0.0, wrong=()):
    x = np.zeros(int(seconds * sr))
    for i, (s, e, m) in enumerate(MELODY):
        if e > seconds:
            break
        note = m + shift + (3 if i in wrong else 0)
        seg = tone(note, e - s, sr)
        a = int(s * sr)
        x[a:a + len(seg)] = seg
    return x


# ---- efectos ---------------------------------------------------------------------------------
def test_chain_without_effects_is_transparent():
    from karaoke_app.mic_fx import FX_PRESETS, FxParams, MicChain

    c = MicChain(SR, FxParams.from_dict(FX_PRESETS["Sin efectos"]))
    x = tone(60, 0.2)
    out = np.vstack([c.process(x[i:i + 256]) for i in range(0, len(x), 256)])
    assert out.shape == (len(x), 2)
    # el limitador sigue puesto (seguridad): no cambia nada por debajo del techo, solo retrasa 2 ms
    d = c.limiter.latency
    assert np.allclose(out[d:, 0], x[:-d], atol=1e-6) and np.allclose(out[d:, 1], x[:-d], atol=1e-6)


def test_all_presets_are_stable_and_fast_enough():
    import time

    from karaoke_app.mic_fx import FX_PRESETS, FxParams, MicChain

    x = tone(64, 1.0) + 0.001 * np.random.default_rng(0).standard_normal(SR)
    for name, data in FX_PRESETS.items():
        c = MicChain(SR, FxParams.from_dict(data))
        t0 = time.perf_counter()
        out = np.vstack([c.process(x[i:i + 256]) for i in range(0, len(x), 256)])
        took = time.perf_counter() - t0
        assert np.isfinite(out).all() and np.abs(out).max() <= 1.0, name
        assert took < 0.6, f"{name}: {took:.2f} s para 1 s de audio"


def test_echo_delay_and_reverb_tail():
    from karaoke_app.mic_fx import FxParams, MicChain

    imp = np.zeros(SR)
    imp[0] = 1.0
    p = FxParams(gate_on=False, eq_on=False, comp_on=False, reverb_on=False, echo_on=True,
                 echo_ms=250, echo_feedback=0.5, echo_mix=1.0, hpf_on=False, limit_on=False)
    out = np.vstack([MicChain(SR, p).process(imp)])
    d = int(0.25 * SR)
    assert abs(out[d, 0] - 1.0) < 1e-6 and abs(out[2 * d, 0] - 0.5) < 1e-6
    p = FxParams(gate_on=False, eq_on=False, comp_on=False, reverb_mix=1.0, reverb_size=0.8, hpf_on=False)
    c = MicChain(SR, p)
    sig = np.zeros(SR * 3)
    sig[0] = 1.0
    out = np.vstack([c.process(sig[i:i + 512]) for i in range(0, len(sig), 512)])
    e = (out ** 2).sum(axis=1)
    early, late = e[int(0.1 * SR):int(0.4 * SR)].sum(), e[int(2.5 * SR):].sum()
    assert early > 0 and late < early * 0.01  # la cola se apaga


def test_eq_and_gate():
    from karaoke_app.mic_fx import FxParams, MicChain

    low = tone(43, 0.5)[:, None][:, 0] / 3  # ~98 Hz
    base = FxParams(gate_on=False, comp_on=False, reverb_on=False, eq_low=0, eq_mid=0, eq_high=0, hpf_on=False)
    boost = FxParams(gate_on=False, comp_on=False, reverb_on=False, eq_low=9, eq_mid=0, eq_high=0, hpf_on=False)
    a = MicChain(SR, base).process(low)[SR // 10:, 0]
    b = MicChain(SR, boost).process(low)[SR // 10:, 0]
    assert np.abs(b).max() > np.abs(a).max() * 1.8
    # La puerta corta el ruido flojo y deja pasar la voz
    gate = FxParams(gate_on=True, gate_db=-40, eq_on=False, comp_on=False, reverb_on=False)
    c = MicChain(SR, gate)
    noise = 0.001 * np.random.default_rng(1).standard_normal(SR // 2)
    assert np.abs(c.process(noise)[SR // 10:]).max() < 1e-4
    assert np.abs(c.process(tone(60, 0.3))[SR // 10:]).max() > 0.1


# ---- tono -----------------------------------------------------------------------------------------
def test_yin_detects_notes_and_silence():
    from karaoke_app.pitch import hz_to_midi, yin

    for midi in (45, 57, 64, 72, 81):
        f0, _ = yin(tone(midi, 0.05)[None, :2048], SR)
        assert abs(hz_to_midi(f0[0]) - midi) < 0.15, midi
    f0, _ = yin(np.zeros((1, 2048)), SR)
    assert np.isnan(f0[0])


def test_reference_contour_notes_and_cache(tmp_path):
    from karaoke_app import pitch

    sr = 44100
    path = tmp_path / "vocals.wav"
    x = melody_audio(12.0, sr)
    x = x + 0.002 * np.random.default_rng(2).standard_normal(len(x))
    sf.write(str(path), np.stack([x, x], 1).astype(np.float32), sr)
    ref = pitch.reference_contour(path)
    assert (tmp_path / pitch.CACHE_NAME).exists()
    assert abs(ref.at(5.25) - 57) < 0.3 and abs(ref.at(6.0) - 60) < 0.3 and np.isnan(ref.at(11.0))
    notes = [(round(n.start, 1), round(n.end, 1), n.midi) for n in ref.notes]
    assert [n[2] for n in notes] == [57, 60, 62, 64, 62, 60]
    assert abs(notes[0][0] - 5.0) <= 0.05 and abs(notes[1][1] - 6.5) <= 0.05
    again = pitch.reference_contour(path)  # de la caché
    assert np.allclose(np.nan_to_num(again.midi), np.nan_to_num(ref.midi), atol=1e-3)


def _sing(analyzer, x, start_time, block=256):
    items = []
    for i in range(0, len(x), block):
        analyzer.push(x[i:i + block].astype(np.float32), start_time + i / analyzer.sr)
        if len(analyzer.queue) > 50:
            items += analyzer.process()
    return items + analyzer.process()


def test_scoring_good_octave_and_bad_singers(tmp_path):
    from karaoke_app.pitch import MicAnalyzer, Reference, clean_contour, track_pitch
    from karaoke_app.scoring import Scorer

    ref = Reference(clean_contour(track_pitch(melody_audio(11.0, 22050), 22050)))
    results = {}
    for who, shift, wrong in (("bien", 0, ()), ("octava", -12, ()), ("mal", 0, (0, 1, 2, 4, 5)),
                              ("calla", None, ())):
        sc = Scorer(ref, "normal")
        an = MicAnalyzer(SR)
        x = np.zeros(int(11 * SR)) if shift is None else melody_audio(11.0, SR, shift, wrong)
        items = _sing(an, x[int(4 * SR):], 4.0)
        assert items and abs(items[0][0] - (4.0 + an.size / 2 / SR)) < 1e-6
        sc.add_many(items)
        results[who] = sc.score
    assert results["bien"] >= 9000
    assert results["octava"] >= 9000  # cantar una octava más grave también vale
    assert results["mal"] < 4000
    assert results["calla"] < 500


def test_score_book(tmp_path):
    from karaoke_app.scoring import ScoreBook, rating_for

    b = ScoreBook(tmp_path / "p.json")
    b.add(1, "Ana", 7000)
    b.add(1, "Beto", 8200)
    b.add(2, "Ana", 9100)
    b2 = ScoreBook(tmp_path / "p.json")
    assert b2.best(1)["singer"] == "Beto" and b2.top(1)[0]["score"] == 9100
    assert rating_for(10000).stars == 5 and rating_for(5000).stars == 2.5


# ---- reproductor con micro -------------------------------------------------------------------
def _player_with_song(seconds=12.0, sr=SR):
    from karaoke_app.mic_fx import FX_PRESETS, FxParams, MicChain
    from karaoke_app.pitch import MicAnalyzer
    from karaoke_app.player import MultitrackPlayer

    p = MultitrackPlayer()
    n = int(seconds * sr)
    p.tracks = {"drums": np.full((n, 2), 0.1, np.float32)}
    p.length, p.samplerate = n, sr
    p.limiter_on = False  # el limitador retrasa 2 ms: aquí se mira la mezcla muestra a muestra
    p.mic_enabled = True
    p.set_mic_params(FxParams.from_dict(dict(FX_PRESETS["Sin efectos"], limit_on=False)))
    p.mic_chain = MicChain(sr, p.mic_params)
    p.mic_analyzer = MicAnalyzer(sr)
    return p


def test_duplex_callback_mixes_mic_and_keeps_running_after_song():
    p = _player_with_song(1.0)
    frames = 512
    indata = np.zeros((frames, 2), np.float32)
    indata[:, 1] = 0.25  # canal 2 de la tarjeta
    out = np.zeros((frames, 2), np.float32)
    p.input_channel = 1
    p.playing = True
    p._duplex_callback(indata, out, frames, None, None)
    assert np.allclose(out, 0.35, atol=1e-5)  # música 0,1 + micro 0,25
    assert p.mic_level == 0.25 and p.position == frames
    assert p.mic_analyzer.queue[-1][1] == 0.0  # se cantó en el instante 0 de la canción
    # Sin "oírme": la salida es solo la música, pero el micro se sigue analizando
    p.mic_monitor = False
    p._duplex_callback(indata, out, frames, None, None)
    assert np.allclose(out, 0.1, atol=1e-6) and len(p.mic_analyzer.queue) == 2
    # Al acabar la canción el micro sigue sonando (no se para el audio)
    p.mic_monitor = True
    p.position = p.length
    p.playing = False
    p._duplex_callback(indata, out, frames, None, None)
    assert np.allclose(out, 0.25, atol=1e-5) and p.mic_analyzer.queue[-1][1] is None


def test_separate_input_stream_goes_through_fifo():
    p = _player_with_song(1.0)
    p._in_stream = object()  # entrada aparte (sin stream real)
    p.playing = True
    for _ in range(3):
        p._input_callback(np.full((200, 1), 0.2, np.float32), 200, None, None)
    out = np.zeros((512, 2), np.float32)
    p._callback(out, 512, None, None)
    assert np.allclose(out[:512], 0.3, atol=1e-5)
    assert len(p._mic_fifo) == 1 and len(p._mic_fifo[0]) == 88


def test_resample_on_forced_rate(tmp_path):
    from karaoke_app.player import MultitrackPlayer

    path = tmp_path / "a.wav"
    sf.write(str(path), np.zeros((44100, 2), np.float32), 44100)
    p = MultitrackPlayer()
    p.forced_rate = 48000
    p.load({"drums": path})
    assert p.samplerate == 48000 and abs(p.length - 48000) <= 1


# ---- interfaz ---------------------------------------------------------------------------------
def _song_with_melody(L, libdir, seconds=30.0):
    from karaoke_app import library as lib

    sr = 22050
    song = L.import_file(make_song(libdir / "Ana - Uno.flac", seconds=1.0))
    song.stems_dir.mkdir(parents=True, exist_ok=True)
    voice = melody_audio(seconds, sr)
    for stem in ("vocals", "drums", "bass", "other"):
        data = voice if stem == "vocals" else 0.05 * np.sin(2 * np.pi * 110 * np.arange(int(seconds * sr)) / sr)
        sf.write(str(song.stem_path(stem)), np.stack([data, data], 1).astype(np.float32), sr)
    L.set_status(song.id, lib.SEPARATED)
    L.save_lyrics(song.id, _lyrics(SPEC))
    L.set_lyrics_status(song.id, lib.LYR_SYNCED)
    return L.get(song.id)


def test_mic_page_and_karaoke_guide(libdir, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import time

    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.pitch import MicAnalyzer
    from karaoke_app.ui import main_window as mw

    app = QApplication.instance() or QApplication([])
    if os.environ.get("KARAOKE_SHOTS"):  # capturas con el aspecto de la app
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
    # Sin tarjeta de sonido: el micro se "abre" a mano
    def fake_mic(on):
        p.mic_enabled = on
        p.mic_analyzer = MicAnalyzer(p.samplerate) if on else None
    monkeypatch.setattr(p, "set_mic_enabled", fake_mic)
    w.resize(1280, 760)
    w.show()

    # Página del micrófono: presets y efectos
    w.show_page(w.PAGE_MIC)
    assert w.settings_window.mic_visible() and w.settings_window.current_section() == "micro"
    mp = w.mic_panel
    mp.choose_preset("Estadio")
    assert p.mic_params.echo_on and settings.mic_preset == "Estadio"
    mp.sliders["reverb_mix"].slider.setValue(40)
    assert abs(p.mic_params.reverb_mix - 0.4) < 1e-9 and "(cambiado)" in mp.preset.currentText()
    monkeypatch.setattr(mw.MicPanel, "_save_preset", lambda self: (
        settings.mic_presets.__setitem__("Mi voz", self.params.to_dict()),
        setattr(settings, "mic_preset", "Mi voz"), self._refresh_presets()))
    mp._save_preset()
    assert mp.preset.currentData() == "Mi voz" and "Mi voz" in mp.preset_names()
    assert w.cycle_mic_preset() == "Natural"  # tras el último, vuelve al primero
    mp.choose_preset("Sala de conciertos")
    assert w.set_mic_enabled(True) and settings.mic_enabled
    p.mic_level = 0.3
    p.mic_analyzer.last_midi = 69.0
    mp.sync_state()
    mp.tick()
    assert mp.note.text() == "La4" and mp.btn_on.text() == "Apagar micrófono"
    app.processEvents()
    out = Path(os.environ.get("KARAOKE_SHOTS", libdir))
    w.grab().save(str(out / "microfono.png"))

    # Karaoke con guía de tono y puntuación
    w.current_song = song
    w.now_singer = "Beto"
    w.sing_selected()
    k = w.karaoke
    assert k is not None and w.loaded_id == song.id
    w.now_singer = "Beto"
    for _ in range(200):  # la guía se calcula en segundo plano
        w._tick()
        if w.singing.reference is not None:
            break
        time.sleep(0.05)
    ref = w.singing.reference
    assert ref is not None and [n.midi for n in ref.notes][:3] == [57, 60, 62]
    # Beto canta una octava más grave y falla la nota 7,4-7,6 (la canta 3 semitonos alta)
    # Al abrir el audio con la canción, el micro se analiza a la frecuencia de la canción
    an = p.mic_analyzer = MicAnalyzer(p.samplerate)
    sung = melody_audio(8.6, p.samplerate, shift=-12, wrong=(3,))[int(4.5 * p.samplerate):]
    for i in range(0, len(sung), 512):
        an.push(sung[i:i + 512].astype(np.float32), 4.5 + i / p.samplerate)
    p.seek(8.35)
    k.resize(1280, 720)
    k.tick()
    c = k.canvas
    assert c.session is w.singing and c.mic_on and c.show_guide
    live = w.singing.live_score
    assert live is not None and live.score > 7000
    hits = [h for t, m, h in w.singing.trail if 5.1 < t < 6.4]
    assert hits and sum(1 for h in hits if h) / len(hits) > 0.9
    misses = [h for t, m, h in w.singing.trail if 7.45 < t < 7.55]
    assert misses and not any(misses)
    c.show_hints = False
    c.grab().save(str(out / "karaoke_guia_tono.png"))

    # Al terminar: nota final, guardada como récord
    p.position = p.length
    p.playing = False
    k.tick()
    res = w.singing.result
    sc = w.singing.scorer
    diag = (sc.chances if sc else None, an.sr, len(w.singing.trail), w.singing._saved, settings.scoring, p.length, p.position, p.playing)
    assert res is not None, diag
    assert res.singer == "Beto" and res.rating.score == live.score
    assert w.singing.book.best(song.id)["score"] == live.score
    c.grab().save(str(out / "karaoke_puntuacion.png"))
    # Teclas: T oculta la guía, Ctrl+M apaga el micro
    k.toggle_pitch_guide()
    assert not settings.pitch_guide
    k.toggle_mic()
    assert not p.mic_enabled and not settings.mic_enabled
    k.close()
    w.close()
    L.close()


def test_settings_dialog_lists_audio_options(libdir):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.ui.settings_window import SettingsWindow as SettingsDialog

    app = QApplication.instance() or QApplication([])  # noqa: F841
    s = config.Settings()
    d = SettingsDialog(s)
    d.blocksize.setCurrentIndex(d.blocksize.findData(256))
    d.rate.setCurrentIndex(d.rate.findData(48000))
    d.apply()
    s2 = config.Settings.load()
    assert s2.audio_blocksize == 256 and s2.audio_samplerate == 48000
    d.close()
