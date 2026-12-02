"""Perfiles de cantante (0.13): avatar, historial, récords por canción y tono preferido.

Se guardan en `perfiles.json`, en la carpeta de la biblioteca. Un perfil se reconoce por su
nombre sin tener en cuenta mayúsculas ni tildes («lucia» es «Lucía»), así que da igual cómo lo
escriba cada uno al apuntarse desde la app o desde el móvil. Los móviles del modo fiesta que han
usado un perfil quedan enlazados a él para ofrecérselo primero la próxima vez.
"""
from __future__ import annotations

import datetime as _dt
import json
import random
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config

PROFILES_FILE = "perfiles.json"
PHOTOS_DIR = "perfiles"          # fotos de los perfiles (PNG de 256 px), junto a perfiles.json
MAX_HISTORY = 400                # veces cantadas que se guardan por perfil
MAX_NAME = 24
KEY_RANGE = 6                    # tono preferido: −6..+6 semitonos

AVATARS = ["🎤", "🎸", "🎹", "🥁", "🎷", "🎺", "🎻", "🦄", "🐱", "🐶", "🦊", "🐼", "🐸", "🦁",
           "🐧", "🌟", "🔥", "🌈", "👑", "😎", "🤘", "💃", "🕺", "🍕", "🌵", "🚀", "👽", "🤖"]
COLORS = ["#ff6ec7", "#5ac8ff", "#ffaf50", "#c896ff", "#6eeb96", "#ff6464", "#ffd84a", "#4ae0d0"]


