"""Separación de pistas con Demucs v4, en GPU (CUDA) si está disponible."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

import numpy as np
import soundfile as sf

from . import config
from .audio_io import load_audio, to_stereo

ProgressFn = Callable[[float, str], None]  # (0..1, mensaje)


class Cancelled(Exception):
    pass


def pick_device(preference: str = "auto") -> str:
    import torch

    if preference == "cpu":
        return "cpu"
    if torch.cuda.is_available():
        return "cuda"
    if preference == "cuda":
        raise RuntimeError(
            "No se detecta la GPU NVIDIA (CUDA). Revisa que PyTorch se instaló con CUDA (instalar.bat)."
        )
    return "cpu"


def device_description(preference: str = "auto") -> str:
    try:
        import torch

        dev = pick_device(preference)
        if dev == "cuda":
            return f"GPU: {torch.cuda.get_device_name(0)}"
        return "CPU (sin GPU, será lento)"
    except Exception as exc:  # torch no instalado o roto
        return f"No disponible: {exc}"


_model_cache: dict[tuple[str, str], object] = {}
_model_lock = threading.Lock()


def _get_model(name: str, device: str):
    from demucs.pretrained import get_model

    key = (name, device)
    with _model_lock:
        if key not in _model_cache:
            _model_cache.clear()  # solo un modelo en VRAM a la vez
            model = get_model(name)
            model.to(device)
            model.eval()
            _model_cache[key] = model
        return _model_cache[key]


def separate(
    audio_path: Path,
    out_dir: Path,
    model_name: str = "htdemucs",
    device_pref: str = "auto",
    progress: ProgressFn | None = None,
    cancel_event: threading.Event | None = None,
    _model_override=None,  # solo para pruebas
) -> dict[str, Path]:
    """Separa `audio_path` en voz, batería, bajo y otros. Devuelve {pista: ruta FLAC}."""
    import julius
    import torch
    import demucs.apply as dapply

    def report(frac: float, msg: str):
        if progress:
            progress(max(0.0, min(1.0, frac)), msg)

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled()

    device = pick_device(device_pref)
    report(0.0, f"Cargando modelo {model_name} en {device.upper()}…")
    model = _model_override or _get_model(model_name, device)
    check_cancel()

    report(0.03, "Leyendo audio…")
    data, sr = load_audio(audio_path)
    data = to_stereo(data)
    wav = torch.from_numpy(np.ascontiguousarray(data.T))  # [canales, muestras]
    if sr != model.samplerate:
        wav = julius.resample_frac(wav, sr, model.samplerate)
    check_cancel()

    # Normalización como hace el CLI de Demucs
    ref = wav.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    wav = (wav - mean) / std

    # Demucs avisa al terminar cada fragmento; lo usamos para el progreso y para cancelar.
    total = wav.shape[-1]
    stride = int((1 - 0.25) * model.samplerate * float(getattr(model, "segment", 7.8) or 7.8))

    def on_chunk(info: dict):
        if info.get("state") != "end":
            return
        check_cancel()
        models = max(1, info.get("models", 1))
        done = min(1.0, (info.get("segment_offset", 0) + stride) / max(1, total))
        frac = (info.get("model_idx_in_bag", 0) + done) / models
        report(0.05 + 0.85 * frac, f"Separando pistas… {int(frac * 100)} %")

    try:
        with torch.inference_mode():
            sources = dapply.apply_model(
                model,
                wav[None],
                device=device,
                shifts=1,
                split=True,
                overlap=0.25,
                progress=False,
                num_workers=0,
                callback=on_chunk,
            )[0]
    except torch.cuda.OutOfMemoryError:
        torch.cuda.empty_cache()
        raise RuntimeError("La GPU se quedó sin memoria. Cierra otros programas o usa el modelo rápido.")

    sources = sources * std + mean
    check_cancel()

    report(0.92, "Guardando pistas…")
    out_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, Path] = {}
    # Un único factor para todas las pistas, así la mezcla mantiene su equilibrio
    peak = float(sources.abs().max()) if sources.numel() else 0.0
    scale = 0.999 / peak if peak > 0.999 else 1.0
    for name, source in zip(model.sources, sources):
        if name not in config.STEM_NAMES:
            continue
        audio = source.cpu().numpy().T * scale
        path = out_dir / f"{name}.flac"
        tmp = out_dir / f"{name}.tmp.flac"
        sf.write(str(tmp), audio, model.samplerate, subtype="PCM_24")
        tmp.replace(path)
        result[name] = path

    if device == "cuda":
        torch.cuda.empty_cache()
    report(1.0, "Listo")
    return result
