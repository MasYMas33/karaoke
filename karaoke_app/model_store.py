"""Descarga de modelos de Hugging Face a la carpeta `modelos` de la app, con progreso.

Se descargan con nuestro propio código (en vez de la caché de Hugging Face) para poder
mostrar los megas descargados, cancelar, y no depender de enlaces simbólicos en Windows.
"""
from __future__ import annotations

import http.client
import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from . import config

HF = "https://huggingface.co"
USER_AGENT = "KaraokeIA (app de karaoke de escritorio)"

ProgressFn = Callable[[float, str], None]

_WEIGHT_SKIP = ("flax_model", "tf_model", "rust_model", "model.ckpt", ".msgpack", ".h5", ".onnx", ".ot")
_SMALL_EXT = (".json", ".txt", ".model")


class DownloadCancelled(Exception):
    pass


def models_dir() -> Path:
    return Path(os.environ.get("KARAOKE_MODELS", config.MODELS_DIR / "huggingface"))


def local_path(repo_id: str) -> Path:
    return models_dir() / repo_id.replace("/", "--")


def is_downloaded(repo_id: str) -> bool:
    return (local_path(repo_id) / ".completo").exists()


def _open(url: str, timeout: int = 30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


def pick_files(siblings: list[dict]) -> list[tuple[str, int]]:
    """Elige qué archivos del repositorio hacen falta: configuración, vocabulario y pesos de PyTorch."""
    names = {s["rfilename"]: int(s.get("size") or 0) for s in siblings}
    root = [n for n in names if "/" not in n]
    small = [n for n in root if n.endswith(_SMALL_EXT) and not n.startswith(".")]
    safetensors = [n for n in root if n.endswith(".safetensors") and not n.startswith(_WEIGHT_SKIP)]
    if safetensors:
        weights = safetensors
    else:
        weights = [n for n in root if n.startswith("pytorch_model") and n.endswith(".bin")]
        small = [n for n in small if n != "model.safetensors.index.json"]
    if not weights:
        raise RuntimeError("El modelo no tiene pesos para PyTorch")
    return [(n, names[n]) for n in sorted(small) + sorted(weights)]


def fmt_size(n: int) -> str:
    return f"{n / 1e9:.2f}".replace(".", ",") + " GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def download(repo_id: str, label: str, progress: ProgressFn | None = None,
             cancel_event: threading.Event | None = None, opener=None) -> Path:
    """Descarga el modelo si falta y devuelve su carpeta local."""
    dest = local_path(repo_id)
    if is_downloaded(repo_id):
        return dest
    open_ = opener or _open
    if progress:
        progress(0.0, f"Preparando la descarga de {label}…")
    try:
        with open_(f"{HF}/api/models/{repo_id}?blobs=true") as resp:
            info = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise RuntimeError(f"No se pudo descargar {label}. Revisa tu conexión a internet.") from exc
    files = pick_files(info.get("siblings", []))
    total = sum(size for _n, size in files) or 1
    done = 0
    dest.mkdir(parents=True, exist_ok=True)
    for name, size in files:
        target = dest / name
        if target.exists() and size and target.stat().st_size == size:
            done += size
            continue
        tmp = target.with_name(target.name + ".part")
        url = f"{HF}/{repo_id}/resolve/main/{urllib.parse.quote(name)}"
        try:
            with open_(url) as resp, open(tmp, "wb") as out:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelled()
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(min(1.0, done / total),
                                 f"Descargando {label}: {fmt_size(done)} de {fmt_size(total)}")
        except DownloadCancelled:
            tmp.unlink(missing_ok=True)
            raise
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"Se cortó la descarga de {label}. Vuelve a intentarlo.") from exc
        # 0.17.2: un archivo cortado sin error de red se daba por bueno y el modelo quedaba
        # roto para siempre (marcado como «completo»)
        if size and tmp.stat().st_size != size:
            got = tmp.stat().st_size
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"Se cortó la descarga de {label} ({fmt_size(got)} de {fmt_size(size)}). "
                               "Vuelve a intentarlo.")
        tmp.replace(target)
    (dest / ".completo").write_text(json.dumps([n for n, _s in files]), encoding="utf-8")
    return dest
