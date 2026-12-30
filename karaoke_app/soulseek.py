"""Descargar de Soulseek las canciones que piden los invitados (0.22), solo cuando se da la orden.

La app lleva dentro `slskd` (https://github.com/slskd/slskd, AGPL-3.0, sin modificar), un cliente de
Soulseek que se maneja por HTTP. Se lanza como programa aparte, igual que `cloudflared`:

- Arranca con la primera descarga y se cierra solo tras unos minutos sin nada que hacer.
- Su API solo escucha en este equipo (127.0.0.1) y pide una clave al azar, nueva cada vez.
- No comparte ninguna carpeta y no escribe registros en el disco.
- La cuenta la escribe el dueño en Ajustes. Se guarda cifrada con Windows (solo la abre su usuario),
  fuera de ajustes.json, y se le pasa a slskd por variables de entorno: nunca sale en el registro.

Lo que escriben los invitados solo se usa como texto de búsqueda; el archivo se elige con `choose`.
"""
from __future__ import annotations

import base64
import json
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path, PureWindowsPath

from . import config
from .party import fold

APP_DIR = Path(__file__).resolve().parent.parent
EXE_NAME = "slskd.exe" if sys.platform == "win32" else "slskd"
WORK_DIR = config.DATA_DIR / "soulseek"
ACCOUNT_FILE = WORK_DIR / "cuenta.bin"

START_TIMEOUT = 60      # s para que arranque slskd
LOGIN_TIMEOUT = 40      # s para entrar en la red
SEARCH_MAX = 30         # s de búsqueda como mucho
SEARCH_GAP = 8          # s entre búsquedas: el servidor bloquea 30 min a quien busca muy seguido
QUEUE_MAX = 45          # s esperando turno en otro usuario antes de probar con el siguiente
STALL_MAX = 45          # s sin recibir nada antes de probar con el siguiente
IDLE_STOP = 300         # s sin trabajo antes de cerrar slskd
MAX_TRIES = 5           # archivos que se prueban por canción
MIN_SECS, MAX_SECS = 60, 900
MAX_BYTES = 150_000_000
# Lo que no se comparte: todo lo que acabe en .algo que no sea música.
# shortcut: slskd lo mira también en las carpetas («Vol.2» se queda fuera) y no ve archivos sin extensión,
# cambiarlo si slskd separa algún día los filtros de archivos y carpetas.
SHARE_FILTER = r"\.(?!(mp3|flac)$)[^.\\/ ]+$"
# Versiones que casi nunca son la que se quiere cantar (salvo que se pidan con esa palabra)
OTHER_VERSIONS = {"live", "directo", "vivo", "karaoke", "instrumental", "remix", "cover", "tribute", "acoustic",
                  "acustico", "acustica", "demo", "mix", "nightcore", "acapella", "backing", "midi", "8d"}


def share_problem(folder: str) -> str:
    """Por qué no se puede compartir esa carpeta ("" si se puede): nunca la biblioteca ni nada que la contenga."""
    p = Path(folder).resolve()
    if ";" in str(p):  # slskd separa las carpetas con ;
        return "La ruta de la carpeta no puede llevar punto y coma."
    if re.search(SHARE_FILTER, str(p)):
        return "El nombre de la carpeta no puede acabar en un punto y letras o números, como «Vol.2»."
    if p == Path(p.anchor) or Path.home().resolve().is_relative_to(p):
        return "Elige una carpeta más concreta: esa contiene todos tus archivos."
    for private in (config.LIBRARY_DIR.resolve(), config.DATA_DIR.resolve()):
        if p.is_relative_to(private) or private.is_relative_to(p):
            return "Esa carpeta incluye la biblioteca o los datos de la app. Elige otra solo para compartir."
    return "" if p.is_dir() else "No se encuentra la carpeta."


class SoulseekError(Exception):
    """Fallo con un mensaje que se puede enseñar tal cual."""


class Cancelled(Exception):
    pass


