"""Mide la sincronización de la letra con canciones UltraStar (.txt + su audio original).

Uso (con el Python de la app instalada y el portátil enchufado):
    "%LOCALAPPDATA%\\Programs\\Karaoke IA\\runtime\\python.exe" herramientas\\medir_ultrastar.py ^
        --carpeta banco-cdg

El .txt de UltraStar trae, hecho a mano para ese audio, cuándo empieza cada sílaba: es la
«respuesta correcta». Para cada canción:
  1. se separa la voz como en la app 0.20.3 (RoFormer overlap 2, Demucs fp16; con caché);
  2. se le da a la app la letra de dos formas: solo el texto (como pegarla a mano) y con el
     momento de cada línea (como un LRC de LRCLIB);
  3. se compara dónde pone la app el inicio de cada palabra con el del UltraStar.
Resultado: error medio, mediana, % a menos de 0,1 y 0,3 s, sesgo (positivo = la app va tarde),
y las líneas peores de cada canción. Informe en herramientas\\medicion-ultrastar.txt (y .json).
Solo lee la carpeta del banco: no toca la biblioteca ni los ajustes.

Ojo: UltraStar guarda los tiempos en «beats» (60 / (BPM · 4) s, unos 50 ms), así que la
referencia ya tiene ±25 ms de redondeo: medianas por debajo de ~30 ms no significan nada.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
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

WORK = HERE / "_medir_ultrastar"
REPORT = HERE / "medicion-ultrastar.txt"
AUDIO_EXT = (".mp3", ".flac", ".ogg", ".wav", ".m4a")
LANGS = {"spanish": "es", "español": "es", "espanol": "es", "english": "en", "inglés": "en",
         "ingles": "en", "german": "de", "french": "fr", "italian": "it", "portuguese": "pt"}
LINES: list[str] = []
RESULTS: dict = {"canciones": []}


def say(msg: str = "") -> None:
    print(msg, flush=True)
    LINES.append(msg)


def save_report() -> None:
    REPORT.write_text("\n".join(LINES) + "\n", encoding="utf-8")
    REPORT.with_suffix(".json").write_text(json.dumps(RESULTS, indent=1, ensure_ascii=False, default=float),
                                           encoding="utf-8")


# ---- leer UltraStar ----------------------------------------------------------------------
def _num(text: str) -> float:
    return float(text.strip().replace(",", "."))


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252"):  # muchos .txt de UltraStar están en ANSI (Windows-1252)
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def parse_ultrastar(text: str) -> dict:
    """Devuelve {"headers": {...}, "lines": [[(inicio_s, fin_s, palabra), ...], ...]}.

    Las sílabas se juntan en palabras: empieza palabra nueva al empezar línea o cuando el texto
    de la sílaba empieza (o la anterior acaba) con un espacio. «~» alarga la sílaba anterior.
    """
    headers: dict[str, str] = {}
    notes: list[tuple[int, int, str]] = []  # (beat, duración, texto) con «\n» como salto de línea
    offset = 0  # #RELATIVE:YES: los beats cuentan desde el último salto de línea
    for raw in text.splitlines():
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        if line.startswith("#"):
            key, _, value = line[1:].partition(":")
            headers[key.strip().upper()] = value.strip()
            continue
        tag = line[0]
        if tag == "E":
            break
        if tag == "-":
            parts = line[1:].split()
            notes.append((0, 0, "\n"))
            if headers.get("RELATIVE", "").upper() == "YES" and parts:
                offset += int(parts[-1])
            continue
        if tag in ":*FRG":
            m = re.match(r"[:*FRG]\s*(-?\d+)\s+(\d+)\s+(-?\d+)\s?(.*)$", line)
            if m:
                notes.append((int(m.group(1)) + offset, int(m.group(2)), m.group(4)))
    bpm = _num(headers.get("BPM", "0") or "0")
    if bpm <= 0:
        raise ValueError("UltraStar sin #BPM")
    gap = _num(headers.get("GAP", "0") or "0") / 1000.0
    beat = 60.0 / (bpm * 4)
    lines: list[list[list]] = [[]]
    new_word = True
    for start, length, txt in notes:
        if txt == "\n":
            if lines[-1]:
                lines.append([])
            new_word = True
            continue
        t0, t1 = gap + start * beat, gap + (start + length) * beat
        piece = txt.replace("~", "")
        if txt.startswith(" "):
            new_word = True
        if new_word or not lines[-1]:
            if piece.strip():
                lines[-1].append([t0, t1, piece.strip()])
                new_word = False
        else:
            lines[-1][-1][1] = t1
            lines[-1][-1][2] += piece.strip()
        if txt.endswith(" "):
            new_word = True
    lines = [[(a, b, w) for a, b, w in ln if re.search(r"\w", w)] for ln in lines]
    return {"headers": headers, "lines": [ln for ln in lines if ln]}


def find_audio(folder: Path, headers: dict) -> Path | None:
    for key in ("AUDIO", "MP3"):
        name = headers.get(key)
        if name and (folder / name).exists():
            return folder / name
    found = sorted(p for p in folder.iterdir() if p.suffix.lower() in AUDIO_EXT)
    return found[0] if found else None


def songs_in(base: Path) -> list[tuple[Path, Path]]:
    out = []
    for txt in sorted(base.rglob("*.txt")):
        if txt.name.upper().startswith("LEEME"):
            continue
        head = read_text(txt)[:2000].upper()
        if "#BPM" in head and ("#MP3" in head or "#AUDIO" in head):
            out.append((txt, txt.parent))
    return out


# ---- medir -------------------------------------------------------------------------------
def to_lyrics(lines, language: str, with_line_times: bool):
    from karaoke_app.lyrics import Line, Lyrics, Word

    out = []
    for ln in lines:
        words = [Word(w) for _a, _b, w in ln]
        line = Line(" ".join(w for _a, _b, w in ln), words)
        if with_line_times:
            line.start, line.end = ln[0][0], ln[-1][1]
        out.append(line)
    return Lyrics(out, language=language, source="ultrastar")


def separated(audio: Path, separation) -> Path:
    key = hashlib.blake2b(f"{audio.resolve()}|{audio.stat().st_size}|o2fp16".encode(), digest_size=8).hexdigest()
    out = WORK / "pistas" / key
    vocals = out / "vocals.flac"
    if not vocals.exists():
        out.mkdir(parents=True, exist_ok=True)
        t0 = time.perf_counter()
        separation.separate(audio, out, mode="karaoke", fmt="flac")
        say(f"  separada en {time.perf_counter() - t0:.0f} s")
    return vocals


def stats(diffs: list[float]) -> dict:
    d = np.asarray([x for x in diffs if x is not None and not np.isnan(x)], dtype=float)
    if d.size == 0:
        return {"palabras": 0}
    a = np.abs(d)
    return {"palabras": int(d.size), "error_medio_ms": round(float(a.mean()) * 1000),
            "mediana_ms": round(float(np.median(a)) * 1000),
            "a_menos_de_0.1s": round(float((a < 0.1).mean()) * 100, 1),
            "a_menos_de_0.3s": round(float((a < 0.3).mean()) * 100, 1),
            "sesgo_ms": round(float(np.median(d)) * 1000)}


def fmt(s: dict) -> str:
    if not s.get("palabras"):
        return "sin datos"
    return (f"error medio {s['error_medio_ms']:>4} ms · mediana {s['mediana_ms']:>3} ms · "
            f"<0,1 s {s['a_menos_de_0.1s']:>5.1f} % · <0,3 s {s['a_menos_de_0.3s']:>5.1f} % · "
            f"sesgo {s['sesgo_ms']:+d} ms")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--carpeta", type=Path, required=True, help="carpeta con las canciones UltraStar")
    ap.add_argument("--max", type=int, default=0, help="como mucho estas canciones (0 = todas)")
    args = ap.parse_args()

    from karaoke_app import alignment, separation

    # Separar como la 0.20.3 aunque el código de esta carpeta sea anterior
    separation.ROFORMER_OVERLAP = 2
    separation.DEMUCS_AUTOCAST = True
    WORK.mkdir(parents=True, exist_ok=True)
    songs = songs_in(args.carpeta)
    if args.max:
        songs = songs[: args.max]
    say(f"Medición con UltraStar · {time.strftime('%Y-%m-%d %H:%M')} · {len(songs)} canciones en {args.carpeta}")
    variants = ("texto", "con líneas")
    all_d = {v: [] for v in variants}
    for i, (txt, folder) in enumerate(songs, 1):
        try:
            us = parse_ultrastar(read_text(txt))
        except Exception as exc:  # noqa: BLE001
            say(f"\n[{i}/{len(songs)}] {txt.name}: no se puede leer ({exc})")
            continue
        h = us["headers"]
        name = f"{h.get('ARTIST', '?')} - {h.get('TITLE', txt.stem)}"
        lang = LANGS.get(h.get("LANGUAGE", "").strip().lower(), "")
        audio = find_audio(folder, h)
        say(f"\n[{i}/{len(songs)}] {name} ({lang or '?'}) · {sum(len(x) for x in us['lines'])} palabras")
        if audio is None:
            say("  sin audio; se salta")
            continue
        try:
            vocals = separated(audio, separation)
            vox = alignment.load_vocals_16k(vocals)
            duration = len(vox) / alignment.SAMPLE_RATE
            active = alignment.vocal_activity(vox)
            text_lang = lang or alignment.detect_language(" ".join(w for ln in us["lines"] for *_x, w in ln)) or "en"
            emitter = alignment.get_emitter(text_lang, alignment.pick_device("auto"))
            lp, spf = emitter(vox)
        except Exception as exc:  # noqa: BLE001
            say(f"  falla al preparar la voz: {exc}")
            continue
        truth = [a for ln in us["lines"] for a, _b, _w in ln]
        row = {"cancion": name, "idioma": text_lang, "variantes": {}}
        for v in variants:
            lyr = to_lyrics(us["lines"], text_lang, with_line_times=(v == "con líneas"))
            t0 = time.perf_counter()
            alignment.align_lyrics(lyr, lp, spf, emitter.vocab, duration, active, audio=vox)
            t = time.perf_counter() - t0
            got = [w.start for w in lyr.words]
            diffs = [(g - r) if g is not None else np.nan for g, r in zip(got, truth)]
            all_d[v] += diffs
            st = stats(diffs)
            st["segundos"] = round(t, 1)
            row["variantes"][v] = st
            say(f"  {v:<10} {fmt(st)}")
            if v == "texto":  # las 3 líneas peores, para escucharlas
                k = 0
                worst = []
                for li, ln in enumerate(us["lines"]):
                    e = [abs(x) for x in diffs[k:k + len(ln)] if not np.isnan(x)]
                    k += len(ln)
                    if e:
                        worst.append((float(np.median(e)), li, ln))
                for med, li, ln in sorted(worst, reverse=True)[:3]:
                    if med >= 0.3:
                        say(f"     línea {li + 1} ({ln[0][0]:.1f} s) va {med:.1f} s mal: "
                            f"«{' '.join(w for *_x, w in ln)[:60]}»")
        RESULTS["canciones"].append(row)
        save_report()
    say("\n== Total (inicio de cada palabra frente al UltraStar) ==")
    RESULTS["total"] = {}
    for v in variants:
        st = stats(all_d[v])
        RESULTS["total"][v] = st
        say(f"{v:<10} {fmt(st)}")
    say("Sesgo: positivo = la app pone la palabra más tarde que el UltraStar; negativo = antes.")
    save_report()
    say(f"Informe: {REPORT}")


if __name__ == "__main__":
    main()
