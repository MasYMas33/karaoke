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
    # Filtro: en cola / sin analizar
    w.status_filter.setCurrentIndex(w.status_filter.findData("queued"))
    assert w.table.rowCount() == 3
    w.status_filter.setCurrentIndex(w.status_filter.findData("pending"))
    assert w.table.rowCount() == 0
    w.status_filter.setCurrentIndex(0)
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
