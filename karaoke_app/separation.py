"""Separación de pistas en GPU (CUDA): RoFormer para la voz y Demucs v4 para el resto."""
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


class _ProgressIter:
    """Envuelve un iterable para avisar del progreso (sustituye a tqdm en audio-separator)."""

    def __init__(self, iterable, on_step):
        self._items = list(iterable)
        self._on_step = on_step

    def __iter__(self):
        n = len(self._items) or 1
        for i, item in enumerate(self._items):
            yield item
            self._on_step((i + 1) / n)

    def __len__(self):
        return len(self._items)


_separator_cache: dict[str, object] = {}


# Formatos de muestra que audio-separator puede copiar al escribir sus pistas en FLAC
_FLAC_SUBTYPES = {"PCM_S8", "PCM_16", "PCM_24"}


def _roformer_input(audio_path: Path, work: Path) -> Path:
    """Archivo que se le pasa a audio-separator.

    audio-separator escribe sus pistas en FLAC con el mismo formato de muestra que la entrada.
    Con un MP3 (MPEG_LAYER_III), un WAV en coma flotante o similares eso es imposible y falla
    con «Invalid combination of format, subtype and endian». En esos casos le damos una copia
    en WAV de 24 bits.
    """
    try:
        subtype = sf.info(str(audio_path)).subtype
    except Exception:  # noqa: BLE001 - si no se puede leer, que lo intente con la copia
        subtype = ""
    if subtype in _FLAC_SUBTYPES:
        return audio_path
    data, sr = load_audio(audio_path)
    copy = work / "entrada.wav"
    peak = float(np.max(np.abs(data))) if data.size else 0.0
    if peak > 1.0:  # un MP3 decodificado puede pasarse de 1: bajar en vez de recortar
        data = data / peak
    sf.write(str(copy), data, sr, subtype="PCM_24")
    return copy


def _run_roformer(audio_path: Path, model_file: str, on_step, check_cancel) -> tuple[np.ndarray, np.ndarray, int]:
    """Separa voz e instrumental con un modelo RoFormer (audio-separator). Devuelve (voz, resto, sr)."""
    import shutil
    import tempfile

    from audio_separator.separator import Separator
    import audio_separator.separator.architectures.mdxc_separator as mdxc

    # audio-separator comprueba que exista ffmpeg, pero escribimos con soundfile y no lo necesitamos
    Separator.check_ffmpeg_installed = lambda self: None
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="sep_", dir=config.MODELS_DIR.parent))
    try:
        with _model_lock:
            sep = _separator_cache.get(model_file)
            if sep is None:
                _separator_cache.clear()
                sep = Separator(
                    model_file_dir=str(config.MODELS_DIR),
                    output_dir=str(work),
                    output_format="FLAC",
                    normalization_threshold=0.999,
                    use_soundfile=True,
                    sample_rate=44100,
                )
                sep.load_model(model_filename=model_file)
                _separator_cache[model_file] = sep
        sep.output_dir = str(work)
        if getattr(sep, "model_instance", None) is not None:
            sep.model_instance.output_dir = str(work)

        def fake_tqdm(iterable, *args, **kwargs):
            def step(frac):
                check_cancel()
                on_step(frac)
            return _ProgressIter(iterable, step)

        original = mdxc.tqdm
        mdxc.tqdm = fake_tqdm
        try:
            outputs = sep.separate(str(_roformer_input(audio_path, work)))
        finally:
            mdxc.tqdm = original

        files = [Path(f) if Path(f).is_absolute() else work / f for f in outputs]
        vocal_files = [f for f in files if "(vocals)" in f.name.lower()]
        other_files = [f for f in files if f not in vocal_files]
        if not vocal_files or not other_files:
            raise RuntimeError(f"RoFormer no devolvió voz e instrumental: {[f.name for f in files]}")
        vocals, sr = load_audio(vocal_files[0])
        rest, sr2 = load_audio(other_files[0])
        if sr != sr2:
            raise RuntimeError("Las pistas de RoFormer tienen frecuencias distintas")
        return to_stereo(vocals), to_stereo(rest), sr
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run_demucs(model, data: np.ndarray, sr: int, device: str, on_step, check_cancel) -> dict[str, np.ndarray]:
    """Aplica Demucs a un audio [muestras, 2]. Devuelve {pista: audio [muestras, 2]} a model.samplerate."""
    import julius
    import torch
    import demucs.apply as dapply

    wav = torch.from_numpy(np.ascontiguousarray(to_stereo(data).T))  # [canales, muestras]
    if sr != model.samplerate:
        wav = julius.resample_frac(wav, sr, model.samplerate)
    check_cancel()

    # Normalización como hace el CLI de Demucs
    ref = wav.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    wav = (wav - mean) / std

    total = wav.shape[-1]
    stride = int((1 - 0.25) * model.samplerate * float(getattr(model, "segment", 7.8) or 7.8))

    def on_chunk(info: dict):
        if info.get("state") != "end":
            return
        check_cancel()
        models = max(1, info.get("models", 1))
        done = min(1.0, (info.get("segment_offset", 0) + stride) / max(1, total))
        on_step((info.get("model_idx_in_bag", 0) + done) / models)

    try:
        with torch.inference_mode():
            sources = dapply.apply_model(
                model, wav[None], device=device, shifts=1, split=True, overlap=0.25,
                progress=False, num_workers=0, callback=on_chunk,
            )[0]
    except torch.cuda.OutOfMemoryError:
        torch.cuda.empty_cache()
        raise RuntimeError("La GPU se quedó sin memoria. Cierra otros programas o usa el modelo rápido.")
    sources = sources * std + mean
    return {name: src.cpu().numpy().T for name, src in zip(model.sources, sources)}


