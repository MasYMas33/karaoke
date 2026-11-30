"""0.14: más rápido sin cambiar el resultado."""
import os
import random
import time

import numpy as np
import pytest
import soundfile as sf

from tests.test_core import libdir, make_song  # noqa: F401


def test_demucs_por_lotes_da_lo_mismo_que_trozo_a_trozo():
    torch = pytest.importorskip("torch")
    from demucs.apply import BagOfModels, apply_model
    from demucs.htdemucs import HTDemucs

    from karaoke_app.separation import _apply_batched

    torch.manual_seed(0)
    models = [HTDemucs(sources=["drums", "bass", "other", "vocals"], channels=8, depth=2, t_layers=1,
                       segment=2).eval() for _ in range(2)]
    bag = BagOfModels(models, weights=[[1, 0, 1, 0], [0, 1, 0, 1]])
    wav = torch.randn(2, 44100 * 5)

    # Lo que hace Demucs (apply_model con shifts=1) con el mismo sorteo del desplazamiento
    ref, tot = 0, [0.0] * 4
    for i, (m, w) in enumerate(zip(bag.models, bag.weights)):
        random.seed(1234 + i)
        o = apply_model(m, wav[None], shifts=1, split=True, overlap=0.25, progress=False)[0]
        for k, x in enumerate(w):
            o[k] *= x
            tot[k] += x
        ref = ref + o
    for k in range(4):
        ref[k] /= tot[k]

    steps = []
    one = _apply_batched(bag, wav, "cpu", steps.append, lambda: None, 1)
    two = _apply_batched(bag, wav, "cpu", lambda f: None, lambda: None, 2)
    assert float((one - ref).abs().max()) == 0.0
    assert float((two - ref).abs().max()) < 1e-5
    assert steps == sorted(steps) and abs(steps[-1] - 1.0) < 1e-6
    # Y es repetible: separar dos veces da las mismas pistas
    assert float((_apply_batched(bag, wav, "cpu", lambda f: None, lambda: None, 1) - one).abs().max()) == 0.0


def test_la_voz_a_16k_se_lee_una_vez_y_la_deja_lista_la_separacion(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    from karaoke_app import alignment, audio_io

    path = make_song(tmp_path / "vocals.flac", seconds=2.0)
    calls = []
    real = audio_io.load_audio
    monkeypatch.setattr(audio_io, "load_audio", lambda p: calls.append(p) or real(p))
    alignment._vocals_cache.clear()
    a = alignment.load_vocals_16k(path)
    b = alignment.load_vocals_16k(path)
    assert len(calls) == 1 and a is b and len(a) == 32000

    # La separación deja la voz en memoria: la letra no tiene que volver a leerla
    data, sr = real(path)
    alignment._vocals_cache.clear()
    alignment.prime_vocals_16k(path, data, sr)
    c = alignment.load_vocals_16k(path)
    assert len(calls) == 1 and np.abs(c - a).max() < 1e-4
    # Si la pista cambia en el disco, se vuelve a leer
    time.sleep(0.01)
    sf.write(str(path), data * 0.5, sr)
    os.utime(path, None)
    d = alignment.load_vocals_16k(path)
    assert len(calls) == 2 and np.abs(d).max() < np.abs(a).max() * 0.6


def test_guia_de_tono_precalculada_igual_que_leyendo_el_archivo(tmp_path):
    from karaoke_app import pitch

    sr = 44100
    t = np.arange(sr * 2) / sr
    voice = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    path = tmp_path / "vocals.flac"
    sf.write(str(path), np.stack([voice, voice], 1), sr, subtype="PCM_24")
    pitch.save_contour(path, np.stack([voice, voice], 1), sr)
    cached = pitch.reference_contour(path)  # sale de la caché recién escrita
    (tmp_path / pitch.CACHE_NAME).unlink()
    fresh = pitch.reference_contour(path)
    a, b = np.nan_to_num(cached.midi, nan=-1), np.nan_to_num(fresh.midi, nan=-1)
    assert len(a) == len(b) and np.abs(a - b).max() < 0.05


def test_biblioteca_grande_se_refresca_rapido(libdir, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    config.ensure_dirs()
    L = Library()
    with L._lock:
        for i in range(600):
            L._conn.execute(
                "insert into songs (title, artist, album, duration, folder, original_file, source_path, "
                "file_hash, status, lyrics_status, created_at, updated_at) values (?,?,?,?,?,?,?,?,?,?,1,1)",
                (f"Canción {i}", f"Artista {i % 40}", "", 200.0, f"{i:04d}_x", "original.flac", f"/m/{i}.flac",
                 f"h{i}", "importada", ""))
        L._conn.commit()
    settings = config.Settings()
    jobs = JobQueue(L, settings)
    w = MainWindow(L, settings, jobs)
    w.show()
    app.processEvents()
    t0 = time.perf_counter()
    w.refresh()
    for i in range(50):
        w._on_progress(5, "separar", i / 50, "x")
    took = time.perf_counter() - t0
    assert w.table.rowCount() == 600
    assert took < 3.0, took  # antes: ~20 s con 600 canciones
    w.close()
    jobs.shutdown()
    L.close()


def test_texto_del_karaoke_desde_cache_igual_que_dibujado(qtbot=None):
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtWidgets import QApplication

    from karaoke_app.ui import karaoke_screen as ks

    app = QApplication.instance() or QApplication([])  # noqa: F841
    c = ks.KaraokeCanvas()
    font = ks._font(90)
    rect = QRectF(100.3, 200.6, 1500, 120)

    def draw(direct: bool) -> np.ndarray:
        img = QImage(1920, 600, QImage.Format_RGB32)
        img.fill(0)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        if direct:
            off = max(1.5, font.pixelSize() / 22)
            p.setFont(font)
            p.setPen(ks.SHADOW)
            p.drawText(rect.translated(off, off * 1.3), Qt.AlignCenter, "Hola, ¿qué tal estás?")
            p.setPen(QColor(255, 255, 255))
            p.drawText(rect, Qt.AlignCenter, "Hola, ¿qué tal estás?")
        else:
            c._text(p, rect, "Hola, ¿qué tal estás?", font, QColor(255, 255, 255))
        p.end()
        return np.frombuffer(img.constBits(), np.uint8).reshape(600, 1920, 4)[..., :3].astype(int)

    a, b = draw(True), draw(False)
    assert a.max() > 200  # se ha dibujado algo
    # Mismos píxeles salvo el suavizado del borde (posición subpíxel redondeada a 1/4)
    assert np.mean(np.abs(a - b)) < 1.0
