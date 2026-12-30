"""Rutas y ajustes persistentes de la app."""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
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

# Datos que deben sobrevivir a las actualizaciones y vivir fuera de la carpeta de la app:
# el motor de IA (PyTorch, ~3 GB) y los modelos descargados.
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "Karaoke IA"
ENGINE_DIR = DATA_DIR / f"motor-py{sys.version_info.major}{sys.version_info.minor}"
MODELS_DIR = DATA_DIR / "modelos"


def activate_engine_path() -> None:
    """Hace visible el motor de IA descargado (solo en la app instalada)."""
    if INSTALLED and ENGINE_DIR.is_dir() and str(ENGINE_DIR) not in sys.path:
        sys.path.insert(0, str(ENGINE_DIR))


SUPPORTED_EXTENSIONS = {".mp3", ".flac"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".wmv", ".mpg", ".mpeg"}
VIDEO_MODES = {
    "cancion": "Vídeo de la canción si lo tiene; si no, vídeos de fondo",
    "fondo": "Siempre vídeos de fondo",
    "animado": "Fondo animado (sin vídeo)",
}
# "backing" (coros) solo existe con los modelos RoFormer Karaoke; las otras cuatro siempre.
# "rhythm" (Ritmo = batería + bajo) es la pista de las canciones guardadas en .stem.mp4, que
# solo admite 4 pistas: Voz, Coros, Ritmo y Otros. Las guardadas en FLAC tienen batería y bajo aparte.
STEM_NAMES = ["vocals", "backing", "rhythm", "drums", "bass", "other"]
REQUIRED_STEMS = ["vocals", "drums", "bass", "other"]
STEM_LABELS = {"vocals": "Voz", "backing": "Coros", "rhythm": "Ritmo", "drums": "Batería", "bass": "Bajo",
               "other": "Otros"}
# Cómo se guardan las pistas al separar: "stem.mp4" (un archivo, AAC) o "flac" (5 archivos sin pérdida)
STEM_FORMATS = {"stem.mp4": "Un archivo .stem.mp4 (ocupa unas 4 veces menos)",
                "flac": "Archivos FLAC sin pérdida (batería y bajo por separado)"}

# Mezclas de serie (volumen de cada pista; las que no salen quedan al 100 %)
MIX_PRESETS = {
    "Karaoke (voz guía baja)": {"vocals": 0.15, "backing": 1.0, "rhythm": 1.0, "drums": 1.0, "bass": 1.0, "other": 1.0},
    "Sin voz": {"vocals": 0.0, "backing": 1.0, "rhythm": 1.0, "drums": 1.0, "bass": 1.0, "other": 1.0},
    "Sin voz ni coros": {"vocals": 0.0, "backing": 0.0, "rhythm": 1.0, "drums": 1.0, "bass": 1.0, "other": 1.0},
    "Ensayo (voz guía alta)": {"vocals": 0.6, "backing": 1.0, "rhythm": 1.0, "drums": 1.0, "bass": 1.0, "other": 1.0},
    "Original (todo al 100 %)": {"vocals": 1.0, "backing": 1.0, "rhythm": 1.0, "drums": 1.0, "bass": 1.0, "other": 1.0},
}

# Modos de separación. La voz se saca con RoFormer (mejor calidad) y el resto con Demucs.
SEPARATION_MODES = {
    "karaoke": "RoFormer Karaoke + Demucs: voz principal aparte, coros en su propia pista (recomendado)",
    "voz": "RoFormer voz completa + Demucs: toda la voz junta, coros incluidos",
    "demucs": "Solo Demucs: el más rápido, peor separación de la voz",
}
ROFORMER_MODELS = {
    "karaoke": "mel_band_roformer_karaoke_becruily.ckpt",
    "voz": "model_bs_roformer_ep_368_sdr_12.9628.ckpt",
}

