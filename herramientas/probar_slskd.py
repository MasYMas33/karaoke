"""Comprueba que la app sabe arrancar y cerrar el slskd del instalador, sin conectarse a Soulseek.

Lo ejecuta packaging/build_windows.ps1 con el Python de la app. También prueba el cifrado de la cuenta.
"""
import os
import sys
import tempfile
import time
import urllib.error
from pathlib import Path

os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()  # sin tocar los datos de verdad
from karaoke_app import soulseek as sk  # noqa: E402

sk.save_account("prueba", "clave ñ;1")
assert sk.load_account() == ("prueba", "clave ñ;1")
assert b"prueba" not in sk.ACCOUNT_FILE.read_bytes()
sk.forget_account()

engine = sk.Slskd(extra_env={"SLSKD_NO_CONNECT": "true"})
t0 = time.monotonic()
engine.start(("prueba", "clave ñ;1"))
print(f"slskd contesta en {time.monotonic() - t0:.1f} s")
assert engine.logged_in() is False
key, engine._key = engine._key, "otra-clave-cualquiera"
try:
    engine.api("GET", "server")
    sys.exit("slskd contesta sin la clave")
except urllib.error.HTTPError as exc:
    assert exc.code in (401, 403), exc.code
engine._key = key
assert not [p for p in Path(sk.WORK_DIR).rglob("*") if p.is_file() and "clave ñ".encode() in p.read_bytes()]
proc = engine.proc
if sys.platform == "win32":  # si la app muere, Windows cierra slskd al soltar el «job»
    import ctypes

    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(engine._job))
    engine._job = None
    proc.wait(timeout=10)
engine.stop()
assert proc.poll() is not None
print("slskd: bien")
