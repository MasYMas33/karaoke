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


# RoFormer en media precisión (autocast fp16) sobre la GPU. Es como lo ejecutan los autores de
# estos modelos (Music-Source-Separation-Training usa autocast al inferir), así que la calidad
# publicada del modelo es justo esa; en una RTX va bastante más rápido. Ver medir_velocidad.py.
ROFORMER_AUTOCAST = True
# Cuántas veces pasa RoFormer cada trozo de audio (None = lo de audio-separator, 8) y cuántos
# trozos a la vez. 0.20.3: overlap 2, medido el 03-12 en la RTX 5060: RoFormer ~3,6x más rápido y
# la letra se sincroniza igual o algo mejor (JamendoLyrics 12: <0,3 s 93,5 % frente a 92,6 %).
# El lote 4 no aceleraba nada.
ROFORMER_OVERLAP: int | None = 2
ROFORMER_BATCH: int | None = None


def _new_separator(work: Path, autocast: bool):
    import inspect

    from audio_separator.separator import Separator

    kwargs = dict(
        model_file_dir=str(config.MODELS_DIR),
        output_dir=str(work),
        output_format="FLAC",
        normalization_threshold=0.999,
        use_soundfile=True,
        sample_rate=44100,
    )
    params = inspect.signature(Separator.__init__).parameters
    if autocast and "use_autocast" in params:
        kwargs["use_autocast"] = True
    if ROFORMER_OVERLAP and "mdxc_params" in params:
        mdxc = dict(params["mdxc_params"].default or {})
        mdxc.update(overlap=ROFORMER_OVERLAP, batch_size=ROFORMER_BATCH or 1)
        kwargs["mdxc_params"] = mdxc
    return Separator(**kwargs)


def _get_separator(model_file: str, autocast: bool, work: Path):
    """El separador de audio-separator con el modelo ya cargado (se guarda para la siguiente)."""
    key = f"{model_file}|{autocast}|{ROFORMER_OVERLAP}|{ROFORMER_BATCH}"
    with _model_lock:
        sep = _separator_cache.get(key)
        if sep is None:
            _separator_cache.clear()
            sep = _new_separator(work, autocast)
            sep.load_model(model_filename=model_file)
            _separator_cache[key] = sep
    sep.output_dir = str(work)
    if getattr(sep, "model_instance", None) is not None:
        sep.model_instance.output_dir = str(work)
    return sep


def _run_roformer(audio_path: Path, model_file: str, on_step, check_cancel,
                  autocast: bool | None = None, in_memory: bool = True) -> tuple[np.ndarray, np.ndarray, int]:
    """Separa voz e instrumental con un modelo RoFormer (audio-separator). Devuelve (voz, resto, sr).

    Con las versiones de audio-separator que lo permiten, todo se hace en memoria: sin escribir
    una copia de la entrada ni las dos pistas en FLAC para volver a leerlas.
    """
    import shutil
    import tempfile

    from audio_separator.separator import Separator
    import audio_separator.separator.architectures.mdxc_separator as mdxc

    if autocast is None:
        import torch

        autocast = ROFORMER_AUTOCAST and torch.cuda.is_available()  # en CPU no compensa
    # audio-separator comprueba que exista ffmpeg, pero escribimos con soundfile y no lo necesitamos
    Separator.check_ffmpeg_installed = lambda self: None
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="sep_", dir=config.MODELS_DIR.parent))
    try:
        sep = _get_separator(model_file, autocast, work)

        def fake_tqdm(iterable, *args, **kwargs):
            def step(frac):
                check_cancel()
                on_step(frac)
            return _ProgressIter(iterable, step)

        original = mdxc.tqdm
        mdxc.tqdm = fake_tqdm
        try:
            stems = None
            if in_memory and hasattr(sep, "separate_numpy"):
                data, sr_in = load_audio(audio_path)
                try:
                    stems = sep.separate_numpy(to_stereo(data), int(sr_in))
                except ImportError as exc:
                    # separate_numpy importa los separadores ONNX (paquete onnx), que la app
                    # instalada no lleva: entonces se hace como siempre, con archivos
                    print("RoFormer en memoria no disponible:", exc)
            if stems is not None:
                vocal_keys = [k for k in stems if "vocal" in k.lower()]
                other_keys = [k for k in stems if k not in vocal_keys]
                if not vocal_keys or not other_keys:
                    raise RuntimeError(f"RoFormer no devolvió voz e instrumental: {list(stems)}")
                return (to_stereo(stems[vocal_keys[0]]), to_stereo(stems[other_keys[0]]),
                        int(sep.sample_rate))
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


