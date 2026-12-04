"""Mide RoFormer Karaoke en este PC con distintos «overlap» y tamaños de lote.

Uso (con el Python de la app instalada y el portátil enchufado):
    "%LOCALAPPDATA%\\Programs\\Karaoke IA\\runtime\\python.exe" herramientas\\medir_roformer.py ^
        --carpeta "C:\\ruta\\a\\canciones" --max 3

audio-separator pasa por defecto cada trozo de audio unas 8 veces (overlap 8) y de uno en uno
(batch 1). Se compara eso (la referencia, lo de la app) con overlap 4 y 2 y con lotes de 4.
Para cada variante: tiempo, pico de memoria de la GPU y diferencia en dB con la referencia, en
la voz y en el resto (más alto = más parecido). En la primera canción se mide también la
variación natural: la referencia otra vez, para ver si es determinista.
Deja 30 s de la voz y del resto de cada variante en herramientas\\_medir_roformer\\escuchar.
Informe en herramientas\\medicion-roformer.txt (y .json). No toca la biblioteca ni los ajustes.
"""
from __future__ import annotations

import argparse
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

WORK = HERE / "_medir_roformer"
REPORT = HERE / "medicion-roformer.txt"
AUDIO_EXT = {".mp3", ".flac", ".wav", ".ogg", ".m4a"}
# (etiqueta, overlap, batch); None = lo que ponga audio-separator por defecto (lo de la app)
VARIANTS = (("app (por defecto)", None, None), ("overlap 4", 4, 1), ("overlap 2", 2, 1),
            ("overlap 4 lote 4", 4, 4), ("overlap 2 lote 4", 2, 4))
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


def run(torch, separation, path: Path, overlap, batch):
    """separation._run_roformer tal cual, con otros mdxc_params si se piden."""
    original = separation._new_separator

    def patched(work, autocast):
        sep = original(work, autocast)
        if overlap is not None:
            params = dict(getattr(sep, "arch_specific_params", {}).get("MDXC", {}) or {})
            params.update(overlap=overlap, batch_size=batch)
            sep.arch_specific_params["MDXC"] = params
        return sep

    separation._separator_cache.clear()
    separation._new_separator = patched
    try:
        from karaoke_app import config

        sep = separation._get_separator(config.ROFORMER_MODELS["karaoke"], separation.ROFORMER_AUTOCAST,
                                        WORK)  # cargar fuera del tiempo medido
        inst = getattr(sep, "model_instance", None)  # lo que de verdad usa (por defecto, la config del modelo)
        used = {"overlap": getattr(inst, "overlap", "?"), "lote": getattr(inst, "batch_size", "?")}
        if torch.cuda.is_available():
            torch.cuda.synchronize()
            torch.cuda.reset_peak_memory_stats()
        t0 = time.perf_counter()
        voc, rest, sr = separation._run_roformer(path, config.ROFORMER_MODELS["karaoke"],
                                                 lambda f: None, lambda: None)
        if torch.cuda.is_available():
            torch.cuda.synchronize()
        t = time.perf_counter() - t0
        peak = torch.cuda.max_memory_allocated() / 2**30 if torch.cuda.is_available() else 0.0
    finally:
        separation._new_separator = original
        separation._separator_cache.clear()
    return voc.astype(np.float32), rest.astype(np.float32), sr, t, peak, used


def excerpt(voc, rest, sr, out: Path, tag: str) -> None:
    import soundfile as sf

    out.mkdir(parents=True, exist_ok=True)
    a = max(0, len(voc) // 2 - 15 * sr)
    sf.write(str(out / f"voz - {tag}.flac"), voc[a:a + 30 * sr], sr, subtype="PCM_16")
    sf.write(str(out / f"resto - {tag}.flac"), rest[a:a + 30 * sr], sr, subtype="PCM_16")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--carpeta", type=Path, required=True, help="carpeta con canciones (MP3/FLAC)")
    ap.add_argument("--max", type=int, default=3, help="canciones a probar")
    ap.add_argument("--max-segundos", type=float, default=600, help="saltar canciones más largas")
    args = ap.parse_args()

    import torch

    from karaoke_app import separation
    from karaoke_app.audio_io import read_metadata

    WORK.mkdir(parents=True, exist_ok=True)
    say(f"Medición de RoFormer · {time.strftime('%Y-%m-%d %H:%M')} · PyTorch {torch.__version__}")
    say(f"GPU: {torch.cuda.get_device_name(0)}" if torch.cuda.is_available() else "¡Sin GPU! No sirve.")
    try:
        import audio_separator

        say(f"audio-separator {getattr(audio_separator, '__version__', '?')}")
    except Exception:  # noqa: BLE001
        pass
    songs = []
    for p in sorted(p for p in args.carpeta.rglob("*") if p.suffix.lower() in AUDIO_EXT):
        try:
            dur = float(read_metadata(p).duration or 0)
        except Exception:  # noqa: BLE001
            dur = 0
        if 0 < dur <= args.max_segundos:
            songs.append(p)
        if len(songs) >= args.max:
            break
    totals = {v[0]: 0.0 for v in VARIANTS}
    for i, path in enumerate(songs, 1):
        say(f"\n[{i}/{len(songs)}] {path.name}")
        row = {"cancion": path.name, "variantes": {}}
        ref = None
        for tag, overlap, batch in VARIANTS:
            try:
                voc, rest, sr, t, peak, used = run(torch, separation, path, overlap, batch)
            except Exception as exc:  # noqa: BLE001
                say(f"  {tag}: falla ({exc})")
                row["variantes"][tag] = {"error": str(exc)}
                continue
            totals[tag] += t
            secs = len(voc) / sr
            info = {"t": t, "pico_gb": peak, "params": used}
            if ref is None:
                ref = (voc, rest, t)
                say(f"  {tag} {used}: {t:.1f} s ({t / secs:.2f} s por s) · pico GPU {peak:.1f} GB · referencia")
                if i == 1:
                    v2, r2, *_ = run(torch, separation, path, None, None)
                    nat = {"voz": diff_db(voc, v2), "resto": diff_db(rest, r2)}
                    RESULTS["natural_db"] = nat
                    say(f"  Referencia otra vez: voz {nat['voz']:.0f} dB, resto {nat['resto']:.0f} dB "
                        "(200 = idéntica)")
            else:
                info["db"] = {"voz": diff_db(ref[0], voc), "resto": diff_db(ref[1], rest)}
                say(f"  {tag}: {t:.1f} s ({ref[2] / t:.2f}x) · pico GPU {peak:.1f} GB · "
                    f"dB voz {info['db']['voz']:.0f}, resto {info['db']['resto']:.0f}")
            row["variantes"][tag] = info
            excerpt(voc, rest, sr, WORK / "escuchar" / f"{i:02d} {path.stem[:40]}", tag)
        RESULTS["canciones"].append(row)
        save_report()
    say("\n== Total ==")
    base = totals[VARIANTS[0][0]]
    for tag, t in totals.items():
        say(f"{tag}: {t:.0f} s · {base / max(t, 1e-6):.2f}x frente a la app")
    RESULTS["totales"] = totals
    say(f"\nPara escuchar: {WORK / 'escuchar'}")
    save_report()
    say(f"Informe: {REPORT}")


if __name__ == "__main__":
    main()
