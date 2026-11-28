"""Rutas y ajustes persistentes de la app."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
# Instalada con el instalador: la biblioteca va a Música\Karaoke IA (la carpeta de la app se
# puede reemplazar al actualizar). Desde el código fuente: carpeta "biblioteca" junto al código.
INSTALLED = (APP_ROOT / "instalado.txt").exists()
_DEFAULT_LIBRARY = Path.home() / "Music" / "Karaoke IA" if INSTALLED else APP_ROOT / "biblioteca"
LIBRARY_DIR = Path(os.environ.get("KARAOKE_LIBRARY", _DEFAULT_LIBRARY))
SONGS_DIR = LIBRARY_DIR / "canciones"
DB_PATH = LIBRARY_DIR / "karaoke.db"
SETTINGS_PATH = LIBRARY_DIR / "ajustes.json"

SUPPORTED_EXTENSIONS = {".mp3", ".flac"}
STEM_NAMES = ["vocals", "drums", "bass", "other"]
STEM_LABELS = {"vocals": "Voz", "drums": "Batería", "bass": "Bajo", "other": "Otros"}

# Modelos de Demucs que ofrecemos
DEMUCS_MODELS = {
    "htdemucs": "Rápido (htdemucs)",
    "htdemucs_ft": "Máxima calidad, 4x más lento (htdemucs_ft)",
}


@dataclass
class Settings:
    demucs_model: str = "htdemucs"
    device: str = "auto"  # auto | cuda | cpu
    output_device: str = ""  # nombre "API :: dispositivo"; vacío = predeterminado
    stem_volumes: dict = field(default_factory=lambda: {"vocals": 0.15})
    auto_lyrics: bool = True      # al terminar de separar, buscar y sincronizar la letra
    search_online: bool = True    # buscar la letra en LRCLIB / lyrics.ovh
    auto_transcribe: bool = True  # si no aparece, transcribirla de la voz con Whisper

    @classmethod
    def load(cls) -> "Settings":
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
            return cls(**known)
        except (OSError, ValueError, TypeError):
            return cls()

    def save(self) -> None:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")


def ensure_dirs() -> None:
    SONGS_DIR.mkdir(parents=True, exist_ok=True)
