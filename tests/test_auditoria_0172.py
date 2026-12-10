"""0.17.2: correcciones de la auditoría (ajustes, cola, caché de la letra, descargas)."""
from __future__ import annotations

import io
import json
import threading

import numpy as np
import pytest


@pytest.fixture()
def libdir(tmp_path, monkeypatch):
    from karaoke_app import config

    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path / "biblioteca")
    monkeypatch.setattr(config, "SONGS_DIR", tmp_path / "biblioteca" / "canciones")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "biblioteca" / "karaoke.db")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "biblioteca" / "ajustes.json")
    monkeypatch.setenv("KARAOKE_MODELS", str(tmp_path / "modelos"))
    return tmp_path


# ---- ajustes --------------------------------------------------------------------------
def test_settings_survive_concurrent_saves(libdir):
    from karaoke_app import config

    s = config.Settings()
    s.output_device = "ASIO :: Focusrite"
    errors = []

    def hammer():
        try:
            for _ in range(50):
                s.save()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=hammer) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert config.Settings.load().output_device == "ASIO :: Focusrite"
    assert not config.SETTINGS_PATH.with_name("ajustes.json.tmp").exists()


def test_damaged_settings_fall_back_to_previous_copy(libdir):
    from karaoke_app import config

    s = config.Settings()
    s.input_device = "ASIO :: micro"
    s.save()
    s.save()  # la segunda deja copia (.bak) de la primera
    config.SETTINGS_PATH.write_text('{"input_device": "ASIO :: mi', encoding="utf-8")  # cortado
    assert config.Settings.load().input_device == "ASIO :: micro"


# ---- caché de probabilidades de la letra ------------------------------------------------
class _FakeEmitter:
    def __init__(self, value):
        self.value = value
        self.calls = 0

    def __call__(self, audio, progress=None, check_cancel=None):
        self.calls += 1
        return np.full((4, 3), self.value, np.float32), 0.02


def test_emission_cache_never_mixes_models():
    from karaoke_app import alignment

    alignment._emission_cache.clear()
    audio = np.zeros(1600, np.float32)
    a, b = _FakeEmitter(1.0), _FakeEmitter(2.0)
    key = ("voz.flac", 1, 2)
    lp_a, _ = alignment._emissions(a, audio, key)
    lp_a2, _ = alignment._emissions(a, audio, key)
    lp_b, _ = alignment._emissions(b, audio, key)
    assert a.calls == 1 and b.calls == 1
    assert lp_a2 is lp_a and float(lp_b[0, 0]) == 2.0
    assert a.uid != b.uid
    alignment._emission_cache.clear()


# ---- descargas ------------------------------------------------------------------------
def test_truncated_model_download_is_not_marked_complete(libdir):
    from karaoke_app import model_store

    def opener(url, timeout=30):
        if "/api/models/" in url:
            return io.BytesIO(json.dumps({"siblings": [
                {"rfilename": "config.json", "size": 2}, {"rfilename": "model.safetensors", "size": 1000}
            ]}).encode())
        return io.BytesIO(b"{}" if url.endswith("config.json") else b"x" * 400)  # se corta

    with pytest.raises(RuntimeError, match="Se cortó"):
        model_store.download("org/cortado", "modelo", opener=opener)
    assert not model_store.is_downloaded("org/cortado")
    folder = model_store.local_path("org/cortado")
    assert not (folder / "model.safetensors").exists()
    assert not list(folder.glob("*.part"))


# ---- motor de IA ----------------------------------------------------------------------
def test_engine_install_pins_torch_range():
    from karaoke_app.engine_setup import TORCH_SPEC, pip_args

    assert TORCH_SPEC in pip_args() and ("<" in TORCH_SPEC or "==" in TORCH_SPEC)
    assert "torch" not in pip_args()


# ---- cola -----------------------------------------------------------------------------
def test_queue_is_busy_and_cancel_use_the_lock(libdir):
    pytest.importorskip("PySide6")
    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library

    lib = Library()
    q = JobQueue(lib, config.Settings())
    try:
        with q._cond:  # simular un trabajo en curso y otro en cola sin que el hilo los coja
            q._pending.add(("separar", 1))
            q._current = ("letra", 2)
        assert q.is_busy(1) and q.is_busy(2) and not q.is_busy(3)
        q.cancel(2)
        assert q._cancel.is_set()
    finally:
        with q._cond:
            q._pending.clear()
            q._current = None
        q.shutdown()
        lib.close()


def test_settings_save_survives_tmp_vanishing(libdir, monkeypatch):
    """0.20.6 (Sentry KARAOKE-IA-2): si OneDrive/antivirus se lleva ajustes.json.tmp, se reintenta."""
    from karaoke_app import config

    real = config._replace
    calls = {"n": 0}

    def flaky(src, dst, tries=5):
        calls["n"] += 1
        if calls["n"] == 1:
            src.unlink()  # el .tmp desaparece antes de renombrarlo
            raise FileNotFoundError(2, "no existe", str(src))
        return real(src, dst, tries)

    monkeypatch.setattr(config, "_replace", flaky)
    s = config.Settings()
    s.save()
    assert calls["n"] == 2 and config.SETTINGS_PATH.exists()

    monkeypatch.setattr(config, "_replace", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    s.save()  # si nunca se puede, no rompe la app
