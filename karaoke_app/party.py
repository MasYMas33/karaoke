"""Modo fiesta: una página web en la wifi de casa para apuntarse a cantar desde el móvil.

La app abre un pequeño servidor HTTP (solo la biblioteca estándar de Python) en la red local.
La tele muestra un código QR con la dirección; al escanearlo, cada invitado busca en la
biblioteca y se apunta a la cola de turnos con su nombre, sin instalar nada.

El servidor corre en su propio hilo y nunca toca la ventana ni la lista de turnos directamente:
la ventana le publica una «foto» de la biblioteca y de los turnos (`PartyState.publish`) y
recoge las peticiones de los móviles en cada vuelta del temporizador (`PartyState.take_requests`).

Privacidad (0.19): la página solo responde en /<código-secreto>/, un código al azar que se crea
cada vez que se enciende la fiesta, que va dentro del QR y que caduca a las pocas horas. Sin el
código, cualquier dirección contesta «no encontrado» (no se sabe ni que hay un karaoke). Además
se pide a los buscadores que no guarden nada, no se registra quién entra y cada móvil tiene un
límite de peticiones por minuto. Ver también `tunnel.py` (entrar sin la wifi de casa).
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DEFAULT_PORT = 8765
MAX_NAME = 24          # caracteres del nombre de quien canta
MAX_RESULTS = 60       # canciones por búsqueda
MAX_ASKS = 3           # canciones que no están pedidas a la vez por cada móvil (0.22)
MAX_SINGERS = 30      # cantantes que se ofrecen en el móvil para elegir con un toque (0.13)
FIREWALL_RULE = "Karaoke IA - modo fiesta"
DEFAULT_HOURS = 12     # horas que vale el código del QR
TOKEN_BYTES = 16       # 128 bits al azar: imposible de adivinar
RATE_WINDOW = 60.0     # segundos
RATE_ALL = 300         # peticiones por minuto y móvil (la página consulta cada 4 s)
RATE_POST = 30         # apuntarse / quitar por minuto y móvil
PAGE_FILE = Path(__file__).with_name("party_page.html")


# ---- texto ----------------------------------------------------------------
def fold(text: str) -> str:
    """Minúsculas y sin tildes, para buscar «cancion» y encontrar «Canción»."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def clean_name(name: str) -> str:
    """Nombre de quien canta: sin saltos de línea ni caracteres raros y con un largo razonable."""
    name = "".join(c if c.isprintable() else " " if c.isspace() else "" for c in str(name or ""))
    return " ".join(name.split())[:MAX_NAME]


# ---- estado compartido entre la ventana y el servidor -------------------------
@dataclass
class CatalogSong:
    id: int
    title: str
    artist: str
    duration: float
    key: str = ""  # texto para buscar (título y artista sin tildes)

    def as_json(self) -> dict:
        return {"id": self.id, "titulo": self.title, "artista": self.artist,
                "duracion": int(round(self.duration or 0))}


@dataclass
class Request:
    """Lo que pide un móvil. La ventana lo aplica en su hilo."""
    kind: str            # "add" | "remove" | "ask" (pedir una que no está) | "unask"
    guest: str           # identificador del móvil (se guarda en el propio móvil)
    singer: str = ""
    song_id: int = 0
    uid: str = ""        # turno (o petición) que se quiere quitar
    artist: str = ""     # "ask": lo que ha escrito el invitado
    title: str = ""


