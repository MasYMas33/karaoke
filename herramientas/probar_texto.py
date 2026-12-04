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
import copy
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
# 04-12 14:20: Whisper large-v3 cuando turbo entiende <30 % no cambia nada (83,2 %) y tarda 200 s más.
# Ahora: el comodín (STAR_PENALTY), lo que cuesta que la voz suene a algo que no está en la letra.
# Se fijó en la 0.11 con LRC; sin tiempos quizá deja que una línea se vaya a otra repetición.
# «STAR»: comodín; «BEST»: el comodín que más encaje con la voz en cada canción (variantes con STAR).
# 04-12 15:00: el comodín no ayuda (0,5: 82,8 %; 2: 82,7 %; 3: 81,9 %; el de más encaje: 82,2 %).
# Pero con la guía de Whisper, align_lyrics «corrige» un desfase de +1,7 a +2,7 s en 11 canciones:
# place_lines pone cada línea 1,5 s antes de lo que oye Whisper y _guided_offset lo toma por un LRC
# desplazado. «NOOFFSET»: sin esa corrección.
# 04-12 15:00: el comodín no ayuda (0,5: 82,8 %; 2: 82,7 %; 3: 81,9 %; el de más encaje: 82,2 %).
# Sin la «corrección» de desfase de la guía de Whisper: igual (83,2 %) y más rápido; ya en la app.
# 04-12 15:10: ¿cuánto falta por colocar mal las líneas y cuánto por el oído de la IA? «techo»: la
# app recibe la hora real de cada línea (UltraStar). Lo que falla con ella es del oído (entrenar).
# Las líneas a más de 2 s de su sitio (como la app) se listan en probar-texto-lineas.txt.
# 04-12 15:20: techo 85,4 % y >2 s 4,7 % (app 83,2 % / 12,4 %). Los errores >2 s son bloques de
# líneas con confianza ~0 desplazados 3-40 s. «SPREAD»: repartirlos por la voz entre sus vecinas
# bien oídas (alignment.spread_lost_lines, umbral de confianza de línea).
# 04-12 15:40: repartir solo las de confianza <0,10/0,20 apenas toca líneas (Bohemian 20, resto 0-3)
# y no mejora (>2 s 12,4 → 12,3 %): los bloques desplazados sí «suenan» a algo. Muchos están
# apiñados (la intro de Bohemian: 27 palabras en 4 s mientras el comodín se come 20 s de voz).
# «RATE»: también se reparten las líneas con más de N palabras por segundo.
VARIANTS = (
    ("actual", None, {}),
    ("whisper si encaja mejor", "whisper", {"GAIN": True}),  # como la app 0.20.4
    ("+ repartir apiñadas >4/s", "whisper", {"GAIN": True, "SPREAD": 0.10, "RATE": 4.0}),
    ("+ repartir apiñadas >6/s", "whisper", {"GAIN": True, "SPREAD": 0.10, "RATE": 6.0}),
    ("techo: con hora de línea", "lineas", {}),
)
LINES: list[str] = []
RESULTS: dict = {"canciones": []}
FIRM_DEFAULTS: dict = {}
JUMPS: list[str] = []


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
        plains: dict = {}  # comodín -> (letra sin guía, encaje)
        for tag, guide, kw in VARIANTS:
            lyr = mu.to_lyrics(us["lines"], lang, with_line_times=guide == "lineas")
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
                    lyr.whisper_guided = lyrics_verify.place_lines(lyr, tr, m, margin=kw.get("margin", 1.5))
                    if not lyr.whisper_guided:
                        say(f"  {tag}: Whisper no coincide lo bastante; sin guía")
                st_: dict = {}
                star = kw.get("STAR", alignment.STAR_PENALTY)
                if kw.get("BEST"):
                    lyr, m_ = max(plains.values(), key=lambda x: x[1])
                    st_["match"] = m_
                else:
                    alignment.align_lyrics(lyr, lp, spf, vocab, duration, active, audio=vox, stats=st_,
                                           star_penalty=star)
            except Exception as exc:  # noqa: BLE001
                say(f"  {tag}: falla ({exc})")
                continue
            if guide is None and not kw.get("BEST"):
                plains[star] = (lyr, st_.get("match", 0.0))
            elif kw.get("GAIN") and st_.get("match", 0.0) < plains[star][1] + alignment.GUIDE_MIN_GAIN:
                lyr = plains[star][0]
            if kw.get("SPREAD"):
                lyr = copy.deepcopy(lyr)
                n_ = alignment.spread_lost_lines(lyr, active, conf_max=kw["SPREAD"], rate_max=kw.get("RATE"))
                say(f"  {tag}: {n_} líneas repartidas")
            matches.append(f"{st_.get('match', 0):.3f}")
            secs[tag] += time.perf_counter() - t0
            diffs = [(w.start - r) if w.start is not None else np.nan for w, r in zip(lyr.words, truth)]
            all_d[tag] += diffs
            st = mu.stats(diffs)
            row["variantes"][tag] = st
            parts.append(f"{st.get('a_menos_de_0.3s', 0):5.1f}")
            if kw.get("GAIN") and not kw.get("SPREAD"):  # líneas de la app a más de 2 s: ¿salto de línea o palabras sueltas?
                k = 0
                for li, ln in enumerate(us["lines"]):
                    d = diffs[k:k + len(ln)]
                    k += len(ln)
                    bad = [x for x in d if not np.isnan(x) and abs(x) > 2]
                    if bad:
                        JUMPS.append(f"{name[:30]:<30} línea {li + 1:3} a {ln[0][0]:6.1f} s · "
                                     f"{len(bad)}/{len(ln)} palabras · {np.median(bad):+7.1f} s · "
                                     + " ".join(w for *_x, w in ln)[:50])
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
    REPORT.with_name(REPORT.stem + "-lineas.txt").write_text("\n".join(JUMPS) + "\n", encoding="utf-8")
    say(f"Informe: {REPORT} (y {REPORT.stem}-lineas.txt)")


if __name__ == "__main__":
    main()
