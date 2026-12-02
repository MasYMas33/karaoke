"""0.13: perfiles de cantante, aspecto de la letra y saltar / repetir líneas."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import libdir, make_song  # noqa: E402,F401


# ---- perfiles ----------------------------------------------------------------
def test_perfil_se_reconoce_sin_tildes_ni_mayusculas(tmp_path):
    from karaoke_app.profiles import ProfileBook

    book = ProfileBook(tmp_path / "perfiles.json")
    lucia = book.create("Lucía")
    assert book.find("lucia") is lucia
    assert book.find("  LUCÍA ") is lucia
    assert book.create("LUCIA") is lucia  # no se duplica
    assert len(book.profiles) == 1
    assert lucia.avatar and lucia.color.startswith("#")


def test_perfiles_se_guardan_y_cargan(tmp_path):
    from karaoke_app.profiles import ProfileBook

    path = tmp_path / "perfiles.json"
    book = ProfileBook(path)
    p = book.create("Mario", avatar="🎸")
    p.key_shift = -2
    book.record("mario", 7, 8123, key=-2)
    book.record("Mario", 7, 9001, key=-2)
    book.record("Mario", 3, None)
    book.save()
    again = ProfileBook(path)
    m = again.find("Mario")
    assert m.avatar == "🎸" and m.key_shift == -2
    assert m.times_sung == 3
    assert m.best(7)["score"] == 9001
    assert m.best(3) is None
    assert m.best_score == 9001 and m.average == 8562
    recs = m.records()
    assert recs[0]["song_id"] == 7 and recs[0]["times"] == 2 and recs[0]["score"] == 9001
    assert recs[1]["song_id"] == 3 and recs[1]["score"] is None


def test_tono_preferido_general_y_por_cancion(tmp_path):
    from karaoke_app.profiles import ProfileBook

    book = ProfileBook(tmp_path / "perfiles.json")
    p = book.create("Ana")
    assert p.key_for(1) is None          # sin preferencia: el de la canción
    p.key_shift = 2
    assert p.key_for(1) == 2             # su tono general
    p.set_song_key(1, -1)
    assert p.key_for(1) == -1            # el de esa canción manda
    assert p.key_for(5) == 2
    p.set_song_key(1, 2)                 # igual que el general: no se guarda aparte
    assert "1" not in p.song_keys


def test_resolver_desde_el_movil_crea_y_enlaza(tmp_path):
    from karaoke_app.profiles import ProfileBook

    book = ProfileBook(tmp_path / "perfiles.json")
    a = book.resolve("Pepe", guest="movil1")
    b = book.resolve("pepe", guest="movil2")
    assert a is b and a.name == "Pepe"
    assert a.guests == ["movil1", "movil2"]
    assert book.for_guest("movil2") == [a]
    assert book.resolve("Nadie", create=False) is None
    assert book.resolve("   ") is None


def test_renombrar_a_un_nombre_existente_une_los_perfiles(tmp_path):
    from karaoke_app.profiles import ProfileBook

    book = ProfileBook(tmp_path / "perfiles.json")
    a = book.create("Jose")
    b = book.create("José Luis")
    book.record("Jose", 1, 5000)
    book.record("José Luis", 2, 7000)
    a.song_keys["1"] = -3
    kept = book.rename(a, "jose luis")
    assert kept is b and len(book.profiles) == 1
    assert {h["song_id"] for h in b.history} == {1, 2}
    assert b.song_keys["1"] == -3
    assert book.rename(b, "Jota").name == "Jota"


def test_borrar_canciones_limpia_los_perfiles(tmp_path):
    from karaoke_app.profiles import ProfileBook

    book = ProfileBook(tmp_path / "perfiles.json")
    p = book.create("Eva")
    book.record("Eva", 1, 100)
    book.record("Eva", 2, 200)
    p.song_keys["1"] = 1
    book.drop_songs([1])
    assert [h["song_id"] for h in p.history] == [2]
    assert p.song_keys == {}


def test_primera_vez_crea_perfiles_con_las_puntuaciones(tmp_path):
    from karaoke_app.profiles import ProfileBook

    book = ProfileBook(tmp_path / "perfiles.json")
    scores = [{"song_id": 1, "singer": "Luis", "score": 6000, "date": "2026-11-01T20:00:00"},
              {"song_id": 1, "singer": "luis", "score": 7000, "date": "2026-11-02T20:00:00"},
              {"song_id": 2, "singer": "", "score": 100, "date": "2026-11-02T20:00:00"}]
    made = book.bootstrap(scores, ["Marta", "Luis"])
    assert made == 2
    assert book.find("Luis").best(1)["score"] == 7000
    assert book.find("Marta").times_sung == 0
    # La segunda vez (ya existe el archivo) no hace nada
    again = ProfileBook(tmp_path / "perfiles.json")
    assert again.bootstrap(scores, ["Otro"]) == 0


def test_mejor_nota_de_un_cantante(tmp_path):
    from karaoke_app.scoring import ScoreBook

    sb = ScoreBook(tmp_path / "p.json")
    sb.add(1, "Lucía", 5000)
    sb.add(1, "Pepe", 9000)
    sb.add(1, "lucia", 6000)
    assert sb.best(1)["singer"] == "Pepe"
    assert sb.best_for(1, "LUCÍA")["score"] == 6000
    assert sb.best_for(1, "Nadie") is None
    assert sb.best_for(1, "") is None


# ---- aspecto de la letra ---------------------------------------------------------
def test_estilo_de_letra_valida_lo_guardado():
    from karaoke_app.lyric_style import LyricStyle

    st = LyricStyle.from_dict({"vpos": "abajo", "outline": 5, "text": "rojo", "halign": "x",
                               "guide_size": 0.1, "bold": 0, "desconocido": 1})
    assert st.vpos == "abajo"
    assert st.outline == 0.2
    assert st.text == "#ffffff"
    assert st.halign == "centro"
    assert st.guide_size == 0.5
    assert st.bold is False
    assert LyricStyle.from_dict(None) == LyricStyle()


def test_posicion_de_la_letra_y_la_guia():
    from karaoke_app.lyric_style import LyricStyle

    h, w = 1000.0, 1600.0
    centro = LyricStyle()
    abajo = LyricStyle(vpos="abajo")
    arriba = LyricStyle(vpos="arriba", guide_size=2.0)
    assert abajo.line_ys(h)[0] > centro.line_ys(h)[0] > arriba.line_ys(h)[0]
    # La guía no pisa nunca la letra
    for st in (centro, abajo, LyricStyle(guide_size=2.0)):
        x, y, gw, gh = st.guide_rect(w, h)
        assert y + gh < st.line_ys(h)[0] - 0.05 * h
    x, y, gw, gh = arriba.guide_rect(w, h)
    assert y > arriba.line_ys(h)[1] and y + gh <= 0.8 * h + 1e-6
    assert LyricStyle(halign="izquierda").line_x(w, 400) == pytest.approx(80)
    assert LyricStyle(halign="derecha").line_x(w, 400) == pytest.approx(1600 - 80 - 400)
    assert centro.line_x(w, 400) == pytest.approx(600)


# ---- saltar y repetir ---------------------------------------------------------------
def _timeline():
    from karaoke_app.karaoke_timeline import Timeline
    from karaoke_app.lyrics import Line, Lyrics, Word

    def line(text, start, end):
        words = text.split()
        step = (end - start) / len(words)
        return Line(text, [Word(wd, start + i * step, start + (i + 1) * step) for i, wd in enumerate(words)],
                    start, end)

    return Timeline(Lyrics([line("uno dos tres", 20.0, 23.0), line("cuatro cinco", 24.0, 27.0),
                            line("seis siete", 45.0, 48.0)]))


def test_saltar_intro_instrumental_y_final():
    tl = _timeline()
    assert tl.skip_target(2.0, 200.0) == pytest.approx(17.0)   # intro: 3 s antes de la letra
    assert tl.skip_label(2.0, 200.0) == "Saltar la intro"
    assert tl.skip_target(18.0, 200.0) is None                  # ya casi empieza
    assert tl.skip_target(21.0, 200.0) is None                  # cantando
    assert tl.skip_target(30.0, 200.0) == pytest.approx(42.0)   # instrumental
    assert tl.skip_label(30.0, 200.0) == "Saltar la parte instrumental"
    assert tl.skip_label(38.0, 200.0) == ""                     # se ahorra poco: sin aviso
    assert tl.skip_target(60.0, 200.0) == pytest.approx(200.0)  # final
    assert tl.skip_label(60.0, 200.0) == "Saltar el final"
    assert tl.skip_target(199.5, 200.0) is None


def test_repetir_y_cambiar_de_linea():
    tl = _timeline()
    assert tl.repeat_target(21.0) == pytest.approx(18.5)   # la que suena
    assert tl.repeat_target(30.0) == pytest.approx(22.5)   # la que se acaba de cantar
    assert tl.repeat_target(5.0) == pytest.approx(18.5)    # antes de empezar: la primera
    assert tl.step_target(24.5, -1) == pytest.approx(18.5)  # recién empezada: la anterior
    assert tl.step_target(26.5, -1) == pytest.approx(22.5)  # ya avanzada: su principio
    assert tl.step_target(24.5, +1) == pytest.approx(43.5)
    assert tl.step_target(46.0, +1) == pytest.approx(43.5)  # la última: se queda
    assert tl.step_target(5.0, +1) == pytest.approx(18.5)
    assert tl.step_target(20.5, -1) == pytest.approx(18.5)


# ---- la pantalla con estilos y avatares (sin pantalla real) ------------------------
@pytest.fixture
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("style", ["Clásico", "Alto contraste", "Neón", "Tele lejos (mayúsculas)"])
def test_la_pantalla_pinta_cada_estilo(qapp, style):
    from PySide6.QtGui import QImage

    from karaoke_app.lyric_style import PRESETS
    from karaoke_app.ui.karaoke_screen import KaraokeCanvas

    c = KaraokeCanvas()
    c.resize(960, 540)
    tl = _timeline()
    c.timeline = tl
    c.has_song = True
    c.title, c.artist, c.singer = "Prueba", "Grupo", "Lucía"
    c.avatar_for = lambda name: ("🎤", "#ff6ec7", None)
    c.lyric_style = PRESETS[style]
    c.duration = 200.0
    for t in (2.0, 21.0, 30.0, 46.0):
        c.t = t
        c.state = tl.state(t)
        c.skip_hint = tl.skip_label(t, 200.0)
        img = QImage(c.size(), QImage.Format_ARGB32)
        c.render(img)
        assert not img.isNull()


def test_dialogo_de_perfiles_y_de_aspecto(qapp, tmp_path):
    from karaoke_app import config
    from karaoke_app.profiles import ProfileBook
    from karaoke_app.ui.lyrics_style_dialog import LyricsStyleDialog
    from karaoke_app.ui.profiles_dialog import ProfilesDialog

    book = ProfileBook(tmp_path / "perfiles.json")
    book.create("Lucía")
    book.record("Lucía", 1, 8000)
    dlg = ProfilesDialog(book, song_label=lambda sid: f"Canción {sid}")
    assert dlg.list.count() == 1
    dlg.list.setCurrentRow(0)
    assert dlg.records.rowCount() == 1
    dlg.key.setValue(-3)
    assert book.find("Lucía").key_shift == -3

    settings = config.Settings()
    seen = []
    sd = LyricsStyleDialog(settings, on_change=seen.append)
    sd.preset.setCurrentIndex(sd.preset.findText("Alto contraste"))
    assert seen and seen[-1].sung == "#ffd400"
    sd.apply()
    assert settings.lyrics_style["sung"] == "#ffd400"


# ---- ventana principal: perfiles con el móvil, tono preferido, historial y teclas ----------
def test_ventana_perfiles_movil_tono_e_historial(libdir, monkeypatch):
    import json
    import urllib.request

    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui import main_window as mw
    from test_karaoke import _ready_song

    app = QApplication.instance() or QApplication([])
    L = Library()
    song = _ready_song(L, libdir)
    settings = config.Settings(party_port=18840, bgm_enabled=False, party_remote=False)
    w = mw.MainWindow(L, settings, JobQueue(L, settings))
    monkeypatch.setattr(w.player, "play", lambda: setattr(w.player, "playing", True))
    lucia = w.profiles.create("Lucía", avatar="🦄")
    lucia.key_shift = -2
    w.profiles.save()

    # Desde el móvil se escribe «lucia»: queda apuntada como «Lucía» y el móvil se enlaza
    w.set_party(True, ask_firewall=False)
    base = f"http://127.0.0.1:{w.party_server.port}/{w.party_server.token}"
    req = urllib.request.Request(base + "/api/apuntarse", method="POST",
                                 data=json.dumps({"invitado": "m1", "nombre": "lucia",
                                                  "cancion": song.id}).encode(),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=5).read()
    w._tick()
    assert [t.singer for t in w.turns.turns] == ["Lucía"]
    assert "🦄" in w.turns_panel.list.item(0).text()
    assert "m1" in lucia.guests
    w._publish_party()
    with urllib.request.urlopen(base + "/api/estado?invitado=m1", timeout=5) as r:
        st = json.loads(r.read())
    assert st["cantantes"][0] == {"nombre": "Lucía", "avatar": "🦄", "mio": True}
    assert st["turnos"][0]["avatar"] == "🦄"

    # Empieza su turno: se pone su tono preferido y la tele enseña su avatar
    w.open_karaoke()
    w.start_next_turn()
    assert w.now_singer == "Lucía"
    assert w.tone_target()[1] == -2
    k = w.karaoke
    k.tick()
    assert k.canvas.avatar_for("Lucía")[0] == "🦄"
    k.canvas.grab()

    # Cambia el tono durante la canción: se le recuerda a ella, no a la canción
    k.change_tone(0, +1)
    assert lucia.key_for(song.id) == -1
    assert int(L.get(song.id).key_shift or 0) == 0

    # Teclas de ensayo
    on = w.player.mic_monitor
    k.toggle_monitor()
    assert w.player.mic_monitor is (not on) and settings.mic_monitor is (not on)
    w.player.seek(1.0)
    k.skip()
    assert w.player.time > 1.0 or k.timeline.skip_target(1.0, w.player.duration) is None
    t_line = k.timeline.starts[k.timeline.timed[0]]
    w.player.seek(t_line + 0.5)
    k.repeat_line()
    assert abs(w.player.time - max(0.0, t_line - 1.5)) < 0.05

    # Acaba la canción: se apunta en su historial
    w.player.playing = False
    w.player.position = w.player.length
    w._tick()
    w._tick()
    assert lucia.times_sung == 1 and lucia.history[0]["song_id"] == song.id

    # Borrar la canción limpia su historial
    w.profiles.drop_songs([song.id])
    assert lucia.times_sung == 0
    w.set_party(False)
    k.close()
    w.close()
    app.processEvents()