@dataclass
class PartyState:
    """Foto de la biblioteca y de los turnos que ve el servidor (se cambia con `publish`)."""
    catalog: list[CatalogSong] = field(default_factory=list)
    now: dict | None = None             # {"cantante", "cancion"} de lo que suena
    turns: list[dict] = field(default_factory=list)  # {"uid","cantante","cancion","guest"}
    open: bool = True                   # se aceptan turnos nuevos
    max_per_guest: int = 2              # turnos pendientes por móvil (0 = sin límite)
    singers: list[dict] = field(default_factory=list)  # perfiles (0.13): {"nombre","avatar","guests"}
    asks_on: bool = False               # 0.22: se pueden pedir canciones que no están
    asks: list[dict] = field(default_factory=list)  # {"uid","cancion","clave","estado","texto","guest","abierta"}
    version: int = 0

    def __post_init__(self):
        self._lock = threading.Lock()
        self._requests: queue.Queue[Request] = queue.Queue()
        self._by_id: dict[int, CatalogSong] = {}

    # -- desde la ventana --
    def set_catalog(self, songs: list[CatalogSong]) -> None:
        for s in songs:
            s.key = fold(f"{s.title} {s.artist}")
        songs = sorted(songs, key=lambda s: (fold(s.artist), fold(s.title)))
        with self._lock:
            self.catalog = songs
            self._by_id = {s.id: s for s in songs}
            self.version += 1

    def publish(self, now: dict | None, turns: list[dict], *, open_: bool | None = None,
                max_per_guest: int | None = None, singers: list[dict] | None = None) -> None:
        with self._lock:
            self.now = now
            self.turns = turns
            if singers is not None:
                self.singers = singers
            if open_ is not None:
                self.open = open_
            if max_per_guest is not None:
                self.max_per_guest = max_per_guest
            self.version += 1

    def publish_asks(self, on: bool, asks: list[dict]) -> None:
        with self._lock:
            self.asks_on, self.asks = on, asks

    def take_requests(self) -> list[Request]:
        out = []
        while True:
            try:
                out.append(self._requests.get_nowait())
            except queue.Empty:
                return out

    # -- desde el servidor --
    def search(self, text: str, limit: int = MAX_RESULTS) -> list[dict]:
        words = fold(text).split()
        with self._lock:
            songs = self.catalog
        if not words:
            return [s.as_json() for s in songs[:limit]]
        hits = [s for s in songs if all(w in s.key for w in words)]
        # Primero las que empiezan por lo buscado (título o artista)
        hits.sort(key=lambda s: 0 if any(p.startswith(words[0]) for p in s.key.split()) else 1)
        return [s.as_json() for s in hits[:limit]]

    def status(self, guest: str = "") -> dict:
        with self._lock:
            turns = [{"uid": t["uid"], "cantante": t["cantante"], "cancion": t["cancion"],
                      "avatar": t.get("avatar", ""),
                      "mio": bool(guest) and t.get("guest") == guest} for t in self.turns]
            # Cantantes para elegir con un toque: primero los que ya usó este móvil
            mine = [p for p in self.singers if guest and guest in p.get("guests", ())]
            rest = [p for p in self.singers if p not in mine]
            singers = [{"nombre": p["nombre"], "avatar": p.get("avatar", ""), "mio": p in mine}
                       for p in (mine + rest)[:MAX_SINGERS]]
            return {"ahora": self.now, "turnos": turns, "abierto": self.open,
                    "canciones": len(self.catalog), "version": self.version, "cantantes": singers,
                    "pedir": self.asks_on and self.open,
                    # Cada móvil solo ve lo que ha pedido él
                    "peticiones": [{k: a[k] for k in ("uid", "cancion", "estado", "texto")} for a in self.asks
                                   if guest and a.get("guest") == guest]}

    def request_add(self, guest: str, singer: str, song_id: int) -> tuple[bool, str]:
        singer = clean_name(singer)
        if not singer:
            return False, "Escribe tu nombre para apuntarte."
        with self._lock:
            if not self.open:
                return False, "Ahora mismo no se aceptan turnos nuevos."
            song = self._by_id.get(int(song_id))
            if song is None:
                return False, "Esa canción ya no está en la biblioteca."
            mine = sum(1 for t in self.turns if t.get("guest") == guest)
            if self.max_per_guest and mine >= self.max_per_guest:
                return False, (f"Ya tienes {mine} turnos esperando. "
                               "Cuando cantes uno podrás apuntarte a otro.")
            # Se cuenta ya, para que dos toques seguidos no se cuelen antes de que la ventana lo vea
            self.turns = self.turns + [{"uid": "", "cantante": singer, "cancion": song.title, "guest": guest}]
            position = len(self.turns)
        self._requests.put(Request("add", guest, singer, song.id))
        return True, f"¡Apuntado! {singer} canta «{song.title}». Vas el {position}.º en la cola."

    def request_remove(self, guest: str, uid: str) -> tuple[bool, str]:
        with self._lock:
            ok = any(t["uid"] == uid and t.get("guest") == guest for t in self.turns)
            if ok:
                self.turns = [t for t in self.turns if t["uid"] != uid]
        if not ok:
            return False, "Ese turno ya no está en la cola."
        self._requests.put(Request("remove", guest, uid=uid))
        return True, "Turno quitado."

    def request_song(self, guest: str, singer: str, artist: str, title: str) -> tuple[bool, str]:
        """Pedir una canción que no está. Solo la apunta: la descarga la ordena el dueño."""
        from .song_requests import GUEST_LABELS, MAX_WAITING, WAITING, clean_text, same_song

        singer, artist, title = clean_name(singer), clean_text(artist), clean_text(title)
        if not singer:
            return False, "Escribe tu nombre para pedir una canción."
        if not all(any(c.isalnum() for c in t) for t in (artist, title)):
            return False, "Escribe el título y el artista."
        key = same_song(artist, title)
        with self._lock:
            if not (self.asks_on and self.open):
                return False, "Ahora mismo no se pueden pedir canciones nuevas."
            pending = [a for a in self.asks if a["abierta"]]
            if any(a["clave"] == key for a in pending):
                return False, "Esa canción ya está pedida."
            if sum(1 for a in pending if a["guest"] == guest) >= MAX_ASKS:
                return False, f"Ya has pedido {MAX_ASKS} canciones. Espera a que estén listas."
            if len(pending) >= MAX_WAITING:
                return False, "Hay demasiadas canciones pedidas. Prueba dentro de un rato."
            # Se cuenta ya, como en request_add
            self.asks = self.asks + [{"uid": "", "cancion": f"{artist} – {title}", "clave": key, "estado": WAITING,
                                      "texto": GUEST_LABELS[WAITING], "guest": guest, "abierta": True}]
        self._requests.put(Request("ask", guest, singer, artist=artist, title=title))
        return True, f"Pedida: «{title}». Cuando la acepten y esté lista, entrarás solo en la cola."

    def request_unask(self, guest: str, uid: str) -> tuple[bool, str]:
        from .song_requests import WAITING

        with self._lock:
            ok = bool(uid) and any(a["uid"] == uid and a["guest"] == guest and a["estado"] == WAITING
                                   for a in self.asks)
            if ok:
                self.asks = [a for a in self.asks if a["uid"] != uid]
        if not ok:
            return False, "Esa petición ya no se puede quitar."
        self._requests.put(Request("unask", guest, uid=uid))
        return True, "Petición quitada."


