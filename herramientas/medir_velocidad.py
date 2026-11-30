"""Mide en este PC cuánto tarda cada paso de la IA y si las versiones rápidas suenan igual.

Uso (con el Python de la app instalada):
    "%LOCALAPPDATA%\\Programs\\Karaoke IA\\runtime\\python.exe" herramientas\\medir_velocidad.py canción.flac

Compara, con la misma canción:
- RoFormer como en la 0.12 (precisión completa, pasando por archivos) y en media precisión
  (autocast, en memoria).
- Demucs htdemucs_ft trozo a trozo (como la 0.12) y con varios trozos a la vez en la GPU.
- Whisper con 4 trozos a la vez (0.12) y con 8.

La "diferencia" se da en dB: cuánto más baja está la diferencia entre las dos versiones que la
propia pista. Como referencia se mide también lo que cambia Demucs entre dos pasadas normales
(lleva un pequeño desplazamiento al azar): todo lo que quede por debajo de eso es inaudible.
Escribe el informe en medicion-velocidad.txt junto a este archivo.
"""
from __future__ import annotations

import json
import os
import random
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # el código de esta carpeta, no el de la app instalada

LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "Karaoke IA"
for engine in sorted(LOCAL.glob("motor-py*")):
    if engine.is_dir() and str(engine) not in sys.path:
        sys.path.insert(0, str(engine))

import numpy as np  # noqa: E402

LINES: list[str] = []
RESULTS: dict = {}


def say(msg: str = "") -> None:
    print(msg, flush=True)
    LINES.append(msg)


def diff_db(ref: np.ndarray, x: np.ndarray) -> float:
    n = min(len(ref), len(x))
    ref, x = ref[:n].astype(np.float64), x[:n].astype(np.float64)
    err = float(np.sum((ref - x) ** 2))
    sig = float(np.sum(ref ** 2))
    if err <= 0:
        return 200.0
    return 10 * np.log10(sig / err)


def sync(torch):
    if torch.cuda.is_available():
        torch.cuda.synchronize()


def timed(torch, fn):
    sync(torch)
    t0 = time.perf_counter()
    out = fn()
    sync(torch)
    return out, time.perf_counter() - t0


