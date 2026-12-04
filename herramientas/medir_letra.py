"""Banco de pruebas de la letra: mide en este PC la 0.16 frente a la 0.17 con varias canciones.

Uso (con el Python de la app instalada; mejor con el portátil enchufado):
    "%LOCALAPPDATA%\\Programs\\Karaoke IA\\runtime\\python.exe" herramientas\\medir_letra.py ^
        --carpeta "C:\\ruta\\a\\canciones" --max 8 --jamendo 12

Dos pruebas (se puede hacer una sola):

1. --jamendo N: descarga JamendoLyrics (canciones con licencia libre cuyos tiempos palabra a
   palabra midió una persona) y, con N canciones en español e inglés, compara con la verdad:
   - error medio al empezar cada palabra (ms) y % de palabras a menos de 0,1 y 0,3 s;
   - con la letra sin tiempos, con un LRC exacto, con un LRC impreciso (±1 s al azar) y con
     un LRC desplazado 2,5 s (otra edición de la canción);
   - si elegir la letra con el alineador acierta frente a letras de otras canciones, y qué
     puntuación sacan unas y otras (para fijar alignment.AUDIO_MATCH_MIN).
2. --carpeta: canciones de verdad sin tiempos de referencia. Para cada una se buscan letras en
   internet y se compara la 0.16 (Whisper elige la letra) con la 0.17 (la elige el alineador):
   cuánto tarda cada una, si eligen la misma, la confianza y cuántas líneas habría que revisar.

Las pistas separadas se guardan en herramientas\\_medir_letra para no repetirlas.
Escribe el informe en herramientas\\medicion-letra.txt.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import io
import json
import os
import random
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # el código de esta carpeta, no el de la app instalada

LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "Karaoke IA"
for engine in sorted(LOCAL.glob("motor-py*")):
    if engine.is_dir() and str(engine) not in sys.path:
        sys.path.insert(0, str(engine))

import numpy as np  # noqa: E402

WORK = HERE / "_medir_letra"
REPORT = HERE / "medicion-letra.txt"
ALIGN_MODE = "auto"
JAMENDO_ZIP = "https://codeload.github.com/f90/jamendolyrics/zip/refs/heads/master"
JAMENDO_MEDIA = "https://media.githubusercontent.com/media/f90/jamendolyrics/master/"
AUDIO_EXT = {".mp3", ".flac", ".wav", ".ogg", ".m4a"}
LINES: list[str] = []
RESULTS: dict = {}
ONLY_PICK = False  # --solo-elegir: en Jamendo, solo la prueba de elegir la letra
FAST = 0  # --rapida N: separar con RoFormer overlap N y Demucs en fp16


def say(msg: str = "") -> None:
    print(msg, flush=True)
    LINES.append(msg)


def save_report() -> None:
    REPORT.write_text("\n".join(LINES) + "\n\n" + json.dumps(RESULTS, indent=1, ensure_ascii=False),
                      encoding="utf-8")


# ---- separar (con caché) --------------------------------------------------------------
def separated(audio: Path, mode: str) -> tuple[Path, Path | None]:
    """(voz, coros) de la canción, separándola la primera vez."""
    from karaoke_app import separation

    extra = f"|rapida{FAST}" if FAST else ''  # sin --rapida, la misma caché que las mediciones de antes
    h = hashlib.blake2b(f"{audio.resolve()}|{audio.stat().st_size}|{mode}{extra}".encode(), digest_size=8).hexdigest()
    out = WORK / "pistas" / h
    vocals, backing = out / "vocals.flac", out / "backing.flac"
    if not vocals.exists():
        out.mkdir(parents=True, exist_ok=True)
        t0 = time.perf_counter()
        separation.separate(audio, out, mode=mode, fmt="flac")
        say(f"    separada en {time.perf_counter() - t0:.0f} s")
    return vocals, (backing if backing.exists() else None)


# ---- medidas -----------------------------------------------------------------------------
def onset_errors(words, truth: list[float]) -> np.ndarray:
    got = [w.start if w.start is not None else np.nan for w in words]
    n = min(len(got), len(truth))
    return np.abs(np.array(got[:n], dtype=float) - np.array(truth[:n], dtype=float))


def summary(errs: list[np.ndarray]) -> dict:
    e = np.concatenate(errs) if errs else np.zeros(0)
    e = e[~np.isnan(e)]
    if e.size == 0:
        return {"palabras": 0}
    return {"palabras": int(e.size), "error_medio_ms": round(float(e.mean()) * 1000),
            "mediana_ms": round(float(np.median(e)) * 1000),
            "a_menos_de_0.1s": round(float((e < 0.1).mean()) * 100, 1),
            "a_menos_de_0.3s": round(float((e < 0.3).mean()) * 100, 1)}


def fmt(s: dict) -> str:
    if not s.get("palabras"):
        return "sin datos"
    return (f"error medio {s['error_medio_ms']:>4} ms · mediana {s['mediana_ms']:>4} ms · "
            f"<0,1 s {s['a_menos_de_0.1s']:>5.1f} % · <0,3 s {s['a_menos_de_0.3s']:>5.1f} %")


# ---- JamendoLyrics --------------------------------------------------------------------
def fetch(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "karaoke-ia-medicion"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    return dest


def jamendo_dir() -> Path:
    root = WORK / "jamendolyrics"
    if not any(root.glob("*/annotations")):
        say("Descargando JamendoLyrics…")
        data = io.BytesIO()
        req = urllib.request.Request(JAMENDO_ZIP, headers={"User-Agent": "karaoke-ia-medicion"})
        with urllib.request.urlopen(req, timeout=300) as r:
            data.write(r.read())
        zipfile.ZipFile(data).extractall(root)
    return next(p for p in root.iterdir() if p.is_dir())


def real_audio(base: Path, path: Path) -> Path | None:
    """El mp3 de la canción; si en el zip solo hay el puntero de Git LFS, se descarga aparte."""
    if not path.exists():
        return None
    if path.stat().st_size > 10_000:
        return path
    head = path.read_bytes()[:200]
    if b"git-lfs" not in head:
        return None
    rel = path.relative_to(base).as_posix()
    full = WORK / "jamendo-audio" / rel
    if not full.exists() or full.stat().st_size < 10_000:
        fetch(JAMENDO_MEDIA + urllib.request.quote(rel), full)
    return full


def read_rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def jamendo_songs(base: Path) -> list[dict]:
    """Canciones con su idioma, audio, letra por líneas y el inicio real de cada palabra."""
    from karaoke_app.lyrics import Line, Lyrics, Word

    meta = {}
    index = next(iter(base.glob("JamendoLyrics*.csv")), None)
    if index:
        for row in read_rows(index):
            key = Path(row.get("Filepath") or row.get("filepath") or "").stem
            meta[key] = row
    songs = []
    for words_csv in sorted(base.glob("annotations/words/*.csv")):
        name = words_csv.stem
        rows = read_rows(words_csv)
        col = next((c for c in rows[0] if "start" in c.lower()), None) if rows else None
        if col is None:
            continue
        truth = [float(r[col]) for r in rows]
        text_col = next((c for c in rows[0] if c.lower() in ("word", "words", "text", "lyrics")), None)
        lines_csv = base / "annotations" / "lines" / f"{name}.csv"
        lines: list[Line] = []
        if lines_csv.exists():
            for r in read_rows(lines_csv):
                tcol = next((c for c in r if "lyric" in c.lower() or c.lower() in ("line", "text")), None)
                scol = next((c for c in r if "start" in c.lower()), None)
                if tcol and r[tcol].strip():
                    lines.append(Line(r[tcol].strip(), [Word(w) for w in r[tcol].split()],
                                      start=float(r[scol]) if scol else None))
        if sum(len(l.words) for l in lines) != len(truth):
            # Sin líneas que cuadren: las palabras de la anotación (o del .words.txt), de 8 en 8
            if text_col:
                ws = [r[text_col] for r in rows]
            else:
                wf = base / "lyrics" / f"{name}.words.txt"
                ws = wf.read_text(encoding="utf-8").split() if wf.exists() else []
            if len(ws) != len(truth):
                continue
            lines = []
            for i in range(0, len(ws), 8):
                lines.append(Line(" ".join(ws[i:i + 8]), [Word(w) for w in ws[i:i + 8]], start=truth[i]))
        audio = None
        for d in ("mp3", "audio", "."):
            for ext in AUDIO_EXT:
                cand = base / d / f"{name}{ext}"
                if cand.exists():
                    audio = cand
                    break
            if audio:
                break
        if audio is None:
            continue
        lang = (meta.get(name, {}).get("Language") or meta.get(name, {}).get("language") or "").lower()
        lang = {"english": "en", "spanish": "es", "german": "de", "french": "fr"}.get(lang, lang[:2])
        songs.append({"name": name, "audio": audio, "lang": lang, "truth": truth,
                      "lyrics": Lyrics(lines, lang, "jamendo")})
    return songs


def lrc_variant(lyr, kind: str, rng: random.Random):
    out = copy.deepcopy(lyr)
    for line in out.lines:
        for w in line.words:
            w.start = w.end = w.score = None
    if kind == "texto":
        for line in out.lines:
            line.start = line.end = None
        return out
    for line in out.lines:
        line.end = None
        if line.start is None:
            continue
        if kind == "lrc impreciso":
            line.start = max(0.0, line.start + max(-3.0, min(3.0, rng.gauss(0.0, 1.0))))
        elif kind == "lrc desplazado":
            line.start = line.start + 2.5
        line.start = round(line.start, 2)
    return out


def run_jamendo(n: int, mode: str, device: str) -> None:
    from karaoke_app import alignment

    base = jamendo_dir()
    songs = jamendo_songs(base)
    say(f"JamendoLyrics: {len(songs)} canciones con tiempos por palabra en {base.name}")
    if not songs:
        say("  No se encontró el formato esperado; se omite esta prueba.")
        return
    rng = random.Random(1234)
    by_lang: dict[str, list] = {}
    for s in songs:
        by_lang.setdefault(s["lang"], []).append(s)
    picked = []
    for lang in ("es", "en"):
        group = by_lang.get(lang, [])
        rng.shuffle(group)
        picked += group[: max(1, n // 2)]
    if not picked:
        picked = songs[:n]
    variants = [] if ONLY_PICK else ["texto", "texto + whisper", "lrc exacto", "lrc impreciso", "lrc desplazado"]
    methods = ["0.16", "0.17 sin seguir la voz", "0.17"]
    errs = {(v, m): [] for v in variants for m in methods}
    times = {m: 0.0 for m in methods}
    right_scores, wrong_scores, picks_ok = [], [], 0
    for si, song in enumerate(picked):
        say(f"\n[{si + 1}/{len(picked)}] {song['name']} ({song['lang']})")
        audio_path = real_audio(base, song["audio"])
        if audio_path is None:
            say("    sin audio; se omite")
            continue
        vocals, backing = separated(audio_path, mode)
        lang = song["lang"] or "en"
        emitter = alignment.get_emitter(lang, alignment.pick_device(device), mode=ALIGN_MODE)
        audio = alignment.load_vocals_16k(vocals)
        duration = len(audio) / alignment.SAMPLE_RATE
        active = alignment.vocal_activity(audio)
        lp, spf = emitter(audio)
        heard = None
        if "texto + whisper" in variants:  # 0.20.4: como la app con una letra sin tiempos
            from karaoke_app import lyrics_verify

            alignment.free_memory()
            heard = alignment.transcribe_vocals(vocals, lang, device, model="turbo")
        song_rng = random.Random(si)
        for v in variants:
            base_lyr = lrc_variant(song["lyrics"], "texto" if v == "texto + whisper" else v, song_rng)
            if v == "texto + whisper":
                m_ = lyrics_verify.compare(base_lyr, heard)
                placed = lyrics_verify.place_lines(base_lyr, heard, m_)
                say(f"    Whisper reconoce {m_.similarity:.0%} de la letra{'' if placed else ' (no guía)'}")
            for m in methods:
                lyr = copy.deepcopy(base_lyr)
                lyr.language = lang
                t0 = time.perf_counter()
                if m == "0.16":
                    alignment.align_lyrics(lyr, lp, spf, emitter.vocab, duration, active, guided=False)
                elif m == "0.17 sin seguir la voz":
                    alignment.align_lyrics(lyr, lp, spf, emitter.vocab, duration, active)
                else:
                    st_: dict = {}
                    alignment.align_lyrics(lyr, lp, spf, emitter.vocab, duration, active, audio=audio, stats=st_)
                    if v.startswith("texto"):
                        say(f"    encaje con la voz ({v}): {st_.get('match', 0):.3f}")
                times[m] += time.perf_counter() - t0
                errs[(v, m)].append(onset_errors(lyr.words, song["truth"]))
                if m == "0.17" and v == "texto":
                    plain = (errs[(v, m)][-1], st_.get("match", 0.0))
                if m == "0.17" and v == "texto + whisper":  # 0.20.4: la guía solo si encaja mejor
                    keep = st_.get("match", 0.0) >= plain[1] + alignment.GUIDE_MIN_GAIN
                    errs.setdefault(("texto + whisper si encaja", m), []).append(
                        errs[(v, m)][-1] if keep else plain[0])
            say(f"    {v:<15} " + " | ".join(f"{m}: {fmt(summary([errs[(v, m)][-1]]))}" for m in methods))
        # Elegir la letra: la buena frente a la de otras 3 canciones del mismo idioma
        others = [s for s in songs if s is not song and s["lang"] == song["lang"]]
        rng.shuffle(others)
        cands = [lrc_variant(song["lyrics"], "lrc exacto", rng)] + \
                [lrc_variant(o["lyrics"], "lrc exacto", rng) for o in others[:3]]
        scores, raws = [], []
        for c in cands:
            st: dict = {}
            c.language = lang
            alignment.align_lyrics(c, lp, spf, emitter.vocab, duration, active, stats=st)
            scores.append(st.get("match", 0.0))
            raws.append({"fit": st.get("fit"), "good_words": st.get("good_words")})
        right_scores.append(scores[0])
        wrong_scores += scores[1:]
        # Empate = fallo (la buena va primera y argmax la elegiría siempre)
        picks_ok += int(scores[0] > max(scores[1:], default=-1))
        RESULTS.setdefault("elegir_crudo", []).append({"cancion": song["name"], "buena": raws[0], "otras": raws[1:]})
        say(f"    elegir letra: buena {scores[0]:.2f} · otras {', '.join(f'{x:.2f}' for x in scores[1:])}")
        say(f"      crudo: buena {raws[0]} · otras {raws[1:]}")
    say("\nRESUMEN JamendoLyrics (inicio de cada palabra frente a lo medido a mano)")
    if ("texto + whisper si encaja", "0.17") in errs:
        say(f"  texto + whisper si encaja (0.17, como la app 0.20.4): "
            f"{fmt(summary(errs[('texto + whisper si encaja', '0.17')]))}")
    for v in variants:
        say(f"  {v}")
        for m in methods:
            s = summary(errs[(v, m)])
            RESULTS.setdefault("jamendo", {}).setdefault(v, {})[m] = s
            say(f"    {m:<24} {fmt(s)}")
    if not ONLY_PICK:
        say("  tiempo de colocar las palabras (todas las canciones y variantes): " +
            ", ".join(f"{m} {t:.1f} s" for m, t in times.items()))
    if right_scores:
        say(f"  elegir letra: acierta {picks_ok}/{len(right_scores)}; puntuación buena "
            f"mín {min(right_scores):.2f} / media {np.mean(right_scores):.2f}; otras "
            f"máx {max(wrong_scores, default=0):.2f} / media {np.mean(wrong_scores) if wrong_scores else 0:.2f}"
            f" (umbral actual {alignment.AUDIO_MATCH_MIN})")
        RESULTS.setdefault("jamendo", {})["elegir"] = {
            "aciertos": picks_ok, "canciones": len(right_scores),
            "buenas": [round(x, 3) for x in right_scores], "otras": [round(x, 3) for x in wrong_scores]}
    save_report()


# ---- canciones de una carpeta (sin referencia) -----------------------------------------
def run_folder(folder: Path, n: int, mode: str, device: str, whisper_model: str) -> None:
    from karaoke_app import alignment, lyrics_search, lyrics_verify
    from karaoke_app.audio_io import read_metadata
    from karaoke_app.lyrics import detect_language, from_text, parse_lrc

    files = sorted(p for p in folder.rglob("*") if p.suffix.lower() in AUDIO_EXT)
    rng = random.Random(42)
    rng.shuffle(files)
    say(f"\nCarpeta {folder}: {len(files)} canciones; se prueban hasta {n} con letra en internet")
    done = 0
    rows = []
    for path in files:
        if done >= n:
            break
        meta = read_metadata(path)
        try:
            found = lyrics_search.candidates(meta.title, meta.artist, meta.album, meta.duration)
        except Exception as exc:  # noqa: BLE001
            say(f"  {path.name}: búsqueda falló ({exc})")
            continue
        cands = [parse_lrc(r.synced, source=r.source) if r.synced else from_text(r.plain, source=r.source)
                 for r in found]
        cands = [c for c in cands if c.words]
        if not cands:
            continue
        done += 1
        say(f"\n[{done}/{n}] {meta.artist} – {meta.title} ({len(cands)} letra(s) en internet)")
        vocals, backing = separated(path, mode)
        # Los modelos se cargan antes de cronometrar (en la app se quedan cargados entre canciones)
        lang_guess = max(cands, key=lambda c: len(c.words))
        lang_guess = lang_guess.language or detect_language(lang_guess.text) or "es"
        alignment.get_transcriber(alignment.pick_device(device), model=whisper_model)
        alignment.get_emitter(lang_guess, alignment.pick_device(device))
        # 0.16: Whisper escucha la voz y elige; luego cada línea en su ventana
        t0 = time.perf_counter()
        tr = alignment.transcribe_vocals(vocals, "", device, whisper_model)
        idx, m = lyrics_verify.choose(cands, tr)
        old = copy.deepcopy(cands[idx])
        old.language = old.language or tr.language
        if old.has_line_times():
            off = lyrics_verify.line_offset(old, tr, m)
            if off:
                lyrics_verify.shift_lines(old, off)
        else:
            lyrics_verify.place_lines(old, tr, m)
        emitter = alignment.get_emitter(old.language or "es", alignment.pick_device(device))
        audio = alignment.load_vocals_16k(vocals)
        duration = len(audio) / alignment.SAMPLE_RATE
        active = alignment.vocal_activity(audio)
        lp, spf = emitter(audio)
        alignment.align_lyrics(old, lp, spf, emitter.vocab, duration, active, guided=False)
        t_old = time.perf_counter() - t0
        alignment._emission_cache.clear()  # que la 0.17 analice la voz por su cuenta
        # 0.17: el alineador escucha la voz una vez y elige; Whisper solo si ninguna encaja
        t0 = time.perf_counter()
        choice = alignment.choose_and_sync(cands, vocals, "", device, backing_path=backing)
        new = choice.lyrics
        whisper_needed = choice.lyrics is None or choice.match < alignment.AUDIO_MATCH_MIN
        t_new = time.perf_counter() - t0
        if new is None:
            say("    0.17: sin modelo de alineado para este idioma")
            continue

        def conf(l):
            v = [w.score for w in l.words if w.score is not None]
            return float(np.mean(v)) if v else 0.0

        same = choice.index == idx
        diffs = []
        if same:
            diffs = [abs(a.start - b.start) for a, b in zip(old.words, new.words)
                     if a.start is not None and b.start is not None]
        print_fits = ", ".join(f"{f['fit']:+.2f}/{f['good_words']:.0%}" for f in choice.fits)
        say(f"    elegir: Whisper eligió la {idx + 1}ª (parecido {m.similarity:.2f}); 0.17 la {choice.index + 1}ª · "
            f"encaje crudo/palabras que se oyen: {print_fits}")
        row = {
            "cancion": f"{meta.artist} – {meta.title}", "letras": len(cands),
            "t_0.16_s": round(t_old, 1), "t_0.17_s": round(t_new, 1),
            "misma_letra": same, "parecido_whisper": round(m.similarity, 2) if m else None,
            "encaje_0.17": choice.match, "encajes": choice.matches, "crudo": choice.fits,
            "whisper_parecidos": [round(lyrics_verify.compare(c, tr).similarity, 2) for c in cands],
            "haria_falta_whisper": whisper_needed,
            "confianza_0.16": round(conf(old), 3), "confianza_0.17": round(conf(new), 3),
            "revisar_0.16": len(alignment.review_lines(old, active)),
            "revisar_0.17": len(alignment.review_lines(new, active)),
            "lineas": len(new.lines),
            "inicios_distintos_>0.3s_%": round(100 * float(np.mean(np.array(diffs) > 0.3)), 1) if diffs else None,
        }
        rows.append(row)
        say(f"    0.16 {t_old:5.1f} s · 0.17 {t_new:5.1f} s · misma letra: {'sí' if same else 'NO'} · "
            f"encaje {choice.match:.2f}{' (haría falta Whisper)' if whisper_needed else ''} · "
            f"líneas a revisar {row['revisar_0.16']} → {row['revisar_0.17']} de {row['lineas']}")
        RESULTS["carpeta"] = rows
        save_report()
    if rows:
        say("\nRESUMEN carpeta")
        say(f"  tiempo medio de la letra: 0.16 {np.mean([r['t_0.16_s'] for r in rows]):.1f} s · "
            f"0.17 {np.mean([r['t_0.17_s'] for r in rows]):.1f} s")
        say(f"  eligen la misma letra: {sum(r['misma_letra'] for r in rows)}/{len(rows)}; "
            f"haría falta Whisper en {sum(r['haria_falta_whisper'] for r in rows)}")
        say(f"  líneas a revisar: 0.16 {sum(r['revisar_0.16'] for r in rows)} · "
            f"0.17 {sum(r['revisar_0.17'] for r in rows)} (de {sum(r['lineas'] for r in rows)})")
    save_report()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--carpeta", type=Path, help="carpeta con canciones (MP3/FLAC)")
    ap.add_argument("--max", type=int, default=8, help="canciones de la carpeta a probar")
    ap.add_argument("--jamendo", type=int, default=0, help="canciones de JamendoLyrics a probar")
    ap.add_argument("--modo", default="", help="modo de separación (por defecto, el de tus ajustes)")
    ap.add_argument("--whisper", default="", help="turbo | large-v3 (por defecto, el de tus ajustes)")
    ap.add_argument("--rapida", type=int, default=0, metavar="OVERLAP",
                    help="separar con RoFormer con este overlap (2 o 4) y Demucs fp16 (informe aparte)")
    ap.add_argument("--alineador", default="auto", choices=("auto", "mms", "idioma"),
                    help="modelo de alineado en la prueba de Jamendo (como el ajuste align_mode)")
    ap.add_argument("--solo-elegir", action="store_true", help="en Jamendo, solo la prueba de elegir letra")
    args = ap.parse_args()
    global ONLY_PICK, FAST, REPORT, ALIGN_MODE
    ONLY_PICK = args.solo_elegir
    ALIGN_MODE = args.alineador
    if args.rapida:
        from karaoke_app import separation

        FAST = args.rapida
        separation.ROFORMER_OVERLAP = args.rapida
        separation.DEMUCS_AUTOCAST = True
        REPORT = HERE / f"medicion-letra-overlap{args.rapida}.txt"
    if ALIGN_MODE != "auto":
        REPORT = REPORT.with_name(REPORT.stem + f"-{ALIGN_MODE}.txt")
    if not args.carpeta and not args.jamendo:
        ap.error("indica --carpeta y/o --jamendo")
    from karaoke_app import config

    try:
        st = config.Settings.load()
    except Exception:  # noqa: BLE001
        st = config.Settings()
    mode = args.modo or st.separation_mode
    whisper = args.whisper or st.whisper_model
    WORK.mkdir(parents=True, exist_ok=True)
    say(f"Medición de la letra · {time.strftime('%Y-%m-%d %H:%M')} · separación «{mode}» · Whisper {whisper}")
    try:
        import torch

        if torch.cuda.is_available():
            say(f"GPU: {torch.cuda.get_device_name(0)}")
    except ImportError:
        pass
    if args.jamendo:
        run_jamendo(args.jamendo, mode, st.device)
    if args.carpeta:
        run_folder(args.carpeta, args.max, mode, st.device, whisper)
    say(f"\nInforme en {REPORT}")
    save_report()


if __name__ == "__main__":
    main()
