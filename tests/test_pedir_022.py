"""0.22: pedir desde el móvil canciones que no están y descargarlas solo cuando el dueño lo ordena."""
import json
import shutil
import sys
import time
import urllib.error
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import libdir, make_song  # noqa: E402,F401
from test_fiesta import _get, _post  # noqa: E402

from karaoke_app import party, soulseek as sk  # noqa: E402


def _file(name, size=8_000_000, **kw):
    return {"filename": name, "size": size, "length": 240, "bitRate": 320, **kw}


def _resp(user, *files, free=True, queue_=0, speed=1000):
    return {"username": user, "files": list(files), "hasFreeUploadSlot": free, "queueLength": queue_,
            "uploadSpeed": speed}


# ---- elegir archivo ----
def test_choose_picks_the_right_song():
    rs = [_resp("directo", _file(r"@@a\Queen\Queen - Under Pressure (Live).mp3")),
          _resp("lleno", _file(r"@@b\Queen\Under Pressure.mp3"), free=False, queue_=30),
          _resp("bueno", _file(r"@@c\Queen\Hot Space\11 - Under Pressure.mp3")),
          _resp("flac", _file(r"@@d\Queen\Under Pressure.flac", size=30_000_000)),
          _resp("malo", _file(r"@@e\Queen\Under Pressure.mp3", bitRate=64)),
          _resp("otra", _file(r"@@f\Queen\Bohemian Rhapsody.mp3")),
          _resp("otro artista", _file(r"@@g\Varios\Under Pressure.mp3")),
          _resp("exe", _file(r"@@h\Queen\Under Pressure.mp3.exe")),
          _resp("corta", _file(r"@@i\Queen\Under Pressure.mp3", length=20)),
          _resp("enorme", _file(r"@@j\Queen\Under Pressure.flac", size=900_000_000)),
          {"username": "bloqueado", "lockedFiles": [_file(r"@@k\Queen\Under Pressure.mp3")]}]
    assert [c["user"] for c in sk.choose(rs, "queen", "under pressure")] == ["bueno", "flac", "lleno", "malo", "directo"]
    # Si se pide en directo, el directo ya no va el último
    assert sk.choose(rs, "Queen", "Under Pressure Live")[0]["user"] == "directo"
    assert sk.choose(rs, "¿?", "Under Pressure") == []


def test_words_and_queries():
    assert sk.words("Don’t Stop (Canción)") == ["dont", "stop", "cancion"]
    assert sk.queries("AC/DC", "Canción -live") == ["AC DC Canción live", "ac dc cancion live"]
    assert sk.queries("Queen", "") == ["Queen", "queen"]


def test_account_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(sk, "ACCOUNT_FILE", tmp_path / "x" / "cuenta.bin")
    assert sk.load_account() is None
    sk.save_account("yo", "ñ;1")
    assert sk.load_account() == ("yo", "ñ;1") and b"yo" not in sk.ACCOUNT_FILE.read_bytes()
    if sys.platform != "win32":
        assert sk.ACCOUNT_FILE.stat().st_mode & 0o077 == 0
    sk.forget_account()
    assert sk.load_account() is None


# ---- descargas con un slskd de mentira ----
class FakeEngine:
    running = True

    def __init__(self, tmp, responses, bad=(), song=None):
        self.downloads, self.responses, self.bad, self.song = tmp / "descargas", responses, set(bad), song
        self.searches, self.asked, self.batches = [], [], {}

    def ensure(self, account, check):
        self.account = account

    def stop(self):
        pass

    def api(self, method, path, body=None, timeout=30):
        if path == "searches":
            self.searches.append(body["searchText"])
        elif path.endswith("/responses"):
            return self.responses
        elif path.startswith("searches/"):
            return {"isComplete": True}
        elif path == "transfers/downloads/batches":
            self.asked.append(body["username"])
            if body["username"] == "ido":
                raise urllib.error.HTTPError("", 404, "", {}, None)
            self.batches[body["id"]] = body
            if body["username"] not in self.bad:
                d = self.downloads / body["options"]["destination"]
                d.mkdir(parents=True)
                shutil.copy(self.song, d / "x.flac")
            return {"batch": {}, "failures": []}
        elif path.startswith("transfers/downloads/batches/"):
            b = self.batches[path.rsplit("/", 1)[1]]
            ok = b["username"] not in self.bad
            return {"transfers": [{"id": "t", "state": "Completed, " + ("Succeeded" if ok else "Errored")}]}


def _events(d, n):
    out, end = [], time.monotonic() + 10
    while len(out) < n and time.monotonic() < end:
        out += [e for e in d.take_events() if e[1] != "descargando"]
        time.sleep(0.02)
    return out


@pytest.fixture
def fast(monkeypatch, tmp_path):
    monkeypatch.setattr(sk, "SEARCH_GAP", 0)
    monkeypatch.setattr(sk, "MIN_SECS", 0)
    monkeypatch.setattr(sk, "WORK_DIR", tmp_path)


