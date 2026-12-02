"""Modo fiesta sin wifi (0.19): un túnel gratuito de Cloudflare hasta el servidor del modo fiesta.

Los móviles no tienen que conectarse a la wifi de casa: el QR lleva una dirección https de
internet (https://<palabras-al-azar>.trycloudflare.com/<código-secreto>/) que Cloudflare reenvía
al servidor del modo fiesta, que sigue corriendo en este equipo.

- Sin cuenta, sin dominio y sin abrir puertos en el router: `cloudflared` sale hacia Cloudflare
  (como un navegador) y Cloudflare devuelve a este equipo lo que piden los móviles.
- La dirección es nueva y al azar cada vez que se enciende la fiesta; además el servidor solo
  responde a quien trae el código secreto del QR (ver `party.PartyServer`).
- `cloudflared.exe` va dentro del instalador (carpeta «herramientas»). Si falta (p. ej. al ejecutar
  desde el código), se descarga una vez de la página oficial de Cloudflare en GitHub y, en Windows,
  solo se usa si lleva la firma digital válida de Cloudflare.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from .config import DATA_DIR

EXE_NAME = "cloudflared.exe" if sys.platform == "win32" else "cloudflared"
DOWNLOAD_URL = ("https://github.com/cloudflare/cloudflared/releases/latest/download/"
                "cloudflared-windows-amd64.exe")
URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
APP_DIR = Path(__file__).resolve().parent.parent  # carpeta de la app instalada (junto a karaoke_app)
MAX_RESTARTS = 5

# Estados
OFF, DOWNLOADING, STARTING, READY, ERROR = "off", "downloading", "starting", "ready", "error"


def bundled_path() -> Path:
    return APP_DIR / "herramientas" / EXE_NAME


def downloaded_path() -> Path:
    return DATA_DIR / "herramientas" / EXE_NAME


def find_cloudflared() -> str | None:
    """Ruta de cloudflared: la del instalador, la descargada o la del sistema."""
    for p in (bundled_path(), downloaded_path()):
        if p.is_file():
            return str(p)
    return shutil.which("cloudflared")


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def signed_by_cloudflare(path: str | Path) -> bool:
    """En Windows: la firma digital del .exe es válida y es de Cloudflare."""
    if sys.platform != "win32":
        return True
    ps = ("$s = Get-AuthenticodeSignature -LiteralPath $env:KIA_EXE; "
          "if ($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -match 'Cloudflare') { 'OK' }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=60, creationflags=_no_window(),
                           env={**os.environ, "KIA_EXE": str(path)})
    except (OSError, subprocess.SubprocessError):
        return False
    return "OK" in (r.stdout or "")


def download_cloudflared(progress=None, url: str = DOWNLOAD_URL) -> str:
    """Descarga cloudflared (unos 60 MB, una sola vez). Devuelve la ruta o lanza una excepción."""
    dest = downloaded_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": "KaraokeIA"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            out.write(chunk)
            got += len(chunk)
            if progress:
                progress(got, total)
    if not signed_by_cloudflare(part):
        part.unlink(missing_ok=True)
        raise RuntimeError("El archivo descargado no lleva la firma de Cloudflare; no se usa.")
    os.replace(part, dest)
    return str(dest)


class Tunnel:
    """Lanza `cloudflared tunnel --url http://127.0.0.1:<puerto>` y lee la dirección pública.

    Todo pasa en hilos: la ventana solo mira `state`, `url` y `error` (y llama a `poll` de vez en
    cuando para que se vuelva a lanzar solo si se cae).
    """

    def __init__(self, port: int, exe: str | None = None):
        self.port = int(port)
        self.exe = exe
        self.state = OFF
        self.url = ""
        self.error = ""
        self.restarts = 0
        self._proc: subprocess.Popen | None = None
        self._wanted = False
        self._retry_at = 0.0
        self._lock = threading.Lock()
        self.changed_at = time.monotonic()  # para que la ventana sepa cuándo refrescar

    # -- estado --
    def _set(self, state: str, url: str | None = None, error: str | None = None) -> None:
        self.state = state
        if url is not None:
            self.url = url
        if error is not None:
            self.error = error
        self.changed_at = time.monotonic()

    @property
    def ready(self) -> bool:
        return self.state == READY and bool(self.url)

    # -- arrancar y parar --
    def start(self) -> None:
        self._wanted = True
        self.restarts = 0
        self._launch()

    def _launch(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            self._set(STARTING, url="", error="")
        threading.Thread(target=self._run, name="tunel-fiesta", daemon=True).start()

    def _run(self) -> None:
        exe = self.exe or find_cloudflared()
        if not exe:
            if sys.platform != "win32":
                self._set(ERROR, error="No está cloudflared en este equipo.")
                return
            self._set(DOWNLOADING)
            try:
                exe = download_cloudflared()
            except Exception as exc:  # sin internet, GitHub caído…
                self._set(ERROR, error=f"No se pudo descargar la conexión por internet: {exc}")
                return
        self.exe = exe
        if not self._wanted:
            self._set(OFF)
            return
        cmd = [exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}"]
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                    errors="replace", creationflags=_no_window())
        except OSError as exc:
            self._set(ERROR, error=f"No se pudo abrir la conexión por internet: {exc}")
            return
        with self._lock:
            if not self._wanted:  # se apagó mientras arrancaba
                proc.terminate()
                self._set(OFF)
                return
            self._proc = proc
        tail: list[str] = []
        for line in proc.stdout:  # cloudflared escribe la dirección en su registro
            tail = (tail + [line.strip()])[-6:]
            m = URL_RE.search(line)
            if m and not self.url:
                self._set(READY, url=m.group(0))
        proc.wait()
        with self._lock:
            if self._proc is proc:
                self._proc = None
            if not self._wanted:
                self._set(OFF, url="")
                return
        detail = next((t for t in reversed(tail) if "ERR" in t or "error" in t.lower()), "")
        self._set(ERROR, url="", error="Se cortó la conexión por internet" + (f" ({detail[-160:]})" if detail else "")
                  + ". Se vuelve a intentar sola.")
        self._retry_at = time.monotonic() + min(60, 5 * (2 ** self.restarts))

    def poll(self) -> None:
        """Vuelve a lanzar el túnel si se cayó (con esperas cada vez más largas)."""
        if (self._wanted and self.state == ERROR and self._proc is None and self.exe
                and self.restarts < MAX_RESTARTS and time.monotonic() >= self._retry_at):
            self.restarts += 1
            self._launch()

    def stop(self) -> None:
        self._wanted = False
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        self._set(OFF, url="", error="")