def _match_length(audio: np.ndarray, length: int) -> np.ndarray:
    if len(audio) >= length:
        return audio[:length]
    return np.vstack([audio, np.zeros((length - len(audio), audio.shape[1]), audio.dtype)])


def separate(
    audio_path: Path,
    out_dir: Path,
    mode: str = "karaoke",
    model_name: str = "htdemucs_ft",
    device_pref: str = "auto",
    progress: ProgressFn | None = None,
    cancel_event: threading.Event | None = None,
    _model_override=None,  # solo para pruebas
    _roformer_override=None,  # solo para pruebas
) -> dict[str, Path]:
    """Separa `audio_path` en pistas FLAC dentro de `out_dir`. Devuelve {pista: ruta}.

    - mode "karaoke": RoFormer Karaoke saca la voz principal; Demucs reparte el resto en
      coros, batería, bajo y otros.
    - mode "voz": RoFormer saca toda la voz; Demucs reparte el resto.
    - mode "demucs": solo Demucs (voz, batería, bajo y otros).
    """
    import torch

    def report(frac: float, msg: str):
        if progress:
            progress(max(0.0, min(1.0, frac)), msg)

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled()

    device = pick_device(device_pref)
    use_roformer = mode in config.ROFORMER_MODELS
    stems: dict[str, np.ndarray] = {}

    if use_roformer:
        report(0.01, "Preparando RoFormer (la primera vez descarga el modelo, 1,7 GB)…")
        runner = _roformer_override or _run_roformer
        lead, rest, sr = runner(
            audio_path, config.ROFORMER_MODELS[mode],
            lambda f: report(0.03 + 0.47 * f, f"Separando la voz (RoFormer)… {int(f * 100)} %"),
            check_cancel,
        )
        check_cancel()
        demucs_start, demucs_span = 0.52, 0.38
    else:
        report(0.03, "Leyendo audio…")
        rest, sr = load_audio(audio_path)
        lead = None
        demucs_start, demucs_span = 0.05, 0.85

    report(demucs_start - 0.01, f"Cargando {model_name} en {device.upper()}…")
    model = _model_override or _get_model(model_name, device)
    check_cancel()
    label = "Separando batería, bajo y otros" if use_roformer else "Separando pistas"
    parts = _run_demucs(
        model, rest, sr, device,
        lambda f: report(demucs_start + demucs_span * f, f"{label} (Demucs)… {int(f * 100)} %"),
        check_cancel,
    )
    out_sr = model.samplerate
    check_cancel()

    if use_roformer:
        import julius

        if sr != out_sr:
            lead = julius.resample_frac(torch.from_numpy(np.ascontiguousarray(lead.T)), sr, out_sr).numpy().T
        stems["vocals"] = lead
        stems["backing"] = parts.get("vocals")  # lo que queda de voz tras quitar la principal: coros
    else:
        stems["vocals"] = parts.get("vocals")
    for name in ("drums", "bass", "other"):
        stems[name] = parts.get(name)
    stems = {k: v for k, v in stems.items() if v is not None}
    length = max(len(v) for v in stems.values())
    stems = {k: _match_length(v.astype(np.float32), length) for k, v in stems.items()}

    report(0.93, "Guardando pistas…")
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.flac"):  # quitar pistas de una separación anterior
        old.unlink()
    # Un único factor para todas las pistas, así la mezcla mantiene su equilibrio
    peak = max(float(np.abs(v).max()) for v in stems.values())
    scale = 0.999 / peak if peak > 0.999 else 1.0
    result: dict[str, Path] = {}
    for name, audio in stems.items():
        path = out_dir / f"{name}.flac"
        tmp = out_dir / f"{name}.tmp.flac"
        sf.write(str(tmp), audio * scale, out_sr, subtype="PCM_24")
        tmp.replace(path)
        result[name] = path

    if device == "cuda":
        torch.cuda.empty_cache()
    report(1.0, "Listo")
    return result
