"""Biblioteca de canciones: SQLite + una carpeta por canción."""
from __future__ import annotations

import hashlib
import re
import shutil
import sqlite3
import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import config
from .audio_io import read_metadata

# Estados de una canción
IMPORTED = "importada"
QUEUED = "en_cola"
SEPARATING = "separando"
SEPARATED = "separada"
ERROR = "error"

# Estado de la letra (columna aparte: una canción puede estar separada y con la letra pendiente)
LYR_NONE = ""             # todavía no se ha buscado
LYR_QUEUED = "en_cola"
LYR_WORKING = "trabajando"
LYR_TEXT = "texto"        # hay letra pero sin sincronizar palabra a palabra
LYR_SYNCED = "sincronizada"
LYR_MISSING = "sin_letra" # no se encontró ni se pudo transcribir
LYR_ERROR = "error"

LYRICS_LABELS = {
    LYR_NONE: "—",
    LYR_QUEUED: "En cola",
    LYR_WORKING: "Sincronizando…",
    LYR_TEXT: "Sin sincronizar",
    LYR_SYNCED: "Sincronizada",
    LYR_MISSING: "Sin letra",
    LYR_ERROR: "Error",
}

STATUS_LABELS = {
    IMPORTED: "Importada",
    QUEUED: "En cola",
    SEPARATING: "Separando…",
    SEPARATED: "Separada",
    ERROR: "Error",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    artist        TEXT NOT NULL DEFAULT '',
    album         TEXT NOT NULL DEFAULT '',
    duration      REAL NOT NULL DEFAULT 0,
    folder        TEXT NOT NULL,
    original_file TEXT NOT NULL,
    source_path   TEXT NOT NULL,
    file_hash     TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL,
    model         TEXT NOT NULL DEFAULT '',
    error         TEXT NOT NULL DEFAULT '',
    language      TEXT NOT NULL DEFAULT '',
    lyrics_text   TEXT NOT NULL DEFAULT '',
    lyrics_synced INTEGER NOT NULL DEFAULT 0,
    video_file    TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    lyrics_status TEXT NOT NULL DEFAULT '',
    lyrics_source TEXT NOT NULL DEFAULT '',
    lyrics_error  TEXT NOT NULL DEFAULT ''
);
"""

# Columnas añadidas después de la fase 1 (las bibliotecas antiguas se actualizan solas)
MIGRATIONS = {
    "lyrics_status": "TEXT NOT NULL DEFAULT ''",
    "lyrics_source": "TEXT NOT NULL DEFAULT ''",
    "lyrics_error": "TEXT NOT NULL DEFAULT ''",
}


@dataclass
class Song:
    id: int
    title: str
    artist: str
    album: str
    duration: float
    folder: str
    original_file: str
    source_path: str
    file_hash: str
    status: str
    model: str
    error: str
    language: str
    lyrics_text: str
    lyrics_synced: int
    video_file: str
    created_at: str
    updated_at: str
    lyrics_status: str = ""
    lyrics_source: str = ""
    lyrics_error: str = ""

    @property
    def folder_path(self) -> Path:
        return config.SONGS_DIR / self.folder

    @property
    def original_path(self) -> Path:
        return self.folder_path / self.original_file

    @property
    def stems_dir(self) -> Path:
        return self.folder_path / "stems"

    @property
    def vocals_path(self) -> Path:
        return self.stem_path("vocals")

    def load_lyrics(self):
        from .lyrics import Lyrics

        return Lyrics.load(self.folder_path) if self.folder else None

    def stem_path(self, name: str) -> Path:
        return self.stems_dir / f"{name}.flac"

    def has_stems(self) -> bool:
        return all(self.stem_path(n).exists() for n in config.REQUIRED_STEMS)

    def available_stems(self) -> list[str]:
        return [n for n in config.STEM_NAMES if self.stem_path(n).exists()]

    @property
    def display_name(self) -> str:
        return f"{self.artist} – {self.title}" if self.artist else self.title


def slugify(text: str, max_len: int = 60) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    text = re.sub(r"[-\s]+", "-", text)
    return text[:max_len].strip("-") or "cancion"


def file_hash(path: Path) -> str:
    """Huella del contenido (blake2b): detecta la misma canción aunque cambie de nombre o carpeta."""
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Library:
    def __init__(self, db_path: Path | None = None):
        config.ensure_dirs()
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path or config.DB_PATH), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(songs)")}
        for name, decl in MIGRATIONS.items():
            if name not in cols:
                self._conn.execute(f"ALTER TABLE songs ADD COLUMN {name} {decl}")
        self._conn.commit()
        # Trabajos que se quedaron a medias al cerrar la app vuelven a "importada"
        self._conn.execute(
            "UPDATE songs SET status=? WHERE status IN (?, ?)", (IMPORTED, QUEUED, SEPARATING)
        )
        self._conn.execute(
            "UPDATE songs SET lyrics_status=CASE WHEN lyrics_synced=1 THEN ? WHEN lyrics_text<>'' THEN ?"
            " ELSE ? END WHERE lyrics_status IN (?, ?)",
            (LYR_SYNCED, LYR_TEXT, LYR_NONE, LYR_QUEUED, LYR_WORKING),
        )
        self._conn.commit()

    # ---- consultas -------------------------------------------------------
    def all_songs(self, search: str = "") -> list[Song]:
        sql = "SELECT * FROM songs"
        args: tuple = ()
        if search:
            sql += " WHERE title LIKE ? OR artist LIKE ? OR album LIKE ? OR lyrics_text LIKE ?"
            like = f"%{search}%"
            args = (like, like, like, like)
        sql += " ORDER BY artist COLLATE NOCASE, title COLLATE NOCASE"
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [Song(**dict(r)) for r in rows]

    def get(self, song_id: int) -> Song | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM songs WHERE id=?", (song_id,)).fetchone()
        return Song(**dict(row)) if row else None

    def find_by_hash(self, digest: str) -> Song | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM songs WHERE file_hash=?", (digest,)).fetchone()
        return Song(**dict(row)) if row else None

    # ---- cambios ---------------------------------------------------------
    def import_file(self, source: Path) -> Song:
        """Copia el archivo a la biblioteca y crea la entrada. Si ya existe, la devuelve."""
        source = Path(source)
        if source.suffix.lower() not in config.SUPPORTED_EXTENSIONS:
            raise ValueError(f"Formato no soportado: {source.suffix} (usa MP3 o FLAC)")
        if not source.is_file():
            raise FileNotFoundError(str(source))
        digest = file_hash(source)
        existing = self.find_by_hash(digest)
        if existing:
            return existing

        meta = read_metadata(source)
        now = _now()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO songs (title, artist, album, duration, folder, original_file, source_path,"
                " file_hash, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (meta.title, meta.artist, meta.album, meta.duration, "", "", str(source.resolve()),
                 digest, IMPORTED, now, now),
            )
            song_id = cur.lastrowid
            folder = f"{song_id:04d}_{slugify(f'{meta.artist} {meta.title}')}"
            original = f"original{source.suffix.lower()}"
            dest = config.SONGS_DIR / folder
            try:
                dest.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest / original)
            except OSError:
                self._conn.execute("DELETE FROM songs WHERE id=?", (song_id,))
                self._conn.commit()
                raise
            self._conn.execute(
                "UPDATE songs SET folder=?, original_file=? WHERE id=?", (folder, original, song_id)
            )
            self._conn.commit()
        return self.get(song_id)

    def update(self, song_id: int, **fields) -> None:
        if not fields:
            return
        fields["updated_at"] = _now()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._conn.execute(f"UPDATE songs SET {cols} WHERE id=?", (*fields.values(), song_id))
            self._conn.commit()

    def set_status(self, song_id: int, status: str, error: str = "") -> None:
        self.update(song_id, status=status, error=error)

    def set_lyrics_status(self, song_id: int, status: str, error: str = "") -> None:
        self.update(song_id, lyrics_status=status, lyrics_error=error)

    def save_lyrics(self, song_id: int, lyrics) -> None:
        """Guarda la letra en lyrics.json y su resumen en la base de datos."""
        song = self.get(song_id)
        if song is None:
            return
        if lyrics is None or not lyrics.lines:
            (song.folder_path / "lyrics.json").unlink(missing_ok=True)
            self.update(song_id, lyrics_text="", lyrics_synced=0, language="", lyrics_source="",
                        lyrics_status=LYR_NONE, lyrics_error="")
            return
        lyrics.save(song.folder_path)
        synced = lyrics.is_synced()
        self.update(song_id, lyrics_text=lyrics.text, lyrics_synced=int(synced),
                    language=lyrics.language, lyrics_source=lyrics.source,
                    lyrics_status=LYR_SYNCED if synced else LYR_TEXT, lyrics_error="")

    def delete(self, song_id: int) -> None:
        song = self.get(song_id)
        if not song:
            return
        with self._lock:
            self._conn.execute("DELETE FROM songs WHERE id=?", (song_id,))
            self._conn.commit()
        if song.folder:
            shutil.rmtree(song.folder_path, ignore_errors=True)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
