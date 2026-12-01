"""Pistas separadas en un solo archivo .stem.mp4 (formato Stems de Native Instruments).

Un .stem.mp4 es un MP4 con varias pistas de audio AAC. El formato admite el master y
exactamente 4 pistas; la app separa 5 (voz, coros, batería, bajo y otros), así que la
batería y el bajo van juntos en «Ritmo» y los coros conservan su pista:

  1. master  (la canción entera, la mezcla de todas)
  2. rhythm  (Ritmo: batería + bajo)
  3. backing (Coros; en silencio si el modo de separación no los saca aparte)
  4. other   (Otros instrumentos)
  5. vocals  (Voz principal)

La etiqueta «stem» de NI (nombre y color de cada pista) va dentro del archivo, así que
Traktor, Mixxx y similares lo reconocen; allí las pistas se llaman Ritmo, Coros, Otros y Voz.

Se comprime con AAC a 256 kbit/s: ocupa unas 4 veces menos que los FLAC y la diferencia no
se oye. La separación y la sincronización de la letra se calculan antes de comprimir, con el
audio sin pérdidas, así que no cambian.

El codificador AAC añade 1024 muestras de silencio al principio. Se escriben los tiempos de
cada trozo, así el MP4 lleva una lista de edición que las descuenta al leer: la pista empieza
exactamente donde empezaba y la letra no se adelanta.
"""
from __future__ import annotations

import json
import struct
import threading
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import numpy as np

SUFFIX = ".stem.mp4"
FILE_NAME = "pistas" + SUFFIX
BITRATE = 256_000
NI_ORDER = ["rhythm", "backing", "other", "vocals"]
_CHUNK = 1024 * 32

# Etiqueta que Traktor/Mixxx leen para saber qué es cada pista (nombre y color).
NI_MANIFEST = {
    "mastering_dsp": {
        "compressor": {"enabled": False, "ratio": 3, "output_gain": 0.5, "release": 0.3,
                       "attack": 0.003, "input_gain": 0.5, "threshold": 0, "hp_cutoff": 300,
                       "dry_wet": 50},
        "limiter": {"enabled": False, "release": 0.05, "threshold": 0, "ceiling": -0.35},
    },
    "version": 1,
    "stems": [
        {"name": "Ritmo", "color": "#FF0000"},
        {"name": "Coros", "color": "#00FF00"},
        {"name": "Otros", "color": "#0000FF"},
        {"name": "Voz", "color": "#FFFF00"},
    ],
}


def is_stem_file(path) -> bool:
    return str(path).lower().endswith(SUFFIX)


# ---- escribir -----------------------------------------------------------------
def _encode(stream, audio: np.ndarray, sr: int) -> list:
    """Comprime una pista [muestras, 2] y devuelve sus paquetes (sin meterlos aún en el MP4)."""
    import av

    tb = Fraction(1, sr)
    planar = np.ascontiguousarray(audio.T.astype(np.float32))
    packets = []
    for i in range(0, planar.shape[1], _CHUNK):
        frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(planar[:, i:i + _CHUNK]),
                                           format="fltp", layout="stereo")
        frame.sample_rate = sr
        frame.pts = i  # con tiempos, el MP4 descuenta el silencio inicial del AAC
        frame.time_base = tb
        packets.extend(stream.encode(frame))
    packets.extend(stream.encode(None))
    return packets


