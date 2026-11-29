"""Pruebas básicas: biblioteca, lectura de audio, mezclador y separación (con un modelo de prueba)."""
import os
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture()
def libdir(tmp_path, monkeypatch):
    from karaoke_app import config

    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path / "biblioteca")
    monkeypatch.setattr(config, "SONGS_DIR", tmp_path / "biblioteca" / "canciones")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "biblioteca" / "karaoke.db")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "biblioteca" / "ajustes.json")
    return tmp_path


def make_song(path: Path, seconds=3.0, sr=44100, title=None, artist=None):
    t = np.arange(int(seconds * sr)) / sr
    data = np.stack([0.3 * np.sin(2 * np.pi * 440 * t), 0.3 * np.sin(2 * np.pi * 220 * t)], 1)
    sf.write(str(path), data.astype(np.float32), sr)
    if title:
        import mutagen

        f = mutagen.File(str(path), easy=True)
        if f.tags is None:
            f.add_tags()
        f["title"] = title
        f["artist"] = artist or ""
        f.save()
    return path


def test_metadata_mp3_and_flac(tmp_path):
    from karaoke_app.audio_io import read_metadata

    flac = make_song(tmp_path / "x.flac", title="Bésame", artist="Ana")
    m = read_metadata(flac)
    assert (m.title, m.artist) == ("Bésame", "Ana")
    assert abs(m.duration - 3.0) < 0.05

    mp3 = make_song(tmp_path / "Queen - Bohemian Rhapsody.mp3")
    m = read_metadata(mp3)
    assert (m.artist, m.title) == ("Queen", "Bohemian Rhapsody")
    assert abs(m.duration - 3.0) < 0.2


def test_library_import_dedup_delete(libdir):
    from karaoke_app import library as lib

    src = make_song(libdir / "Ana - Canción.flac")
    L = lib.Library()
    s = L.import_file(src)
    assert s.status == lib.IMPORTED and s.original_path.exists()
    assert s.folder.startswith("0001_ana-cancion")
    # mismo contenido con otro nombre: no se duplica
    copy = libdir / "otra.flac"
    copy.write_bytes(src.read_bytes())
    assert L.import_file(copy).id == s.id
    assert len(L.all_songs()) == 1
    assert len(L.all_songs("ana")) == 1 and not L.all_songs("zzz")
    with pytest.raises(ValueError):
        L.import_file(libdir / "a.wav")
    L.set_status(s.id, lib.SEPARATING)
    L.close()
    # al reabrir, los trabajos a medias vuelven a "importada"
    L = lib.Library()
    assert L.get(s.id).status == lib.IMPORTED
    L.delete(s.id)
    assert not s.folder_path.exists() and L.get(s.id) is None


def test_mixer_gains_mute_solo(tmp_path):
    from karaoke_app.player import MultitrackPlayer

    paths = {}
    for i, name in enumerate(["vocals", "drums"]):
        p = tmp_path / f"{name}.flac"
        sf.write(str(p), np.full((1000, 2), 0.1 * (i + 1), np.float32), 44100)
        paths[name] = p
    pl = MultitrackPlayer()
    pl.load(paths)
    assert np.allclose(pl.mix(0, 10), 0.3, atol=1e-3)
    pl.set_gain("vocals", 0.5)
    assert np.allclose(pl.mix(0, 10), 0.25, atol=1e-3)
    pl.set_mute("drums", True)
    assert np.allclose(pl.mix(0, 10), 0.05, atol=1e-3)
    pl.set_mute("drums", False)
    pl.set_solo("drums", True)
    assert np.allclose(pl.mix(0, 10), 0.2, atol=1e-3)
    # al final de la canción rellena con silencio
    tail = pl.mix(995, 10)
    assert np.allclose(tail[5:], 0)
    pl.seek(1.0)
    assert pl.position == 1000


def test_separation_pipeline_with_test_model(tmp_path):
    torch = pytest.importorskip("torch")
    from demucs.htdemucs import HTDemucs

    from karaoke_app.separation import Cancelled, separate

    torch.manual_seed(0)
    model = HTDemucs(sources=["drums", "bass", "other", "vocals"], channels=8, depth=2,
                     t_layers=1, segment=2).eval()
    src = make_song(tmp_path / "s.mp3", seconds=5.0, sr=48000)  # fuerza remuestreo a 44.1 kHz
    steps = []
    out = separate(src, tmp_path / "stems", mode="demucs", device_pref="cpu", _model_override=model,
                   progress=lambda f, m: steps.append(f))
    assert set(out) == {"vocals", "drums", "bass", "other"}
    for p in out.values():
        info = sf.info(str(p))
        assert info.samplerate == 44100 and info.channels == 2
        assert abs(info.frames / 44100 - 5.0) < 0.05
    assert steps[-1] == 1.0 and steps == sorted(steps)
    assert not list((tmp_path / "stems").glob("*.tmp.flac"))

    ev = threading.Event()
    ev.set()
    with pytest.raises(Cancelled):
        separate(src, tmp_path / "stems2", mode="demucs", device_pref="cpu", _model_override=model,
                 cancel_event=ev)

    # Modo karaoke: RoFormer (simulado) saca la voz principal y Demucs reparte el resto en coros,
    # batería, bajo y otros. La voz de RoFormer llega a 48 kHz y se convierte a 44,1 kHz.
    calls = []

    def fake_roformer(path, model_file, on_step, check_cancel):
        calls.append(model_file)
        for f in (0.5, 1.0):
            on_step(f)
        n = 48000 * 5
        lead = np.full((n, 2), 0.2, np.float32)
        rest = np.random.default_rng(0).uniform(-0.1, 0.1, (n, 2)).astype(np.float32)
        return lead, rest, 48000

    steps = []
    out = separate(src, tmp_path / "stems3", mode="karaoke", device_pref="cpu", _model_override=model,
                   _roformer_override=fake_roformer, progress=lambda f, m: steps.append(f))
    assert calls == ["mel_band_roformer_karaoke_becruily.ckpt"]
    assert set(out) == {"vocals", "backing", "drums", "bass", "other"}
    lead, sr = sf.read(str(out["vocals"]))
    assert sr == 44100 and abs(len(lead) / sr - 5.0) < 0.05
    assert abs(float(np.median(lead)) - 0.2) < 0.01
    assert steps == sorted(steps) and steps[-1] == 1.0


def test_ui_smoke(libdir, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    L = Library()
    settings = config.Settings()
    jobs = JobQueue(L, settings)
    monkeypatch.setattr(jobs, "enqueue_separation", lambda sid: None)
    w = MainWindow(L, settings, jobs)
    w.show()
    w.import_files([make_song(libdir / "Ana - Uno.flac"), make_song(libdir / "Beto - Dos.mp3")])
    assert w.table.rowCount() == 2
    w.table.selectRow(0)
    app.processEvents()
    assert w.current_song is not None
    w.search.setText("beto")
    assert w.table.rowCount() == 1
    w.grab().save(str(libdir / "ui.png"))
    w.close()
    L.close()


def test_console_log_when_pythonw(tmp_path, monkeypatch):
    """Con pythonw no hay stdout/stderr: deben ir a un archivo y no romper al escribir."""
    from karaoke_app import app, config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "datos")
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    log = app.setup_console_log()
    print("hola desde la app")
    sys.stderr.write("aviso\n")
    sys.stdout.flush()
    text = log.read_text(encoding="utf-8")
    assert "hola desde la app" in text and "aviso" in text
