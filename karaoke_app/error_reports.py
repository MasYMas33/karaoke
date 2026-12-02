"""Informes de errores con Sentry (0.18.0).

Cuando la app falla (un error de Python en la ventana, en un hilo o en un trabajo de la cola) o se
cierra de golpe (un fallo dentro de CUDA, PortAudio o Qt), se manda un informe al proyecto Sentry
de Mario para poder arreglarlo sin tener que pedir el registro.

Privacidad: no se manda ningún dato personal. Antes de salir de la app, cada informe pasa por
`scrub`, que cambia la carpeta del usuario, su nombre, el nombre del equipo y las carpetas de música por
marcadores como «<usuario>» o «<carpeta de música>». No se mandan variables del programa (podrían llevar
letras o rutas) ni la IP (además, el proyecto Sentry tiene activado no guardarla). Se puede apagar en
Ajustes → Actualizaciones y errores.

Los cierres de golpe no se pueden mandar en el momento (Python ya no corre). Se detectan al abrir la
app otra vez: la sesión anterior del registro no terminó con «Karaoke IA cerrada» y tiene el volcado de
faulthandler («Fatal Python error» / «Windows fatal exception»).
"""
from __future__ import annotations

import os
import re
import socket
import sys
from pathlib import Path

from . import __version__, config

# DSN del proyecto Sentry «karaoke-ia». No es secreto: solo permite enviar informes a ese proyecto.
# Se puede cambiar sin tocar el código con la variable de entorno KARAOKE_SENTRY_DSN
# (vacía = no enviar nada).
SENTRY_DSN = "https://afb996e9f1ad05c1299b5c0ccc8bdf37@o4512531214434304.ingest.de.sentry.io/4512531234947152"

OPENED = "--- Karaoke IA abierta"
CLOSED = "--- Karaoke IA cerrada"
_CRASH_MARKS = ("Fatal Python error", "Windows fatal exception")
_TAIL_BYTES = 256_000
_CRASH_TEXT_MAX = 20_000

_active = False
_replacements: list[tuple[re.Pattern, str]] = []
pending_crash: str | None = None  # volcado del cierre de golpe de la sesión anterior (se manda al iniciar)


def dsn() -> str:
    env = os.environ.get("KARAOKE_SENTRY_DSN")
    return (env if env is not None else SENTRY_DSN).strip()


def available() -> bool:
    """Hay DSN y la librería está instalada (si no, la opción de Ajustes no hace nada)."""
    if not dsn():
        return False
    try:
        import sentry_sdk  # noqa: F401
    except ImportError:
        return False
    return True


def is_active() -> bool:
    return _active


# ---- quitar datos personales ---------------------------------------------------------------------
def _path_variants(path: str) -> list[str]:
    path = path.rstrip("\\/")
    if len(path) < 4:
        return []
    out = {path, path.replace("\\", "/"), path.replace("/", "\\")}
    # en las trazas también aparecen con la barra doble de repr() ('C:\\Users\\...')
    out.add(path.replace("/", "\\").replace("\\", "\\\\"))
    return [p for p in out if p]


