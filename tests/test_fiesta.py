"""0.12: modo fiesta (apuntarse desde el móvil con un QR) y música entre turnos."""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import libdir, make_song  # noqa: E402,F401


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.headers.get("Content-Type", ""), r.read()


def _post(url, data):
    req = urllib.request.Request(url, data=json.dumps(data).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.fixture
def server():
    from karaoke_app import party

    state = party.PartyState()
    state.set_catalog([party.CatalogSong(1, "Canción del verano", "Ánimo", 200),
                       party.CatalogSong(2, "Bohemian Rhapsody", "Queen", 354),
                       party.CatalogSong(3, "Otra", "", 10)])
    srv = party.PartyServer(state, port=18765, host="127.0.0.1")
    assert srv.start()
    yield srv, state, f"http://127.0.0.1:{srv.port}/{srv.token}"
    srv.stop()


def test_page_and_search(server):
    srv, state, base = server
    code, ctype, body = _get(base + "/")
    assert code == 200 and "text/html" in ctype and "Apúntate".encode() in body
    # Buscar sin tildes ni mayúsculas, por título o artista y con varias palabras
    _, _, body = _get(base + "/api/buscar?q=cancion")
    assert [s["id"] for s in json.loads(body)["canciones"]] == [1]
    _, _, body = _get(base + "/api/buscar?q=ANIMO%20verano")
    assert [s["id"] for s in json.loads(body)["canciones"]] == [1]
    _, _, body = _get(base + "/api/buscar?q=queen")
    hit = json.loads(body)["canciones"][0]
    assert hit == {"id": 2, "titulo": "Bohemian Rhapsody", "artista": "Queen", "duracion": 354}
    _, _, body = _get(base + "/api/buscar?q=")
    assert len(json.loads(body)["canciones"]) == 3
    # Lo que no existe da 404 (sin listar archivos del equipo)
    with pytest.raises(urllib.error.HTTPError):
        _get(base + "/../karaoke.db")


def test_sign_up_limits_and_remove(server):
    srv, state, base = server
    # Sin nombre o sin identificador del móvil: no
    assert _post(base + "/api/apuntarse", {"invitado": "abc", "nombre": "  ", "cancion": 1})[0] == 409
    assert _post(base + "/api/apuntarse", {"nombre": "Lucía", "cancion": 1})[0] == 400
    assert _post(base + "/api/apuntarse", {"invitado": "abc", "nombre": "Lucía", "cancion": 99})[0] == 409
    code, r = _post(base + "/api/apuntarse", {"invitado": "abc", "nombre": " Lucía\n<b>", "cancion": 1})
    assert code == 200 and r["ok"] and "Lucía <b>" in r["mensaje"]
    reqs = state.take_requests()
    assert len(reqs) == 1 and reqs[0].kind == "add" and reqs[0].song_id == 1 and reqs[0].singer == "Lucía <b>"
    # Como máximo 2 turnos esperando por móvil (se cuentan aunque la ventana aún no los haya visto)
    assert _post(base + "/api/apuntarse", {"invitado": "abc", "nombre": "Lucía", "cancion": 2})[0] == 200
    code, r = _post(base + "/api/apuntarse", {"invitado": "abc", "nombre": "Lucía", "cancion": 3})
    assert code == 409 and "2 turnos" in r["mensaje"]
    assert _post(base + "/api/apuntarse", {"invitado": "xyz", "nombre": "Pablo", "cancion": 3})[0] == 200
    # La ventana publica los turnos de verdad (con su identificador)
    state.take_requests()
    state.publish({"cantante": "Ana", "cancion": "Otra"},
                  [{"uid": "u1", "cantante": "Lucía", "cancion": "Canción del verano", "guest": "abc"},
                   {"uid": "u2", "cantante": "Pablo", "cancion": "Otra", "guest": "xyz"}])
    _, _, body = _get(base + "/api/estado?invitado=abc")
    st = json.loads(body)
    assert st["ahora"] == {"cantante": "Ana", "cancion": "Otra"}
    assert [(t["uid"], t["mio"]) for t in st["turnos"]] == [("u1", True), ("u2", False)]
    assert "guest" not in st["turnos"][0]  # no se enseña quién apuntó cada turno
    # Solo se puede quitar un turno propio
    assert _post(base + "/api/quitar", {"invitado": "abc", "turno": "u2"})[0] == 409
    assert _post(base + "/api/quitar", {"invitado": "abc", "turno": "u1"})[0] == 200
    reqs = state.take_requests()
    assert [(r.kind, r.uid) for r in reqs] == [("remove", "u1")]
    # Cola cerrada
    state.publish(None, [], open_=False)
    code, r = _post(base + "/api/apuntarse", {"invitado": "new", "nombre": "Eva", "cancion": 1})
    assert code == 409 and "no se aceptan" in r["mensaje"]
    # Petición rota
    req = urllib.request.Request(base + "/api/apuntarse", data=b"{no json", method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=5)
    assert e.value.code == 400


def test_port_in_use_moves_to_next():
    from karaoke_app import party

    a = party.PartyServer(party.PartyState(), port=18790, host="127.0.0.1")
    b = party.PartyServer(party.PartyState(), port=18790, host="127.0.0.1")
    try:
        assert a.start() and b.start()
        assert a.port == 18790 and b.port == 18791
    finally:
        a.stop()
        b.stop()


def test_helpers_qr_ip_and_firewall():
    from karaoke_app import party

    assert party.clean_name("  Ana\tMaría \x00 " + "x" * 50) == ("Ana María " + "x" * 50)[:party.MAX_NAME]
    assert party.fold("Canción ÁRBOL") == "cancion arbol"
    m = party.qr_matrix("http://192.168.1.40:8765/")
    n = len(m)
    assert all(len(row) == n for row in m) and n >= 25
    assert not any(m[0]) and not any(r[0] for r in m)  # margen blanco
    # Patrón de posición (esquina de arriba a la izquierda) tras el margen
    assert all(m[2][2:9]) and all(m[8][2:9])
    for ip in party.lan_ips():
        assert not ip.startswith("127.")
    cmds = party.firewall_commands(8765, r"C:\Programas\Karaoke IA\runtime\pythonw.exe")
    assert "delete rule name=all dir=in" in cmds[0] and "pythonw.exe" in cmds[0]
    assert "localport=8765-8774" in cmds[2] and "remoteip=localsubnet" in cmds[2] and "action=allow" in cmds[2]
    if sys.platform != "win32":
        assert party.firewall_rule_exists() is None
        assert party.allow_in_firewall(8765) is False


def test_turns_keep_uid_and_guest(tmp_path):
    from karaoke_app.turns import TurnQueue

    q = TurnQueue(tmp_path / "turnos.json")
    a = q.add(1, "Ana")
    b = q.add(2, "Luis", guest="movil1")
    assert a.uid and b.uid and a.uid != b.uid and b.guest == "movil1"
    q2 = TurnQueue(tmp_path / "turnos.json")
    assert [(t.uid, t.guest) for t in q2.turns] == [(a.uid, ""), (b.uid, "movil1")]
    assert not q2.remove_uid(b.uid, guest="otro")
    assert q2.remove_uid(b.uid, guest="movil1") and len(q2) == 1
    # Archivos de versiones anteriores (sin uid) siguen valiendo
    (tmp_path / "viejo.json").write_text(json.dumps({"turns": [{"song_id": 5, "singer": "Eva"}]}))
    old = TurnQueue(tmp_path / "viejo.json")
    assert old.turns[0].song_id == 5 and old.turns[0].uid


# ---- música entre turnos ------------------------------------------------------------
def test_player_bgm_fades_in_and_out():
    from karaoke_app.player import MultitrackPlayer

    p = MultitrackPlayer()
    p.samplerate = 1000
    p.bgm_fade = 1.0  # 1 s = 1000 muestras de fundido
    p.bgm = np.ones((5000, 2), np.float32)
    p.bgm_rate = 1000
    p.bgm_target = 0.5
    levels = []
    for _ in range(8):
        pa = np.zeros((100, 2), np.float32)
        p._mix_bgm(pa, None, 100)
        levels.append(float(pa[-1, 0]))
    assert all(b >= a for a, b in zip(levels, levels[1:]))  # sube poco a poco
    assert 0.4 < levels[-1] <= 0.5
    assert abs(p.bgm_gain - 0.5) < 1e-6
    # Empieza una canción: baja sola hasta soltarse
    p.playing = True
    for _ in range(12):
        p._mix_bgm(np.zeros((100, 2), np.float32), None, 100)
    assert p.bgm is None


def test_player_bgm_tail_fade_and_done():
    from karaoke_app.player import MultitrackPlayer

    p = MultitrackPlayer()
    p.samplerate = 1000
    p.bgm_fade = 0.5
    p.bgm = np.ones((1200, 2), np.float32)
    p.bgm_rate = 1000
    p.bgm_gain = p.bgm_target = 1.0
    out = []
    for _ in range(13):
        pa = np.zeros((100, 2), np.float32)
        p._mix_bgm(pa, None, 100)
        out.append(pa[:, 0].copy())
    sig = np.concatenate(out)
    assert sig[100] == pytest.approx(1.0)       # en medio, a tope
    assert sig[1199] < 0.01                     # el final se desvanece
    assert p.bgm_done
    # Si el audio se abre con otra frecuencia, la música de fondo se suelta
    p.bgm, p.bgm_rate, p.bgm_done = np.ones((100, 2), np.float32), 44100, False
    p._mix_bgm(np.zeros((10, 2), np.float32), None, 10)
    assert p.bgm is None


def test_render_keeps_stream_for_bgm(monkeypatch):
    from karaoke_app import player as pl

    p = pl.MultitrackPlayer()
    p.samplerate = 1000
    p.bgm = np.full((3000, 2), 0.5, np.float32)
    p.bgm_rate = 1000
    p.bgm_gain = p.bgm_target = 1.0
    out = np.zeros((100, 2), np.float32)
    p._callback(out, 100, None, None)  # sin canción ni micro: no se para el audio mientras haya música
    assert out.max() > 0.4 and p.master_level > 0.4


def test_background_music_picks_and_loads(tmp_path):
    from karaoke_app import bgm as bg
    from karaoke_app import config

    folder = tmp_path / "fondo"
    folder.mkdir()
    for i in range(3):
        sr = 8000
        t = np.arange(sr * 2) / sr
        sf.write(str(folder / f"tema{i}.wav"), (0.2 * np.sin(2 * np.pi * 300 * t)).astype(np.float32), sr)
    (folder / "nota.txt").write_text("no es audio")
    assert len(bg.folder_tracks(folder)) == 3
    data, sr = bg.read_excerpt(folder / "tema0.wav", max_seconds=1.0, rate_hint=16000)
    assert sr == 16000 and data.shape == (16000, 2)

    class FakePlayer:
        bgm = None
        bgm_done = False
        bgm_target = 0.0
        tracks = {}
        samplerate = 44100
        _stream = None

        def __init__(self):
            self.started = []

        def start_bgm(self, data, rate, volume):
            self.started.append((len(data), rate, volume))
            self.bgm = data
            self.bgm_target = volume
            return True

        def fade_bgm(self, v):
            self.bgm_target = v

        def stop_bgm(self):
            self.bgm = None

    settings = config.Settings(bgm_folder=str(folder), bgm_volume=0.4)
    fp = FakePlayer()
    m = bg.BackgroundMusic(fp, settings)
    import time

    deadline = time.time() + 5
    while not fp.started and time.time() < deadline:
        m.update(True)
        time.sleep(0.02)
    assert fp.started and fp.started[0][2] == 0.4 and m.title.startswith("tema")
    # Ya no hace falta (empieza una canción): fundido de salida
    m.update(False)
    assert fp.bgm_target == 0.0
    # Volver a querer música: sube otra vez sin cargar otro tema
    m.update(True)
    assert fp.bgm_target == 0.4 and len(fp.started) == 1
    # Desactivada en los ajustes: no suena
    settings.bgm_enabled = False
    m.update(True)
    assert fp.bgm_target == 0.0
    # No repite los últimos temas
    settings.bgm_enabled = True
    picks = [m._pick().name for _ in range(6)]
    assert all(a != b for a, b in zip(picks, picks[1:]))


# ---- ventana principal y pantalla de karaoke ------------------------------------------
def test_main_window_party_flow(libdir, monkeypatch, tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui import main_window as mw
    from test_karaoke import _ready_song

    app = QApplication.instance() or QApplication([])
    L = Library()
    song = _ready_song(L, libdir)
    other = _ready_song(L, libdir, "Beto - Dos.flac", original=1.5)
    L.import_file(make_song(libdir / "Sin analizar.flac", seconds=1.0))  # no sale en el móvil
    settings = config.Settings(party_port=18800, bgm_enabled=False, party_remote=False)
    jobs = JobQueue(L, settings)
    w = mw.MainWindow(L, settings, jobs)
    monkeypatch.setattr(w.player, "play", lambda: setattr(w.player, "playing", True))
    w.show()
    w.set_party(True, ask_firewall=False)
    assert w.party_running() and settings.party_enabled
    base = f"http://127.0.0.1:{w.party_server.port}/{w.party_server.token}"
    _, _, body = _get(base + "/api/buscar?q=")
    assert sorted(s["id"] for s in json.loads(body)["canciones"]) == sorted([song.id, other.id])
    assert w.party_box.btn.isChecked() and "wifi" in w.party_box.info.text()

    code, r = _post(base + "/api/apuntarse", {"invitado": "m1", "nombre": "Lucía", "cancion": other.id})
    assert code == 200
    w._tick()
    assert [(t.song_id, t.singer, t.guest) for t in w.turns.turns] == [(other.id, "Lucía", "m1")]
    assert "📱" in w.turns_panel.list.item(0).text()
    _, _, body = _get(base + "/api/estado?invitado=m1")
    st = json.loads(body)
    assert st["turnos"][0]["mio"] and st["turnos"][0]["uid"] == w.turns.turns[0].uid

    # La pantalla de karaoke enseña el QR y «Siguiente: Lucía»
    w.open_karaoke()
    k = w.karaoke
    k.tick()
    assert k.canvas.party_qr is not None and k.canvas.party_url.endswith(f":{w.party_server.port}/{w.party_server.token}/")
    assert k.canvas.upcoming[0][0] == "Lucía"
    img = k.canvas.grab().toImage()
    assert not img.isNull()
    shots = os.environ.get("KARAOKE_SHOTS")
    if shots:
        k.resize(1280, 720)
        k.tick()
        k.canvas.grab().save(str(Path(shots) / "fiesta_tele_espera.png"))

    # Empieza el turno: se ve lo que suena desde el móvil
    w.start_next_turn()
    assert w.now_singer == "Lucía" and len(w.turns) == 0
    w._publish_party()
    _, _, body = _get(base + "/api/estado")
    assert json.loads(body)["ahora"]["cantante"] == "Lucía"
    k.toggle_qr()
    assert k.canvas.qr_in_song
    k.tick()
    k.canvas.grab()

    # Desde el móvil se quita un turno propio
    _post(base + "/api/apuntarse", {"invitado": "m2", "nombre": "Pablo", "cancion": song.id})
    w._tick()
    uid = w.turns.turns[0].uid
    assert _post(base + "/api/quitar", {"invitado": "m2", "turno": uid})[0] == 200
    w._tick()
    assert len(w.turns) == 0

    # Opciones: cerrar la cola
    dlg = w.open_party_dialog() or w._party_dialog
    dlg.open_.setChecked(False)
    assert not settings.party_open
    assert _post(base + "/api/apuntarse", {"invitado": "m3", "nombre": "Eva", "cancion": song.id})[0] == 409
    dlg.close()

    w.set_party(False)
    assert not w.party_running() and not settings.party_enabled
    k.tick()
    assert k.canvas.party_qr is None
    k.close()
    w.close()
    app.processEvents()


def test_karaoke_screen_between_turns_with_qr(libdir, monkeypatch):
    """Al acabar la canción: «Siguiente», el QR y lo que suena de fondo (y captura para el README)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui import main_window as mw
    from test_karaoke import _ready_song

    app = QApplication.instance() or QApplication([])
    L = Library()
    song = _ready_song(L, libdir, "Ana - Uno.flac")
    other = _ready_song(L, libdir, "Beto - Dos.flac", original=1.5)
    settings = config.Settings(party_port=18820, bgm_enabled=False)
    w = mw.MainWindow(L, settings, JobQueue(L, settings))
    monkeypatch.setattr(w.player, "play", lambda: setattr(w.player, "playing", True))
    w.set_party(True, ask_firewall=False)
    w.turns.add(other.id, "Marta", guest="m1")
    w._turns_changed()
    w.open_karaoke()
    w.play_song(song.id, "Lucía")
    w.player.playing = False
    w.player.position = w.player.length  # la canción ha terminado
    w.bgm.title = "Tema de fondo"
    w.player.bgm = np.zeros((10, 2), np.float32)
    k = w.karaoke
    k.resize(1280, 720)
    k.tick()
    assert k.canvas.finished and k.canvas.next_turn[0] == "Marta" and k.canvas.bgm_title == "Tema de fondo"
    img = k.canvas.grab()
    shots = os.environ.get("KARAOKE_SHOTS")
    if shots:
        img.save(str(Path(shots) / "fiesta_tele_siguiente.png"))
        w.open_party_dialog()
        w._party_dialog.grab().save(str(Path(shots) / "fiesta_opciones.png"))
        w._party_dialog.close()
    w.player.bgm = None
    w.set_party(False)
    k.close()
    w.close()
    app.processEvents()