def to_four(stems: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Junta batería y bajo en «rhythm» (Ritmo). Las demás pistas quedan igual."""
    out = {k: v for k, v in stems.items() if k not in ("drums", "bass")}
    parts = [stems[k] for k in ("drums", "bass") if k in stems]
    if parts and "rhythm" not in out:
        n = min(len(p) for p in parts)
        out["rhythm"] = sum(p[:n].astype(np.float32) for p in parts)
    unknown = [k for k in out if k not in NI_ORDER]
    if unknown:
        raise ValueError(f"Pistas que no caben en un .stem.mp4: {unknown}")
    return out


def write(path: Path, stems: dict[str, np.ndarray], sr: int, master: np.ndarray | None = None,
          bitrate: int = BITRATE) -> Path:
    """Guarda las pistas [muestras, 2] en un .stem.mp4 (a través de un temporal)."""
    import av

    path = Path(path)
    stems = to_four(stems)
    length = max(len(v) for v in stems.values())
    empty = [n for n in NI_ORDER if n not in stems]
    for n in empty:  # p. ej. sin coros: pista en silencio para que siga habiendo 4
        stems[n] = np.zeros((length, 2), np.float32)
    if master is None:
        master = np.clip(sum(stems[n] for n in NI_ORDER), -1.0, 1.0)
    tracks = [("master", master)] + [(n, stems[n]) for n in NI_ORDER]

    tmp = path.with_name(path.name + ".tmp")
    container = av.open(str(tmp), "w", format="mp4")
    try:
        container.metadata["comment"] = json.dumps({"karaoke_ia": 1, "tracks": [n for n, _ in tracks],
                                                    "empty": empty, "samples": int(len(master))})
        streams = []
        for name, _ in tracks:
            s = container.add_stream("aac", rate=sr, layout="stereo")
            s.bit_rate = bitrate
            s.time_base = Fraction(1, sr)
            s.metadata["title"] = name
            streams.append(s)
        # Comprimir es lo lento: cada pista en su hilo (FFmpeg suelta el GIL, ~4 veces más rápido)
        with ThreadPoolExecutor(max_workers=len(tracks)) as pool:
            results = list(pool.map(lambda st: _encode(st[0], st[1][1], sr), zip(streams, tracks)))
        for packets in results:
            for p in packets:
                container.mux(p)
    except BaseException:
        container.close()
        tmp.unlink(missing_ok=True)
        raise
    container.close()
    try:
        add_ni_manifest(tmp, NI_MANIFEST)
    except Exception:  # noqa: BLE001 - sin la etiqueta la app lo lee igual
        pass
    tmp.replace(path)
    _names_cache.pop(str(path), None)
    return path


def _boxes(data: bytes, start: int, end: int):
    """Recorre las cajas MP4 de data[start:end]: (tipo, inicio, tamaño)."""
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        if size == 1:
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
        elif size == 0:
            size = end - pos
        if size < 8:
            return
        yield kind, pos, size
        pos += size


def add_ni_manifest(path: Path, manifest: dict) -> None:
    """Añade la caja moov/udta/stem con la descripción de las pistas (como hace NI).

    Solo se toca la caja moov, que FFmpeg deja al final del archivo, así que no cambian las
    posiciones del audio.
    """
    path = Path(path)
    data = path.read_bytes()
    boxes = list(_boxes(data, 0, len(data)))
    moov = next(((p, s) for k, p, s in boxes if k == b"moov"), None)
    if moov is None or moov[0] + moov[1] != len(data):
        raise ValueError("moov no está al final")
    mpos, msize = moov
    payload = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
    stem_box = struct.pack(">I4s", 8 + len(payload), b"stem") + payload
    moov_body = bytearray(data[mpos + 8:mpos + msize])
    udta = next(((p, s) for k, p, s in _boxes(data, mpos + 8, mpos + msize) if k == b"udta"), None)
    if udta is None:
        moov_body += struct.pack(">I4s", 8 + len(stem_box), b"udta") + stem_box
    else:
        upos, usize = udta[0] - (mpos + 8), udta[1]
        moov_body[upos:upos + 4] = struct.pack(">I", usize + len(stem_box))
        moov_body[upos + usize:upos + usize] = stem_box
    new_moov = struct.pack(">I4s", 8 + len(moov_body), b"moov") + bytes(moov_body)
    with open(path, "r+b") as f:
        f.seek(mpos)
        f.write(new_moov)
        f.truncate()


def read_ni_manifest(path: Path) -> dict | None:
    data = Path(path).read_bytes()
    for kind, pos, size in _boxes(data, 0, len(data)):
        if kind != b"moov":
            continue
        for k2, p2, s2 in _boxes(data, pos + 8, pos + size):
            if k2 != b"udta":
                continue
            for k3, p3, s3 in _boxes(data, p2 + 8, p2 + s2):
                if k3 == b"stem":
                    return json.loads(data[p3 + 8:p3 + s3].decode("utf-8"))
    return None


# ---- leer ---------------------------------------------------------------------
_names_cache: dict[str, tuple[float, list[str], int, list[str]]] = {}
_names_lock = threading.Lock()


def _info(path: Path) -> tuple[list[str], int, list[str]]:
    """Nombres de las pistas en orden, número de muestras (0 si no se sabe) y pistas vacías."""
    import av

    key = str(path)
    mtime = Path(path).stat().st_mtime
    with _names_lock:
        hit = _names_cache.get(key)
        if hit and hit[0] == mtime:
            return hit[1], hit[2], hit[3]
    with av.open(key) as c:
        audio = list(c.streams.audio)
        names, samples, empty = None, 0, []
        try:
            meta = json.loads(c.metadata.get("comment", "") or "{}")
            if meta.get("karaoke_ia") and len(meta.get("tracks", [])) == len(audio):
                names, samples = list(meta["tracks"]), int(meta.get("samples", 0))
                empty = list(meta.get("empty", []))
        except (ValueError, TypeError):
            pass
        if names is None:  # .stem.mp4 de otro programa (batería, bajo, otros, voz)
            names = ["master", "drums", "bass", "other", "vocals"]
            names = (names + [f"extra{i}" for i in range(len(audio))])[:len(audio)]
    with _names_lock:
        _names_cache[key] = (mtime, names, samples, empty)
    return names, samples, empty


def track_names(path: Path) -> list[str]:
    """Pistas separadas con sonido que hay en el archivo (sin el master)."""
    names, _, empty = _info(path)
    return [n for n in names if n != "master" and n not in empty]


def read(path: Path, names=None) -> tuple[dict[str, np.ndarray], int]:
    """Lee las pistas pedidas (todas si names es None). Devuelve ({pista: [muestras, 2]}, Hz)."""
    import av

    path = Path(path)
    all_names, samples, _ = _info(path)
    wanted = set(all_names if names is None else names)
    chunks: dict[str, list[np.ndarray]] = {}
    sr = 0
    with av.open(str(path)) as c:
        streams = {s.index: all_names[i] for i, s in enumerate(c.streams.audio) if all_names[i] in wanted}
        if not streams:
            return {}, int(c.streams.audio[0].rate) if c.streams.audio else 44100
        sel = [s for s in c.streams.audio if s.index in streams]
        sr = int(sel[0].rate)
        for s in sel:
            s.thread_type = "AUTO"
        for packet in c.demux(*sel):  # una sola pasada por el archivo para todas las pistas
            name = streams.get(packet.stream.index)
            if name is None:
                continue
            for frame in packet.decode():
                arr = frame.to_ndarray()
                if arr.ndim == 2 and frame.format.is_planar:
                    arr = arr.T
                else:
                    arr = arr.reshape(-1, len(frame.layout.channels))
                chunks.setdefault(name, []).append(arr.astype(np.float32, copy=False))
    out = {}
    for name, parts in chunks.items():
        data = np.concatenate(parts, axis=0)
        if data.shape[1] == 1:
            data = np.repeat(data, 2, axis=1)
        if samples and len(data) > samples:
            data = data[:samples]
        out[name] = np.ascontiguousarray(data[:, :2])
    return out, sr


def read_track(path: Path, name: str) -> tuple[np.ndarray, int]:
    tracks, sr = read(path, [name])
    if name not in tracks:
        raise KeyError(f"{Path(path).name} no tiene la pista «{name}»")
    return tracks[name], sr