def build_replacements(music_folders: list[str] | None = None) -> list[tuple[re.Pattern, str]]:
    """Lista de (patrón, marcador), de lo más concreto a lo más general."""
    pairs: list[tuple[str, str]] = []
    for folder in music_folders or []:
        for v in _path_variants(str(folder)):
            pairs.append((v, "<carpeta de música>"))
    for path, label in ((config.LIBRARY_DIR, "<biblioteca>"), (config.DATA_DIR, "<datos de la app>"),
                        (config.APP_ROOT, "<app>"), (Path.home(), "~")):
        for v in _path_variants(str(path)):
            pairs.append((v, label))
    # Rutas primero (las más largas antes, para que «C:\Users\mario\Music» no quede a medias)
    pairs.sort(key=lambda p: len(p[0]), reverse=True)
    pats: list[tuple[re.Pattern, str]] = [(re.compile(re.escape(s), re.IGNORECASE), label) for s, label in pairs]
    # Nombre de usuario y del equipo como palabra suelta (p. ej. dentro de un mensaje o de otra ruta)
    names: set[tuple[str, str]] = set()
    for key in ("USERNAME", "USER", "LOGNAME"):
        if os.environ.get(key):
            names.add((os.environ[key], "<usuario>"))
    try:
        names.add((Path.home().name, "<usuario>"))
    except Exception:  # noqa: BLE001
        pass
    for host in (os.environ.get("COMPUTERNAME", ""), _hostname()):
        if host:
            names.add((host, "<equipo>"))
    for name, label in sorted(names, key=lambda p: len(p[0]), reverse=True):
        if len(name) >= 3 and name.lower() not in {"root", "user", "admin", "usuario", "localhost"}:
            pats.append((re.compile(r"(?<![\w])" + re.escape(name) + r"(?![\w])", re.IGNORECASE), label))
    return pats


def _hostname() -> str:
    try:
        return socket.gethostname()
    except Exception:  # noqa: BLE001
        return ""


def scrub_text(text: str, replacements: list[tuple[re.Pattern, str]] | None = None) -> str:
    for pat, label in (replacements if replacements is not None else _replacements):
        text = pat.sub(label, text)
    return text


def scrub(obj, replacements: list[tuple[re.Pattern, str]] | None = None):
    """Aplica scrub_text a todos los textos de un informe (diccionarios y listas anidados)."""
    reps = replacements if replacements is not None else _replacements
    if isinstance(obj, str):
        return scrub_text(obj, reps)
    if isinstance(obj, dict):
        return {k: scrub(v, reps) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub(v, reps) for v in obj]
    if isinstance(obj, tuple):
        return tuple(scrub(v, reps) for v in obj)
    return obj


def before_send(event: dict, _hint: dict | None = None) -> dict:
    for key in ("user", "server_name", "request"):
        event.pop(key, None)
    event = scrub(event)
    tags = event.setdefault("tags", {})
    gpu = _gpu_name()
    if gpu:
        tags.setdefault("gpu", gpu)
    return event


def _gpu_name() -> str:
    """Nombre de la tarjeta gráfica si PyTorch ya la usó (no se carga CUDA solo para esto)."""
    torch = sys.modules.get("torch")
    if torch is None:
        return ""
    try:
        if torch.cuda.is_initialized():
            return torch.cuda.get_device_name(0)
    except Exception:  # noqa: BLE001
        pass
    return ""


# ---- encender y apagar -----------------------------------------------------------------------------
def start(settings: config.Settings, **extra) -> bool:
    """Activa los informes si están permitidos en Ajustes. Devuelve si quedaron activos."""
    global _active, _replacements
    if not getattr(settings, "error_reports", True) or not available():
        stop()
        return False
    _replacements = build_replacements(settings.music_folders)
    if _active:
        return True
    os.environ.setdefault("SENTRY_AGENT_HINTS", "0")  # sin avisos de la librería en el registro
    import sentry_sdk

    try:
        sentry_sdk.init(
            dsn=dsn(),
            release=f"karaoke-ia@{__version__}",
            environment="instalada" if config.INSTALLED else "codigo-fuente",
            send_default_pii=False,
            include_local_variables=False,  # podrían llevar letras, rutas o nombres
            server_name="",
            traces_sample_rate=0.0,
            max_breadcrumbs=50,
            in_app_include=["karaoke_app"],
            before_send=before_send,
            **extra,  # pruebas: transport falso
        )
        sentry_sdk.set_tag("modo_separacion", settings.separation_mode)
        sentry_sdk.set_tag("dispositivo", settings.device)
    except Exception as exc:  # noqa: BLE001 - un fallo aquí no puede impedir que abra la app
        print(f"Sentry no se pudo activar: {exc}", file=sys.stderr)
        return False
    _active = True
    send_pending_crash()
    return True


