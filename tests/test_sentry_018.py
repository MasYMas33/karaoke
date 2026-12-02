"""0.18.0: informes de errores con Sentry, sin datos personales."""
from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from karaoke_app import config, error_reports

sentry_sdk = pytest.importorskip("sentry_sdk")
from sentry_sdk.transport import Transport  # noqa: E402

FAKE_DSN = "https://abc123@o1.ingest.de.sentry.io/1"


class Capture(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.envelopes = []

    def capture_envelope(self, envelope):
        self.envelopes.append(envelope)

    def events(self):
        out = []
        for env in self.envelopes:
            for item in env.items:
                if item.type == "event":
                    out.append(item.payload.json)
        return out

    def attachments(self):
        return [item for env in self.envelopes for item in env.items if item.type == "attachment"]


@pytest.fixture
def capture(monkeypatch, tmp_path):
    monkeypatch.setenv("KARAOKE_SENTRY_DSN", FAKE_DSN)
    monkeypatch.setenv("USERNAME", "mariotest")
    monkeypatch.setenv("COMPUTERNAME", "PORTATIL-MARIO")
    transport = Capture()
    settings = config.Settings()
    settings.music_folders = [r"C:\Users\mariotest\OneDrive\Documentos\Soulseek Downloads\complete"]
    assert error_reports.start(settings, transport=transport)
    yield transport
    error_reports.stop()


def test_scrub_quita_rutas_usuario_y_equipo(monkeypatch):
    monkeypatch.setenv("USERNAME", "mariotest")
    monkeypatch.setenv("COMPUTERNAME", "PORTATIL-MARIO")
    reps = error_reports.build_replacements([r"C:\Users\mariotest\Música\Mis canciones"])
    home = str(Path.home())
    text = (r"No se pudo abrir C:\Users\mariotest\Música\Mis canciones\a.mp3 "
            r"ni 'C:\\Users\\mariotest\\Música\\Mis canciones\\b.flac' en PORTATIL-MARIO "
            f"(usuario MarioTest) ni {home}/x.txt")
    out = error_reports.scrub_text(text, reps)
    assert "mariotest" not in out.lower()
    assert "PORTATIL-MARIO" not in out
    assert home not in out
    assert out.count("<carpeta de música>") == 2
    assert "<equipo>" in out and "<usuario>" in out
    # no rompe palabras que solo contienen el nombre
    assert error_reports.scrub_text("mariotestera", reps) == "mariotestera"


def test_error_en_hilo_llega_sin_datos_personales(capture):
    def boom():
        raise RuntimeError(r"fallo leyendo C:\Users\mariotest\OneDrive\Documentos\Soulseek Downloads\complete\x.mp3"
                           " en PORTATIL-MARIO")

    t = threading.Thread(target=boom)
    t.start()
    t.join()
    error_reports.flush()
    events = capture.events()
    assert events, "el error del hilo no se mandó"
    ev = events[-1]
    # (las líneas de código de alrededor salen de este archivo de pruebas, que sí lleva el nombre)
    for exc in ev["exception"]["values"]:
        for frame in exc.get("stacktrace", {}).get("frames", []):
            frame.pop("pre_context", None), frame.pop("post_context", None), frame.pop("context_line", None)
    text = repr(ev)
    assert "mariotest" not in text.lower() and "PORTATIL-MARIO" not in text
    assert "<carpeta de música>" in text and "<equipo>" in text
    assert "user" not in ev and not ev.get("server_name")
    assert ev["release"] == f"karaoke-ia@{__import__('karaoke_app').__version__}"
    # sin variables del programa
    for exc in ev["exception"]["values"]:
        for frame in exc.get("stacktrace", {}).get("frames", []):
            assert "vars" not in frame


def test_fallo_de_trabajo_se_manda_con_su_tipo(capture):
    try:
        raise ValueError("modelo roto")
    except ValueError as exc:
        error_reports.capture_job_error(exc, "separate")
    error_reports.flush()
    ev = capture.events()[-1]
    assert ev["tags"]["trabajo"] == "separate"
    assert ev["exception"]["values"][-1]["value"] == "modelo roto"


def test_apagado_en_ajustes_no_manda(monkeypatch):
    monkeypatch.setenv("KARAOKE_SENTRY_DSN", FAKE_DSN)
    s = config.Settings()
    s.error_reports = False
    assert not error_reports.start(s, transport=Capture())
    assert not error_reports.is_active()


def test_sin_dsn_no_hace_nada(monkeypatch):
    monkeypatch.setenv("KARAOKE_SENTRY_DSN", "")
    assert not error_reports.start(config.Settings())
    assert "DSN" in error_reports.send_test()


CRASH_LOG = """--- Karaoke IA abierta 2026-12-01 20:00:00 · v0.18.0 ---
cargando modelo
Windows fatal exception: access violation

Thread 0x00001234 (most recent call first):
  File "C:\\Users\\mariotest\\AppData\\Local\\Programs\\Karaoke IA\\karaoke_app\\jobs.py", line 300 in _run

Current thread 0x00005678 (most recent call first):
  File "C:\\Users\\mariotest\\AppData\\Local\\Programs\\Karaoke IA\\karaoke_app\\player.py", line 812 in _callback
  File "C:\\x\\threading.py", line 1012 in run
"""


def test_detecta_cierre_de_golpe():
    clean = "--- Karaoke IA abierta 2026-12-01 19:00:00 · v0.18.0 ---\nhola\n--- Karaoke IA cerrada ---\n"
    assert error_reports.find_crash(clean) is None
    old = "--- Karaoke IA abierta 2026-12-01 19:00:00 ---\nWindows fatal exception: access violation\n"
    assert error_reports.find_crash(old) is None  # versión vieja: sin marca de cierre, no se sabe
    crash = error_reports.find_crash(clean + CRASH_LOG)
    assert crash and crash.startswith("Windows fatal exception")
    title, where = error_reports.crash_summary(crash)
    assert title == "Windows fatal exception: access violation"
    assert where == "player.py:812 (_callback)"
    # sesión que cerró bien después de un aviso no fatal
    assert error_reports.find_crash(CRASH_LOG + "--- Karaoke IA cerrada ---\n") is None


def test_cierre_de_golpe_se_manda_al_abrir(monkeypatch, tmp_path):
    log = tmp_path / "karaoke.log"
    log.write_text(CRASH_LOG, encoding="utf-8")
    error_reports.check_log_for_crash(log)
    assert error_reports.pending_crash
    monkeypatch.setenv("KARAOKE_SENTRY_DSN", FAKE_DSN)
    monkeypatch.setenv("USERNAME", "mariotest")
    transport = Capture()
    try:
        assert error_reports.start(config.Settings(), transport=transport)
        error_reports.flush()
        ev = transport.events()[-1]
        assert ev["level"] == "fatal"
        msg = ev.get("message") or ev.get("logentry", {}).get("message")
        msg = msg.get("formatted", msg.get("message")) if isinstance(msg, dict) else msg
        assert "player.py:812" in msg
        att = transport.attachments()
        assert att and b"mariotest" not in att[0].payload.get_bytes().lower()
        assert error_reports.pending_crash is None
    finally:
        error_reports.stop()


def test_opcion_en_ajustes(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from karaoke_app.ui.settings_window import SettingsWindow

    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "ajustes.json")
    app = QApplication.instance() or QApplication([])
    s = config.Settings()
    win = SettingsWindow(s)
    try:
        assert win.error_reports.isChecked()
        assert "no tiene el código" in win.error_status.text()  # pruebas: sin DSN
        win.error_reports.setChecked(False)
        assert config.Settings.load().error_reports is False
        assert not win.error_test.isEnabled()
    finally:
        win.close()
        win.deleteLater()
        app.processEvents()


def test_registro_marca_version_y_cierre():
    src = (Path(config.__file__).parent / "app.py").read_text(encoding="utf-8")
    assert "error_reports.CLOSED" in src and "v{__version__}" in src
    assert os.environ.get("KARAOKE_SENTRY_DSN") is not None