# Modelos de Demucs que ofrecemos (para batería, bajo y otros)
DEMUCS_MODELS = {
    "htdemucs": "Rápido (htdemucs)",
    "htdemucs_ft": "Máxima calidad, 4x más lento (htdemucs_ft)",
}


@dataclass
class Settings:
    separation_mode: str = "karaoke"
    stem_format: str = "stem.mp4"
    demucs_model: str = "htdemucs_ft"
    device: str = "auto"  # auto | cuda | cpu
    output_device: str = ""  # nombre "API :: dispositivo"; vacío = predeterminado
    audio_api: str = ""      # API para filtrar dispositivos (ASIO, Windows WASAPI, MME…); vacío = todas
    input_device: str = ""   # micrófono: "API :: dispositivo"; vacío = predeterminado
    input_channel: int = 0   # canal de la entrada (tarjetas con varias entradas)
    audio_blocksize: int = 0     # muestras por bloque; 0 = automático
    audio_samplerate: int = 0    # 0 = la de cada canción; si no, se convierten las pistas al cargar
    mic_enabled: bool = False
    mic_monitor: bool = True     # oír el micro por la salida
    mic_fx: dict = field(default_factory=dict)       # efectos actuales (ver mic_fx.FxParams)
    mic_preset: str = "Natural"
    mic_presets: dict = field(default_factory=dict)  # presets propios: nombre -> efectos
    mic_offset_ms: int = 0       # ajuste del retardo del micro para la puntuación
    latency_ms: float = 0.0      # última prueba de latencia (ida y vuelta, ms); 0 = sin medir
    normalize_loudness: bool = True  # igualar el volumen de las canciones (LUFS)
    pitch_guide: bool = True     # guía de tono en la pantalla de karaoke
    scoring: bool = True         # puntuación al cantar
    score_difficulty: str = "normal"
    # Varios micrófonos: canales de la misma entrada (hasta 4)
    mic_count: int = 1
    mic_channels: list = field(default_factory=lambda: [0, 1, 2, 3])
    mic_gains: list = field(default_factory=lambda: [1.0, 1.0, 1.0, 1.0])
    mic_names: list = field(default_factory=lambda: ["", "", "", ""])  # vacío = quien tenga el turno / "Micro N"
    # Dos salidas: sala (PA) y cascos (IEM)
    pa_channel: int = 0          # primer canal de la sala (0 = 1-2)
    iem_device: str = ""         # "" sin cascos; "__misma__" otros canales de la misma salida; o otra salida
    iem_channel: int = 2         # primer canal de los cascos en la misma salida (2 = 3-4)
    iem_volume: float = 1.0
    routes: dict = field(default_factory=dict)  # pista o "mic" -> both | pa | iem
    stem_volumes: dict = field(default_factory=lambda: {"vocals": 0.15})
    master_volume: float = 1.0
    mix_presets: dict = field(default_factory=dict)  # mezclas propias: nombre -> {pista: volumen}
    karaoke_text_size: float = 1.0  # tamaño de la letra en la pantalla de karaoke (0.6..1.8)
    karaoke_screen: str = ""        # nombre de la pantalla donde se abrió el karaoke la última vez
    video_mode: str = "cancion"     # ver VIDEO_MODES
    video_folder: str = ""          # carpeta con vídeos de fondo (se ponen en bucle, al azar)
    video_dim: float = 0.45         # cuánto se oscurece el vídeo para que se lea la letra (0..0.8)
    auto_lyrics: bool = True      # al terminar de separar, buscar y sincronizar la letra
    pause_while_singing: bool = True  # 0.19.2: la cola no analiza con la pantalla de karaoke abierta
    search_online: bool = True    # buscar la letra en LRCLIB / lyrics.ovh
    auto_transcribe: bool = True  # si no aparece, transcribirla de la voz con Whisper
    verify_lyrics: bool = True    # comprobar la letra contra lo que se canta y elegir la que cuadra
    whisper_model: str = "turbo"  # turbo (rápido) | large-v3 (máxima precisión)
    align_mode: str = "auto"      # modelo de alineado palabra a palabra: ver alignment.ALIGN_MODES
    music_folders: list = field(default_factory=list)  # carpetas que forman la biblioteca
    # Modo fiesta (0.12): apuntarse desde el móvil y música entre turnos
    party_enabled: bool = False   # servidor web en la wifi de casa
    party_port: int = 8765
    party_open: bool = True       # se aceptan turnos nuevos desde los móviles
    party_max_turns: int = 2      # turnos esperando por móvil (0 = sin límite)
    party_ip: str = ""            # dirección que sale en el QR; vacío = la de la wifi/cable
    party_remote: bool = True     # 0.19: entrar por internet, sin la wifi de casa (túnel de Cloudflare)
    party_hours: int = 12         # 0.19: horas que vale el código secreto del QR
    party_asks: bool = False      # 0.22: pedir desde el móvil canciones que no están (se descargan de Soulseek)
    soulseek_share: str = ""      # 0.22.1: única carpeta que se comparte en Soulseek ("" = ninguna)
    bgm_enabled: bool = True      # música de fondo entre turnos (con la pantalla de karaoke abierta)
    bgm_volume: float = 0.35
    bgm_folder: str = ""          # vacío = canciones de la biblioteca al azar
    # Personalización (0.13): perfiles de cantante y aspecto de la letra
    profiles_auto: bool = True    # crear un perfil para cada nombre nuevo que se apunte
    profile_keys: bool = True     # aplicar el tono preferido de quien canta
    lyrics_style: dict = field(default_factory=dict)  # ver lyric_style.LyricStyle
    # Informes de errores (0.18.0): mandar fallos y cierres inesperados a Sentry, sin datos personales
    error_reports: bool = True
    # Para el tiempo estimado: segundos de trabajo por segundo de canción (se ajustan solos)
    rate_separate: float = 0.35
    rate_lyrics: float = 0.15

    @classmethod
    def load(cls) -> "Settings":
        # 0.17.2: si ajustes.json está dañado se usa la copia anterior (antes se perdía todo)
        for path in (SETTINGS_PATH, SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".bak")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
                return cls(**known)
            except (OSError, ValueError, TypeError, AttributeError):
                continue
        return cls()

    def save(self) -> None:
        """Guarda los ajustes sin dejar nunca el archivo a medias.

        La ventana y el hilo de la cola (tiempo estimado) guardan a la vez: antes podían mezclar
        lo que escribían y, al abrir la app otra vez, todos los ajustes volvían a los de serie.
        """
        text = json.dumps(asdict(self), indent=2, ensure_ascii=False)
        with _save_lock:
            SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".tmp")
            if SETTINGS_PATH.exists():
                try:
                    bak = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".bak")
                    bak.write_bytes(SETTINGS_PATH.read_bytes())
                except OSError:
                    pass
            # 0.20.6 (Sentry KARAOKE-IA-2): OneDrive o el antivirus pueden llevarse el .tmp entre
            # escribirlo y renombrarlo; se vuelve a escribir y, si sigue fallando, no se cierra la app.
            for i in range(3):
                try:
                    tmp.write_text(text, encoding="utf-8")
                    _replace(tmp, SETTINGS_PATH)
                    return
                except FileNotFoundError:
                    time.sleep(0.05 * (i + 1))
            logging.getLogger(__name__).warning("No se pudieron guardar los ajustes: %s desaparece al renombrarlo", tmp.name)


_save_lock = threading.Lock()


def _replace(src: Path, dst: Path, tries: int = 5) -> None:
    """os.replace con reintentos: en Windows falla si el antivirus o OneDrive tiene el archivo abierto."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05 * (i + 1))


def ensure_dirs() -> None:
    SONGS_DIR.mkdir(parents=True, exist_ok=True)