def fold(text: str) -> str:
    """Nombre para comparar: minúsculas, sin tildes y sin espacios de más."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.lower().split())


def clean_name(name: str) -> str:
    name = "".join(c if c.isprintable() else " " for c in str(name or ""))
    return " ".join(name.split())[:MAX_NAME]


def _now() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


@dataclass
class Profile:
    name: str
    avatar: str = "🎤"           # emoji
    color: str = COLORS[0]       # color del círculo del avatar y del nombre en la tele
    photo: str = ""              # archivo en la carpeta perfiles/ (si tiene foto, se usa en vez del emoji)
    key_shift: int = 0           # tono preferido para todas sus canciones (semitonos)
    song_keys: dict = field(default_factory=dict)  # id de canción (texto) -> semitonos para esa canción
    guests: list = field(default_factory=list)     # móviles del modo fiesta que lo han usado
    history: list = field(default_factory=list)    # {"song_id", "date", "score" (o None), "key"}
    created: str = field(default_factory=_now)

    @property
    def key(self) -> str:
        return fold(self.name)

    # ---- tono -------------------------------------------------------------
    def key_for(self, song_id: int) -> int | None:
        """Tono con el que canta esta canción; None = el de la canción (no tiene preferencia)."""
        k = self.song_keys.get(str(int(song_id)))
        if k is not None:
            return int(k)
        return int(self.key_shift) if self.key_shift else None

    def set_song_key(self, song_id: int, semitones: int) -> None:
        semitones = max(-12, min(12, int(semitones)))
        if semitones == int(self.key_shift):
            self.song_keys.pop(str(int(song_id)), None)  # igual que su tono general: no hace falta
        else:
            self.song_keys[str(int(song_id))] = semitones

    # ---- historial y récords ------------------------------------------------
    @property
    def times_sung(self) -> int:
        return len(self.history)

    @property
    def last_sung(self) -> str:
        return self.history[-1]["date"] if self.history else ""

    def best(self, song_id: int) -> dict | None:
        mine = [h for h in self.history if h.get("song_id") == int(song_id) and h.get("score") is not None]
        return max(mine, key=lambda h: h["score"]) if mine else None

    @property
    def best_score(self) -> int | None:
        scores = [h["score"] for h in self.history if h.get("score") is not None]
        return max(scores) if scores else None

    @property
    def average(self) -> int | None:
        scores = [h["score"] for h in self.history if h.get("score") is not None]
        return int(round(sum(scores) / len(scores))) if scores else None

    def records(self) -> list[dict]:
        """Una fila por canción: récord, veces cantada y última vez (el mejor récord primero)."""
        rows: dict[int, dict] = {}
        for h in self.history:
            sid = int(h.get("song_id", 0))
            row = rows.setdefault(sid, {"song_id": sid, "score": None, "times": 0, "date": "", "best_date": ""})
            row["times"] += 1
            row["date"] = max(row["date"], h.get("date", ""))
            sc = h.get("score")
            if sc is not None and (row["score"] is None or sc > row["score"]):
                row["score"], row["best_date"] = int(sc), h.get("date", "")
        return sorted(rows.values(), key=lambda r: (-(r["score"] if r["score"] is not None else -1), -r["times"]))


class ProfileBook:
    """Todos los perfiles. Se guarda al cambiar (escritura atómica)."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else config.LIBRARY_DIR / PROFILES_FILE
        self.photos_dir = self.path.parent / PHOTOS_DIR
        self.profiles: list[Profile] = []
        self.existed = self.path.exists()
        self.load()

    # ---- guardar -----------------------------------------------------------
    def load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        known = Profile.__dataclass_fields__
        out = []
        for item in data.get("perfiles", []) if isinstance(data, dict) else []:
            if not isinstance(item, dict) or not clean_name(item.get("name", "")):
                continue
            try:
                out.append(Profile(**{k: v for k, v in item.items() if k in known}))
            except TypeError:
                continue
        self.profiles = out

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"perfiles": [asdict(p) for p in self.profiles]},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    # ---- buscar --------------------------------------------------------------
    def find(self, name: str) -> Profile | None:
        k = fold(name)
        if not k:
            return None
        return next((p for p in self.profiles if p.key == k), None)

    def names(self) -> list[str]:
        """Nombres, el que cantó más recientemente primero."""
        return [p.name for p in sorted(self.profiles, key=lambda p: (p.last_sung or p.created), reverse=True)]

    def for_guest(self, guest: str) -> list[Profile]:
        return [p for p in self.profiles if guest and guest in p.guests]

    # ---- cambios -------------------------------------------------------------
    def create(self, name: str, avatar: str = "", color: str = "") -> Profile:
        name = clean_name(name)
        if not name:
            raise ValueError("Falta el nombre")
        existing = self.find(name)
        if existing is not None:
            return existing
        used = {p.avatar for p in self.profiles}
        free = [a for a in AVATARS if a not in used] or AVATARS
        prof = Profile(name, avatar=avatar or random.choice(free),
                       color=color or COLORS[len(self.profiles) % len(COLORS)])
        self.profiles.append(prof)
        self.save()
        return prof

    def resolve(self, name: str, guest: str = "", create: bool = True) -> Profile | None:
        """El perfil de quien se apunta (lo crea si no existe y `create`) y enlaza su móvil."""
        name = clean_name(name)
        if not name:
            return None
        prof = self.find(name)
        if prof is None and create:
            prof = self.create(name)
        if prof is not None and guest and guest not in prof.guests:
            prof.guests = (prof.guests + [guest])[-8:]
            self.save()
        return prof

    def rename(self, prof: Profile, new_name: str) -> Profile:
        """Cambia el nombre; si ya hay otro perfil con ese nombre, los une en él."""
        new_name = clean_name(new_name)
        if not new_name:
            raise ValueError("Falta el nombre")
        other = self.find(new_name)
        if other is not None and other is not prof:
            self.merge(prof, other)
            return other
        prof.name = new_name
        self.save()
        return prof

    def merge(self, src: Profile, dst: Profile) -> None:
        """Pasa el historial, los tonos y los móviles de `src` a `dst` y borra `src`."""
        if src is dst:
            return
        dst.history = sorted(dst.history + src.history, key=lambda h: h.get("date", ""))[-MAX_HISTORY:]
        for sid, k in src.song_keys.items():
            dst.song_keys.setdefault(sid, k)
        dst.guests = list(dict.fromkeys(dst.guests + src.guests))[-8:]
        if not dst.photo and src.photo:
            dst.photo = src.photo
        self.profiles = [p for p in self.profiles if p is not src]
        self.save()

    def delete(self, prof: Profile) -> None:
        self.profiles = [p for p in self.profiles if p is not prof]
        if prof.photo:
            try:
                (self.photos_dir / prof.photo).unlink()
            except OSError:
                pass
        self.save()

    def record(self, name: str, song_id: int, score: int | None = None, key: int = 0) -> Profile | None:
        """Apunta que `name` ha cantado una canción (con su nota si la hubo)."""
        prof = self.find(name)
        if prof is None:
            return None
        prof.history.append({"song_id": int(song_id), "date": _now(),
                             "score": int(score) if score is not None else None, "key": int(key)})
        prof.history = prof.history[-MAX_HISTORY:]
        self.save()
        return prof

    def drop_songs(self, song_ids) -> None:
        """Olvida las canciones borradas de la biblioteca (historial y tonos)."""
        ids = {int(i) for i in song_ids}
        changed = False
        for p in self.profiles:
            before = (len(p.history), len(p.song_keys))
            p.history = [h for h in p.history if int(h.get("song_id", 0)) not in ids]
            p.song_keys = {k: v for k, v in p.song_keys.items() if int(k) not in ids}
            changed = changed or before != (len(p.history), len(p.song_keys))
        if changed:
            self.save()

    def photo_path(self, prof: Profile) -> Path | None:
        if not prof.photo:
            return None
        path = self.photos_dir / prof.photo
        return path if path.is_file() else None

    # ---- primera vez -----------------------------------------------------------
    def bootstrap(self, scores: list[dict], names: list[str]) -> int:
        """Primera vez: crea perfiles con los nombres ya usados y su historial de puntuaciones."""
        if self.existed or self.profiles:
            return 0
        made = 0
        for item in sorted(scores, key=lambda i: i.get("date", "")):
            singer = clean_name(item.get("singer", ""))
            if not singer:
                continue
            prof = self.find(singer)
            if prof is None:
                prof = self.create(singer)
                made += 1
            prof.history.append({"song_id": int(item.get("song_id", 0)), "date": item.get("date", ""),
                                 "score": int(item.get("score", 0)), "key": 0})
        for name in names:
            if clean_name(name) and self.find(name) is None:
                self.create(name)
                made += 1
        self.save()
        return made