# ---- servidor -----------------------------------------------------------------
GONE_PAGE = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">
<title>Karaoke</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#14121c;
color:#f4f2fa;font:17px/1.5 system-ui,sans-serif;text-align:center;padding:24px;box-sizing:border-box}</style>
</head><body><p>Este enlace no vale o ya ha caducado.<br>Escanea el código QR de la pantalla del karaoke.</p>
</body></html>""".encode("utf-8")

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow, noarchive, nosnippet",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                                "connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
                                "form-action 'none'; frame-ancestors 'none'"),
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


class RateLimiter:
    """Cuántas peticiones hace cada móvil por minuto (solo en memoria, se olvida en un minuto)."""

    def __init__(self, window: float = RATE_WINDOW):
        self.window = window
        self._hits: dict[tuple[str, str], list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, who: str, kind: str, limit: int, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            if len(self._hits) > 5000:  # que no crezca sin fin
                self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > now - self.window}
            hits = [t for t in self._hits.get((who, kind), ()) if t > now - self.window]
            ok = len(hits) < limit
            if ok:
                hits.append(now)
            self._hits[(who, kind)] = hits
            return ok


class _Handler(BaseHTTPRequestHandler):
    server_version = "Servidor"
    sys_version = ""
    state: PartyState = None  # se rellena en PartyServer
    page: bytes = b""
    owner: "PartyServer" = None
    limiter: RateLimiter = None

    def log_message(self, *_args):  # sin registro de quién entra
        pass

    # -- respuestas --
    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _gone(self) -> None:
        self._send(404, GONE_PAGE, "text/html; charset=utf-8")

    def _guest(self, params: dict | None = None) -> str:
        g = (params or {}).get("invitado") or self.headers.get("X-Invitado", "")
        g = "".join(c for c in str(g) if c.isalnum())[:40]
        return g

    def _client(self) -> str:
        """Quién pide: la IP del móvil (por el túnel llega en Cf-Connecting-Ip). Solo para el límite."""
        ip = self.client_address[0] if self.client_address else ""
        if ip in ("127.0.0.1", "::1"):
            ip = self.headers.get("Cf-Connecting-Ip", "") or ip
        return ip[:64]

    def _route(self) -> tuple[str, dict] | None:
        """Ruta dentro de /<código>/ (o None si el código no vale). Responde ella misma si hace falta."""
        url = urlparse(self.path)
        if url.path == "/robots.txt":
            self._send(200, b"User-agent: *\nDisallow: /\n", "text/plain; charset=utf-8")
            return None
        parts = url.path.lstrip("/").split("/", 1)
        if not self.owner.token_ok(parts[0]):
            if not self.limiter.allow(self._client(), "mal", 60):
                self._json({"error": "Demasiadas peticiones"}, 429)
            else:
                self._gone()
            return None
        if not self.limiter.allow(self._client(), "todo", RATE_ALL):
            self._json({"ok": False, "mensaje": "Vas muy rápido. Espera un momento."}, 429)
            return None
        if len(parts) == 1:  # /<código> → /<código>/ (la página pide la API con rutas relativas)
            self._send(301, b"", "text/plain", {"Location": f"/{parts[0]}/"})
            return None
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        return "/" + parts[1], q

    # -- rutas --
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        r = self._route()
        if r is None:
            return
        path, q = r
        if path in ("/", "/index.html"):
            self._send(200, self.page, "text/html; charset=utf-8")
        elif path == "/api/buscar":
            self._json({"canciones": self.state.search(q.get("q", "")[:80])})
        elif path == "/api/estado":
            self._json(self.state.status(self._guest(q)))
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self._json({"error": "No encontrado"}, 404)

    def do_POST(self):
        r = self._route()
        if r is None:
            return
        path, _q = r
        if not self.limiter.allow(self._client(), "post", RATE_POST):
            self._json({"ok": False, "mensaje": "Vas muy rápido. Espera un momento."}, 429)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 4096:
                raise ValueError
            data = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, json.JSONDecodeError):
            self._json({"ok": False, "mensaje": "Petición no válida."}, 400)
            return
        guest = self._guest(data)
        if not guest:
            self._json({"ok": False, "mensaje": "Recarga la página e inténtalo otra vez."}, 400)
            return
        if path == "/api/apuntarse":
            try:
                song_id = int(data.get("cancion", 0))
            except (TypeError, ValueError):
                song_id = 0
            ok, msg = self.state.request_add(guest, str(data.get("nombre", "")), song_id)
        elif path == "/api/quitar":
            ok, msg = self.state.request_remove(guest, str(data.get("turno", ""))[:40])
        elif path == "/api/pedir":
            ok, msg = self.state.request_song(guest, data.get("nombre", ""), data.get("artista", ""),
                                              data.get("titulo", ""))
        elif path == "/api/quitar-peticion":
            ok, msg = self.state.request_unask(guest, str(data.get("peticion", ""))[:40])
        else:
            self._json({"error": "No encontrado"}, 404)
            return
        self._json({"ok": ok, "mensaje": msg}, 200 if ok else 409)


class PartyServer:
    """Servidor web del modo fiesta (en su propio hilo)."""

    def __init__(self, state: PartyState, port: int = DEFAULT_PORT, host: str = "0.0.0.0",
                 hours: float = DEFAULT_HOURS):
        self.state = state
        self.port = port
        self.host = host
        self.hours = float(hours)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.error = ""
        self.token = ""
        self.expires_at = 0.0  # time.time() en que caduca el código
        self.new_token()

    # -- código secreto del QR --
    def new_token(self, hours: float | None = None) -> str:
        """Código nuevo: los móviles con el anterior dejan de entrar (tienen que volver a escanear)."""
        if hours is not None:
            self.hours = float(hours)
        self.token = secrets.token_urlsafe(TOKEN_BYTES)
        self.expires_at = time.time() + self.hours * 3600 if self.hours > 0 else 0.0
        return self.token

    @property
    def expired(self) -> bool:
        return bool(self.expires_at) and time.time() >= self.expires_at

    def token_ok(self, token: str) -> bool:
        if not self.token or self.expired:
            return False
        return hmac.compare_digest(token.encode("utf-8", "replace"), self.token.encode("utf-8"))

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> bool:
        """Abre el puerto (si está ocupado prueba los 9 siguientes)."""
        if self._httpd is not None:
            return True
        page = PAGE_FILE.read_bytes()
        handler = type("PartyHandler", (_Handler,), {"state": self.state, "page": page, "owner": self,
                                                      "limiter": RateLimiter()})
        last = None
        for port in range(self.port, self.port + 10):
            try:
                httpd = ThreadingHTTPServer((self.host, port), handler)
            except OSError as exc:
                last = exc
                continue
            httpd.daemon_threads = True
            self._httpd, self.port, self.error = httpd, port, ""
            self._thread = threading.Thread(target=httpd.serve_forever, name="modo-fiesta",
                                            kwargs={"poll_interval": 0.3}, daemon=True)
            self._thread.start()
            return True
        self.error = f"No se pudo abrir el puerto {self.port}: {last}"
        return False

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        self._thread = None

    def url(self, ip: str | None = None) -> str:
        """Dirección en la red de casa, con el código secreto."""
        return f"http://{ip or lan_ip()}:{self.port}/{self.token}/"

    def public_url(self, base: str) -> str:
        """Dirección por internet (la del túnel), con el código secreto."""
        return f"{base.rstrip('/')}/{self.token}/"


# ---- red ------------------------------------------------------------------------
def _usable(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.version == 4 and not (a.is_loopback or a.is_link_local or a.is_unspecified)


def lan_ips() -> list[str]:
    """Direcciones IPv4 del equipo en la red local (la de la wifi o el cable primero)."""
    found: list[str] = []
    try:  # la interfaz por la que sale el tráfico (no envía nada: UDP sin datos)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.255.255", 1))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    out = []
    for ip in found:
        if _usable(ip) and ip not in out:
            out.append(ip)
    # Las privadas típicas de casa primero (192.168.x.x, luego 10.x y 172.16-31.x)
    out.sort(key=lambda ip: (not ip.startswith("192.168."), not ipaddress.ip_address(ip).is_private))
    return out


def lan_ip() -> str:
    ips = lan_ips()
    return ips[0] if ips else "127.0.0.1"


def url_without_token(url: str) -> str:
    """La dirección para enseñar en pantalla, sin el código secreto (ese solo va en el QR)."""
    u = urlparse(url or "")
    return u.netloc or url


def new_uid() -> str:
    return secrets.token_hex(4)


# ---- código QR ----------------------------------------------------------------
def qr_matrix(text: str) -> list[list[bool]]:
    """Módulos del código QR (True = negro), con su margen blanco de 2 módulos."""
    import segno  # pequeño y sin dependencias; va en el instalador

    qr = segno.make(text, error="m", micro=False)
    rows = [[bool(v) for v in row] for row in qr.matrix]
    n = len(rows)
    border = 2
    blank = [False] * (n + 2 * border)
    return ([list(blank) for _ in range(border)]
            + [[False] * border + r + [False] * border for r in rows]
            + [list(blank) for _ in range(border)])


# ---- firewall de Windows ----------------------------------------------------------
def _netsh(*args: str) -> subprocess.CompletedProcess:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(["netsh", "advfirewall", "firewall", *args], capture_output=True,
                          text=True, timeout=15, creationflags=flags)


def firewall_rule_exists() -> bool | None:
    """True si ya está la regla que deja entrar a los móviles; None si no se puede saber."""
    if sys.platform != "win32":
        return None
    try:
        r = _netsh("show", "rule", f"name={FIREWALL_RULE}")
    except (OSError, subprocess.SubprocessError):
        return None
    return r.returncode == 0 and FIREWALL_RULE in (r.stdout or "")


def firewall_commands(port: int, program: str | None = None) -> list[str]:
    """Órdenes de netsh que dejan entrar a la app desde la red local.

    Antes se borran las reglas que Windows crea para este Python si alguien pulsó «Cancelar» en
    su aviso (esas reglas bloquean, y bloquear gana a permitir). Solo tocan este programa.
    """
    program = program or sys.executable
    return [
        f'netsh advfirewall firewall delete rule name=all dir=in program="{program}"',
        f'netsh advfirewall firewall delete rule name="{FIREWALL_RULE}"',
        (f'netsh advfirewall firewall add rule name="{FIREWALL_RULE}" dir=in action=allow '
         f'program="{program}" protocol=TCP localport={port}-{port + 9} remoteip=localsubnet '
         'profile=private,public,domain'),
    ]


def allow_in_firewall(port: int) -> bool:
    """Crea la regla del firewall. Windows pide permiso de administrador (una sola vez)."""
    if sys.platform != "win32":
        return False
    import ctypes

    script = " & ".join(firewall_commands(port))
    # ShellExecute con «runas»: aparece el aviso de Windows para permitir cambios
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", os.environ.get("COMSPEC", "cmd.exe"),
                                              f'/c {script}', None, 0)
    if rc <= 32:  # cancelado o error
        return False
    for _ in range(40):  # esperar a que netsh termine (hasta 10 s)
        time.sleep(0.25)
        if firewall_rule_exists():
            return True
    return bool(firewall_rule_exists())
