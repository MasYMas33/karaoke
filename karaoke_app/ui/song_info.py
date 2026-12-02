"""Ficha de una canción (pestaña «Vídeo y detalles» de la canción): datos, pistas, letra y accesos rápidos."""
from __future__ import annotations

import html
import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea, QVBoxLayout, QWidget

from .. import config
from .. import library as lib

SOURCE_LABELS = {
    "manual": "pegada a mano",
    "lrclib": "LRCLIB (internet)",
    "lyrics.ovh": "lyrics.ovh (internet)",
    "lrc": "archivo LRC",
    "etiquetas": "etiquetas del archivo",
    "transcripcion": "transcrita de la voz (Whisper)",
}


def _fmt_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _fmt_size(n: int) -> str:
    return f"{n / 1e6:.1f} MB".replace(".", ",")


class SongInfoPanel(QWidget):
    """Muestra la información de la canción elegida en la biblioteca."""

    play_requested = Signal()
    lyrics_requested = Signal()
    mixer_requested = Signal()
    sing_requested = Signal()   # abrir la pantalla de karaoke con esta canción
    turn_requested = Signal()   # añadirla a los turnos
    video_choose = Signal()     # elegir el vídeo propio de la canción
    video_offset = Signal()     # ajustar su sincronía
    video_remove = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.song: lib.Song | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 4, 0, 0)
        outer.setSpacing(8)

        self.title = QLabel("")
        self.title.setObjectName("infoTitle")
        self.title.setWordWrap(True)
        self.artist = QLabel("")
        self.artist.setObjectName("muted")
        self.artist.setWordWrap(True)
        self.badge = QLabel("")
        self.badge.setObjectName("infoBadge")
        outer.addWidget(self.title)
        outer.addWidget(self.artist)
        outer.addWidget(self.badge, 0, Qt.AlignLeft)

        sing = QHBoxLayout()
        sing.setSpacing(4)
        self.btn_sing = QPushButton("Cantar ahora")
        self.btn_sing.setObjectName("primary")
        self.btn_sing.setToolTip("Abre la pantalla de karaoke y empieza la canción")
        self.btn_sing.clicked.connect(self.sing_requested)
        self.btn_turn = QPushButton("Añadir a turnos")
        self.btn_turn.setToolTip("Apunta quién la canta y la pone en la lista de turnos")
        self.btn_turn.clicked.connect(self.turn_requested)
        sing.addWidget(self.btn_sing, 1)
        sing.addWidget(self.btn_turn, 1)
        outer.addLayout(sing)

        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.btn_play = QPushButton("Reproducir")
        self.btn_play.setToolTip("Escuchar aquí, sin abrir la pantalla de karaoke")
        self.btn_play.clicked.connect(self.play_requested)
        self.btn_lyrics = QPushButton("Letra")
        self.btn_lyrics.clicked.connect(self.lyrics_requested)
        self.btn_mixer = QPushButton("Mezclador")
        self.btn_mixer.clicked.connect(self.mixer_requested)
        for b in (self.btn_play, self.btn_lyrics, self.btn_mixer):
            b.setStyleSheet("padding: 6px 8px;")
            buttons.addWidget(b)
        outer.addLayout(buttons)

        self.details = QLabel("")
        self.details.setObjectName("infoDetails")
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.RichText)
        self.details.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.details.setTextInteractionFlags(Qt.TextSelectableByMouse)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self.details)
        outer.addWidget(scroll, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(4)
        self.btn_video = QPushButton("Vídeo…")
        self.btn_video.setToolTip("Poner un vídeo propio a la canción (se ve detrás de la letra)")
        self.btn_video.clicked.connect(self._video_menu)
        self.btn_folder = QPushButton("Abrir su carpeta")
        self.btn_folder.clicked.connect(self._open_folder)
        bottom.addWidget(self.btn_video)
        bottom.addWidget(self.btn_folder, 1)
        outer.addLayout(bottom)

        self.empty = QLabel("Elige una canción de la biblioteca para ver aquí su información.")
        self.empty.setObjectName("hint")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        outer.addWidget(self.empty, 1)
        self.set_song(None)

    compact = False

    def set_compact(self, on: bool) -> None:
        """0.20: dentro de la página de la canción el título y los botones de cantar ya están arriba;
        aquí quedan los datos, el vídeo y la carpeta."""
        self.compact = on
        self.set_song(getattr(self, "song", None))

    def set_song(self, song: lib.Song | None) -> None:
        self.song = song
        has = song is not None
        for w in (self.title, self.artist, self.badge, self.btn_sing, self.btn_turn,
                  self.btn_play, self.btn_lyrics, self.btn_mixer,
                  self.details.parentWidget().parentWidget(), self.btn_folder, self.btn_video):
            w.setVisible(has)
        if self.compact:
            for w in (self.title, self.artist, self.badge, self.btn_sing, self.btn_turn,
                      self.btn_play, self.btn_lyrics, self.btn_mixer):
                w.setVisible(False)
        self.empty.setVisible(not has)
        if not has:
            return
        self.title.setText(song.title)
        self.artist.setText(" · ".join(x for x in (song.artist or "Artista desconocido", song.album) if x))
        separated = song.has_stems()
        synced = song.lyrics_status == lib.LYR_SYNCED
        if separated and synced:
            self.badge.setText("Lista para cantar")
            self.badge.setProperty("state", "ready")
        elif separated:
            self.badge.setText("Pistas listas, sin letra sincronizada")
            self.badge.setProperty("state", "partial")
        else:
            self.badge.setText("Sin analizar")
            self.badge.setProperty("state", "todo")
        self.badge.style().unpolish(self.badge)
        self.badge.style().polish(self.badge)
        self.btn_mixer.setEnabled(separated)
        self.details.setText(self._details_html(song))

    # ---- contenido -----------------------------------------------------------
    def _details_html(self, song: lib.Song) -> str:
        rows: list[tuple[str, str]] = []

        def add(label: str, value: str) -> None:
            if value:
                rows.append((label, value))

        sections: list[str] = []

        def section(name: str) -> None:
            if rows:
                body = "".join(
                    f"<tr><td style='color:#8b9098; padding:2px 10px 2px 0'>{html.escape(k)}</td>"
                    f"<td style='padding:2px 0'>{v}</td></tr>" for k, v in rows)
                sections.append(f"<div style='color:#7d828a; font-size:8.5pt; font-weight:600; "
                                f"letter-spacing:1px; margin-top:6px'>{name}</div>"
                                f"<table cellspacing='0'>{body}</table>")
                rows.clear()

        e = html.escape
        add("Duración", _fmt_duration(song.duration))
        add("Añadida", e(song.created_at.replace("T", " ")[:16]))
        path = song.original_path
        add("Archivo", e(path.name) + ("" if path.exists() else " <span style='color:#ff6b6b'>(no se encuentra)</span>"))
        add("Ubicación", e(str(path.parent)) if song.linked else "copiada en la biblioteca")
        if path.exists():
            add("Tamaño", _fmt_size(path.stat().st_size))
        section("CANCIÓN")

        if song.has_stems():
            names = [config.STEM_LABELS.get(n, n) for n in song.available_stems()]
            add("Pistas", e(", ".join(names)))
            add("Modelo", e(song.model or "—"))
        elif song.status == lib.ERROR:
            add("Estado", f"<span style='color:#ff6b6b'>Error: {e(song.error)}</span>")
        else:
            add("Estado", e(lib.STATUS_LABELS.get(song.status, song.status)))
        section("PISTAS")

        add("Estado", e(lib.LYRICS_LABELS.get(song.lyrics_status, song.lyrics_status)))
        lyr = None
        try:
            lyr = song.load_lyrics()
        except Exception:  # noqa: BLE001 - un archivo de letra roto no debe romper la ficha
            lyr = None
        if lyr is not None and lyr.lines:
            from ..lyrics import LANGUAGES

            add("Origen", e(SOURCE_LABELS.get(lyr.source or song.lyrics_source, lyr.source or "—")))
            lang = lyr.language or song.language
            add("Idioma", e(LANGUAGES.get(lang, lang) if lang else "—"))
            words = sum(len(line.words) for line in lyr.lines)
            add("Tamaño", f"{len(lyr.lines)} líneas, {words} palabras")
            match = getattr(lyr, "match", None)
            if match is not None:
                color = "#5fd38d" if match >= 0.6 else "#f0b35a" if match >= 0.3 else "#ff6b6b"
                add("Coincide con la voz", f"<span style='color:{color}'>{int(match * 100)} %</span>")
            first = next((line.text for line in lyr.lines if line.text.strip()), "")
            if first:
                add("Empieza", f"<i>“{e(first[:60])}{'…' if len(first) > 60 else ''}”</i>")
        if song.lyrics_error:
            add("Aviso", f"<span style='color:#f0b35a'>{e(song.lyrics_error)}</span>")
        section("LETRA")

        video = song.video_path
        if video is not None:
            add("Vídeo", e(video.name))
            if song.video_offset:
                add("Sincronía", f"{song.video_offset:+.2f} s".replace(".", ","))
        elif song.video_file:
            add("Vídeo", f"<span style='color:#ff6b6b'>{e(Path(song.video_file).name)} (no se encuentra)</span>")
        else:
            add("Vídeo", "— (se ven los vídeos de fondo)")
        if song.key_shift or abs((song.tempo or 1.0) - 1.0) > 1e-6:
            parts = []
            if song.key_shift:
                parts.append(f"{song.key_shift:+d} semitonos")
            if abs((song.tempo or 1.0) - 1.0) > 1e-6:
                parts.append(f"{int(round((song.tempo or 1.0) * 100))} %")
            add("Tono/velocidad", e(", ".join(parts)))
        section("VÍDEO Y TONO")
        return "".join(sections)

    def _video_menu(self) -> None:
        if self.song is None:
            return
        menu = QMenu(self)
        menu.addAction("Elegir vídeo…", self.video_choose.emit)
        has = bool(self.song.video_file)
        act = menu.addAction("Sincronizar el vídeo…", self.video_offset.emit)
        act.setEnabled(has)
        act = menu.addAction("Quitar el vídeo", self.video_remove.emit)
        act.setEnabled(has)
        menu.exec(self.btn_video.mapToGlobal(self.btn_video.rect().bottomLeft()))

    def _open_folder(self) -> None:
        if self.song is None:
            return
        path = self.song.original_path
        folder = path.parent if path.exists() else self.song.folder_path
        try:
            if sys.platform == "win32":
                if path.exists():
                    subprocess.Popen(["explorer", "/select,", str(path)])
                else:
                    os.startfile(str(folder))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except OSError:
            pass
