"""Diagnóstico: ¿los tiempos de Whisper (caché de probar_texto.py) van desplazados?

Uso: python herramientas\\diag_whisper.py --carpeta banco-cdg
Para cada canción compara la hora que Whisper da a cada palabra reconocida con la del UltraStar:
mediana de la diferencia, % a menos de 2 s, y la mediana por tramos de 30 s (si salta de un
tramo a otro, el fallo está al juntar los trozos de 30 s de Whisper). Solo cifras, sin letras.
"""
from __future__ import annotations

import argparse
import hashlib
import pickle
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import medir_ultrastar as mu  # noqa: E402

import numpy as np  # noqa: E402

EMIS = mu.WORK / "emisiones"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--carpeta", type=Path, required=True)
    args = ap.parse_args()
    from karaoke_app import lyrics_verify

    try:
        import transformers
        print("transformers", transformers.__version__)
    except Exception:  # noqa: BLE001
        pass
    for txt, folder in mu.songs_in(args.carpeta):
        us = mu.parse_ultrastar(mu.read_text(txt))
        h = us["headers"]
        name = f"{h.get('ARTIST', '?')} - {h.get('TITLE', txt.stem)}"[:40]
        audio = mu.find_audio(folder, h)
        if audio is None:
            continue
        key = hashlib.blake2b(f"{audio.resolve()}|{audio.stat().st_size}|o2fp16".encode(), digest_size=8).hexdigest()
        vocals = mu.WORK / "pistas" / key / "vocals.flac"
        cache = EMIS / f"{hashlib.blake2b(str(vocals.resolve()).encode(), digest_size=8).hexdigest()}-whisper-frases.pkl"
        if not cache.exists():
            print(f"{name}: sin caché de Whisper")
            continue
        heard = pickle.loads(cache.read_bytes())
        lyr = mu.to_lyrics(us["lines"], "", with_line_times=False)
        truth = [a for ln in us["lines"] for a, _b, _w in ln]
        m = lyrics_verify.compare(lyr, heard)
        times = lyrics_verify.word_times(heard)
        pairs = [(truth[i], times[j]) for i, j in enumerate(m.mapping) if j is not None]
        segs = [(l.start, l.end, len(l.words)) for l in heard.lines]
        if not pairs:
            print(f"{name}: sin palabras emparejadas")
            continue
        d = np.array([w - t for t, w in pairs])
        print(f"\n{name}: {len(pairs)}/{len(truth)} palabras emparejadas · similitud {m.similarity:.2f} · "
              f"{len(segs)} frases de Whisper (primera {segs[0][0]:.1f} s, última {segs[-1][0]:.1f} s)")
        print(f"  Whisper - UltraStar: mediana {np.median(d):+.2f} s · a menos de 2 s {np.mean(abs(d) < 2) * 100:.0f} %")
        row = []
        for k in range(0, int(max(t for t, _ in pairs)) + 30, 30):
            sel = [w - t for t, w in pairs if k <= t < k + 30]
            if sel:
                row.append(f"{k:>3}s:{np.median(sel):+.1f}")
        print("  por tramos: " + "  ".join(row))
        dur = [b - a for a, b, _n in segs]
        print(f"  duración de frase: mediana {np.median(dur):.1f} s, máx {max(dur):.1f} s · "
              f"frases con fin antes del inicio: {sum(1 for a, b, _ in segs if b < a)}")


if __name__ == "__main__":
    main()