def test_downloader_tries_the_next_person(fast, tmp_path):
    song = make_song(tmp_path / "s.flac", seconds=1.0)
    rs = [_resp(u, _file(r"@@a\Queen\Under Pressure.mp3"), speed=s) for u, s in (("ido", 9), ("falla", 5), ("va", 1))]
    eng = FakeEngine(tmp_path, rs, bad={"falla"}, song=song)
    d = sk.Downloader(eng, lambda: ("u", "c"))
    d.order("p1", "Queen", "Under Pressure")
    d.order("p2", "Nadie", "Nada")
    d.cancel("p3")
    a, b = _events(d, 2)
    assert a[:2] == ("p1", "descargada") and Path(a[3]).is_file() and eng.asked == ["ido", "falla", "va"]
    assert b[:2] == ("p2", "error") and "No aparece" in b[2]
    sk.clean_download(a[3])
    assert not Path(a[3]).parent.exists()
    outside = tmp_path / "s.flac"
    sk.clean_download(outside)
    assert outside.exists()
    d.shutdown()


def test_downloader_needs_account_and_rejects_fakes(fast, tmp_path):
    fake = tmp_path / "f.flac"
    fake.write_bytes(b"MZ no es musica")
    eng = FakeEngine(tmp_path, [_resp("u", _file(r"@@a\Queen\Under Pressure.mp3"))], song=fake)
    d = sk.Downloader(eng, lambda: None)
    d.order("p1", "Queen", "Under Pressure")
    assert "Falta la cuenta" in _events(d, 1)[0][2] and eng.searches == []
    d.account = lambda: ("u", "c")
    d.order("p2", "Queen", "Under Pressure")
    assert _events(d, 1)[0][1] == "error" and not list((tmp_path / "descargas").rglob("*.flac"))
    d.shutdown()


def test_share_only_a_safe_folder(tmp_path, monkeypatch):
    from karaoke_app import config

    lib_dir, ok = tmp_path / "biblioteca", tmp_path / "para compartir"
    for d in (lib_dir / "canciones", ok, tmp_path / "a;b"):
        d.mkdir(parents=True)
    monkeypatch.setattr(config, "LIBRARY_DIR", lib_dir)
    assert sk.share_problem(str(ok)) == ""
    for bad in (tmp_path.anchor, Path.home(), lib_dir, lib_dir / "canciones", tmp_path, tmp_path / "a;b", ok / "Vol.2",
                ok / "no"):
        assert sk.share_problem(str(bad)), bad


def test_share_reaches_slskd(tmp_path, monkeypatch):
    seen = {}

    def popen(_cmd, env, **_kw):
        seen.clear()
        seen.update(env)
        raise OSError("hasta aquí")

    monkeypatch.setattr(sk, "WORK_DIR", tmp_path / "sk")
    monkeypatch.setattr(sk.subprocess, "Popen", popen)
    (tmp_path / "libre").mkdir()
    eng = sk.Slskd("slskd")
    for share in ("", str(tmp_path / "no existe"), str(tmp_path / "libre")):
        eng.share = share
        with pytest.raises(sk.SoulseekError):
            eng.start(("u", "c"))
        assert ("SLSKD_SHARED_DIR" in seen) == share.endswith("libre")
    assert seen["SLSKD_SHARED_DIR"].endswith("libre") and str(tmp_path) in seen["SLSKD_SHARED_DIR"]


# ---- página del móvil ----
def test_api_ask_limits_and_privacy():
    state = party.PartyState()
    srv = party.PartyServer(state, port=18865, host="127.0.0.1")
    assert srv.start()
    base = f"http://127.0.0.1:{srv.port}/{srv.token}"

    def ask(guest, title, artist="Queen", name="Ana"):
        return _post(base + "/api/pedir", {"invitado": guest, "nombre": name, "titulo": title, "artista": artist})

    try:
        assert ask("a", "Uno")[0] == 409  # apagado de serie
        state.publish_asks(True, [])
        assert ask("a", "Uno", name=" ")[0] == 409 and ask("a", "¿?")[0] == 409 and ask("a", "Uno", artist="")[0] == 409
        assert ask("a", {"x": 1}, artist=["y"])[0] in (200, 409)  # tipos raros: se tratan como texto, sin romperse
        state.take_requests()
        state.publish_asks(True, [])
        assert ask("a", "Uno\n<b>" + "x" * 200)[0] == 200
        r = state.take_requests()
        assert len(r) == 1 and r[0].kind == "ask" and "\n" not in r[0].title and len(r[0].title) == 80
        assert ask("a", "Dos")[0] == 200
        assert ask("b", "  dós ", "QUEEN")[1]["mensaje"] == "Esa canción ya está pedida."
        assert ask("a", "Tres")[0] == 200 and ask("a", "Cuatro")[0] == 409
        one = {"uid": "u1", "cancion": "Queen – Uno", "clave": "k", "estado": "pedida", "texto": "t", "guest": "a",
               "abierta": True}
        state.publish_asks(True, [one])
        st = {g: json.loads(_get(base + f"/api/estado?invitado={g}")[2]) for g in "ab"}
        assert st["a"]["pedir"] and st["a"]["peticiones"][0]["uid"] == "u1" and "guest" not in st["a"]["peticiones"][0]
        assert st["b"]["peticiones"] == []
        state.take_requests()
        assert _post(base + "/api/quitar-peticion", {"invitado": "b", "peticion": "u1"})[0] == 409
        assert _post(base + "/api/quitar-peticion", {"invitado": "a", "peticion": "u1"})[0] == 200
        assert [(x.kind, x.uid) for x in state.take_requests()] == [("unask", "u1")]
    finally:
        srv.stop()


