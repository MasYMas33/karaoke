"""Prueba arreglos para la letra SIN tiempos (estribillos y palabras repetidas que saltan de sitio).

Uso (con el Python de la app instalada y el portátil enchufado):
    "%LOCALAPPDATA%\\Programs\\Karaoke IA\\runtime\\python.exe" herramientas\\probar_texto.py ^
        --carpeta banco-cdg

Usa las canciones UltraStar de medir_ultrastar.py (y su caché de voz separada). La IA escucha
cada voz una sola vez (se guarda en herramientas\\_medir_ultrastar\\emisiones) y después se
prueban sobre ella las variantes (la de Whisper le añade unos 15 s por canción, que se suman a su tiempo).
Informe en herramientas\\probar-texto.txt (y .json).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import medir_ultrastar as mu  # noqa: E402  (también prepara sys.path para karaoke_app)

import numpy as np  # noqa: E402

REPORT = HERE / "probar-texto.txt"  # con --alineador mms: probar-texto-mms.txt
EMIS = mu.WORK / "emisiones"
# (etiqueta, guía, ajustes)
# 04-12: «reparto» y «anclas» no mejoraron (81,5 % → 77-81 %). Se prueba lo que ya hace la app
# cuando pasa Whisper: hora aproximada de cada línea según lo que oye (lyrics_verify.place_lines)
# y luego el alineado guiado, como con un LRC.
# 04-12 11:40: con los tiempos de Whisper arreglados, guiar todo da 79,5 % (sube en 3 canciones,
# baja en 4 por estribillos emparejados con otra repetición). Ahora las líneas repetidas o poco
# reconocidas van «sueltas» (solo entre sus vecinas fiables): lyrics_verify.FIRM_*.
# 04-12 11:50: «fiables» (repetidas sueltas) empata (81,4 %): arregla Villancico pero Let It Be
# y Dani California bajan. Ahora: estribillos fiables si Whisper los oye enteros, y sueltas con
# un margen suave en su hora de Whisper (alignment.LOOSE_MARGIN) en vez de libres.
# 04-12 12:40: elegido 0,8 con estribillos + mínimo 0,3 (82,9 %), pero en JamendoLyrics empeora
# 3 de 12. Se mira si «cuánto encaja con la voz» (stats match) delata las guías que estropean:
# se imprime el encaje sin guía y con guía de cada canción.
VARIANTS = (
    ("actual", None, {}),
    ("whisper", "whisper", {}),
    ("whisper si encaja mejor", "whisper", {"GAIN": True}),  # como la app 0.20.4
    # 04-12 13:45: si turbo entiende menos del 30 %, repetir con Whisper large-v3 (más lento)
    ("+ grande si turbo <30 %", "whisper", {"GAIN": True, "BIG": True}),
)
LINES: list[str] = []
RESULTS: dict = {"canciones": []}
FIRM_DEFAULTS: dict = {}


def say(msg: str = "") -> None:
    print(msg, flush=True)
    LINES.append(msg)


def save_report() -> None:
    REPORT.write_text("\n".join(LINES) + "\n", encoding="utf-8")
    REPORT.with_suffix(".json").write_text(json.dumps(RESULTS, indent=1, default=float), encoding="utf-8")


ALIGN_MODE = "auto"


def emissions(alignment, vocals: Path, vox, lang: str):
    model = alignment.align_model_for(lang, ALIGN_MODE)  # la caché va por modelo, no por modo
    key = hashlib.blake2b(f"{vocals.resolve()}|{vocals.stat().st_size}|{lang}|{model}".encode(), digest_size=8).hexdigest()
    f = EMIS / f"{key}.npz"
    emitter = alignment.get_emitter(lang, alignment.pick_device("auto"), mode=ALIGN_MODE)
    if f.exists():
        d = np.load(f)
        return d["lp"], float(d["spf"]), emitter.vocab
    lp, spf = emitter(vox)
    EMIS.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(f, lp=lp, spf=spf)
    return lp, spf, emitter.vocab


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--carpeta", type=Path, required=True, help="carpeta con las canciones UltraStar")
    ap.add_argument("--max", type=int, default=0, help="como mucho estas canciones (0 = todas)")
    ap.add_argument("--alineador", default="auto", choices=("auto", "mms", "idioma"),
                    help="modelo de alineado (como el ajuste align_mode)")
    args = ap.parse_args()
    global ALIGN_MODE
    ALIGN_MODE = args.alineador
    if ALIGN_MODE != "auto":
        global REPORT
        REPORT = HERE / f"probar-texto-{ALIGN_MODE}.txt"

    from karaoke_app import alignment, separation

    separation.ROFORMER_OVERLAP = 2
    separation.DEMUCS_AUTOCAST = True
    from karaoke_app import lyrics_verify

    global FIRM_DEFAULTS
    FIRM_DEFAULTS = {k: getattr(lyrics_verify, k) for k in ("FIRM_RATIO", "FIRM_MIN_WORDS", "FIRM_UNIQUE", "GUIDE_MIN_SIMILARITY")}

    songs = mu.songs_in(args.carpeta)[: args.max or None]
    say(f"Letra sin tiempos · {time.strftime('%Y-%m-%d %H:%M')} · {len(songs)} canciones · "
        f"{len(VARIANTS)} variantes (% de palabras a menos de 0,3 s del UltraStar)")
    all_d = {v[0]: [] for v in VARIANTS}
    secs = {v[0]: 0.0 for v in VARIANTS}
    for i, (txt, folder) in enumerate(songs, 1):
        try:
            us = mu.parse_ultrastar(mu.read_text(txt))
            h = us["headers"]
            name = f"{h.get('ARTIST', '?')} - {h.get('TITLE', txt.stem)}"
            audio = mu.find_audio(folder, h)
            if audio is None:
                say(f"[{i}/{len(songs)}] {name}: sin audio; se salta")
                continue
            vocals = mu.separated(audio, separation)
            vox = alignment.load_vocals_16k(vocals)
            duration = len(vox) / alignment.SAMPLE_RATE
            active = alignment.vocal_activity(vox)
            lang = (mu.LANGS.get(h.get("LANGUAGE", "").strip().lower(), "")
                    or alignment.detect_language(" ".join(w for ln in us["lines"] for *_x, w in ln)) or "en")
            lp, spf, vocab = emissions(alignment, vocals, vox, lang)
        except Exception as exc:  # noqa: BLE001
            say(f"[{i}/{len(songs)}] {txt.name}: falla al preparar ({exc})")
            continue
        truth = [a for ln in us["lines"] for a, _b, _w in ln]
        heard = None
        cache = EMIS / f"{hashlib.blake2b(str(vocals.resolve()).encode(), digest_size=8).hexdigest()}-whisper-frases.pkl"
        try:
            if cache.exists():
                heard = pickle.loads(cache.read_bytes())
            else:
                t0 = time.perf_counter()
                alignment.free_memory()  # Whisper y el alineador no caben juntos en 8 GB
                heard = alignment.transcribe_vocals(vocals, lang, model="turbo")
                say(f"  Whisper: {time.perf_counter() - t0:.0f} s")
                cache.write_bytes(pickle.dumps(heard))
        except Exception as exc:  # noqa: BLE001
            say(f"  Whisper falla ({exc})")
        row = {"cancion": name, "variantes": {}}
        parts, matches = [], []
        for tag, guide, kw in VARIANTS:
            lyr = mu.to_lyrics(us["lines"], lang, with_line_times=False)
            t0 = time.perf_counter()
            try:
                if guide == "whisper":
                    if heard is None:
                        continue
                    for k, v in FIRM_DEFAULTS.items():
                        setattr(lyrics_verify, k, kw.get(k, v))
                    alignment.LOOSE_MARGIN = kw.get("LOOSE_MARGIN")
                    tr = heard
                    m = lyrics_verify.compare(lyr, tr)
                    if kw.get("BIG") and m.similarity < lyrics_verify.GUIDE_MIN_SIMILARITY:
                        big = cache.with_name(cache.name.replace("-whisper-", "-whisper-grande-"))
                        if big.exists():
                            heard_big = pickle.loads(big.read_bytes())
                        else:
                            t1 = time.perf_counter()
                            alignment.free_memory()
                            heard_big = alignment.transcribe_vocals(vocals, lang, model="large-v3")
                            big.write_bytes(pickle.dumps(heard_big))
                            say(f"  Whisper grande: {time.perf_counter() - t1:.0f} s")
                        m_big = lyrics_verify.compare(lyr, heard_big)
                        say(f"  turbo entiende {m.similarity:.0%}, grande {m_big.similarity:.0%}")
                        if m_big.similarity > m.similarity:
                            m, tr = m_big, heard_big
                    if not lyrics_verify.place_lines(lyr, tr, m, margin=kw.get("margin", 1.5)):
                        say(f"  {tag}: Whisper no coincide lo bastante; sin guía")
                st_: dict = {}
                alignment.align_lyrics(lyr, lp, spf, vocab, duration, active, audio=vox, stats=st_)
            except Exception as exc:  # noqa: BLE001
                say(f"  {tag}: falla ({exc})")
                continue
            if guide is None:
                plain = (lyr, st_.get("match", 0.0))
            elif kw.get("GAIN") and st_.get("match", 0.0) < plain[1] + alignment.GUIDE_MIN_GAIN:
                lyr = plain[0]
            matches.append(f"{st_.get('match', 0):.3f}")
            secs[tag] += time.perf_counter() - t0
            diffs = [(w.start - r) if w.start is not None else np.nan for w, r in zip(lyr.words, truth)]
            all_d[tag] += diffs
            st = mu.stats(diffs)
            row["variantes"][tag] = st
            parts.append(f"{st.get('a_menos_de_0.3s', 0):5.1f}")
        say(f"[{i:2}/{len(songs)}] {name[:40]:<40} " + " · ".join(parts) + "   encaje " + " / ".join(matches))
        RESULTS["canciones"].append(row)
        save_report()
    say("\nColumnas: " + " · ".join(v[0] for v in VARIANTS))
    say("\n== Total ==")
    RESULTS["total"] = {}
    for tag, *_x in VARIANTS:
        st = mu.stats(all_d[tag])
        RESULTS["total"][tag] = st
        d = np.abs(np.asarray([x for x in all_d[tag] if not np.isnan(x)]))
        st["mas_de_2s"] = round(float((d > 2).mean()) * 100, 1) if d.size else 0.0
        say(f"{tag:<24} {mu.fmt(st)} · >2 s {st['mas_de_2s']:.1f} % · {secs[tag]:.0f} s")
    save_report()
    say(f"Informe: {REPORT}")


if __name__ == "__main__":
    main()
