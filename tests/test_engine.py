"""Pruebas de la descarga del motor de IA desde la app."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_parser_reads_pip_raw_progress():
    from karaoke_app.engine_setup import PipOutputParser, pip_args

    assert "raw" in pip_args() and "--index-url" in pip_args()
    p = PipOutputParser()
    assert p.feed("Looking in indexes: https://download.pytorch.org/whl/cu128") is None
    frac, msg = p.feed("Downloading https://download.pytorch.org/whl/cu128/torch-2.9.0%2Bcu128-cp312-cp312-win_amd64.whl (2900.1 MB)")
    assert frac is None and "torch" in msg
    frac, msg = p.feed("Progress 1450000000 of 2900000000")
    assert frac == 0.5 and "1,45 GB de 2,90 GB" in msg
    assert p.feed("Installing collected packages: torch")[0] is None
    assert p.feed("Successfully installed torch-2.9.0")[0] == 1.0


def test_dialog_runs_process_and_reports(monkeypatch):
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    from karaoke_app import engine_setup

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(engine_setup, "engine_installed", lambda: True)
    dlg = engine_setup.EngineInstallDialog()
    fake = ("import time\n"
            "print('Downloading https://x/torch-2.9.0-cp312-win_amd64.whl', flush=True)\n"
            "print('Progress 50 of 100', flush=True)\n"
            "time.sleep(0.2)\n"
            "print('Successfully installed torch', flush=True)\n")
    loop = QEventLoop()
    dlg.start(sys.executable, ["-c", fake])
    dlg.process.finished.connect(lambda *_: QTimer.singleShot(50, loop.quit))
    QTimer.singleShot(10000, loop.quit)
    loop.exec()
    assert dlg.succeeded
    assert dlg.bar.value() == 1000

    # Si falla, muestra el registro y permite reintentar
    monkeypatch.setattr(engine_setup, "engine_installed", lambda: False)
    dlg2 = engine_setup.EngineInstallDialog()
    loop2 = QEventLoop()
    dlg2.start(sys.executable, ["-c", "import sys; print('ERROR: red'); sys.exit(1)"])
    dlg2.process.finished.connect(lambda *_: QTimer.singleShot(50, loop2.quit))
    QTimer.singleShot(10000, loop2.quit)
    loop2.exec()
    assert not dlg2.succeeded
    assert dlg2.btn_start.text() == "Reintentar" and dlg2.btn_start.isEnabled()
    assert "ERROR: red" in dlg2.log.toPlainText()


def test_roformer_input_converts_mp3_and_float(tmp_path):
    """audio-separator copia el formato de la entrada al escribir FLAC: un MP3 o un WAV en coma
    flotante hacían fallar la separación («Invalid combination of format, subtype and endian»)."""
    import numpy as np
    import soundfile as sf

    from karaoke_app.separation import _roformer_input

    sr = 44100
    x = (np.random.default_rng(0).normal(0, 0.3, (sr, 2))).astype(np.float32)
    x[100] = 1.4  # se pasa de 1 como puede pasar al decodificar un MP3
    work = tmp_path / "work"
    work.mkdir()

    flac = tmp_path / "a.flac"
    sf.write(str(flac), np.clip(x, -1, 1), sr, subtype="PCM_16")
    assert _roformer_input(flac, work) == flac  # ya vale tal cual

    fwav = tmp_path / "b.wav"
    sf.write(str(fwav), x, sr, subtype="FLOAT")
    out = _roformer_input(fwav, work)
    assert out != fwav and sf.info(str(out)).subtype == "PCM_24"
    data, _ = sf.read(str(out))
    assert np.max(np.abs(data)) <= 1.0 and np.max(np.abs(data)) > 0.99  # bajada, no recortada
    # Lo que hacía audio-separator con ese formato: FLAC no lo admite
    try:
        sf.write(str(tmp_path / "x.flac"), data, sr, subtype="FLOAT")
        raise AssertionError("FLAC no debería admitir FLOAT")
    except (ValueError, RuntimeError, sf.LibsndfileError):
        pass
    sf.write(str(tmp_path / "ok.flac"), data, sr, subtype=sf.info(str(out)).subtype)

    if "MP3" in sf.available_formats():
        mp3 = tmp_path / "c.mp3"
        sf.write(str(mp3), np.clip(x, -1, 1), sr, format="MP3")
        out = _roformer_input(mp3, work)
        assert out.suffix == ".wav" and sf.info(str(out)).subtype == "PCM_24"
