"""Carpetas de música y cola de análisis ordenable."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import libdir, make_song  # noqa: E402,F401


def _stopped_queue(L, **settings):
    """Una cola cuyo hilo ya no coge trabajos: para mirar el orden sin ejecutar nada."""
    from karaoke_app import config
    from karaoke_app.jobs import JobQueue

    q = JobQueue(L, config.Settings(**settings))
    q.shutdown()
    q._thread.join(2)
    q._cancel.clear()
    return q


def test_scan_folder_links_without_copying(libdir):
    from karaoke_app import library as lib

    music = libdir / "Música"
    (music / "Rock").mkdir(parents=True)
    a = make_song(music / "Ana - Uno.flac")
    b = make_song(music / "Rock" / "Beto - Dos.mp3")
    (music / "notas.txt").write_text("no es audio")
    L = lib.Library()
    added, errors = L.scan_folder(music)
    assert len(added) == 2 and not errors
    songs = {s.title: s for s in L.all_songs()}
    uno = songs["Uno"]
    assert uno.linked and uno.original_path == a.resolve()
    assert not any(uno.folder_path.glob("original*"))  # no se copió
    # Volver a revisar no duplica nada
    assert L.scan_folder(music) == ([], [])
    # Un archivo nuevo sí entra
    make_song(music / "Rock" / "Caro - Tres.flac", seconds=2)
    added, _ = L.scan_folder(music)
    assert len(added) == 1 and len(L.all_songs()) == 3
    # Borrar de la biblioteca no toca el archivo ni vuelve a aparecer al revisar
    L.delete(songs["Dos"].id)
    assert b.exists()
    assert L.scan_folder(music) == ([], [])
    assert len(L.all_songs()) == 2
    # Importarla a mano sí la vuelve a añadir
    assert L.import_file(b).title == "Dos"
    L.close()


def test_queue_order_and_moves(libdir):
    from karaoke_app import library as lib
    from karaoke_app.jobs import LYRICS, SEPARATE

    L = lib.Library()
    ids = [L.import_file(make_song(libdir / f"A - {n}.flac", seconds=1 + i * 0.1)).id
           for i, n in enumerate(["Uno", "Dos", "Tres", "Cuatro"])]
    q = _stopped_queue(L)
    for sid in ids:
        assert q.enqueue_analysis(sid)
    assert q.pending_songs() == ids
    assert L.get(ids[0]).status == lib.QUEUED
    assert q.queue_position(ids[2]) == 3

    q.move_song(ids[3], 0)
    assert q.pending_songs() == [ids[3], ids[0], ids[1], ids[2]]
    q.move_song_by(ids[0], 5)
    assert q.pending_songs() == [ids[3], ids[1], ids[2], ids[0]]
    q.set_song_order([ids[2], ids[1]])
    assert q.pending_songs() == [ids[2], ids[1], ids[3], ids[0]]

    # Una canción con trabajo de letra y de pistas se mueve entera y conserva pistas → letra
    q._enqueue(LYRICS, ids[1])
    q.move_song(ids[1], 3)
    assert q.pending_jobs()[-2:] == [(SEPARATE, ids[1]), (LYRICS, ids[1])]

    q.cancel(ids[2])
    assert ids[2] not in q.pending_songs()
    assert L.get(ids[2]).status == lib.IMPORTED
    L.close()


def test_lyrics_right_after_separation(libdir, monkeypatch):
    """Al terminar de separar, la letra de esa canción va la primera (antes que la siguiente canción)."""
    from karaoke_app import jobs as jobs_mod
    from karaoke_app import library as lib
    from karaoke_app.jobs import LYRICS, SEPARATE

    monkeypatch.setattr(jobs_mod, "separate", lambda *a, **k: {})
    L = lib.Library()
    a = L.import_file(make_song(libdir / "A - Uno.flac")).id
    b = L.import_file(make_song(libdir / "A - Dos.flac", seconds=2)).id
    q = _stopped_queue(L, auto_lyrics=False)  # "Analizar" hace la letra aunque no sea automática
    q.enqueue_analysis(a)
    q.enqueue_analysis(b)
    job = q._order.pop(0)
    q._pending.discard(job)
    q._current = job
    q._separate(L.get(a))
    q._current = None
    assert q.pending_jobs() == [(LYRICS, a), (SEPARATE, b)]
    L.close()


def test_ui_folders_and_queue(libdir, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.library import Library
    from karaoke_app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    music = libdir / "Música"
    music.mkdir()
    for i, n in enumerate(("Ana - Uno.flac", "Beto - Dos.mp3", "Caro - Tres.flac")):
        make_song(music / n, seconds=2 + i * 0.5)  # contenidos distintos (los iguales no se duplican)
    L = Library()
    settings = config.Settings()
    q = _stopped_queue(L)
    w = MainWindow(L, settings, q)
    w.show()
    w.add_music_folder(music)
    w.scanner._thread.join(10)
    app.processEvents()
    assert settings.music_folders == [str(music)]
    assert w.table.rowCount() == 3
    assert q.pending_songs() == []  # escanear no analiza nada solo

    # Analizar Tres y luego Uno; después "a continuación" con Dos
    rows = {w.table.item(r, 0).text(): r for r in range(w.table.rowCount())}
    ids = {t: w.table.item(r, 0).data(0x0100) for t, r in rows.items()}
    w.analyze_songs([ids["Tres"], ids["Uno"]])
    w.analyze_songs([ids["Dos"]], first=True)
    app.processEvents()
    assert q.pending_songs() == [ids["Dos"], ids["Tres"], ids["Uno"]]
    assert w.queue_panel.list.count() == 3
    assert w.queue_panel.list.item(0).text().startswith("1. Beto")
    # Bajar Dos una posición desde el panel
    w.queue_panel.list.item(0).setSelected(True)
    w.queue_panel._move(1)
    app.processEvents()
    assert q.pending_songs() == [ids["Tres"], ids["Dos"], ids["Uno"]]
    status = {w.table.item(r, 0).text(): w.table.item(r, 3).text() for r in range(w.table.rowCount())}
    assert status["Tres"] == "En cola (1º)"
    # Filtro: las tres siguen «por preparar» mientras esperan; ninguna está lista
    w.set_library_view("todo")
    assert w.table.rowCount() == 3
    w.set_library_view("ready")
    assert w.table.rowCount() == 0
    w.set_library_view("all")
    w.grab().save(str(libdir / "ui_cola.png"))
    w.close()
    L.close()


def test_queue_survives_restart(libdir, monkeypatch):
    """La cola se guarda en disco y al volver a abrir se retoma en el mismo orden."""
    from karaoke_app import library as lib
    from karaoke_app.jobs import LYRICS, SEPARATE

    L = lib.Library()
    a = L.import_file(make_song(libdir / "A - Uno.flac")).id
    b = L.import_file(make_song(libdir / "A - Dos.flac", seconds=2)).id
    c = L.import_file(make_song(libdir / "A - Tres.flac", seconds=2.5)).id
    q = _stopped_queue(L, auto_lyrics=False)
    q._stopping = False  # el hilo ya no corre, pero los cambios se guardan
    for sid in (a, b, c):
        q.enqueue_analysis(sid)
    q.move_song(c, 0)
    q._enqueue(LYRICS, a)
    q.cancel(b)
    q.shutdown()  # cerrar la app no borra la cola guardada
    L.close()

    L = lib.Library()  # al reabrir, lo que estaba en cola vuelve a "importada"…
    assert L.get(c).status == lib.IMPORTED
    q2 = _stopped_queue(L, auto_lyrics=False)
    q2._stopping = False
    assert q2.restore() == 2  # …y la cola lo vuelve a poner en su sitio
    assert q2.pending_jobs() == [(SEPARATE, c), (SEPARATE, a), (LYRICS, a)]
    assert L.get(c).status == lib.QUEUED
    assert q2.lyrics_follows(c)  # "Analizar" seguía pidiendo la letra después
    L.close()


def test_seek_bar_click_jumps_there(libdir):
    """Un clic en la barra de posición lleva la canción a ese punto, aunque no se haya reproducido aún."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.library import Library
    from karaoke_app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    L = Library()
    L.import_file(make_song(libdir / "Ana - Larga.flac", seconds=20))
    q = _stopped_queue(L)
    w = MainWindow(L, config.Settings(), q)
    w.resize(1300, 800)
    w.show()
    app.processEvents()
    w.table.selectRow(0)
    app.processEvents()
    bar = w.pos_slider
    QTest.mouseClick(bar, Qt.LeftButton, Qt.NoModifier, QPoint(int(bar.width() * 0.75), bar.height() // 2))
    app.processEvents()
    assert w.player.length > 0  # se cargó al pinchar
    assert 13.0 < w.player.time < 17.0, w.player.time
    assert w.time_label.text().startswith("0:1")
    # Arrastrar: no salta hasta soltar, pero el tiempo ya muestra el destino
    QTest.mousePress(bar, Qt.LeftButton, Qt.NoModifier, QPoint(int(bar.width() * 0.75), bar.height() // 2))
    QTest.mouseMove(bar, QPoint(int(bar.width() * 0.25), bar.height() // 2))
    app.processEvents()
    QTest.mouseRelease(bar, Qt.LeftButton, Qt.NoModifier, QPoint(int(bar.width() * 0.25), bar.height() // 2))
    app.processEvents()
    assert 3.0 < w.player.time < 7.0, w.player.time
    w.close()
    L.close()


def test_eta_and_overall_progress(libdir):
    """El tiempo que falta sale de lo que duran las canciones y se ajusta con lo que tardan de verdad."""
    from karaoke_app import library as lib
    from karaoke_app.jobs import LYRICS, SEPARATE
    from karaoke_app.ui.folders import fmt_eta

    L = lib.Library()
    a = L.import_file(make_song(libdir / "A - Uno.flac", seconds=3)).id
    b = L.import_file(make_song(libdir / "A - Dos.flac", seconds=4)).id
    q = _stopped_queue(L, rate_separate=0.5, rate_lyrics=0.2)
    assert q.overall_progress() is None and q.remaining_seconds() == 0
    q.enqueue_analysis(a)
    q.enqueue_analysis(b)
    # Canciones muy cortas cuentan como 30 s: (5 + 0.5·30) + (5 + 0.2·30) por canción = 31 s
    assert abs(q.remaining_seconds() - 62) < 0.01
    assert q.overall_progress() == 0.0
    # Empieza la primera: a mitad de la separación ya cuenta como avance
    job = q._order.pop(0)
    q._pending.discard(job)
    q._current = job
    q._current_est = q.estimate_job(SEPARATE, L.get(a))
    import time
    q._job_started = time.monotonic() - 10  # lleva 10 s, la mitad de lo previsto (20 s)
    q._current_frac = 0.5
    assert 0.1 < q.overall_progress() < 0.5
    # Aprende: si separar tardó el doble de lo previsto, la velocidad estimada sube
    q._learn(SEPARATE, L.get(a), 5 + 1.0 * 30)
    assert q.settings.rate_separate > 0.5
    q._learn(LYRICS, L.get(a), 10_000)  # una descarga de modelo no lo dispara sin límite
    assert q.settings.rate_lyrics <= 0.2 * 0.6 + 0.2 * 4 * 0.4 + 1e-9
    assert fmt_eta(20) == "menos de 1 min" and fmt_eta(12 * 60) == "unos 12 min"
    assert fmt_eta(80 * 60) == "1 h 20 min" and fmt_eta(120 * 60) == "2 h"
    L.close()


def test_library_split_todo_and_ready(libdir):
    """0.20: una sola biblioteca con filtro (Todas, Listas, Por preparar, Con error)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app import library as lib
    from karaoke_app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    L = lib.Library()
    ids = [L.import_file(make_song(libdir / f"A - {n}.flac", seconds=2 + i)).id
           for i, n in enumerate(["Uno", "Dos", "Tres"])]
    # "Uno" ya está analizada: pistas separadas y letra sincronizada
    song = L.get(ids[0])
    song.stems_dir.mkdir(parents=True, exist_ok=True)
    for name in config.REQUIRED_STEMS:
        make_song(song.stems_dir / f"{name}.flac", seconds=1)
    L.update(ids[0], status=lib.SEPARATED, lyrics_status=lib.LYR_SYNCED)
    L.update(ids[2], status=lib.ERROR, error="archivo dañado")
    assert L.get(ids[0]).has_stems()

    q = _stopped_queue(L)
    w = MainWindow(L, config.Settings(), q)
    w.show()
    app.processEvents()
    titles = lambda: sorted(w.table.item(r, 0).text() for r in range(w.table.rowCount()))  # noqa: E731
    # 0.21: dos partes; arranca en «Para cantar» si hay alguna lista
    assert w.library_view == "ready" and titles() == ["Uno"]
    assert [b.text().split()[-1] for b in w.view_filter.buttons.values()] == ["1", "2", "1"]
    w.set_library_view("all")
    assert titles() == ["Dos", "Tres", "Uno"]
    assert w.nav_library.text().split() == ["Biblioteca", "3"]
    w.view_filter.buttons["ready"].click()
    assert w.library_view == "ready" and titles() == ["Uno"]
    assert not w.btn_analyze_all.isVisible()
    w.show_page(w.PAGE_TODO)
    assert titles() == ["Dos", "Tres"] and w.btn_analyze_all.isVisible()
    w.show_library("error")
    assert titles() == ["Tres"]
    # La página Preparación muestra los errores para reintentarlos
    w.show_page(w.PAGE_PREP)
    assert w.prep_page.err_box.isVisible() and w.prep_page.errors.count() == 1
    w.prep_page.btn_retry.click()
    assert q.pending_songs() == [ids[2]] and w.prep_page.errors.count() == 0
    # En cola: aparece la barra total con el tiempo que falta, y el aviso del menú
    w.analyze_songs([ids[1]])
    app.processEvents()
    assert w.queue_panel.total_box.isVisible()
    assert "faltan" in w.queue_panel.eta.text()
    assert w.prep_card.isVisible() and w.nav_prep.text().split() == ["Preparación", "2"]
    w.prep_card.click()
    assert w.pages.currentIndex() == w.PAGE_PREP and w.nav_prep.isChecked()
    w.close()
    L.close()


def test_mark_several_songs_and_add_to_queue(libdir):
    """Casillas para marcar varias canciones y añadirlas a la cola de una vez."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app import library as lib
    from karaoke_app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    L = lib.Library()
    for i, n in enumerate(["Uno", "Dos", "Tres", "Cuatro"]):
        L.import_file(make_song(libdir / f"A{i} - {n}.flac", seconds=2 + i))
    q = _stopped_queue(L)
    w = MainWindow(L, config.Settings(), q)
    w.show()
    app.processEvents()
    row_of = lambda t: next(r for r in range(w.table.rowCount()) if w.table.item(r, 0).text() == t)  # noqa: E731
    # Marcar dos casillas a mano
    for t in ("Dos", "Cuatro"):
        w.table.item(row_of(t), 0).setCheckState(Qt.Checked)
    assert w.mark_label.text() == "2 marcadas" and w.mark_bar.isVisible()
    assert w.side_title.text() == "2 marcadas"
    assert w.btn_side_prep.text() == "Añadir 2 a la cola de preparación"
    assert w.mark_all.checkState() == Qt.PartiallyChecked
    # Los botones actúan sobre las marcadas aunque haya otra fila seleccionada
    w.table.selectRow(row_of("Uno"))
    w.btn_side_prep.click()
    app.processEvents()
    queued = [L.get(s).title for s in q.pending_songs()]
    assert queued == ["Dos", "Cuatro"]
    assert w.mark_label.text() == "" and not w.mark_bar.isVisible()  # se desmarcan al añadirlas
    # "Marcar todas" y luego "Analizarlas primero"
    w.mark_all.click()
    assert w.mark_label.text() == "4 marcadas"
    w.mark_all.click()
    assert w.mark_label.text() == ""
    w.table.item(row_of("Tres"), 0).setCheckState(Qt.Checked)
    w.btn_side_first.click()
    app.processEvents()
    assert [L.get(s).title for s in q.pending_songs()] == ["Tres", "Dos", "Cuatro"]
    w.close()
    L.close()


def test_song_page_tabs_and_details(libdir):
    """0.20: doble clic abre la página de la canción (letra, mezcla y detalles); ya no hay panel derecho."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app import library as lib
    from karaoke_app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    L = lib.Library()
    ids = [L.import_file(make_song(libdir / f"A - {n}.flac", seconds=2 + i)).id
           for i, n in enumerate(["Uno", "Dos"])]
    song = L.get(ids[0])
    song.stems_dir.mkdir(parents=True, exist_ok=True)
    for name in config.REQUIRED_STEMS:
        make_song(song.stems_dir / f"{name}.flac", seconds=1)
    L.update(ids[0], status=lib.SEPARATED, lyrics_status=lib.LYR_SYNCED)

    q = _stopped_queue(L)
    w = MainWindow(L, config.Settings(), q)
    w.show()
    app.processEvents()
    assert not hasattr(w, "side_stack")
    assert w.select_song(ids[0])
    w._open_song()
    app.processEvents()
    assert w.pages.currentIndex() == w.PAGE_SONG and w.nav_library.isChecked()
    assert w.song_title.text() == "A – Uno" or "Uno" in w.song_title.text()
    assert [w.tabs.tabText(i) for i in range(w.tabs.count())] == ["Letra", "Mezcla, tono y velocidad",
                                                                   "Vídeo y detalles"]
    assert "Duración" in w.info_panel.details.text()
    assert not w.info_panel.btn_sing.isVisible()  # el botón de cantar ya está arriba
    assert not w.btn_separate.isVisible() and w.btn_song_sing.isVisible()
    w.show_page(w.PAGE_LIBRARY)
    assert w.select_song(ids[1])
    w._open_song()
    app.processEvents()
    assert w.btn_separate.isVisible()
    w.close()
    L.close()
