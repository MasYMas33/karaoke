"""0.21: biblioteca en dos partes y panel lateral con lo de la canción elegida."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_core import libdir, make_song  # noqa: E402,F401
from test_folders import _stopped_queue  # noqa: E402


def test_two_parts_and_side_panel(libdir):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app import library as lib
    from karaoke_app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    L = lib.Library()
    ids = [L.import_file(make_song(libdir / f"A - {n}.flac", seconds=2 + i)).id
           for i, n in enumerate(("Lista", "Nueva"))]
    song = L.get(ids[0])
    song.stems_dir.mkdir(parents=True, exist_ok=True)
    for name in config.REQUIRED_STEMS:
        make_song(song.stems_dir / f"{name}.flac", seconds=1)
    L.update(ids[0], status=lib.SEPARATED, lyrics_status=lib.LYR_SYNCED)
    q = _stopped_queue(L)
    w = MainWindow(L, config.Settings(), q)
    w.show()
    app.processEvents()
    assert list(w.view_filter.buttons) == ["ready", "todo", "error"]
    assert w.side_empty.isVisible() and not w.side_body.isVisible()
    assert w.table.isColumnHidden(3)  # en «Para cantar» sobran las columnas de estado

    # Elegir una pendiente: la lista sigue y a la derecha sale lo que le falta y qué hacer
    assert w.select_song(ids[1]) and w.library_view == "todo"  # cambia sola de parte
    app.processEvents()
    assert w.pages.currentIndex() == w.PAGE_LIBRARY and w.table.isVisible()
    assert w.side_title.text().endswith("Nueva")
    assert w.side_status.text() == "Falta: separar las pistas y la letra."
    assert w.btn_side_prep.isVisible() and w.btn_side_prep.objectName() == "primary"
    assert w.btn_side_sing.text() == "Cantar sin preparar" and w.btn_side_sing.objectName() != "primary"
    assert w.side_lyrics.btn_edit.isVisible() and not w.side_lyrics.btn_sync.isVisible()
    w.btn_side_prep.click()
    app.processEvents()
    assert q.pending_songs() == [ids[1]]
    assert "En cola" in w.side_status.text() and w.btn_side_cancel.isVisible()
    assert not w.btn_side_prep.isVisible()

    # La lista: «Cantar ahora» como botón principal
    assert w.select_song(ids[0]) and w.library_view == "ready"
    app.processEvents()
    assert w.side_status.text() == "Lista para cantar."
    assert w.btn_side_sing.text() == "Cantar ahora" and w.btn_side_sing.objectName() == "primary"
    assert not w.btn_side_prep.isVisible()
    w.close()
    L.close()
