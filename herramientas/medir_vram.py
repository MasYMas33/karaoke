"""Mide si los modelos de IA caben a la vez en la memoria de la GPU (0.19.2).

Uso (con el Python de la app instalada, desde la carpeta del código):
    "%LOCALAPPDATA%\\Programs\\Karaoke IA\\runtime\\python.exe" herramientas\\medir_vram.py canción1 canción2 canción3

Analiza las canciones (separar + letra) con la cola de trabajos de verdad, en una biblioteca
temporal y con tus ajustes, dos veces:
- "sin": como hasta la 0.19.1, todos los modelos se quedan cargados en la GPU.
- "con": con la protección de la 0.20.1 (gpu_memory: límite de memoria, soltar modelos, lotes más pequeños).
Mientras trabaja, cada segundo apunta la memoria de la GPU en uso (dedicada) y, cada pocos
segundos, la memoria COMPARTIDA que usa el proceso (la RAM del ordenador que el controlador de
NVIDIA usa cuando la GPU se llena: si sube de unos cientos de MB, va lento).

Solo mide enchufado a la corriente. Escribe medicion-vram.txt y medicion-vram.json aquí.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CODE = HERE.parent


def on_ac_power() -> bool | None:
    if sys.platform != "win32":
        return None

    class SPS(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                    ("BatteryLifePercent", ctypes.c_byte), ("SystemStatusFlag", ctypes.c_byte),
                    ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]

    s = SPS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return None
    return s.ACLineStatus == 1


def power_plan() -> str:
    try:
        out = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=10).stdout
        return out.strip()
    except Exception as exc:  # noqa: BLE001
        return f"? ({exc})"


def nvidia_smi() -> str:
    try:
        return subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version,memory.total,memory.used", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception as exc:  # noqa: BLE001
        return f"? ({exc})"


class SharedWatcher:
    """Lee con PowerShell la memoria de GPU dedicada y compartida de ESTE proceso (Windows)."""

    def __init__(self, pid: int):
        self.samples: list[tuple[float, float, float]] = []  # (t, dedicada GB, compartida GB)
        self.proc = None
        if sys.platform != "win32":
            return
        ps = (
            "$ErrorActionPreference='SilentlyContinue';"
            "while($true){"
            f"$d=((Get-Counter '\\GPU Process Memory(pid_{pid}_*)\\Dedicated Usage').CounterSamples|Measure-Object CookedValue -Sum).Sum;"
            f"$s=((Get-Counter '\\GPU Process Memory(pid_{pid}_*)\\Shared Usage').CounterSamples|Measure-Object CookedValue -Sum).Sum;"
            "Write-Output \"$d $s\";Start-Sleep -Milliseconds 1500}"
        )
        self.t0 = time.monotonic()
        self.proc = subprocess.Popen(["powershell", "-NoProfile", "-Command", ps], stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            try:
                d, s = (float(x or 0) for x in line.split())
            except ValueError:
                continue
            self.samples.append((time.monotonic() - self.t0, d / 2**30, s / 2**30))

    def stop(self):
        if self.proc:
            self.proc.kill()


def run_mode(mode: str, songs: list[Path], out_json: Path) -> None:
    """Un análisis completo en un proceso nuevo (los modelos empiezan sin cargar)."""
    os.environ["KARAOKE_VRAM_GUARD"] = "1" if mode == "con" else "0"
    real_settings = Path.home() / "Music" / "Karaoke IA" / "ajustes.json"
    lib_dir = Path(tempfile.mkdtemp(prefix=f"karaoke-vram-{mode}-"))
    if real_settings.exists():
        shutil.copy2(real_settings, lib_dir / "ajustes.json")
    os.environ["KARAOKE_LIBRARY"] = str(lib_dir)
    sys.path.insert(0, str(CODE))
    from karaoke_app import config

    for engine in sorted(config.DATA_DIR.glob("motor-py*")):  # el motor de IA de la app instalada
        if engine.is_dir() and str(engine) not in sys.path:
            sys.path.insert(0, str(engine))
    import torch

    from karaoke_app import gpu_memory, jobs
    from karaoke_app import library as lib

    settings = config.Settings.load()
    library = lib.Library()
    queue = jobs.JobQueue(library, settings)
    total = torch.cuda.mem_get_info()[1] / 2**30
    shared = SharedWatcher(os.getpid())
    samples: list[tuple[float, float, float, str]] = []  # (t, usada en la GPU GB, reservada PyTorch GB, trabajo)
    steps: list[dict] = []
    t0 = time.monotonic()
    ids = []
    for p in songs:
        s = library.import_file(p)
        ids.append(s.id)
        queue.enqueue_analysis(s.id)
    print(f"[{mode}] {len(ids)} canciones en cola; ajustes: separación {settings.separation_mode} + "
          f"{settings.demucs_model}, Whisper {settings.whisper_model}", flush=True)
    last_job = None
    last_print = 0.0
    while True:
        cur = queue.current_job
        free, tot = torch.cuda.mem_get_info()
        t = time.monotonic() - t0
        label = f"{cur[0]} {ids.index(cur[1]) + 1}" if cur and cur[1] in ids else "-"
        samples.append((t, (tot - free) / 2**30, torch.cuda.memory_reserved() / 2**30, label))
        if label != last_job:
            if steps:
                steps[-1]["end"] = t
            if label != "-":
                steps.append({"job": label, "start": t, "guard": dict(gpu_memory._last)})
            last_job = label
        if t - last_print > 30:
            done = sum(1 for i in ids if (library.get(i).lyrics_status in (lib.LYR_SYNCED, lib.LYR_MISSING,
                                                                           lib.LYR_ERROR, lib.LYR_TEXT)
                                          or library.get(i).status == lib.ERROR))
            print(f"[{mode}] {t / 60:.1f} min · {done}/{len(ids)} canciones · trabajo: {label} · "
                  f"GPU {(tot - free) / 2**30:.1f}/{total:.1f} GB · compartida "
                  f"{(shared.samples[-1][2] if shared.samples else 0):.2f} GB", flush=True)
            last_print = t
        if cur is None and not queue.pending_jobs():
            time.sleep(3)
            if queue.current_job is None and not queue.pending_jobs():
                break
        time.sleep(1.0)
    if steps and "end" not in steps[-1]:
        steps[-1]["end"] = time.monotonic() - t0
    shared.stop()
    queue.shutdown()
    result = {
        "mode": mode, "total_gb": total, "seconds": time.monotonic() - t0,
        "torch": torch.__version__, "gpu": torch.cuda.get_device_name(0),
        "samples": samples, "shared": shared.samples, "steps": steps,
        "songs": [{"name": library.get(i).title, "duration": library.get(i).duration,
                   "status": library.get(i).status, "lyrics": library.get(i).lyrics_status,
                   "error": library.get(i).error} for i in ids],
    }
    import transformers

    result["transformers"] = transformers.__version__
    out_json.write_text(json.dumps(result), encoding="utf-8")
    shutil.rmtree(lib_dir, ignore_errors=True)


def summarize(res: dict) -> list[str]:
    lines = [f"== {res['mode'].upper()} protección ({'0.20.1' if res['mode'] == 'con' else 'como la 0.19.1'}) ==",
             f"Total: {res['seconds'] / 60:.1f} min · GPU {res['gpu']} {res['total_gb']:.1f} GB · "
             f"torch {res['torch']} · transformers {res['transformers']}"]
    peak = max((s[1] for s in res["samples"]), default=0)
    lines.append(f"Pico de memoria usada en la GPU: {peak:.2f} GB de {res['total_gb']:.1f}")
    if res["shared"]:
        sh = max(s[2] for s in res["shared"])
        ded = max(s[1] for s in res["shared"])
        lines.append(f"Pico de este proceso: dedicada {ded:.2f} GB, COMPARTIDA (RAM) {sh:.2f} GB")
    for st in res["steps"]:
        part = [s for s in res["samples"] if st["start"] <= s[0] <= st.get("end", 1e9)]
        shp = [s for s in res["shared"] if st["start"] <= s[0] <= st.get("end", 1e9)]
        g = st.get("guard") or {}
        lines.append(
            f"  {st['job']:<12} {st.get('end', 0) - st['start']:6.1f} s · GPU máx "
            f"{max((s[1] for s in part), default=0):.2f} GB · compartida máx "
            f"{max((s[2] for s in shp), default=0):.2f} GB"
            + (f" · protección: {g.get('action')} ({g.get('free', 0) or 0:.1f} GB libres)" if g else ""))
    for s in res["songs"]:
        lines.append(f"  · {s['name']} ({s['duration'] or 0:.0f} s): pistas {s['status']}, letra {s['lyrics']}"
                     + (f" — {s['error']}" if s["error"] else ""))
    return lines


def main() -> None:
    if len(sys.argv) >= 3 and sys.argv[1] == "--modo":
        run_mode(sys.argv[2], [Path(p) for p in sys.argv[4:]], Path(sys.argv[3]))
        return
    songs = [Path(p) for p in sys.argv[1:]]
    if not songs:
        print(__doc__)
        sys.exit(1)
    ac = on_ac_power()
    if ac is False:
        print("El portátil va con batería: enchúfalo a la corriente para medir (no se ha medido nada).")
        sys.exit(2)
    lines = [f"Medición de memoria de la GPU · {time.strftime('%Y-%m-%d %H:%M')}",
             f"Corriente: {'enchufado' if ac else '?'} · {power_plan()}", f"nvidia-smi: {nvidia_smi()}",
             "Canciones: " + ", ".join(p.name for p in songs), ""]
    print("\n".join(lines), flush=True)
    results = {}
    for mode in ("sin", "con"):
        out = HERE / f"medicion-vram-{mode}.json"
        r = subprocess.run([sys.executable, __file__, "--modo", mode, str(out), *map(str, songs)])
        if r.returncode != 0 or not out.exists():
            lines.append(f"[{mode}] falló (código {r.returncode})")
            continue
        results[mode] = json.loads(out.read_text(encoding="utf-8"))
        lines += summarize(results[mode]) + [""]
        if on_ac_power() is False:
            lines.append("¡Se desenchufó durante la medición! Los tiempos no valen.")
    (HERE / "medicion-vram.txt").write_text("\n".join(lines), encoding="utf-8")
    (HERE / "medicion-vram.json").write_text(json.dumps(results), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
