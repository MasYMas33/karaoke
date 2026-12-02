"""Fase 5: vídeo en la pantalla de karaoke, cambio de tono y de velocidad."""
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import libdir, make_song  # noqa: E402,F401
from test_karaoke import _ready_song  # noqa: E402

pedalboard = pytest.importorskip("pedalboard")
av = pytest.importorskip("av")


def _peak_hz(x: np.ndarray, sr: int) -> float:
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return float(np.argmax(spec) * sr / len(x))


def make_video(path: Path, seconds=4.0, fps=25, size=(320, 180)):
    """Vídeo de prueba: el color rojo sube con el tiempo (así se sabe qué fotograma se ve)."""
    w, h = size
    c = av.open(str(path), "w")
    s = c.add_stream("mpeg4", rate=fps)
    s.bit_rate = 4_000_000
    s.width, s.height, s.pix_fmt = w, h, "yuv420p"
    yy, xx = np.mgrid[0:h, 0:w]
    for i in range(int(seconds * fps)):
        t = i / fps
        a = np.zeros((h, w, 3), np.uint8)
        a[..., 0] = min(255, int(t * 50))
        a[..., 1] = (120 + 80 * np.sin(xx / 23 + t * 2)).astype(np.uint8)
        a[..., 2] = (150 + 90 * np.cos(yy / 17 - t * 3)).astype(np.uint8)
        for pk in s.encode(av.VideoFrame.from_ndarray(a, format="rgb24")):
            c.mux(pk)
    for pk in s.encode():
        c.mux(pk)
    c.close()
    return path