# Cuántos trozos de ~8 s pasa Demucs a la vez por la GPU. Da exactamente el mismo resultado que
# de uno en uno (cada trozo se calcula por separado), pero la GPU trabaja mucho menos tiempo
# parada. Si no cabe en la memoria de vídeo, se baja solo.
DEMUCS_BATCH = 4
# Demucs en media precisión en la GPU. Medido el 03-12 (RTX 5060): 1,26x más rápido, 1-2 GB
# menos y 53-64 dB de diferencia con fp32 (dos pasadas normales difieren 19-26 dB).
DEMUCS_AUTOCAST = True

_torch_tuned = False


def tune_torch() -> None:
    """Ajustes de PyTorch que aceleran la GPU sin cambiar el resultado de forma audible.

    cuDNN prueba una vez qué algoritmo de convolución es el más rápido para cada tamaño de
    trozo (siempre los mismos) y se queda con él.
    """
    global _torch_tuned
    if _torch_tuned:
        return
    _torch_tuned = True
    try:
        import torch

        torch.backends.cudnn.benchmark = True
    except Exception:  # noqa: BLE001
        pass


def _apply_one(model, mix, device: str, batch: int, on_chunk, check_cancel, seed: int = 0):
    """Como demucs.apply.apply_model(shifts=1, split=True, overlap=0.25) con un solo modelo,
    pero mandando a la GPU varios trozos de golpe. `mix` es [canales, muestras] en la CPU.

    El pequeño desplazamiento al azar que aplica Demucs (shifts=1) sale de `seed`: así separar
    dos veces la misma canción da exactamente las mismas pistas.
    """
    import random

    import torch
    from demucs.apply import TensorChunk, center_trim, tensor_chunk

    channels, length = mix.shape
    # shifts=1: desplazamiento aleatorio de hasta 0,5 s (igual que Demucs, mismo sorteo)
    max_shift = int(0.5 * model.samplerate)
    padded_mix = tensor_chunk(mix[None]).padded(length + 2 * max_shift)
    offset_shift = random.Random(seed).randint(0, max_shift)
    shifted = TensorChunk(padded_mix, offset_shift, length + max_shift - offset_shift)
    s_length = shifted.length

    segment_length = int(model.samplerate * model.segment)
    stride = int((1 - 0.25) * segment_length)
    offsets = list(range(0, s_length, stride))
    weight = torch.cat([torch.arange(1, segment_length // 2 + 1, device=device),
                        torch.arange(segment_length - segment_length // 2, 0, -1, device=device)])
    weight = (weight / weight.max())
    out = torch.zeros(1, len(model.sources), channels, s_length)
    sum_weight = torch.zeros(s_length)

    i = 0
    while i < len(offsets):
        check_cancel()
        group = offsets[i:i + batch]
        chunks, lengths = [], []
        for off in group:
            chunk = TensorChunk(shifted, off, segment_length)
            valid = model.valid_length(chunk.length) if hasattr(model, "valid_length") else chunk.length
            chunks.append(chunk.padded(valid))
            lengths.append(chunk.length)
        try:
            half = DEMUCS_AUTOCAST and device == "cuda"
            with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16, enabled=half):
                res = model(torch.cat(chunks, 0).to(device)).float()
        except torch.cuda.OutOfMemoryError:
            if batch == 1:
                raise
            torch.cuda.empty_cache()
            batch = max(1, batch // 2)  # no cabe: menos trozos a la vez y se repite este grupo
            continue
        for j, (off, n) in enumerate(zip(group, lengths)):
            piece = center_trim(res[j:j + 1], n)
            out[..., off:off + segment_length] += (weight[:n] * piece).cpu()
            sum_weight[off:off + segment_length] += weight[:n].cpu()
        del res
        i += len(group)
        on_chunk(min(1.0, (group[-1] + stride) / max(1, s_length)))
    out /= sum_weight
    return out[..., max_shift - offset_shift:][0], batch


def _apply_batched(model, mix, device: str, on_step, check_cancel, batch: int = DEMUCS_BATCH):
    """Aplica Demucs (un modelo o la bolsa de 4 de htdemucs_ft) a [canales, muestras]."""
    from demucs.apply import BagOfModels

    if isinstance(model, BagOfModels):
        subs, weights = list(model.models), list(model.weights)
    else:
        subs, weights = [model], [[1.0] * len(model.sources)]
    n = len(subs)
    estimates = 0.0
    totals = [0.0] * len(model.sources)
    for idx, (sub, w) in enumerate(zip(subs, weights)):
        sub.to(device)
        sub.eval()
        res, batch = _apply_one(sub, mix, device, batch, lambda f, i=idx: on_step((i + f) / n), check_cancel,
                                seed=1234 + idx)
        for k, inst_weight in enumerate(w):
            res[k] *= inst_weight
            totals[k] += inst_weight
        estimates = estimates + res
        del res
    for k in range(estimates.shape[0]):
        estimates[k] /= totals[k]
    return estimates


def _run_demucs(model, data: np.ndarray, sr: int, device: str, on_step, check_cancel,
                batch: int = DEMUCS_BATCH) -> dict[str, np.ndarray]:
    """Aplica Demucs a un audio [muestras, 2]. Devuelve {pista: audio [muestras, 2]} a model.samplerate."""
    import julius
    import torch

    wav = torch.from_numpy(np.ascontiguousarray(to_stereo(data).T))  # [canales, muestras]
    if sr != model.samplerate:
        wav = julius.resample_frac(wav, sr, model.samplerate)
    check_cancel()

    # Normalización como hace el CLI de Demucs
    ref = wav.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    wav = (wav - mean) / std

    try:
        sources = _apply_batched(model, wav, device, on_step, check_cancel, batch)
    except torch.cuda.OutOfMemoryError:
        torch.cuda.empty_cache()
        raise RuntimeError("La GPU se quedó sin memoria. Cierra otros programas o usa el modelo rápido.")
    sources = sources * std + mean
    return {name: src.numpy().T for name, src in zip(model.sources, sources)}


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
    keep: dict | None = None,
    fmt: str = "flac",
) -> dict[str, Path]:
    """Separa `audio_path` en pistas dentro de `out_dir`. Devuelve {pista: ruta}.

    - fmt "flac": un FLAC sin pérdida por pista (voz, coros, batería, bajo y otros).
    - fmt "stem.mp4": un solo .stem.mp4 con Voz, Coros, Ritmo (batería + bajo) y Otros.
      Se comprime al final: la letra y la guía de tono usan la voz sin comprimir.

    - mode "karaoke": RoFormer Karaoke saca la voz principal; Demucs reparte el resto en
      coros, batería, bajo y otros.
    - mode "voz": RoFormer saca toda la voz; Demucs reparte el resto.
    - mode "demucs": solo Demucs (voz, batería, bajo y otros).

    Si se pasa `keep` (un dict), se deja en él la pista de voz ya en memoria ("vocals", "sr")
    para que la letra y la guía de tono no tengan que volver a leerla del disco.
    """
    import torch

    def report(frac: float, msg: str):
        if progress:
            progress(max(0.0, min(1.0, frac)), msg)

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled()

    device = pick_device(device_pref)
    tune_torch()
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
        check_cancel, batch=DEMUCS_BATCH if device == "cuda" else 1,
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

    from . import stemfile

    report(0.93, "Guardando pistas…")
    out_dir.mkdir(parents=True, exist_ok=True)
    # Un único factor para todas las pistas, así la mezcla mantiene su equilibrio
    peak = max(float(np.abs(v).max()) for v in stems.values())
    scale = 0.999 / peak if peak > 0.999 else 1.0
    if keep is not None:
        keep["sr"] = out_sr
        keep["vocals"] = stems["vocals"] * scale

    if fmt == "stem.mp4":
        # Ritmo = batería + bajo: puede pasar de 1, así que el factor se calcula con las 4 pistas
        four = stemfile.to_four(stems)
        peak4 = max(float(np.abs(v).max()) for v in four.values())
        scale4 = 0.999 / peak4 if peak4 > 0.999 else 1.0
        if keep is not None and scale4 != 1.0:
            keep["vocals"] = stems["vocals"] * scale4
        target = out_dir / stemfile.FILE_NAME
        stemfile.write(target, {k: v * scale4 for k, v in four.items()}, out_sr)
        for old in out_dir.glob("*.flac"):  # pistas de una separación anterior, ya sustituidas
            old.unlink()
        if device == "cuda":
            torch.cuda.empty_cache()
        report(1.0, "Listo")
        return {name: target for name in four}

    for old in out_dir.glob("*.flac"):  # quitar pistas de una separación anterior
        old.unlink()
    (out_dir / stemfile.FILE_NAME).unlink(missing_ok=True)
    def write(item):
        name, audio = item
        path = out_dir / f"{name}.flac"
        tmp = out_dir / f"{name}.tmp.flac"
        sf.write(str(tmp), audio * scale, out_sr, subtype="PCM_24")
        tmp.replace(path)
        return name, path

    # Comprimir en FLAC es lo más lento de guardar: cada pista en su propio hilo (libsndfile
    # suelta el GIL), unas 3 veces más rápido que una detrás de otra.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=min(len(stems), 5)) as pool:
        result: dict[str, Path] = dict(pool.map(write, stems.items()))

    if device == "cuda":
        torch.cuda.empty_cache()
    report(1.0, "Listo")
    return result