def vram(torch) -> str:
    if not torch.cuda.is_available():
        return "-"
    free, total = torch.cuda.mem_get_info()
    return (f"libre {free / 2**30:.1f} de {total / 2**30:.1f} GB, PyTorch reservada "
            f"{torch.cuda.memory_reserved() / 2**30:.1f} GB")


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    audio_path = Path(sys.argv[1])
    quick = "--rapido" in sys.argv
    import torch

    from karaoke_app import config, separation
    from karaoke_app.audio_io import load_audio, to_stereo

    say(f"Medición de velocidad · {time.strftime('%Y-%m-%d %H:%M')}")
    say(f"Canción: {audio_path.name}")
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    if dev == "cuda":
        say(f"GPU: {torch.cuda.get_device_name(0)} · PyTorch {torch.__version__}")
    else:
        say("¡Sin GPU! Las medidas no sirven para comparar.")
    try:
        import audio_separator

        say(f"audio-separator {getattr(audio_separator, '__version__', '?')}")
    except Exception:
        pass
    data, sr = load_audio(audio_path)
    secs = len(data) / sr
    say(f"Duración: {secs:.0f} s · {vram(torch)}")
    RESULTS["duracion"] = secs

    # ---- RoFormer ------------------------------------------------------------------
    model_file = config.ROFORMER_MODELS["karaoke"]
    say("\n== RoFormer Karaoke (voz principal) ==")
    rof = {}
    for label, autocast, in_memory in (("0.12: precisión completa, con archivos", False, False),
                                       ("0.14: media precisión, en memoria", True, True)):
        separation._separator_cache.clear()
        torch.cuda.empty_cache() if dev == "cuda" else None
        import tempfile

        _, t_load = timed(torch, lambda: separation._get_separator(model_file, autocast,
                                                                   Path(tempfile.gettempdir())))
        (voc, rest, rsr), t = timed(torch, lambda: separation._run_roformer(
            audio_path, model_file, lambda f: None, lambda: None, autocast=autocast, in_memory=in_memory))
        rof[label] = (voc, rest, rsr, t)
        say(f"{label}: {t:.1f} s ({t / secs:.2f} s por s de canción) · carga {t_load:.1f} s · {vram(torch)}")
    (v0, r0, rsr, t0), (v1, r1, _, t1) = rof.values()
    RESULTS["roformer"] = {"antes": t0, "despues": t1, "voz_db": diff_db(v0, v1), "resto_db": diff_db(r0, r1)}
    say(f"Diferencia entre las dos: voz {diff_db(v0, v1):.1f} dB, resto {diff_db(r0, r1):.1f} dB "
        f"· {t0 / max(t1, 1e-6):.2f}x más rápido")

    # ---- Demucs --------------------------------------------------------------------
    say("\n== Demucs htdemucs_ft (batería, bajo, otros y coros) ==")
    from demucs.apply import BagOfModels, apply_model

    model = separation._get_model("htdemucs_ft", dev)
    import julius

    wav = torch.from_numpy(np.ascontiguousarray(to_stereo(r0).T))
    if rsr != model.samplerate:
        wav = julius.resample_frac(wav, rsr, model.samplerate)
    ref = wav.mean(0)
    wav = (wav - ref.mean()) / (ref.std() + 1e-8)
    if quick:
        wav = wav[:, : model.samplerate * 60]
    subs = list(model.models) if isinstance(model, BagOfModels) else [model]
    weights = list(model.weights) if isinstance(model, BagOfModels) else [[1.0] * len(model.sources)]

    def original(seed_base=1234):
        est, tot = 0.0, [0.0] * len(model.sources)
        for i, (m, w) in enumerate(zip(subs, weights)):
            random.seed(seed_base + i)
            with torch.inference_mode():
                o = apply_model(m, wav[None], device=dev, shifts=1, split=True, overlap=0.25,
                                progress=False, num_workers=0)[0]
            for k, x in enumerate(w):
                o[k] *= x
                tot[k] += x
            est = est + o
        for k in range(est.shape[0]):
            est[k] /= tot[k]
        return est

    torch.backends.cudnn.benchmark = False
    base, t_base = timed(torch, original)
    say(f"0.12: trozo a trozo: {t_base:.1f} s · {vram(torch)}")
    other_seed, _ = timed(torch, lambda: original(99))
    natural = min(diff_db(base[k].numpy().T, other_seed[k].numpy().T) for k in range(base.shape[0]))
    say(f"Variación natural de Demucs entre dos pasadas: {natural:.1f} dB (referencia de 'inaudible')")
    RESULTS["demucs"] = {"antes": t_base, "natural_db": natural, "lotes": {}}
    separation.tune_torch()
    for b in ((2, 4) if quick else (2, 4, 6, 8)):
        try:
            out, t = timed(torch, lambda: separation._apply_batched(model, wav, dev, lambda f: None,
                                                                     lambda: None, b))
        except Exception as exc:  # noqa: BLE001
            say(f"{b} trozos a la vez: no cabe ({exc})")
            break
        d = min(diff_db(base[k].numpy().T, out[k].numpy().T) for k in range(base.shape[0]))
        RESULTS["demucs"]["lotes"][b] = {"t": t, "db": d}
        say(f"0.14: {b} trozos a la vez: {t:.1f} s ({t_base / t:.2f}x) · diferencia {d:.1f} dB · {vram(torch)}")

    # Solo para información: precisión reducida en Demucs (no se activa en la app)
    if dev == "cuda":
        torch.backends.cuda.matmul.allow_tf32 = True
        out, t = timed(torch, lambda: separation._apply_batched(model, wav, dev, lambda f: None, lambda: None, 4))
        d = min(diff_db(base[k].numpy().T, out[k].numpy().T) for k in range(base.shape[0]))
        say(f"(info) TF32: {t:.1f} s · diferencia {d:.1f} dB")
        RESULTS["demucs"]["tf32"] = {"t": t, "db": d}
        torch.backends.cuda.matmul.allow_tf32 = False
        try:
            with torch.autocast("cuda", dtype=torch.float16):
                out, t = timed(torch, lambda: separation._apply_batched(model, wav, dev, lambda f: None,
                                                                         lambda: None, 4))
            d = min(diff_db(base[k].numpy().T, out[k].float().numpy().T) for k in range(base.shape[0]))
            say(f"(info) media precisión: {t:.1f} s · diferencia {d:.1f} dB")
            RESULTS["demucs"]["fp16"] = {"t": t, "db": d}
        except Exception as exc:  # noqa: BLE001
            say(f"(info) media precisión: falla ({exc})")

    # ---- Whisper -------------------------------------------------------------------
    from karaoke_app import alignment, model_store

    repo = alignment.WHISPER_MODELS.get("large-v3")
    if model_store.is_downloaded(repo):
        say("\n== Whisper large-v3 (comprobar la letra) ==")
        audio16 = alignment._to_16k(v1, rsr)
        if quick:
            audio16 = audio16[: 16000 * 60]
        tr = alignment.WhisperTranscriber(model_store.local_path(repo), dev)
        say(f"Cargado · {vram(torch)}")
        texts = {}
        for b in (4, 8):
            tr.batch_size = b
            segs, t = timed(torch, lambda: tr(audio16))
            texts[b] = " ".join(x[2] for x in segs)
            RESULTS.setdefault("whisper", {})[b] = t
            say(f"{b} trozos a la vez: {t:.1f} s · {vram(torch)}")
        same = texts[4] == texts[8]
        say("Mismo texto con 4 y con 8" if same else "El texto cambia algo entre 4 y 8 trozos")
        RESULTS["whisper"]["mismo_texto"] = same
        # ¿Se frena RoFormer si Whisper sigue ocupando la memoria de vídeo?
        separation._separator_cache.clear()
        _, t = timed(torch, lambda: separation._run_roformer(
            audio_path, model_file, lambda f: None, lambda: None, autocast=True, in_memory=True))
        say(f"\nRoFormer con Whisper cargado en la GPU: {t:.1f} s (sin él: {t1:.1f} s) · {vram(torch)}")
        RESULTS["roformer_con_whisper"] = t
    else:
        say("\n(Whisper large-v3 no está descargado: no se mide)")

    out = HERE / "medicion-velocidad.txt"
    out.write_text("\n".join(LINES) + "\n\n" + json.dumps(RESULTS, indent=1, default=float) + "\n",
                   encoding="utf-8")
    say(f"\nInforme guardado en {out}")


if __name__ == "__main__":
    main()
