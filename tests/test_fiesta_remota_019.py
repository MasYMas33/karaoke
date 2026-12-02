"""0.19: modo fiesta sin wifi (túnel de Cloudflare) y página privada (solo con el código del QR)."""
import json
import os
import stat
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_core import libdir  # noqa: E402,F401


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _req(url, data=None, headers=None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with _opener.open(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


@pytest.fixture
def server():
    from karaoke_app import party

    state = party.PartyState()
    state.set_catalog([party.CatalogSong(1, "Canción del verano", "Ánimo", 200)])
    srv = party.PartyServer(state, port=18900, host="127.0.0.1")
    assert srv.start()
    yield srv, f"http://127.0.0.1:{srv.port}"
    srv.stop()


def test_sin_codigo_no_se_ve_nada(server):
    srv, root = server
    assert len(srv.token) >= 20  # 128 bits al azar
    for path in ("/", "/index.html", "/api/estado", "/api/buscar?q=", "/abc/", "/" + srv.token[:-1] + "x/"):
        code, headers, body = _req(root + path)
        assert code == 404, path
        assert b"Karaoke IA" not in body and "Apúntate".encode() not in body and b"canciones" not in body
        assert "noindex" in headers.get("X-Robots-Tag", "")
    code, _, body = _req(root + "/abc/api/apuntarse", {"invitado": "m1", "nombre": "Eva", "cancion": 1})
    assert code == 404 and not srv.state.take_requests()
    # Los buscadores no deben guardar nada
    code, _, body = _req(root + "/robots.txt")
    assert code == 200 and b"Disallow: /" in body


def test_con_codigo_entra_y_la_pagina_es_privada(server):
    srv, root = server
    base = f"{root}/{srv.token}"
    code, headers, _ = _req(base)  # sin la barra final: redirige para que funcionen las rutas relativas
    assert code == 301 and headers["Location"] == f"/{srv.token}/"
    code, headers, body = _req(base + "/")
    assert code == 200 and "Apúntate".encode() in body
    assert "noindex" in headers["X-Robots-Tag"] and headers["Referrer-Policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert b'name="robots"' in body
    # La página pide la API con rutas relativas (cuelgan del código), nunca desde la raíz
    assert b'api("/api/' not in body and b'api("api/buscar' in body
    code, _, body = _req(base + "/api/buscar?q=verano")
    assert code == 200 and json.loads(body)["canciones"][0]["id"] == 1
    code, _, body = _req(base + "/api/apuntarse", {"invitado": "m1", "nombre": "Eva", "cancion": 1})
    assert code == 200 and srv.state.take_requests()[0].singer == "Eva"


def test_codigo_nuevo_y_caducado(server):
    srv, root = server
    old = srv.token
    assert _req(f"{root}/{old}/")[0] == 200
    srv.new_token()
    assert srv.token != old
    assert _req(f"{root}/{old}/")[0] == 404  # el código anterior ya no vale
    assert _req(f"{root}/{srv.token}/")[0] == 200
    srv.expires_at = time.time() - 1  # caducado
    assert srv.expired and _req(f"{root}/{srv.token}/")[0] == 404
    srv.new_token(hours=0)  # 0 = no caduca
    assert not srv.expired and srv.expires_at == 0


def test_limite_de_peticiones():
    from karaoke_app import party

    lim = party.RateLimiter(window=60)
    assert all(lim.allow("1.2.3.4", "post", 3, now=100 + i) for i in range(3))
    assert not lim.allow("1.2.3.4", "post", 3, now=104)
    assert lim.allow("5.6.7.8", "post", 3, now=104)       # otro móvil, su propio límite
    assert lim.allow("1.2.3.4", "post", 3, now=161)       # pasado un minuto vuelve a poder


def test_limite_por_movil_a_traves_del_tunel(server, monkeypatch):
    from karaoke_app import party

    srv, root = server
    base = f"{root}/{srv.token}"
    monkeypatch.setattr(party, "RATE_POST", 3)
    a = {"Cf-Connecting-Ip": "203.0.113.5"}
    b = {"Cf-Connecting-Ip": "203.0.113.9"}
    codes = [_req(base + "/api/quitar", {"invitado": "m1", "turno": "x"}, a)[0] for _ in range(4)]
    assert codes[:3] == [409, 409, 409] and codes[3] == 429
    assert _req(base + "/api/quitar", {"invitado": "m2", "turno": "x"}, b)[0] == 409


def test_la_direccion_se_ensena_sin_el_codigo():
    from karaoke_app import party

    assert party.url_without_token("https://uno-dos.trycloudflare.com/SECRETO/") == "uno-dos.trycloudflare.com"
    assert party.url_without_token("http://192.168.1.5:8765/SECRETO/") == "192.168.1.5:8765"


# ---- túnel ------------------------------------------------------------------------
FAKE = """#!{py}
import sys, time
print("2026-12-02T10:00:00Z INF Requesting new quick Tunnel on trycloudflare.com...", flush=True)
print("2026-12-02T10:00:01Z INF |  https://fiesta-de-prueba.trycloudflare.com  |", flush=True)
if "{mode}" == "crash":
    print("2026-12-02T10:00:02Z ERR failed to connect", flush=True)
    sys.exit(1)
time.sleep(60)
"""


def _fake_cloudflared(tmp_path, mode="ok"):
    p = tmp_path / f"cloudflared-{mode}"
    p.write_text(FAKE.format(py=sys.executable, mode=mode))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def _wait(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.skipif(sys.platform == "win32", reason="script falso de cloudflared para Linux/macOS")
def test_tunel_lee_la_direccion_y_se_apaga(tmp_path):
    from karaoke_app import tunnel

    t = tunnel.Tunnel(18901, exe=_fake_cloudflared(tmp_path))
    t.start()
    assert _wait(lambda: t.ready)
    assert t.url == "https://fiesta-de-prueba.trycloudflare.com" and t.state == tunnel.READY
    t.stop()
    assert t.state == tunnel.OFF and not t.url


@pytest.mark.skipif(sys.platform == "win32", reason="script falso de cloudflared para Linux/macOS")
def test_tunel_se_cae_y_se_vuelve_a_lanzar(tmp_path):
    from karaoke_app import tunnel

    t = tunnel.Tunnel(18902, exe=_fake_cloudflared(tmp_path, "crash"))
    t.start()
    assert _wait(lambda: t.state == tunnel.ERROR)
    assert "failed to connect" in t.error and not t.url
    t._retry_at = 0
    t.poll()
    assert t.restarts == 1
    assert _wait(lambda: t.state == tunnel.ERROR and t._proc is None)
    t.stop()


def test_sin_cloudflared_avisa(monkeypatch):
    from karaoke_app import tunnel

    if sys.platform == "win32":
        pytest.skip("en Windows lo descargaría")
    monkeypatch.setattr(tunnel, "find_cloudflared", lambda: None)
    t = tunnel.Tunnel(18903)
    t.start()
    assert _wait(lambda: t.state == tunnel.ERROR) and "cloudflared" in t.error
    t.stop()


@pytest.mark.skipif(sys.platform == "win32", reason="script falso de cloudflared para Linux/macOS")
def test_ventana_qr_por_internet(libdir, monkeypatch, tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from karaoke_app import config, tunnel
    from karaoke_app.jobs import JobQueue
    from karaoke_app.library import Library
    from karaoke_app.ui import main_window as mw

    app = QApplication.instance() or QApplication([])
    fake = _fake_cloudflared(tmp_path)
    monkeypatch.setattr(tunnel, "find_cloudflared", lambda: fake)
    L = Library()
    settings = config.Settings(party_port=18910, bgm_enabled=False, party_remote=True, party_hours=6)
    w = mw.MainWindow(L, settings, JobQueue(L, settings))
    w.show()
    w.set_party(True, ask_firewall=False)
    try:
        assert w.party_tunnel is not None
        assert _wait(lambda: (w._tick(), w.party_tunnel.ready)[1])
        w._tick()
        token = w.party_server.token
        url = w.party_url()
        assert url == f"https://fiesta-de-prueba.trycloudflare.com/{token}/"
        assert 5.9 * 3600 < w.party_server.expires_at - time.time() <= 6 * 3600
        qr, qr_url = w.party_qr()
        assert qr is not None and qr_url == url
        assert "no hace falta la wifi" in w.party_box.info.text() and token not in w.party_box.info.text()

        page = w.open_party_dialog()
        page.refresh()
        assert page.url.text() == "fiesta-de-prueba.trycloudflare.com" and page.remote.isChecked()
        # Cambiar el código: el QR cambia y el anterior deja de valer
        page.btn_code.click()
        assert w.party_server.token != token and w.party_url().endswith(f"/{w.party_server.token}/")
        # Caduca: sale uno nuevo solo
        old = w.party_server.token
        w.party_server.expires_at = time.time() - 1
        w._tick()
        assert w.party_server.token != old and not w.party_server.expired

        # La tele enseña «sin wifi» y nunca el código
        w.open_karaoke()
        k = w.karaoke
        k.tick()
        assert k.canvas.party_url.startswith("https://")
        k.canvas.grab()
        shots = os.environ.get("KARAOKE_SHOTS")
        if shots:
            k.resize(1280, 720)
            k.tick()
            k.canvas.grab().save(str(Path(shots) / "fiesta_sin_wifi_tele.png"))
            w.settings_window.resize(1000, 760)
            w.settings_window.grab().save(str(Path(shots) / "fiesta_sin_wifi_ajustes.png"))
        k.close()

        # Quitar «por internet»: vuelve a la dirección de la wifi
        page.remote.setChecked(False)
        assert w.party_tunnel is None and not settings.party_remote
        assert w.party_url().startswith("http://")
    finally:
        w.set_party(False)
        assert w.party_tunnel is None
        w.close()
        L.close()
        app.processEvents()