# ---- tono y velocidad --------------------------------------------------------------------------
def test_stretch_changes_pitch_without_tempo_and_tempo_without_pitch():
    from karaoke_app import transform

    sr = 22050
    t = np.arange(sr * 2) / sr
    x = np.stack([0.3 * np.sin(2 * np.pi * 440 * t)] * 2, 1).astype(np.float32)
    up = transform.stretch(x, sr, 1.0, 2)
    assert abs(len(up) - len(x)) < sr * 0.02
    assert abs(_peak_hz(up[sr // 2: sr * 3 // 2, 0], sr) - 440 * 2 ** (2 / 12)) < 6
    slow = transform.stretch(x, sr, 0.8, 0)
    assert abs(len(slow) - len(x) / 0.8) < sr * 0.03
    assert abs(_peak_hz(slow[sr // 2: sr * 3 // 2, 0], sr) - 440) < 6
    assert transform.stretch(x, sr, 1.0, 0) is x
    assert transform.clamp_semitones(9) == 6 and transform.clamp_tempo(0.5) == pytest.approx(0.7)
    assert transform.clamp_tempo(0.93) == pytest.approx(0.95)
    assert transform.describe(0.9, -2) == "Tono -2 · Velocidad 90 %"


def test_transformer_renders_in_background_and_caches(tmp_path):
    from karaoke_app import transform

    sr = 22050
    tracks = {n: np.random.default_rng(i).normal(0, 0.05, (sr * 3, 2)).astype(np.float32)
              for i, n in enumerate(("vocals", "drums"))}
    tr = transform.Transformer(cache_dir=tmp_path)
    tr.request("cancion1", tracks, sr, 1.25, 3)
    assert tr.busy
    for _ in range(300):
        ready = tr.take()
        if ready:
            break
        time.sleep(0.02)
    key, tempo, semis, out = ready
    assert (key, tempo, semis) == ("cancion1", 1.25, 3)
    assert set(out) == {"vocals", "drums"} and len(out["vocals"]) == len(out["drums"]) == int(round(sr * 3 / 1.25))
    time.sleep(0.5)  # la caché se escribe justo después
    cached = transform.cache_load(transform.cache_key("cancion1", sr, 1.25, 3), tracks, tmp_path)
    assert cached is not None and len(cached["drums"]) == len(out["drums"])
    # Pedir lo original no procesa nada: devuelve las pistas tal cual
    tr.request("cancion1", tracks, sr, 1.0, 0)
    assert tr.take()[3] is tracks
    # La caché se recorta por tamaño
    transform.prune_cache(tmp_path, limit=0)
    assert not any(tmp_path.iterdir())


def test_player_keeps_song_time_when_tempo_changes():
    from karaoke_app.player import MultitrackPlayer

    p = MultitrackPlayer()
    sr = 1000
    orig = {"vocals": np.zeros((10_000, 2), np.float32), "drums": np.zeros((10_000, 2), np.float32)}
    p.tracks = p.original_tracks = orig
    p.samplerate, p.length = sr, 10_000
    p.seek(4.0)
    assert p.time == pytest.approx(4.0) and p.duration == pytest.approx(10.0)
    slow = {n: np.zeros((12_500, 2), np.float32) for n in orig}   # al 80 %
    p.set_variant(slow, 0.8, -1)
    assert p.position == 5_000 and p.time == pytest.approx(4.0) and p.duration == pytest.approx(10.0)
    assert p.semitones == -1
    p.seek(8.0)
    assert p.position == 10_000
    p.position += 1250  # 1,25 s reales al 80 % son 1 s de canción
    assert p.time == pytest.approx(9.0)
    p.set_variant({"otra": np.zeros((5, 2), np.float32)}, 1.0, 0)  # pistas distintas: se ignora
    assert p.tempo == 0.8


def test_reference_follows_key_change(tmp_path):
    from karaoke_app import config
    from karaoke_app.pitch import Reference
    from karaoke_app.player import MultitrackPlayer
    from karaoke_app.singing import SingSession

    p = MultitrackPlayer()
    ses = SingSession(p, config.Settings(), scores_path=tmp_path / "p.json")
    midi = np.full(500, np.nan)
    midi[100:300] = 60.0
    ref = Reference(midi)
    ses.loader.result = ref
    ses.update()
    first = ses.scorer
    first.add(1.5, 60.0)
    assert ses.reference is ref and first.hits == 1
    p.semitones = 2
    shifted = ses.reference
    assert shifted is not ref and shifted.at(1.5) == 62.0 and ses.reference is shifted
    ses.update()
    assert ses.scorer is not first and ses.scorer.ref is shifted and ses.scorer.hits == 1


# ---- vídeo -------------------------------------------------------------------------------------
def test_video_reader_follows_requested_time(tmp_path):
    from karaoke_app.video import VideoReader

    path = make_video(tmp_path / "v.mp4")
    r = VideoReader(path)
    r.want(1.0)
    assert r.wait_ready()

    def red_at(t):
        r.want(t)
        end = time.monotonic() + 3
        while time.monotonic() < end and abs(r.image_time - t) > 0.05:
            time.sleep(0.01)
        return r.image_time, r.image.pixelColor(3, 3).red()

    t, red = red_at(3.0)
    assert abs(t - 3.0) <= 0.05 and abs(red - 150) < 30
    t, red = red_at(0.5)  # salto atrás
    assert abs(t - 0.5) <= 0.05 and abs(red - 25) < 30
    r.close()
    loop = VideoReader(path, loop=True)
    loop.want(9.0)  # 9 s en un vídeo de 4 s: 1 s
    end = time.monotonic() + 3
    while time.monotonic() < end and abs(loop.image_time - 1.0) > 0.05:
        time.sleep(0.01)
    assert abs(loop.image_time - 1.0) <= 0.05
    loop.close()


def test_side_video_is_found_on_import(libdir):
    from karaoke_app.library import Library

    L = Library()
    audio = make_song(libdir / "Ana - Uno.mp3".replace(".mp3", ".flac"))
    video = make_video(libdir / "Ana - Uno.mp4", seconds=1)
    song = L.import_file(audio, link=True)
    assert song.video_path == video.resolve()
    assert song.key_shift == 0 and song.tempo == 1.0 and song.video_offset == 0.0
    L.update(song.id, key_shift=-3, tempo=0.9, video_offset=0.4)
    s = L.get(song.id)
    assert (s.key_shift, s.tempo, s.video_offset) == (-3, 0.9, 0.4)
    L.close()


# ---- interfaz ----------------------------------------------------------------------------------
def test_karaoke_screen_with_video_and_tone(libdir, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config, transform
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui import main_window as mw

    monkeypatch.setattr(transform, "CACHE_DIR", libdir / "cache")
    app = QApplication.instance() or QApplication([])
    if os.environ.get("KARAOKE_SHOTS"):
        from karaoke_app.app import STYLE, dark_palette

        app.setStyle("Fusion")
        app.setPalette(dark_palette())
        app.setStyleSheet(STYLE)
    L = Library()
    make_video(libdir / "Ana - Uno.mp4", seconds=12, size=(640, 360))
    song = _ready_song(L, libdir, seconds=12.0)
    assert song.video_path is not None
    settings = config.Settings()
    jobs = JobQueue(L, settings)
    w = mw.MainWindow(L, settings, jobs)
    p = w.player
    monkeypatch.setattr(p, "play", lambda: setattr(p, "playing", True))
    w.resize(1280, 760)
    w.show()
    w.current_song = song
    w.sing_selected()
    k = w.karaoke
    k.resize(1280, 720)
    out = Path(os.environ.get("KARAOKE_SHOTS", libdir))

    # El vídeo de la canción va al ritmo de la canción
    p.seek(7.9)
    for _ in range(200):
        k._song_checked = 0
        k.tick()
        r = k.video.reader
        if r is not None and abs(r.image_time - 7.9) < 0.06:
            break
        time.sleep(0.02)
    assert k.video.kind == "cancion" and k.canvas.video_image is not None
    assert abs(k.video.reader.image_time - 7.9) < 0.06
    k.tick()
    k.canvas.show_hints = False

    # Sube 2 semitonos y baja al 90 %: mientras se prepara sigue sonando igual
    msg = w.set_tone(0.9, 2)
    assert msg == "Tono +2 · Velocidad 90 %" and p.tempo == 1.0
    for _ in range(500):
        w._tick()
        if p.tempo != 1.0:
            break
        time.sleep(0.02)
    assert p.tempo == pytest.approx(0.9) and p.semitones == 2
    assert p.time == pytest.approx(7.9, abs=0.01)
    assert w.mixer_box.tone.key_label.text() == "+2" and w.mixer_box.tone.tempo_label.text() == "90 %"
    assert L.get(song.id).key_shift == 2 and L.get(song.id).tempo == pytest.approx(0.9)
    k.canvas.osd = ""
    k.tick()
    assert k.canvas.tone_text == "Tono +2 · Velocidad 90 %"
    k.canvas.grab().save(str(out / "karaoke_video.png"))

    # Teclas en la pantalla de karaoke
    k.change_tone(0, -1)
    assert w.tone_target() == (pytest.approx(0.9), 1)
    k.reset_tone()
    for _ in range(100):
        w._tick()
        if p.tempo == 1.0:
            break
        time.sleep(0.02)
    assert p.tempo == 1.0 and p.semitones == 0 and L.get(song.id).key_shift == 0
    k.nudge_video(+0.1)
    assert L.get(song.id).video_offset == pytest.approx(0.1)

    # Al volver a cargarla, recupera su tono guardado (de la caché: al momento)
    w.set_tone(0.9, 2)
    for _ in range(300):
        w._tick()
        if p.tempo != 1.0:
            break
        time.sleep(0.02)
    time.sleep(0.5)
    w._unload()
    w.current_song = L.get(song.id)
    assert w._load_current()
    for _ in range(200):
        w._tick()
        if p.semitones == 2:
            break
        time.sleep(0.02)
    assert p.semitones == 2 and p.tempo == pytest.approx(0.9)

    # Sin vídeo: fondo animado
    k.toggle_video()
    k._song_checked = 0
    k.tick()
    assert k.video.reader is None and k.canvas.video_image is None
    p.seek(7.9)
    p.playing = True
    p.master_level = 0.6
    k.canvas.osd = ""
    for _ in range(10):
        k.tick()
    k.canvas.grab().save(str(out / "karaoke_fondo_animado.png"))
    p.playing = False

    # Ficha y mezclador con los controles nuevos
    w.show_page(w.PAGE_SONG)
    w.tabs.setCurrentWidget(w.mixer_box)
    w.show_side(w.SIDE_INFO) if hasattr(w, "SIDE_INFO") else None
    w.refresh()
    app.processEvents()
    w.grab().save(str(out / "mezclador_tono.png"))
    k.close()
    w.close()
    L.close()


def test_settings_dialog_has_video_options(libdir):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.ui.settings_window import SettingsWindow as SettingsDialog

    app = QApplication.instance() or QApplication([])  # noqa: F841
    s = config.Settings()
    d = SettingsDialog(s)
    d.video_mode.setCurrentIndex(d.video_mode.findData("fondo"))
    d.video_folder.setText(str(libdir))
    d.video_dim.setValue(30)
    d.apply()
    s2 = config.Settings.load()
    assert s2.video_mode == "fondo" and s2.video_folder == str(libdir) and s2.video_dim == pytest.approx(0.3)
    d.close()


def test_mic_times_follow_tempo():
    from karaoke_app.pitch import MicAnalyzer

    sr = 22050
    an = MicAnalyzer(sr)
    an.rate = 0.8  # al 80 %: 1 s real son 0,8 s de canción
    x = (0.3 * np.sin(2 * np.pi * 220 * np.arange(sr) / sr)).astype(np.float32)
    for i in range(0, sr, 1024):
        an.push(x[i:i + 1024], 10.0 + i / sr * 0.8)
    items = an.process()
    assert items and 10.0 < items[0][0] < 10.05 and abs(items[-1][0] - 10.8) < 0.05
    assert abs(items[len(items) // 2][1] - 57) < 0.3
