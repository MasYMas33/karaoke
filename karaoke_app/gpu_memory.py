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
}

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


def free_gb(torch=None) -> float | None:
    """GB que podría usar este proceso en la GPU: lo libre en la tarjeta + lo que PyTorch tiene
    reservado sin usar. None si no hay GPU."""
    torch = torch or _torch()
    if torch is None:
        return None
    free, _total = torch.cuda.mem_get_info()
    spare = torch.cuda.memory_reserved() - torch.cuda.memory_allocated()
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
    need = NEED_GB.get(step, 4.0)
    before = free_gb(torch)
    if before is None or before >= need:
        _last.update(step=step, free=before, action="nada")
        return "nada"
    release = _release_lyrics if step == "separar" else _release_separation
    released = release()
    _drop(torch)
    after = free_gb(torch)
    action = "soltados" if released else "vaciada"
    print(f"GPU: {before:.1f} GB libres para «{step}» (hacen falta {need:.1f}); "
          f"modelos del otro paso {action}: ahora {after:.1f} GB libres")
    _last.update(step=step, free=before, after=after, action=action)
    return action
