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
    LYR_NONE: "Falta",
    LYR_QUEUED: "En cola",
    LYR_WORKING: "Sincronizando…",
    LYR_TEXT: "Sin sincronizar",
    LYR_SYNCED: "Sincronizada",
    LYR_MISSING: "Sin letra",
    LYR_ERROR: "Error",
}

STATUS_LABELS = {
    IMPORTED: "Sin separar",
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
-- Archivos de las carpetas de música que el usuario borró de la biblioteca: no se vuelven a añadir
CREATE TABLE IF NOT EXISTS ignored (path TEXT PRIMARY KEY);
"""

# Columnas añadidas después de la fase 1 (las bibliotecas antiguas se actualizan solas)
MIGRATIONS = {
    "lyrics_status": "TEXT NOT NULL DEFAULT ''",
    "lyrics_source": "TEXT NOT NULL DEFAULT ''",
    "lyrics_error": "TEXT NOT NULL DEFAULT ''",
    # fase 5: vídeo propio de la canción y tono/velocidad guardados para ella
    "video_offset": "REAL NOT NULL DEFAULT 0",
    "key_shift": "INTEGER NOT NULL DEFAULT 0",
    "tempo": "REAL NOT NULL DEFAULT 1",
    # 0.10: sonoridad integrada (LUFS) para igualar el volumen; 0 = aún sin medir
    "loudness": "REAL NOT NULL DEFAULT 0",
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
    video_offset: float = 0.0   # segundos que se adelanta (+) o retrasa (−) el vídeo
    key_shift: int = 0          # semitonos guardados para esta canción
    tempo: float = 1.0          # velocidad guardada para esta canción
    loudness: float = 0.0       # LUFS de la canción (0 = sin medir)

    @property
    def folder_path(self) -> Path:
        return config.SONGS_DIR / self.folder

    @property
    def linked(self) -> bool:
        """True si la canción se usa desde su carpeta de música (no se copió a la biblioteca)."""
        return Path(self.original_file).is_absolute()

    @property
    def original_path(self) -> Path:
        p = Path(self.original_file)
        return p if p.is_absolute() else self.folder_path / p

    @property
    def stems_dir(self) -> Path:
        return self.folder_path / "stems"

    @property
    def vocals_path(self) -> Path:
        return self.stem_path("vocals")

    def load_lyrics(self):
        from .lyrics import Lyrics

        return Lyrics.load(self.folder_path) if self.folder else None

    @property
    def video_path(self) -> Path | None:
        """Vídeo propio de la canción (elegido a mano o encontrado junto al audio)."""
        if self.video_file:
            p = Path(self.video_file)
            p = p if p.is_absolute() else self.folder_path / p
            return p if p.exists() else None
        return None

    @property
    def stem_file(self) -> Path:
        """El .stem.mp4 con todas las pistas (canciones separadas desde la 0.16)."""
        from . import stemfile

        return self.stems_dir / stemfile.FILE_NAME

    def uses_stem_file(self) -> bool:
        return bool(self.folder) and self.stem_file.exists()

    def stem_path(self, name: str) -> Path:
        """Archivo donde está la pista: el .stem.mp4 (todas juntas) o su FLAC de antes."""
        if self.uses_stem_file():
            return self.stem_file
        return self.stems_dir / f"{name}.flac"

    def has_stems(self) -> bool:
        if self.uses_stem_file():
            return True
        return all((self.stems_dir / f"{n}.flac").exists() for n in config.REQUIRED_STEMS)

    def available_stems(self) -> list[str]:
        if self.uses_stem_file():
            from . import stemfile

            try:
                inside = stemfile.track_names(self.stem_file)
            except Exception:  # noqa: BLE001 - archivo dañado: como si no estuviera separada
                return []
            return [n for n in config.STEM_NAMES if n in inside]
        return [n for n in config.STEM_NAMES if (self.stems_dir / f"{n}.flac").exists()]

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


def quick_hash(path: Path) -> str:
    """Huella rápida (tamaño + primer y último MB) para escanear carpetas grandes sin leerlo todo."""
    size = path.stat().st_size
    h = hashlib.blake2b(digest_size=16)
    h.update(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(1 << 20))
        if size > 2 << 20:
            f.seek(-(1 << 20), 2)
            h.update(f.read(1 << 20))
    return "q:" + h.hexdigest()


def find_side_video(source: Path) -> Path | None:
    """Vídeo con el mismo nombre que el audio en su misma carpeta (p. ej. Canción.mp3 y Canción.mp4)."""
    source = Path(source)
    try:
        for ext in sorted(config.VIDEO_EXTENSIONS):
            for cand in (source.with_suffix(ext), source.with_suffix(ext.upper())):
                if cand.is_file():
                    return cand.resolve()
    except OSError:
        pass
    return None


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
    def count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM songs").fetchone()[0]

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

    def known_sources(self) -> set[str]:
        """Rutas ya conocidas: canciones de la biblioteca y archivos borrados a propósito."""
        with self._lock:
            known = {r[0] for r in self._conn.execute("SELECT source_path FROM songs")}
            known |= {r[0] for r in self._conn.execute("SELECT path FROM ignored")}
        return known

    def find_by_source(self, source: Path) -> Song | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM songs WHERE source_path=?",
                                     (str(Path(source).resolve()),)).fetchone()
        return Song(**dict(row)) if row else None

    def find_by_hash(self, digest: str) -> Song | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM songs WHERE file_hash=?", (digest,)).fetchone()
        return Song(**dict(row)) if row else None

    # ---- cambios ---------------------------------------------------------
    def import_file(self, source: Path, link: bool = False) -> Song:
        """Añade una canción a la biblioteca. Si ya existe, devuelve la que había.

        link=False copia el archivo dentro de la biblioteca (importar archivos sueltos).
        link=True la usa desde donde está, sin copiarla (carpetas de música).
        """
        source = Path(source)
        if source.suffix.lower() not in config.SUPPORTED_EXTENSIONS:
            raise ValueError(f"Formato no soportado: {source.suffix} (usa MP3 o FLAC)")
        if not source.is_file():
            raise FileNotFoundError(str(source))
        if not link:  # importarla a mano anula un borrado anterior
            with self._lock:
                self._conn.execute("DELETE FROM ignored WHERE path=?", (str(source.resolve()),))
                self._conn.commit()
        existing = self.find_by_source(source)
        if existing:
            return existing
        digest = quick_hash(source)
        existing = self.find_by_hash(digest)
        if existing:
            return existing

        meta = read_metadata(source)
        video = find_side_video(source)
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
            original = str(source.resolve()) if link else f"original{source.suffix.lower()}"
            dest = config.SONGS_DIR / folder
            try:
                dest.mkdir(parents=True, exist_ok=True)
                if not link:
                    shutil.copy2(source, dest / original)
            except OSError:
                self._conn.execute("DELETE FROM songs WHERE id=?", (song_id,))
                self._conn.commit()
                raise
            self._conn.execute(
                "UPDATE songs SET folder=?, original_file=?, video_file=? WHERE id=?",
                (folder, original, str(video) if video else "", song_id),
            )
            self._conn.commit()
        return self.get(song_id)

    def scan_folder(self, folder: Path, progress=None, cancel=None) -> tuple[list[int], list[str]]:
        """Busca MP3 y FLAC dentro de `folder` (y subcarpetas) y añade los nuevos sin copiarlos.

        Devuelve (ids añadidos, errores). progress(hechos, total, nombre) se llama por archivo.
        """
        folder = Path(folder)
        known = self.known_sources()
        files = sorted(p for p in folder.rglob("*")
                       if p.suffix.lower() in config.SUPPORTED_EXTENSIONS and p.is_file())
        new = [p for p in files if str(p.resolve()) not in known]
        added: list[int] = []
        errors: list[str] = []
        for i, path in enumerate(new):
            if cancel is not None and cancel():
                break
            if progress:
                progress(i, len(new), path.name)
            try:
                before = self.find_by_hash(quick_hash(path))
                song = self.import_file(path, link=True)
                if before is None:
                    added.append(song.id)
            except Exception as exc:  # archivo corrupto, sin permisos…
                errors.append(f"{path.name}: {exc}")
        if progress:
            progress(len(new), len(new), "")
        return added, errors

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
            if song.linked:
                self._conn.execute("INSERT OR IGNORE INTO ignored (path) VALUES (?)", (song.source_path,))
                self._conn.commit()
        if song.folder:
            shutil.rmtree(song.folder_path, ignore_errors=True)  # en canciones enlazadas no está el original

    def close(self) -> None:
        with self._lock:
            self._conn.close()