def test_list_survives_restart(tmp_path):
    from karaoke_app.song_requests import ORDERED, WAITING, RequestList

    p = tmp_path / "p.json"
    rl = RequestList(p)
    r = rl.add("Queen", "Uno", "Ana", "a")
    assert rl.add("queen", "UNO") is None
    rl.set(r.uid, state=ORDERED)
    assert RequestList(p).items[0].state == WAITING  # a medias: hay que volver a ordenarla
    p.write_text("[1, 2]", encoding="utf-8")
    assert RequestList(p).items == []


# ---- ventana: de la petición al turno ----
class FakeDownloader:
    def __init__(self):
        self.orders, self.cancelled, self.events = [], [], []

    def order(self, *a):
        self.orders.append(a)

    def cancel(self, uid):
        self.cancelled.append(uid)

    def take_events(self):
        e, self.events = self.events, []
        return e

    def shutdown(self):
        pass


def test_window_flow(libdir, monkeypatch, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config, library as lib
    from karaoke_app.jobs import JobQueue
    from karaoke_app.ui import main_window as mw

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(sk, "WORK_DIR", tmp_path / "sk")
    L = lib.Library()
    s = config.Settings(party_port=18900, bgm_enabled=False, party_remote=False, party_asks=True)
    jobs = JobQueue(L, s)
    jobs.pause()  # aquí no se separa de verdad
    w = mw.MainWindow(L, s, jobs)
    w.timer.stop()
    d = w.requests.downloader = FakeDownloader()
    w.show()

    def ticks(n=5):
        for _ in range(n):
            w._tick()

    try:
        w.set_party(True, ask_firewall=False)
        base = f"http://127.0.0.1:{w.party_server.port}/{w.party_server.token}"
        for i, t in enumerate(("Under Pressure", "Otra", "No quiero")):
            assert _post(base + "/api/pedir", {"invitado": f"m{i}", "nombre": "Lucía", "titulo": t,
                                               "artista": "Queen"})[0] == 200
        ticks()
        box, items = w.turns_page.requests_box, w.requests.list.items
        assert box.list.count() == 3 and "(3 pedidas)" in w.nav_turns.text()
        assert d.orders == [] and not box.btn_get.isEnabled()  # sin tu orden no se descarga nada

        box.list.item(2).setCheckState(Qt.Checked)
        box.btn_no.click()
        assert items[2].state == "rechazada"
        box.all.click()  # las dos que esperan, de una vez
        assert box.btn_get.text() == "Descargar (2)"
        box.btn_get.click()
        assert [o[1:] for o in d.orders] == [("Queen", "Under Pressure"), ("Queen", "Otra")]

        # Llega un archivo con las etiquetas mal: se queda con lo que se pidió y se borra la descarga
        got = tmp_path / "sk" / "descargas" / "z" / "track01.flac"
        got.parent.mkdir(parents=True)
        make_song(got, seconds=1.0)
        d.events = [(items[0].uid, "descargada", "", str(got)), (items[1].uid, "error", "No aparece", "")]
        ticks()
        song = L.get(items[0].song_id)
        assert (song.title, song.artist) == ("Under Pressure", "Queen") and not got.exists()
        assert items[0].state == "preparando" and jobs.pending_songs()[0] == song.id
        assert items[1].state == "error" and "No aparece" in box.list.item(1).text()

        # Se prepara en los descansos, y se para al empezar a cantar
        w.open_karaoke()
        ticks()
        assert w.between_turns() and not jobs.paused
        w.player.playing = True
        w._tick()
        assert jobs.paused
        w.player.playing = False

        # Lista: el invitado entra solo en la cola
        assert len(w.turns) == 0
        jobs.cancel(song.id)
        monkeypatch.setattr(w, "_is_analyzed", lambda x: x is not None and x.id == song.id)
        ticks()
        assert items[0].state == "lista"
        assert [(t.song_id, t.singer, t.guest) for t in w.turns.turns] == [(song.id, "Lucía", "m0")]
        ticks()
        assert len(w.turns) == 1 and jobs.paused  # sin nada pedido, la cola espera como siempre
        st = json.loads(_get(base + "/api/estado?invitado=m0")[2])
        assert st["peticiones"][0]["estado"] == "lista" and st["turnos"][0]["mio"]
        box.btn_clear.click()
        assert w.requests.list.items == []
    finally:
        w.set_party(False)
        w.close()
        app.processEvents()