# ---- cuenta (cifrada con Windows) -------------------------------------------------------------
def _dpapi(data: bytes, protect: bool) -> bytes:
    """Cifra o descifra con la clave del usuario de Windows (DPAPI)."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    src, dst = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):  # 1 = sin ventanas
        raise OSError(ctypes.get_last_error(), "Windows no pudo cifrar o descifrar la cuenta")
    try:
        return ctypes.string_at(dst.data, dst.size)
    finally:
        kernel = ctypes.WinDLL("kernel32")
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree(dst.data)


def save_account(user: str, password: str) -> None:
    data = json.dumps([user, password]).encode("utf-8")
    if sys.platform == "win32":
        data = _dpapi(data, True)
    ACCOUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ACCOUNT_FILE.with_suffix(".tmp")
    # Fuera de Windows (solo desarrollo) no hay DPAPI: archivo que solo lee el usuario
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(base64.b64encode(data))
    os.replace(tmp, ACCOUNT_FILE)


def load_account() -> tuple[str, str] | None:
    try:
        data = base64.b64decode(ACCOUNT_FILE.read_bytes())
        if sys.platform == "win32":
            data = _dpapi(data, False)
        user, password = json.loads(data)
        return str(user), str(password)
    except (OSError, ValueError, TypeError):
        return None


def forget_account() -> None:
    ACCOUNT_FILE.unlink(missing_ok=True)


# ---- elegir el archivo -------------------------------------------------------------------------
def words(text: str) -> list[str]:
    """Palabras sin tildes ni signos: «Don't Stop (Live)» -> dont, stop, live."""
    text = re.sub(r"['’´`]", "", fold(text))
    return re.findall(r"[^\W_]+", text)


def queries(artist: str, title: str) -> list[str]:
    """Lo que se busca: primero como lo escribió el invitado y, si no sale nada, sin tildes ni signos.

    Un guion al principio de una palabra excluye en Soulseek, así que se quitan los signos sueltos.
    """
    raw = f"{artist} {title}"
    plain = " ".join(re.sub(r"[^\w'’\s]|_", " ", raw).split())
    simple = " ".join(words(raw))
    return list(dict.fromkeys(q for q in (plain, simple) if q))


def choose(responses: list[dict], artist: str, title: str) -> list[dict]:
    """Archivos que son esa canción, del mejor al peor: {"user", "filename", "size"}."""
    want_title, want_artist = set(words(title)), set(words(artist))
    if not want_title or not want_artist:
        return []
    asked = want_title | want_artist
    found = []
    for r in responses:
        for f in r.get("files") or []:
            name, size = str(f.get("filename") or ""), int(f.get("size") or 0)
            path = PureWindowsPath(name.replace("/", "\\"))
            if path.suffix.lower() not in config.SUPPORTED_EXTENSIONS or not 0 < size <= MAX_BYTES:
                continue
            secs = f.get("length")
            if secs and not MIN_SECS <= secs <= MAX_SECS:
                continue
            in_name, in_path = set(words(path.stem)), set(words(name))
            if not want_title <= in_name or not want_artist <= in_path:
                continue
            low = path.suffix.lower() == ".mp3" and 0 < (f.get("bitRate") or 0) < 160
            found.append(((
                len((in_name & OTHER_VERSIONS) - asked),       # la versión normal antes que un directo
                low,                                           # que se oiga bien para separar
                not r.get("hasFreeUploadSlot"),                # que empiece ya
                min(int(r.get("queueLength") or 0), 50),
                path.suffix.lower() != ".mp3",                 # un MP3 baja antes que un FLAC
                len(in_name - asked),                          # nombre sin cosas de más
                -int(r.get("uploadSpeed") or 0),
            ), {"user": str(r.get("username") or ""), "filename": name, "size": size}))
    found.sort(key=lambda x: x[0])
    out, users = [], set()
    for _score, c in found:  # uno por usuario: si falla, se prueba con otra persona
        if c["user"] and c["user"] not in users:
            users.add(c["user"])
            out.append(c)
    return out


