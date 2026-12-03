"""0.19.2: que los modelos de IA no se salgan de la memoria de la tarjeta gráfica.

La app guarda cargados los modelos de separación (RoFormer y Demucs) y los de la letra (Whisper y
el de alineado) para no volver a cargarlos en cada canción. En una GPU de 8 GB pueden no caber
todos a la vez y, en Windows, el controlador de NVIDIA no da error: pasa parte a la RAM del
ordenador ("memoria compartida") y todo va mucho más lento sin avisar.

Antes de cada trabajo de la cola se mira cuánta memoria queda libre en la GPU. Si no llega para
ese paso, se sueltan los modelos del otro paso (los de la letra antes de separar, y al revés).
Volver a cargarlos cuesta unos segundos; quedarse sin memoria cuesta minutos.
"""
from __future__ import annotations

import os

# Memoria de la GPU que necesita cada paso (modelos + memoria de trabajo), en GB. Medidos en una
# RTX 5060 Laptop de 8 GB con herramientas/medir_vram.py; con margen.
NEED_GB = {
    "separar": 4.0,
    "letra": 4.0,
    "whisper": 5.5,  # 0.20.1: Whisper large-v3 con 8 trozos a la vez (medido: llenaba los 8 GB)
}

# 0.20.1: parte de la memoria de la GPU que puede usar PyTorch. Por encima, PyTorch da un error
# de memoria (que la app sabe manejar: suelta modelos y trabaja en trozos más pequeños) en vez de
# pedir más al controlador, que en Windows la sacaría de la RAM sin avisar y todo iría hasta 20
# veces más lento. Medido el 02-12 en la RTX 5060 de 8 GB: separar llega a 6 GB; con 0,92 la GPU
# entera tocó 7,96 de 8 GB (contexto de CUDA y otros programas van aparte), así que 0,88.
PROCESS_FRACTION = 0.88

# Para medir lo que pasa sin esta protección (herramientas/medir_vram.py): KARAOKE_VRAM_GUARD=0
ENABLED = os.environ.get("KARAOKE_VRAM_GUARD", "1") != "0"

_last: dict = {}  # lo último que se hizo, para el registro y las pruebas


def _torch():
    try:
        import torch
    except Exception:  # noqa: BLE001 - sin motor de IA
        return None
    try:
        return torch if torch.cuda.is_available() else None
    except Exception:  # noqa: BLE001
        return None


_limited = False


def limit_process(torch=None) -> bool:
    """Que PyTorch no use más de PROCESS_FRACTION de la GPU (una vez por proceso)."""
    global _limited
    if _limited or not ENABLED:
        return _limited
    torch = torch or _torch()
    if torch is None:
        return False
    try:
        torch.cuda.set_per_process_memory_fraction(PROCESS_FRACTION)
        _limited = True
        total = torch.cuda.mem_get_info()[1] / 2**30
        print(f"GPU: PyTorch limitado a {PROCESS_FRACTION * total:.1f} de {total:.1f} GB "
              "(sin pasar a la RAM del ordenador)")
    except Exception as exc:  # noqa: BLE001 - versión de PyTorch sin esta función
        print("GPU: no se pudo limitar la memoria:", exc)
    return _limited


def is_oom(exc: BaseException) -> bool:
    """¿Es un error de falta de memoria en la GPU? También si viene envuelto en otro (Demucs lo
    cambia por un RuntimeError en español)."""
    try:
        import torch

        oom_type = torch.cuda.OutOfMemoryError
    except Exception:  # noqa: BLE001
        oom_type = ()
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if (oom_type and isinstance(exc, oom_type)) or "out of memory" in str(exc).lower():
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def release_separation() -> bool:
    """Suelta RoFormer y Demucs de la GPU (antes de Whisper, o al quedarse sin memoria)."""
    torch = _torch()
    released = _release_separation()
    if torch is not None:
        _drop(torch)
    return released


def release_all() -> None:
    """Suelta todos los modelos de la GPU (para repetir un trabajo que se quedó sin memoria)."""
    _release_separation()
    _release_lyrics()
    torch = _torch()
    if torch is not None:
        _drop(torch)


def free_gb(torch=None) -> float | None:
    """GB que podría usar este proceso en la GPU: lo libre en la tarjeta + lo que PyTorch tiene
    reservado sin usar. None si no hay GPU."""
    torch = torch or _torch()
    if torch is None:
        return None
    free, total = torch.cuda.mem_get_info()
    reserved = torch.cuda.memory_reserved()
    spare = reserved - torch.cuda.memory_allocated()
    if _limited:  # con el límite puesto, PyTorch no puede pasar de PROCESS_FRACTION
        free = min(free, max(0, int(PROCESS_FRACTION * total) - reserved))
    return (free + max(0, spare)) / 2**30


def _release_separation() -> bool:
    from . import separation

    with separation._model_lock:
        had = bool(separation._model_cache or separation._separator_cache)
        separation._model_cache.clear()
        separation._separator_cache.clear()
    return had


def _release_lyrics() -> bool:
    from . import alignment

    with alignment._lock:
        had = bool(alignment._cache)
        alignment._cache.clear()
    return had


def _drop(torch) -> None:
    import gc

    gc.collect()
    torch.cuda.empty_cache()


def make_room(step: str, device_pref: str = "auto") -> str:
    """Antes de un trabajo de la cola ("separar" o "letra"): suelta los modelos del otro paso si
    lo libre en la GPU no llega. Devuelve lo que se hizo (para el registro)."""
    if not ENABLED or device_pref == "cpu":
        return "nada"
    torch = _torch()
    if torch is None:
        return "nada"
    limit_process(torch)
    need = NEED_GB.get(step, 4.0)
    before = free_gb(torch)
    if before is None or before >= need:
        _last.update(step=step, free=before, action="nada")
        return "nada"
    release = _release_lyrics if step == "separar" else _release_separation  # letra y whisper
    released = release()
    _drop(torch)
    after = free_gb(torch)
    action = "soltados" if released else "vaciada"
    print(f"GPU: {before:.1f} GB libres para «{step}» (hacen falta {need:.1f}); "
          f"modelos del otro paso {action}: ahora {after:.1f} GB libres")
    _last.update(step=step, free=before, after=after, action=action)
    return action