def stop() -> None:
    global _active
    if not _active:
        return
    try:
        import sentry_sdk

        client = sentry_sdk.get_client()
        client.close(timeout=2)
    except Exception:  # noqa: BLE001
        pass
    _active = False


def flush(timeout: float = 2.0) -> None:
    if _active:
        try:
            import sentry_sdk

            sentry_sdk.flush(timeout=timeout)
        except Exception:  # noqa: BLE001
            pass


def capture_job_error(exc: BaseException, kind: str) -> None:
    """Un trabajo de la cola (separar, letra…) falló: se manda aunque la app siga funcionando."""
    if not _active:
        return
    try:
        import sentry_sdk

        with sentry_sdk.new_scope() as scope:
            scope.set_tag("trabajo", kind)
            sentry_sdk.capture_exception(exc)
    except Exception:  # noqa: BLE001
        pass


def send_test() -> str:
    """Botón «Enviar un informe de prueba». Devuelve el texto que ve el usuario."""
    if not dsn():
        return "Falta el código DSN del proyecto Sentry: esta versión aún no puede enviar informes."
    if not _active:
        return "Los informes de errores están apagados."
    import sentry_sdk

    event_id = sentry_sdk.capture_message("Informe de prueba desde Ajustes", level="info")
    sentry_sdk.flush(timeout=5)
    return (f"Enviado. En un minuto debería aparecer en Sentry como «Informe de prueba desde Ajustes» "
            f"({(event_id or '')[:8]}).")


# ---- cierres de golpe --------------------------------------------------------------------------------
def find_crash(log_text: str) -> str | None:
    """Volcado de la última sesión del registro si terminó de golpe; None si cerró bien."""
    start_at = log_text.rfind(OPENED)
    if start_at < 0:
        return None
    session = log_text[start_at:]
    first_line = session.split("\n", 1)[0]
    if " v" not in first_line:  # sesiones de antes de la 0.18.0 no escriben al cerrar: no se sabe
        return None
    if CLOSED in session or not any(m in session for m in _CRASH_MARKS):
        return None
    # desde el primer aviso de faulthandler (lo de antes es el registro normal)
    pos = min(session.find(m) for m in _CRASH_MARKS if m in session)
    return session[pos:][:_CRASH_TEXT_MAX]


def check_log_for_crash(log_path: Path) -> None:
    """Se llama al arrancar, antes de escribir en el registro."""
    global pending_crash
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - _TAIL_BYTES))
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return
    pending_crash = find_crash(text)


def crash_summary(text: str) -> tuple[str, str]:
    """(título, línea donde estaba) del volcado de faulthandler, para agrupar los iguales."""
    title = next((ln.strip() for ln in text.splitlines() if ln.strip().startswith(_CRASH_MARKS)),
                 "Cierre inesperado")
    where = ""
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("Current thread") or ln.startswith("Thread ") and "most recent call first" in ln:
            for nxt in lines[i + 1:]:
                m = re.search(r'File "([^"]+)", line (\d+) in (\S+)', nxt)
                if m:
                    where = f"{re.split(r'[\\/]', m.group(1))[-1]}:{m.group(2)} ({m.group(3)})"
                    break
            if ln.startswith("Current thread"):
                break
    return title, where


def send_pending_crash() -> None:
    global pending_crash
    text, pending_crash = pending_crash, None
    if not text or not _active:
        return
    try:
        import sentry_sdk

        clean = scrub_text(text)
        title, where = crash_summary(clean)
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("tipo", "cierre inesperado")
            scope.fingerprint = ["cierre-inesperado", title, where]
            scope.set_context("cierre", {"donde": where, "volcado": clean[:8000]})
            scope.add_attachment(bytes=clean.encode("utf-8"), filename="cierre-inesperado.txt",
                                 content_type="text/plain")
            msg = f"Cierre inesperado: {title}" + (f" en {where}" if where else "")
            sentry_sdk.capture_message(msg, level="fatal")
    except Exception:  # noqa: BLE001
        pass
