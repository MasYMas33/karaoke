"""0.15: todos los ajustes en una ventana con secciones (audio, micro, efectos, fiesta, letra…)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent))
from test_core import libdir  # noqa: E402,F401


def _window(libdir, monkeypatch, **kw):
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui import main_window as mw

    app = QApplication.instance() or QApplication([])  # noqa: F841
    L = Library()
    settings = config.Settings(bgm_enabled=False, **kw)
    jobs = JobQueue(L, settings)
    w = mw.MainWindow(L, settings, jobs)
    w.resize(1280, 800)
    w.show()
    return w, settings, L


def test_todas_las_secciones_y_accesos_directos(libdir, monkeypatch):
    w, settings, L = _window(libdir, monkeypatch, party_port=18840)
    win = w.open_settings()
    assert win is w.settings_window and win.isVisible() and not win.isModal()
    assert win.sections() == ["audio", "micro", "efectos", "puntuacion", "fiesta", "bgm", "cantantes",
                              "pantalla", "separacion", "letra", "biblioteca", "acerca"]
    # 0.20: los Ajustes son una página de la ventana principal, no otra ventana
    assert win.parent() is not None and w.pages.currentIndex() == w.PAGE_SETTINGS and w.nav_settings.isChecked()
    # Cada acceso abre su sección, siempre en la misma página
    w.mic_quick.popup_over(w.btn_mic_menu)
    w.mic_quick.findChildren(type(w.btn_mic), "linkButton")[0].click()
    assert w.open_settings() is win and win.current_section() == "micro" and win.mic_visible()
    assert w.mic_panel.rows[0].isVisible() and not w.mic_panel.rows[1].isVisible()
    w.show_page(w.PAGE_MIC)
    assert win.current_section() == "micro"
    w.mic_panel.btn_audio.click()
    assert win.current_section() == "audio"
    w.open_party_dialog()
    assert win.current_section() == "fiesta"
    # Al ir a otra página se sale de Ajustes y el menú lo marca
    w.nav_turns.click()
    assert w.pages.currentIndex() == w.PAGE_TURNS and not win.isVisible()
    page = w.open_party_dialog()
    assert page is win.pages["fiesta"] and "escanean" in page.findChildren(type(page.state))[0].text()
    w.party_box.btn_opts.click()
    assert win.current_section() == "fiesta"
    # Los efectos y la puntuación están en sus propias secciones
    win.show_section("efectos")
    assert w.mic_panel.toggles["reverb_on"].isVisible() and not w.mic_panel.guide.isVisible()
    win.show_section("puntuacion")
    assert w.mic_panel.guide.isVisible() and not w.mic_panel.toggles["reverb_on"].isVisible()
    win.close()
    L.close()


def test_el_modo_fiesta_se_enciende_desde_ajustes(libdir, monkeypatch):
    w, settings, L = _window(libdir, monkeypatch, party_port=18850)
    page = w.open_party_dialog()
    assert not page.on.isChecked() and "apagado" in page.state.text()
    page.on.setChecked(True)
    try:
        assert w.party_running() and settings.party_enabled
        # 0.19: la dirección se enseña sin el código secreto (ese solo va en el QR)
        assert page.url.text() and w.party_server.token not in page.url.text() and w.party_box.btn.isChecked()
        w.set_party(False)
        assert not page.on.isChecked()
    finally:
        w.set_party(False)
        w.settings_window.close()
        L.close()


def test_los_cambios_se_guardan_solos(libdir, monkeypatch):
    from karaoke_app import config

    w, settings, L = _window(libdir, monkeypatch)
    calls = []
    monkeypatch.setattr(w, "_device_changed", lambda: calls.append("tarjeta"))
    win = w.open_settings("letra")
    win.auto_transcribe.setChecked(not settings.auto_transcribe)
    assert config.Settings.load().auto_transcribe == settings.auto_transcribe
    win.show_section("pantalla")
    win.video_dim.setValue(20)
    assert abs(config.Settings.load().video_dim - 0.2) < 1e-6
    win.show_section("cantantes")
    win.profile_keys.setChecked(False)
    assert config.Settings.load().profile_keys is False
    # El audio espera un momento y solo reabre la tarjeta si cambió algo de la tarjeta
    win.show_section("audio")
    win.blocksize.setCurrentIndex(win.blocksize.findData(256))
    assert win._audio_timer.isActive() and not calls
    win._audio_timer.stop()
    win._audio_apply_now()
    assert calls == ["tarjeta"] and config.Settings.load().audio_blocksize == 256
    win.normalize.setChecked(not settings.normalize_loudness)
    win._audio_timer.stop()
    win._audio_apply_now()
    assert calls == ["tarjeta"]  # igualar el volumen no reabre la tarjeta
    win.close()
    L.close()


def test_boton_del_micro_en_la_barra(libdir, monkeypatch):
    w, settings, L = _window(libdir, monkeypatch)
    p = w.player

    def fake(on):
        p.mic_enabled = on
    monkeypatch.setattr(p, "set_mic_enabled", fake)
    w.btn_mic.click()
    assert p.mic_enabled and settings.mic_enabled and w.btn_mic.isChecked()
    assert w.mic_panel.btn_on.isChecked()
    w.mic_panel.btn_on.click()
    assert not p.mic_enabled and not w.btn_mic.isChecked()
    L.close()


def test_capturas_de_ajustes(libdir, monkeypatch):
    shots = os.environ.get("KARAOKE_SHOTS")
    if shots:
        from PySide6.QtWidgets import QApplication

        from karaoke_app.app import STYLE, dark_palette

        app = QApplication.instance() or QApplication([])
        app.setStyle("Fusion")
        app.setPalette(dark_palette())
        app.setStyleSheet(STYLE)
    w, settings, L = _window(libdir, monkeypatch, party_port=18860)
    win = w.open_settings()
    win.resize(1000, 700)
    out = Path(shots) if shots else libdir
    for key in ("audio", "micro", "efectos", "fiesta", "letra"):
        if key == "fiesta":
            w.set_party(True, ask_firewall=False)
        win.show_section(key)
        img = win.grab().toImage()
        assert not img.isNull()
        if shots:
            img.save(str(out / f"captura_ajustes_{key}.png"))
    if shots:
        w.grab().toImage().save(str(out / "captura_principal_015.png"))
    w.set_party(False)
    win.close()
    L.close()