# ---- slskd ---------------------------------------------------------------------------------------
def find_slskd() -> str | None:
    bundled = APP_DIR / "herramientas" / "slskd" / EXE_NAME
    return str(bundled) if bundled.is_file() else shutil.which("slskd")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _kill_with_app(proc: subprocess.Popen):
    """Windows cierra slskd si la app se cierra de golpe (si no, seguiría conectado y no dejaría abrir otro).

    Devuelve el «job»: hay que guardarlo, porque al soltarlo se cierra el programa.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                    ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", wintypes.DWORD),
                    ("f", ctypes.c_size_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("m", ctypes.c_size_t * 4)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job = k.CreateJobObjectW(None, None)
    info = Extended()
    info.basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (not job or not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
            or not k.AssignProcessToJobObject(job, int(proc._handle))):
        print("Soulseek: no se pudo atar slskd a la app", file=sys.stderr)
    return job


class Slskd:
    """El programa slskd en marcha y su API."""

    def __init__(self, exe: str | None = None, extra_env: dict | None = None):
        self.exe = exe
        self.extra_env = extra_env or {}  # pruebas: otro servidor
        self.share = ""                   # única carpeta que se comparte ("" = ninguna)
        self.proc: subprocess.Popen | None = None
        self._job = None
        self._key = ""
        self._base = ""
        self._reason = ""
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # sin proxy: es local

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def downloads(self) -> Path:
        return WORK_DIR / "descargas"

    def api(self, method: str, path: str, body=None, timeout: float = 30):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(f"{self._base}/{path}", data=data, method=method,
                                     headers={"X-API-Key": self._key, "Content-Type": "application/json"})
        with self._opener.open(req, timeout=timeout) as r:
            raw = r.read()
        return json.loads(raw) if raw else None

    def start(self, account: tuple[str, str], check=lambda: None) -> None:
        """Arranca slskd y espera a que conteste. `check` puede lanzar Cancelled."""
        exe = self.exe or find_slskd()
        if not exe:
            raise SoulseekError("Falta slskd en esta instalación. Vuelve a instalar la app.")
        self.stop()
        incomplete = WORK_DIR / "a-medias"
        shutil.rmtree(incomplete, ignore_errors=True)
        for d in (self.downloads, incomplete):
            d.mkdir(parents=True, exist_ok=True)
        port, self._key, self._reason = _free_port(), secrets.token_urlsafe(32), ""
        self._base = f"http://127.0.0.1:{port}/api/v0"
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("SLSKD_")}
        env.update({
            "SLSKD_APP_DIR": str(WORK_DIR / "slskd"), "SLSKD_DOWNLOADS_DIR": str(self.downloads),
            "SLSKD_INCOMPLETE_DIR": str(incomplete), "SLSKD_HEADLESS": "true", "SLSKD_NO_HTTPS": "true",
            "SLSKD_HTTP_IP_ADDRESS": "127.0.0.1", "SLSKD_HTTP_PORT": str(port),
            "SLSKD_API_KEY": f"role=administrator;cidr=127.0.0.1/32;{self._key}",
            "SLSKD_USERNAME": secrets.token_hex(8), "SLSKD_PASSWORD": secrets.token_urlsafe(24),
            "SLSKD_NO_DISK_LOGGER": "true", "SLSKD_NO_COLOR": "true", "SLSKD_NO_LOGO": "true",
            "SLSKD_NO_VERSION_CHECK": "true",
            # Solo este equipo: sin abrir puertos ni el aviso del firewall en mitad de la fiesta
            "SLSKD_SLSK_LISTEN_IP_ADDRESS": "127.0.0.1", "SLSKD_SLSK_LISTEN_PORT": str(_free_port()),
            "SLSKD_SLSK_DESCRIPTION": "Karaoke",
            # Con límites, para no dejar sin internet a la fiesta
            "SLSKD_UPLOAD_SLOTS": "2", "SLSKD_UPLOAD_SPEED_LIMIT": "500",
            "SLSKD_SLSK_USERNAME": account[0], "SLSKD_SLSK_PASSWORD": account[1], **self.extra_env})
        if self.share and not share_problem(self.share):
            env["SLSKD_SHARED_DIR"] = f"[Musica]{Path(self.share).resolve()}"  # con otro nombre: la ruta lleva el tuyo
            env["SLSKD_SHARE_FILTER"] = SHARE_FILTER
        try:
            self.proc = subprocess.Popen(
                [exe], cwd=str(Path(exe).parent), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            raise SoulseekError(f"No se pudo abrir slskd: {exc}") from exc
        self._job = _kill_with_app(self.proc)
        threading.Thread(target=self._read_log, args=(self.proc,), name="slskd", daemon=True).start()
        end = time.monotonic() + START_TIMEOUT
        while True:
            check()
            if not self.running:
                raise SoulseekError(self._reason or "slskd se ha cerrado al arrancar.")
            try:
                self.api("GET", "server", timeout=3)
                return
            except OSError:
                pass
            if time.monotonic() > end:
                self.stop()
                raise SoulseekError("slskd no contesta. Inténtalo otra vez.")
            time.sleep(0.3)

    def _read_log(self, proc: subprocess.Popen) -> None:
        """Lee lo que escribe slskd (hay que vaciarlo) y solo se queda con el motivo si no puede entrar."""
        for line in proc.stdout:
            if "invalid username or password" in line:
                self._reason = "Soulseek no acepta el usuario o la contraseña. Revísalos en Ajustes > Modo fiesta."
            elif "another client logged in" in line:
                self._reason = "Esa cuenta de Soulseek se ha abierto en otro programa. Usa una cuenta solo para el karaoke."
            elif "already running" in line:
                self._reason = "Ya hay otro slskd abierto en este equipo. Ciérralo e inténtalo otra vez."

    def logged_in(self) -> bool:
        try:
            return self.running and bool(self.api("GET", "server", timeout=5).get("isLoggedIn"))
        except (OSError, ValueError):
            return False

    def ensure(self, account: tuple[str, str], check=lambda: None) -> None:
        """En marcha y dentro de la red (o SoulseekError con el motivo)."""
        if self.logged_in():
            return
        self.start(account, check)
        end = time.monotonic() + LOGIN_TIMEOUT
        while not self.logged_in():
            check()
            if self._reason or time.monotonic() > end:
                reason = self._reason or "No se pudo conectar con Soulseek. Revisa internet e inténtalo otra vez."
                self.stop()
                raise SoulseekError(reason)
            time.sleep(0.5)

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if self._job:
            import ctypes

            ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(self._job))
            self._job = None


# ---- cola de descargas --------------------------------------------------------------------------------
class Downloader:
    """Descarga de una en una, en su propio hilo, solo lo que se le manda con `order`.

    La ventana recoge lo que pasa con `take_events`: (uid, estado, texto, ruta). Estados: "descargando",
    "descargada" (con la ruta del archivo) y "error".
    """

    def __init__(self, engine: Slskd | None = None, account=load_account):
        self.engine = engine or Slskd()
        self.account = account
        self._orders: queue.Queue = queue.Queue()
        self._events: queue.Queue = queue.Queue()
        self._cancelled: set[str] = set()
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_search = float("-inf")

    # -- desde la ventana --
    def order(self, uid: str, artist: str, title: str) -> None:
        self._cancelled.discard(uid)
        self._orders.put((uid, artist, title))
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="soulseek", daemon=True)
            self._thread.start()

    def cancel(self, uid: str) -> None:
        self._cancelled.add(uid)

    def take_events(self) -> list[tuple[str, str, str, str]]:
        out = []
        while True:
            try:
                out.append(self._events.get_nowait())
            except queue.Empty:
                return out

    def shutdown(self) -> None:
        self._closing.set()
        self.engine.stop()
        if self._thread is not None:
            self._thread.join(timeout=8)
            self.engine.stop()  # por si estaba arrancando justo en ese momento

    # -- en su hilo --
    def _run(self) -> None:
        idle = 0.0
        while not self._closing.is_set():
            try:
                uid, artist, title = self._orders.get(timeout=1)
            except queue.Empty:
                idle += 1
                if idle >= IDLE_STOP and self.engine.running and not self.engine.share:
                    self.engine.stop()
                continue
            idle = 0.0
            try:
                path = self._fetch(uid, artist, title)
                self._events.put((uid, "descargada", "", str(path)))
            except Cancelled:
                pass
            except SoulseekError as exc:
                self._events.put((uid, "error", str(exc), ""))
            except Exception as exc:  # noqa: BLE001 - un fallo no puede parar las demás
                print(f"Soulseek: {type(exc).__name__}: {exc}", file=sys.stderr)
                self._events.put((uid, "error", "Falló la conexión con slskd. Inténtalo otra vez.", ""))

    def _check(self, uid: str) -> None:
        if self._closing.is_set() or uid in self._cancelled:
            raise Cancelled

    def _say(self, uid: str, text: str) -> None:
        self._events.put((uid, "descargando", text, ""))

    def _fetch(self, uid: str, artist: str, title: str) -> Path:
        def check():
            self._check(uid)

        check()
        account = self.account()
        if account is None:
            raise SoulseekError("Falta la cuenta de Soulseek: ponla en Ajustes > Modo fiesta.")
        self._say(uid, "Conectando con Soulseek…")
        self.engine.ensure(account, check)
        for query in queries(artist, title):
            self._say(uid, "Buscando…")
            candidates = choose(self._search(query, check), artist, title)
            if candidates:
                break
        else:
            raise SoulseekError("No aparece en Soulseek. Prueba a corregir el título o el artista.")
        for i, c in enumerate(candidates[:MAX_TRIES]):
            self._say(uid, "Descargando…" if i == 0 else f"Descargando (intento {i + 1})…")
            path = self._download(uid, c, check)
            if path is not None:
                return path
        raise SoulseekError("Está en Soulseek, pero nadie la envía ahora mismo. Prueba más tarde.")

    def _search(self, query: str, check) -> list[dict]:
        while time.monotonic() < self._last_search + SEARCH_GAP:
            check()
            time.sleep(0.2)
        self._last_search = time.monotonic()
        sid = str(uuid.uuid4())
        self.engine.api("POST", "searches", {"id": sid, "searchText": query})
        end = time.monotonic() + SEARCH_MAX
        try:
            while not self.engine.api("GET", f"searches/{sid}").get("isComplete"):
                check()
                if time.monotonic() > end:
                    self.engine.api("PUT", f"searches/{sid}")  # basta con lo que haya llegado
                    end = float("inf")
                time.sleep(0.5)
            return self.engine.api("GET", f"searches/{sid}/responses") or []
        finally:
            self._quiet("DELETE", f"searches/{sid}")

    def _quiet(self, method: str, path: str) -> None:
        try:
            self.engine.api(method, path, timeout=5)
        except (OSError, ValueError):
            pass

    def _download(self, uid: str, c: dict, check) -> Path | None:
        """Baja un archivo; None si esa persona no lo envía (se prueba con otra)."""
        batch, folder = str(uuid.uuid4()), f"{uid}-{secrets.token_hex(3)}"
        try:
            r = self.engine.api("POST", "transfers/downloads/batches", {
                "id": batch, "username": c["user"], "options": {"destination": folder},
                "files": [{"filename": c["filename"], "size": c["size"]}]}, timeout=60)
        except urllib.error.HTTPError:  # se ha desconectado, no contesta…
            return None
        if not r or r.get("failures"):
            return None
        started = moved = time.monotonic()
        got, tid = 0, ""
        try:
            while True:
                check()
                files = (self.engine.api("GET", f"transfers/downloads/batches/{batch}") or {}).get("transfers") or []
                if not files:
                    return None
                t, now = files[0], time.monotonic()
                tid, state = str(t.get("id") or ""), str(t.get("state") or "")
                if "Completed" in state:
                    return self._finished(folder) if "Succeeded" in state else None
                if int(t.get("bytesTransferred") or 0) > got:
                    got, moved = int(t["bytesTransferred"]), now
                    self._say(uid, f"Descargando… {min(99, got * 100 // max(1, c['size']))} %")
                if now - (moved if got else started) > (STALL_MAX if got else QUEUE_MAX):
                    return None
                time.sleep(0.5)
        finally:
            if tid:  # si no terminó, la cancela; si terminó, la quita de la lista de slskd
                user = urllib.parse.quote(c["user"], safe="")
                self._quiet("DELETE", f"transfers/downloads/{user}/{tid}?remove=true")

    def _finished(self, folder: str) -> Path | None:
        base = self.engine.downloads / folder
        for p in base.rglob("*"):
            if p.is_file() and p.suffix.lower() in config.SUPPORTED_EXTENSIONS and is_audio(p):
                return p
        shutil.rmtree(base, ignore_errors=True)
        return None


def is_audio(path: Path) -> bool:
    """El archivo es de verdad un MP3 o FLAC con una duración normal (viene de un desconocido)."""
    from mutagen import MutagenError
    from mutagen.flac import FLAC
    from mutagen.mp3 import MP3

    try:
        info = (FLAC if path.suffix.lower() == ".flac" else MP3)(path).info
    except (MutagenError, OSError):
        return False
    return MIN_SECS <= info.length <= MAX_SECS


def clean_download(path: str | Path) -> None:
    """Borra la carpeta de una descarga ya copiada a la biblioteca (nunca algo de fuera)."""
    base = (WORK_DIR / "descargas").resolve()
    folder = Path(path).resolve().parent
    if base in folder.parents:
        shutil.rmtree(folder, ignore_errors=True)
