"""0.16.0: las pistas separadas se guardan en un solo .stem.mp4 (Voz, Coros, Ritmo y Otros)."""
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.test_core import libdir, make_song  # noqa: E402,F401

SR = 44100


def _stems(seconds=4.0, backing=True):
    rng = np.random.default_rng(3)
    n = int(seconds * SR) + 77  # longitud que no es múltiplo de 1024
    t = np.arange(n) / SR
    tone = lambda f, a: (a * np.sin(2 * np.pi * f * t))[:, None].repeat(2, 1).astype(np.float32)  # noqa: E731
    out = {
        "vocals": tone(440, 0.2),
        "drums": (0.05 * rng.standard_normal((n, 2))).astype(np.float32),
        "bass": tone(55, 0.3),
        "other": tone(660, 0.1),
    }
    out["vocals"][SR] = 0.95  # un golpe para comprobar que no hay desfase
    if backing:
        out["backing"] = tone(330, 0.1)
    return out


def _corr(a, b):
    a, b = a[:, 0].astype(np.float64), b[:, 0].astype(np.float64)
    return float(np.dot(a, b) / np.sqrt(np.dot(a, a) * np.dot(b, b)))


def test_escribe_y_lee_el_stem_mp4_sin_desfase(tmp_path):
    from karaoke_app import stemfile

    stems = _stems()
    n = len(stems["vocals"])
    path = stemfile.write(tmp_path / "pistas.stem.mp4", stems, SR)
    assert stemfile.track_names(path) == ["rhythm", "backing", "other", "vocals"]
    man = stemfile.read_ni_manifest(path)
    assert [s["name"] for s in man["stems"]] == ["Ritmo", "Coros", "Otros", "Voz"]

    tracks, sr = stemfile.read(path)
    assert sr == SR
    assert set(tracks) == {"master", "rhythm", "backing", "other", "vocals"}
    for data in tracks.values():
        assert data.shape == (n, 2) and data.dtype == np.float32
    # el golpe de la voz sigue en su muestra exacta: la letra no se adelanta ni se retrasa
    v = tracks["vocals"]
    assert abs(int(np.argmax(np.abs(v[SR - 2000:SR + 2000, 0]))) - 2000) <= 1
    assert _corr(tracks["vocals"], stems["vocals"]) > 0.99
    assert _corr(tracks["rhythm"], stems["drums"] + stems["bass"]) > 0.95
    assert _corr(tracks["master"], sum(stems.values())) > 0.95

    # ocupa bastante menos que los FLAC
    flac = 0
    for name, data in stems.items():
        sf.write(str(tmp_path / f"{name}.flac"), data, SR, subtype="PCM_24")
        flac += (tmp_path / f"{name}.flac").stat().st_size
    assert path.stat().st_size < flac / 2


def test_sin_coros_la_pista_va_en_silencio_y_no_se_muestra(tmp_path):
    from karaoke_app import stemfile

    path = stemfile.write(tmp_path / "x.stem.mp4", _stems(2.0, backing=False), SR)
    assert stemfile.track_names(path) == ["rhythm", "other", "vocals"]
    tracks, _ = stemfile.read(path, ["backing"])
    assert np.abs(tracks["backing"]).max() < 1e-3


def test_separar_guarda_un_stem_mp4_y_la_app_lo_usa(libdir, tmp_path):  # noqa: F811
    torch = pytest.importorskip("torch")
    from demucs.htdemucs import HTDemucs

    from karaoke_app import config, loudness, pitch
    from karaoke_app.audio_io import load_audio
    from karaoke_app.library import Library
    from karaoke_app.player import MultitrackPlayer
    from karaoke_app.separation import separate

    assert config.Settings().stem_format == "stem.mp4"
    torch.manual_seed(0)
    model = HTDemucs(sources=["drums", "bass", "other", "vocals"], channels=8, depth=2,
                     t_layers=1, segment=2).eval()

    def fake_roformer(path, model_file, on_step, check_cancel):
        n = SR * 4
        lead = np.full((n, 2), 0.2, np.float32)
        rest = np.random.default_rng(0).uniform(-0.1, 0.1, (n, 2)).astype(np.float32)
        return lead, rest, SR

    L = Library()
    song = L.import_file(make_song(tmp_path / "Ana - Uno.flac", seconds=4.0))
    # una separación anterior en FLAC: se sustituye
    song.stems_dir.mkdir(parents=True, exist_ok=True)
    for name in config.REQUIRED_STEMS:
        sf.write(str(song.stems_dir / f"{name}.flac"), np.zeros((SR, 2), np.float32), SR)
    kept = {}
    out = separate(song.original_path, song.stems_dir, mode="karaoke", device_pref="cpu",
                   _model_override=model, _roformer_override=fake_roformer, keep=kept, fmt="stem.mp4")
    target = song.stems_dir / "pistas.stem.mp4"
    assert set(out) == {"vocals", "backing", "rhythm", "other"} and set(out.values()) == {target}
    assert sorted(p.name for p in song.stems_dir.iterdir()) == ["pistas.stem.mp4"]
    assert abs(float(np.median(kept["vocals"])) - 0.2) < 0.01  # la letra usa la voz sin comprimir

    song = L.get(song.id)
    assert song.has_stems() and song.uses_stem_file()
    assert song.available_stems() == ["vocals", "backing", "rhythm", "other"]
    assert song.vocals_path == target
    vocals, sr = load_audio(song.vocals_path)
    assert sr == SR and abs(len(vocals) / sr - 4.0) < 0.05
    assert abs(float(np.median(vocals)) - 0.2) < 0.02

    pl = MultitrackPlayer()
    pl.load({n: song.stem_path(n) for n in song.available_stems()})
    assert set(pl.tracks) == {"vocals", "backing", "rhythm", "other"}
    pl.set_gain("vocals", 0.0)
    pl.set_gain("backing", 0.0)
    pl.set_gain("rhythm", 0.0)
    pl.set_gain("other", 0.0)
    assert np.allclose(pl.mix(SR, 64), 0.0)

    song.original_path.unlink()  # sin el original, el volumen se mide con el master
    assert loudness.measure_song(song) > -70.0
    ref = pitch.reference_contour(song.vocals_path)
    assert ref is not None


def test_canciones_en_flac_siguen_funcionando(libdir, tmp_path):  # noqa: F811
    from karaoke_app import config
    from karaoke_app.library import Library

    L = Library()
    song = L.import_file(make_song(tmp_path / "Beto - Dos.mp3", seconds=1.0))
    song.stems_dir.mkdir(parents=True, exist_ok=True)
    for name in config.REQUIRED_STEMS:
        sf.write(str(song.stems_dir / f"{name}.flac"), np.zeros((SR, 2), np.float32), SR)
    song = L.get(song.id)
    assert song.has_stems() and not song.uses_stem_file()
    assert song.available_stems() == ["vocals", "drums", "bass", "other"]
    assert song.stem_path("drums") == song.stems_dir / "drums.flac"


def test_ajustes_permiten_elegir_formato(libdir, monkeypatch):  # noqa: F811
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.ui.settings_window import SettingsWindow

    QApplication.instance() or QApplication([])
    s = config.Settings()
    w = SettingsWindow(s)
    assert w.stem_format.currentData() == "stem.mp4"
    w.stem_format.setCurrentIndex(w.stem_format.findData("flac"))
    w._other_store()
    assert s.stem_format == "flac"
    assert config.STEM_LABELS["rhythm"] == "Ritmo"
