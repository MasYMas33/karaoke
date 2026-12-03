"""Lee las palabras corregidas a mano en el editor de tiempos y mide cuánto se equivocaba la IA.

Uso (con el Python de la app instalada; mejor con la app cerrada y el portátil enchufado):
    "%LOCALAPPDATA%\\Programs\\Karaoke IA\\runtime\\python.exe" herramientas\\leer_correcciones.py
    (añade --sin-ia para solo contar, sin volver a alinear)

Solo lee: abre la base de datos en modo lectura y no guarda nada en la biblioteca.
Desde la 0.19.2 cada palabra corregida a mano queda marcada (`manual`) en lyrics.json, pero no
se guarda dónde la había puesto la IA. Para saberlo, se vuelve a alinear una copia de la letra
igual que «Volver a sincronizar» pero sin respetar las correcciones, y se compara.

Resultado por canción y en total: palabras corregidas, error de la IA (mediana, percentil 90,
% a más de 0,2 s), si la IA va adelantada o retrasada (sesgo con signo: positivo = la IA la
pone antes de lo que tú dijiste), y lo mismo solo para la primera palabra de cada línea.
Informe en herramientas\\correcciones.txt (y .json).
Ojo: las líneas conservan los tiempos que quedaron tras corregir, así que la IA recibe algo de
ayuda; el error real de antes de corregir puede ser algo mayor.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # el código de esta carpeta, no el de la app instalada

LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "Karaoke IA"
for engine in sorted(LOCAL.glob("motor-py*")):
    if engine.is_dir() and str(engine) not in sys.path:
        sys.path.insert(0, str(engine))

# Desde esta carpeta la app creería que no está instalada y buscaría la biblioteca aquí al lado:
# se usa la de la app instalada (Música\Karaoke IA) si existe.
_INSTALLED_LIBRARY = Path.home() / "Music" / "Karaoke IA"
if "KARAOKE_LIBRARY" not in os.environ and (_INSTALLED_LIBRARY / "karaoke.db").exists():
    os.environ["KARAOKE_LIBRARY"] = str(_INSTALLED_LIBRARY)

import numpy as np  # noqa: E402

REPORT = HERE / "correcciones.txt"
LINES: list[str] = []
RESULTS: dict = {"canciones": []}


def say(msg: str = "") -> None:
    print(msg, flush=True)
    LINES.append(msg)


def save_report() -> None:
    REPORT.write_text("\n".join(LINES) + "\n", encoding="utf-8")
    REPORT.with_suffix(".json").write_text(json.dumps(RESULTS, indent=1, default=float), encoding="utf-8")


def stats(diffs: list[float]) -> dict:
    """diffs = manual - IA (s). Positivo: la IA la puso antes."""
    if not diffs:
        return {"n": 0}
    d = np.asarray(diffs)
    a = np.abs(d)
    return {"n": len(d), "mediana_ms": float(np.median(a) * 1000), "p90_ms": float(np.percentile(a, 90) * 1000),
            "fuera_200ms": float(np.mean(a > 0.2) * 100), "sesgo_ms": float(np.median(d) * 1000)}


def fmt(s: dict) -> str:
    if not s.get("n"):
        return "sin datos"
    return (f"{s['n']} palabras · error mediana {s['mediana_ms']:.0f} ms, p90 {s['p90_ms']:.0f} ms, "
            f"{s['fuera_200ms']:.0f} % a más de 0,2 s · sesgo {s['sesgo_ms']:+.0f} ms")


def corrected_songs(config) -> list[dict]:
    db = config.DB_PATH
    if not db.exists():
        raise SystemExit(f"No encuentro la biblioteca en {db}. Indícala con: set KARAOKE_LIBRARY=<carpeta>")
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)  # as_uri: espacios y \\ de Windows
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT id, title, artist, folder, language FROM songs ORDER BY id").fetchall()
    conn.close()
    from karaoke_app.lyrics import Lyrics

    out = []
    for r in rows:
        if not r["folder"]:
            continue
        folder = config.SONGS_DIR / r["folder"]
        lyr = Lyrics.load(folder)
        if lyr is None:
            continue
        manual = sum(1 for w in lyr.words if w.manual)
        if manual:
            out.append({"id": r["id"], "name": f"{r['artist']} - {r['title']}".strip(" -"),
                        "folder": folder, "language": r["language"], "lyrics": lyr, "manual": manual})
    return out


def vocals_of(folder: Path) -> Path | None:
    from karaoke_app import stemfile

    stems = folder / "stems"
    for p in (stems / stemfile.FILE_NAME, stems / "vocals.flac"):
        if p.exists():
            return p
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sin-ia", action="store_true", help="solo contar las correcciones")
    args = ap.parse_args()

    from karaoke_app import config

    settings = {}
    try:
        settings = json.loads(config.SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    say(f"Correcciones a mano · {time.strftime('%Y-%m-%d %H:%M')} · biblioteca {config.LIBRARY_DIR}")
    songs = corrected_songs(config)
    total_words = sum(len(s["lyrics"].words) for s in songs)
    say(f"Canciones con palabras corregidas: {len(songs)} · {sum(s['manual'] for s in songs)} de "
        f"{total_words} palabras de esas canciones")
    for s in songs:
        say(f"  {s['name']}: {s['manual']} de {len(s['lyrics'].words)} palabras")
    RESULTS["resumen"] = [{"cancion": s["name"], "corregidas": s["manual"], "palabras": len(s["lyrics"].words)}
                          for s in songs]
    save_report()
    if args.sin_ia or not songs:
        return

    from karaoke_app import alignment

    all_d, first_d = [], []
    for i, s in enumerate(songs, 1):
        vocals = vocals_of(s["folder"])
        if vocals is None:
            say(f"\n[{i}/{len(songs)}] {s['name']}: sin pista de voz, se salta")
            continue
        say(f"\n[{i}/{len(songs)}] {s['name']}")
        manual_lyr = s["lyrics"]
        redo = copy.deepcopy(manual_lyr)
        for w in redo.words:
            w.manual = False
        t0 = time.perf_counter()
        try:
            backing = vocals if vocals.name.endswith(".stem.mp4") else vocals.with_name("backing.flac")
            result = alignment.synchronize(
                vocals, redo, language=s["language"] or manual_lyr.language,
                device_pref=settings.get("device", "auto"), whisper_model=settings.get("whisper_model", "turbo"),
                align_mode=settings.get("align_mode", "auto"),
                backing_path=backing if backing.exists() else None)
        except Exception as exc:  # noqa: BLE001
            say(f"  falla al alinear: {exc}")
            continue
        diffs, firsts = [], []
        for line_m, line_a in zip(manual_lyr.lines, result.lines):
            for j, (wm, wa) in enumerate(zip(line_m.words, line_a.words)):
                if wm.manual and wm.start is not None and wa.start is not None and wm.text == wa.text:
                    d = wm.start - wa.start
                    diffs.append(d)
                    if j == 0:
                        firsts.append(d)
        all_d += diffs
        first_d += firsts
        st, sf_ = stats(diffs), stats(firsts)
        say(f"  {time.perf_counter() - t0:.0f} s · {fmt(st)}")
        say(f"  primera palabra de línea: {fmt(sf_)}")
        RESULTS["canciones"].append({"cancion": s["name"], "todas": st, "primera_de_linea": sf_})
        save_report()
    say("\n== Total ==")
    RESULTS["total"] = {"todas": stats(all_d), "primera_de_linea": stats(first_d)}
    say(f"Todas: {fmt(stats(all_d))}")
    say(f"Primera palabra de línea: {fmt(stats(first_d))}")
    say("Sesgo: positivo = la IA pone la palabra antes de donde la pusiste tú; negativo = después.")
    save_report()
    say(f"Informe: {REPORT}")


if __name__ == "__main__":
    main()
