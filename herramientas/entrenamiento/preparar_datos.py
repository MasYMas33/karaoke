"""Prepara el manifiesto de entrenamiento a partir de carpetas UltraStar (.txt + audio).

Uso: python preparar_datos.py <carpeta_entrenar> <salida.jsonl> [idioma, p. ej. English]
Solo lee; no entrena. Las carpetas de examen y de bancos de prueba no se pasan aquí.
shortcut: comprueba el desfase con una correlación de onsets (±1 s), no con el audio separado; vale para descartar, no para medir.
"""
import json, re, sys
from pathlib import Path

import numpy as np
import subprocess

def parse_ultrastar(txt: Path):
    gap, bpm, words = 0.0, None, []
    for line in txt.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("#GAP:"):
            gap = float(line[5:]) / 1000.0
        elif line.startswith("#BPM:"):
            bpm = float(line[5:].replace(",", "."))
        m = re.match(r"^([:*FRG])\s+(-?\d+)\s+(\d+)\s+(-?\d+)\s?(.*)$", line)
        if m and bpm:
            kind, start, length, _pitch, text = m.groups()
            beat = 60.0 / (bpm * 4)  # UltraStar: 1 beat = 1/4 de tiempo de bpm
            t0 = gap + int(start) * beat
            t1 = t0 + int(length) * beat
            words.append({"t0": round(t0, 3), "t1": round(t1, 3), "text": text, "golden": kind in "*"})
        elif line == "E":
            break
    return words

def load_mono16k(audio: Path) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(audio), "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32)

def onset_offset(x: np.ndarray, words) -> float:
    """Desfase (s) entre las notas y los picos de energía; mayor correlación = mejor encaje."""
    hop, n = 160, 512
    fr = np.lib.stride_tricks.sliding_window_view(x, n)[::hop] * np.hanning(n)
    spec = np.log1p(np.abs(np.fft.rfft(fr, axis=1))[:, 16:96] * 10)
    flux = np.maximum(np.diff(spec, axis=0), 0).sum(1)
    flux = (flux - flux.mean()) / (flux.std() + 1e-9)
    imp = np.zeros(len(flux))
    for w in words:
        i = int(w["t0"] * 100)
        if 0 <= i < len(imp):
            imp[i] = 1
    lags = range(-100, 101)  # ±1 s en pasos de 10 ms
    scores = [np.dot(np.roll(imp, L), flux) for L in lags]
    return (int(np.argmax(scores)) - 100) / 100.0

def main(carpeta: Path, salida: Path, idioma: str | None = None):
    n_ok = n_mal = 0
    with salida.open("w", encoding="utf-8") as out:
        for txt in sorted(carpeta.rglob("*.txt")):
            mp3 = re.search(r"^#MP3:(.*)$", txt.read_text(encoding="utf-8", errors="ignore"), re.M)
            if not mp3:
                continue
            lang = re.search(r"^#LANGUAGE:(.*)$", txt.read_text(encoding="utf-8", errors="ignore"), re.M)
            if idioma and (not lang or idioma.lower() not in lang.group(1).lower()):
                continue
            audio = txt.parent / mp3.group(1).strip()
            words = parse_ultrastar(txt)
            if not audio.exists() or len(words) < 10:
                n_mal += 1
                continue
            off = onset_offset(load_mono16k(audio), words)
            ok = abs(off) <= 0.1
            n_ok += ok
            n_mal += not ok
            out.write(json.dumps({"audio": str(audio), "txt": str(txt), "offset_s": off, "usable": ok,
                                  "words": words}, ensure_ascii=False) + "\n")
    print(f"ok={n_ok} descartadas={n_mal} -> {salida}")

if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else None)
