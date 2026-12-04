"""Afina el alineador wav2vec2 (CTC) con las canciones del manifiesto de preparar_datos.py.

Uso: python entrenar.py manifest_entrenar.jsonl salida_modelo
Corta cada canción en trozos de hasta 12 s según los tiempos del UltraStar, para que quepan en 8 GB.
CTC solo usa el texto de cada trozo. Los bancos de prueba y de examen no entran aquí.
shortcut: sin búsqueda de hiperparámetros; 3 épocas fijas.
"""
import json, os, random, re, subprocess, sys, time
from pathlib import Path

if os.environ.get("KARAOKE_MOTOR"):  # el Python embebido de la app ignora PYTHONPATH
    sys.path.insert(0, os.environ["KARAOKE_MOTOR"])

import numpy as np
import torch
from transformers import Wav2Vec2ForCTC, Wav2Vec2Processor

BASE = os.environ.get("KARAOKE_BASE", "facebook/wav2vec2-base-960h")  # modelo local de la app si existe
LR, ACCUM, EPOCHS, SAVE_EVERY, MAX_SEG, PAD = 3e-5, 8, 3, 100, 12.0, 0.25


def load_16k(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def segments(words):
    """Agrupa sílabas en trozos de <= MAX_SEG s, cortando en silencios de más de 1 s."""
    seg = []
    for w in words:
        if seg and (w["t1"] - seg[0]["t0"] > MAX_SEG or w["t0"] - seg[-1]["t1"] > 1.0):
            yield seg
            seg = []
        seg.append(w)
    if seg:
        yield seg


def to_label(seg):
    text = "".join(w["text"] for w in seg).upper()
    return "|".join(re.sub(r"[^A-Z' ]", "", text).split())


def main(manifest, out_dir):
    out_dir.mkdir(exist_ok=True)
    estado = out_dir / "estado.txt"
    proc = Wav2Vec2Processor.from_pretrained(BASE)
    model = Wav2Vec2ForCTC.from_pretrained(BASE, ctc_loss_reduction="mean").cuda()
    model.freeze_feature_encoder()
    model.gradient_checkpointing_enable()
    rows = [r for r in map(json.loads, open(manifest, encoding="utf-8")) if r["usable"]]
    random.seed(0); random.shuffle(rows)
    train = rows[max(1, len(rows) // 20):]
    n_seg = sum(1 for r in train for _ in segments(r["words"]))
    total_steps = EPOCHS * n_seg // ACCUM
    print(f"{len(train)} canciones, {n_seg} trozos, {total_steps} pasos", flush=True)
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=LR)
    scaler = torch.amp.GradScaler("cuda")
    step, done, t_start = 0, 0, time.time()
    model.train()
    for ep in range(EPOCHS):
        random.shuffle(train)
        for r in train:
            audio = load_16k(r["audio"])
            for seg in segments(r["words"]):
                label = to_label(seg)
                a, b = int(max(0, seg[0]["t0"] - PAD) * 16000), int((seg[-1]["t1"] + PAD) * 16000)
                if not label or b - a < 16000:
                    continue
                x = proc(audio[a:b], sampling_rate=16000, return_tensors="pt").input_values.cuda()
                y = proc.tokenizer(label, return_tensors="pt").input_ids.cuda()
                with torch.autocast("cuda", dtype=torch.float16):
                    loss = model(x, labels=y).loss / ACCUM
                if torch.isfinite(loss):
                    scaler.scale(loss).backward()
                done += 1
                if done % ACCUM == 0:
                    scaler.step(opt); scaler.update(); opt.zero_grad(); step += 1
                    if step % 10 == 0:
                        eta = (time.time() - t_start) / step * (total_steps - step) / 60
                        msg = f"época {ep+1}/{EPOCHS} · paso {step}/{total_steps} · pérdida {loss.item()*ACCUM:.3f} · quedan ~{eta:.0f} min"
                        print(msg, flush=True); estado.write_text(msg, encoding="utf-8")
                    if step % SAVE_EVERY == 0:
                        model.save_pretrained(out_dir); proc.save_pretrained(out_dir)
    model.save_pretrained(out_dir); proc.save_pretrained(out_dir)
    estado.write_text(f"TERMINADO · {step} pasos", encoding="utf-8")
    print(f"Listo. Modelo en {out_dir}", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
