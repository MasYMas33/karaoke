"""Mide Demucs en este PC: htdemucs_ft frente a htdemucs, y precisión completa frente a media.

Uso (con el Python de la app instalada, portátil enchufado y en Máximo rendimiento):
    "%LOCALAPPDATA%\\Programs\\Karaoke IA\\runtime\\python.exe" herramientas\\medir_demucs.py ^
        --carpeta "C:\\ruta\\a\\canciones" --max 3

Para cada canción hace lo mismo que la app en el modo karaoke: RoFormer saca la voz principal
(una vez, con caché) y Demucs reparte lo que queda en coros, batería, bajo y otros. Demucs se
pasa cuatro veces:
    ft fp32   = lo de ahora (referencia)
    ft fp16   = htdemucs_ft con media precisión
    base fp32 = htdemucs
    base fp16 = htdemucs con media precisión
Para cada una: tiempo, memoria de la GPU y diferencia en dB con la referencia, pista a pista
(cuanto más alto, más parecido; por encima de ~60 dB es inaudible). En la primera canción se
mide también la variación natural de Demucs (dos pasadas de ft fp32 con otro sorteo).

Deja 30 s de los coros y de «otros» de cada variante en herramientas\\_medir_demucs\\escuchar,
para comparar de oído. Informe en herramientas\\medicion-demucs.txt (y .json).
No toca la biblioteca ni los ajustes de la app.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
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

WORK = HERE / "_medir_demucs"
REPORT = HERE / "medicion-demucs.txt"
AUDIO_EXT = {".mp3", ".flac", ".wav", ".ogg", ".m4a"}
VARIANTS = (("ft fp32", "htdemucs_ft", False), ("ft fp16", "htdemucs_ft", True),
            ("base fp32", "htdemucs", False), ("base fp16", "htdemucs", True))
LINES: list[str] = []
RESULTS: dict = {"canciones": []}


def say(msg: str = "") -> None:
    print(msg, flush=True)
    LINES.append(msg)


def save_report() -> None:
    REPORT.write_text("\n".join(LINES) + "\n", encoding="utf-8")
    REPORT.with_suffix(".json").write_text(json.dumps(RESULTS, indent=1, default=float), encoding="utf-8")


def diff_db(ref: np.ndarray, x: np.ndarray) -> float:
    n = min(len(ref), len(x))
    ref, x = ref[:n].astype(np.float64), x[:n].astype(np.float64)
    err = float(np.sum((ref - x) ** 2))
    if err <= 0:
        return 200.0
    return 10 * np.log10(max(float(np.sum(ref ** 2)), 1e-12) / err)


def songs_in(folder: Path, n: int) -> list[Path]:
    found = sorted(p for p in folder.rglob("*") if p.suffix.lower() in AUDIO_EXT)
    return found[:n]


def instrumental(path: Path, torch, separation, config) -> tuple[np.ndarray, int]:
    """Lo que queda tras quitar la voz principal con RoFormer (como la app), con caché."""
    import hashlib

    key = hashlib.blake2b(str(path).encode("utf-8"), digest_size=8).hexdigest()
    cache = WORK / f"resto-{key}.npz"
    if cache.exists():
        z = np.load(cache)
        return z["rest"], int(z["sr"])
    t0 = time.perf_counter()
    _voc, rest, sr = separation._run_roformer(path, config.ROFORMER_MODELS["karaoke"],
                                              lambda f: None, lambda: None)
    say(f"  RoFormer: {time.perf_counter() - t0:.1f} s")
    np.savez(cache, rest=rest.astype(np.float32), sr=sr)
    return rest, sr


def run(torch, separation, name: str, half: bool, rest: np.ndarray, sr: int, dev: str):
    model = separation._get_model(name, dev)
    ctx = torch.autocast("cuda", dtype=torch.float16) if half and dev == "cuda" else contextlib.nullcontext()
    if dev == "cuda":
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    with ctx:
        parts = separation._run_demucs(model, rest, sr, dev, lambda f: None, lambda: None,
                                       batch=separation.DEMUCS_BATCH if dev == "cuda" else 1)
    if dev == "cuda":
        torch.cuda.synchronize()
    t = time.perf_counter() - t0
    peak = torch.cuda.max_memory_allocated() / 2**30 if dev == "cuda" else 0.0
    parts = {k: np.asarray(v, dtype=np.float32) for k, v in parts.items()}
    return parts, t, peak, model.samplerate


def excerpt(parts: dict, sr: int, out: Path, tag: str) -> None:
    import soundfile as sf

    out.mkdir(parents=True, exist_ok=True)
    n = len(next(iter(parts.values())))
    a = max(0, n // 2 - 15 * sr)
    for stem, label in (("vocals", "coros"), ("other", "otros")):
        if stem in parts:
            sf.write(str(out / f"{label} - {tag}.flac"), parts[stem][a:a + 30 * sr], sr, subtype="PCM_16")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--carpeta", type=Path, required=True, help="carpeta con canciones (MP3/FLAC)")
    ap.add_argument("--max", type=int, default=3, help="canciones a probar")
    ap.add_argument("--sin-natural", action="store_true", help="no medir la variación natural")
    args = ap.parse_args()

    import torch

    from karaoke_app import config, separation

    WORK.mkdir(parents=True, exist_ok=True)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    say(f"Medición de Demucs · {time.strftime('%Y-%m-%d %H:%M')} · PyTorch {torch.__version__}")
    say(f"GPU: {torch.cuda.get_device_name(0)}" if dev == "cuda" else "¡Sin GPU! Las medidas no sirven.")
    separation.tune_torch()
    songs = songs_in(args.carpeta, args.max)
    if not songs:
        say("No hay canciones en la carpeta.")
        save_report()
        return
    totals = {v[0]: 0.0 for v in VARIANTS}
    total_secs = 0.0
    for i, path in enumerate(songs, 1):
        say(f"\n[{i}/{len(songs)}] {path.name}")
        rest, sr = instrumental(path, torch, separation, config)
        secs = len(rest) / sr
        total_secs += secs
        say(f"  Duración {secs:.0f} s")
        row = {"cancion": path.name, "segundos": secs, "variantes": {}}
        ref = None
        for tag, name, half in VARIANTS:
            try:
                parts, t, peak, out_sr = run(torch, separation, name, half, rest, sr, dev)
            except Exception as exc:  # noqa: BLE001
                say(f"  {tag}: falla ({exc})")
                row["variantes"][tag] = {"error": str(exc)}
                continue
            totals[tag] += t
            info = {"t": t, "pico_gb": peak}
            if ref is None:
                ref = parts
                say(f"  {tag}: {t:.1f} s ({t / secs:.2f} s por s) · pico GPU {peak:.1f} GB · referencia")
            else:
                dbs = {k: diff_db(ref[k], parts[k]) for k in ref if k in parts}
                info["db"] = dbs
                speed = row["variantes"][VARIANTS[0][0]]["t"] / t
                say(f"  {tag}: {t:.1f} s ({speed:.2f}x) · pico GPU {peak:.1f} GB · dB "
                    + ", ".join(f"{k} {v:.0f}" for k, v in dbs.items()))
            row["variantes"][tag] = info
            excerpt(parts, out_sr, WORK / "escuchar" / f"{i:02d} {path.stem[:40]}", tag)
        if i == 1 and not args.sin_natural and ref is not None:
            # Otra pasada de la referencia con otro sorteo del desplazamiento de Demucs
            real_apply = separation._apply_one
            try:
                separation._apply_one = lambda *a, seed=0, **k: real_apply(*a, seed=seed + 777, **k)
                parts, _t, _p, _sr = run(torch, separation, "htdemucs_ft", False, rest, sr, dev)
            finally:
                separation._apply_one = real_apply
            nat = {k: diff_db(ref[k], parts[k]) for k in ref if k in parts}
            RESULTS["natural_db"] = nat
            say("  Variación natural (ft fp32 con otro sorteo): " + ", ".join(f"{k} {v:.0f}" for k, v in nat.items())
                + " dB · por encima de esto, la diferencia es menor que la que ya hay entre dos pasadas")
        RESULTS["canciones"].append(row)
        save_report()
    say("\n== Total ==")
    base_t = totals[VARIANTS[0][0]]
    for tag, t in totals.items():
        say(f"{tag}: {t:.0f} s ({t / max(total_secs, 1):.2f} s por s de canción) · "
            f"{base_t / max(t, 1e-6):.2f}x frente a ft fp32")
    RESULTS["totales"] = totals
    say(f"\nPara escuchar: {WORK / 'escuchar'}")
    save_report()
    say(f"Informe: {REPORT}")


if __name__ == "__main__":
    main()
