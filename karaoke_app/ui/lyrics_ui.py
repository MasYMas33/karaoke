"""Interfaz de la letra: pegar/editar, buscar en internet, vista previa y editor de tiempos."""
from __future__ import annotations

import copy
import html
import re
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import library as lib
from .. import lyrics_search
from ..lyrics import LANGUAGES, Lyrics, detect_language, from_text, parse_lrc, to_lrc

SOURCE_LABELS = {
    "manual": "pegada a mano",
    "LRCLIB": "LRCLIB",
    "lyrics.ovh": "lyrics.ovh",
    "lrc": "archivo LRC",
    "etiquetas": "del propio archivo de audio",
    "transcripcion": "transcrita de la voz con Whisper (revísala)",
}


def fmt_ts(t: float | None) -> str:
    if t is None:
        return "—"
    t = max(0.0, t)
    return f"{int(t // 60)}:{t % 60:05.2f}"


def parse_ts(text: str) -> float:
    """Acepta "1:23.45", "83.45" o "83,45"."""
    text = text.strip().replace(",", ".")
    m = re.fullmatch(r"(?:(\d+):)?(\d+(?:\.\d*)?)", text)
    if not m:
        raise ValueError(f"Tiempo no válido: {text}")
    return int(m.group(1) or 0) * 60 + float(m.group(2))


def language_combo(current: str = "", auto: bool = True) -> QComboBox:
    combo = QComboBox()
    combo.setAccessibleName("Idioma")
    if auto:
        combo.addItem("Detectar automáticamente", "")
    for code, name in LANGUAGES.items():
        combo.addItem(name, code)
    idx = combo.findData(current)
    combo.setCurrentIndex(max(0, idx))
    return combo


# ---- pegar / editar la letra ------------------------------------------------------
class LyricsTextDialog(QDialog):
    """Pegar o corregir el texto de la letra. Una línea por verso; línea en blanco entre estrofas."""

    def __init__(self, song: lib.Song, lyrics: Lyrics | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Letra de {song.display_name}")
        self.resize(620, 680)
        self.result_lyrics: Lyrics | None = None
        self.original = lyrics
        layout = QVBoxLayout(self)
        hint = QLabel("Pega la letra con <b>una línea por verso</b> y una línea en blanco entre estrofas. "
                      "Al guardar, la app la sincroniza palabra a palabra con la voz.")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.edit = QPlainTextEdit()
        self.edit.setPlaceholderText("Pega aquí la letra…")
        self.edit.setPlainText(lyrics.text if lyrics else "")
        layout.addWidget(self.edit, 1)

        row = QHBoxLayout()
        row.addWidget(QLabel("Idioma"))
        self.lang = language_combo(lyrics.language if lyrics else song.language)
        row.addWidget(self.lang, 1)
        btn_lrc = QPushButton("Abrir archivo LRC o TXT…")
        btn_lrc.clicked.connect(self._open_file)
        row.addWidget(btn_lrc)
        layout.addLayout(row)
        self.lrc_lyrics: Lyrics | None = None

        buttons = QDialogButtonBox()
        self.btn_save = buttons.addButton("Guardar y sincronizar", QDialogButtonBox.AcceptRole)
        buttons.addButton("Cancelar", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Abrir letra", str(Path.home()),
                                              "Letra (*.lrc *.txt);;Todos los archivos (*)")
        if not path:
            return
        raw = Path(path).read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", "replace")
        if path.lower().endswith(".lrc"):
            self.lrc_lyrics = parse_lrc(text, self.lang.currentData())
            self.edit.setPlainText(self.lrc_lyrics.text)
        else:
            self.lrc_lyrics = None
            self.edit.setPlainText(text)

    def accept(self) -> None:
        text = self.edit.toPlainText().strip()
        language = self.lang.currentData() or detect_language(text)
        if self.lrc_lyrics is not None and self.lrc_lyrics.text == self.edit.toPlainText():
            self.result_lyrics = self.lrc_lyrics  # conserva los tiempos por línea del LRC
            self.result_lyrics.language = language
        elif self.original is not None and text == self.original.text.strip():
            self.result_lyrics = copy.deepcopy(self.original)
            self.result_lyrics.language = language
        else:
            self.result_lyrics = from_text(text, language, "manual") if text else Lyrics()
        super().accept()


# ---- buscar en internet ------------------------------------------------------------
class _SearchWorker(QObject):
    done = Signal(object, str)  # lista de resultados, error

    def run(self, title: str, artist: str, album: str, duration: float, query: str) -> None:
        def work():
            try:
                res = lyrics_search.search_all(title, artist, album, duration, query=query)
                self.done.emit(res, "")
            except lyrics_search.SearchError as exc:
                self.done.emit([], str(exc))
            except Exception as exc:  # noqa: BLE001
                self.done.emit([], f"Error inesperado: {exc}")

        threading.Thread(target=work, daemon=True).start()


class _AlignWorker(QObject):
    """Trabajos de IA del editor de tiempos, fuera del hilo de la interfaz."""
    activity = Signal(object)             # actividad de la voz (para avisar de palabras en silencio)
    aligned = Signal(object, object, str)  # letra realineada (o None), confianza, error

    def load_activity(self, vocals_path) -> None:
        def work():
            try:
                from .. import alignment

                self.activity.emit(alignment.vocal_activity(alignment.load_vocals_16k(vocals_path)))
            except Exception as exc:  # noqa: BLE001 - sin la voz solo se pierde ese aviso
                print("Editor de tiempos: no se pudo leer la voz:", exc)

        threading.Thread(target=work, daemon=True).start()

    def realign(self, vocals_path, lyrics: Lyrics, lines: list[int], start: float, end: float) -> None:
        def work():
            try:
                from .. import alignment
                from ..config import Settings

                st = Settings.load()
                score = alignment.realign_lines(vocals_path, lyrics, lines, start, end,
                                                device_pref=st.device,
                                                align_mode=getattr(st, "align_mode", "auto"))
                self.aligned.emit(lyrics if score is not None else None, score, "")
            except Exception as exc:  # noqa: BLE001
                self.aligned.emit(None, None, str(exc))

        threading.Thread(target=work, daemon=True).start()


class LyricsSearchDialog(QDialog):
    """Busca la letra en LRCLIB y lyrics.ovh y deja elegir el resultado."""

    def __init__(self, song: lib.Song, parent=None):
        super().__init__(parent)
        self.song = song
        self.setWindowTitle("Buscar letra en internet")
        self.resize(900, 620)
        self.chosen: lyrics_search.LyricsResult | None = None
        layout = QVBoxLayout(self)

        form = QHBoxLayout()
        self.title = QLineEdit(lyrics_search.clean_title(song.title))
        self.artist = QLineEdit(song.artist)
        self.title.setPlaceholderText("Título")
        self.title.setAccessibleName("Título")
        self.artist.setAccessibleName("Artista")
        self.artist.setPlaceholderText("Artista")
        self.btn_search = QPushButton("Buscar")
        self.btn_search.setDefault(True)
        self.btn_search.clicked.connect(self.search)
        form.addWidget(QLabel("Título"))
        form.addWidget(self.title, 2)
        form.addWidget(QLabel("Artista"))
        form.addWidget(self.artist, 2)
        form.addWidget(self.btn_search)
        layout.addLayout(form)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        split = QSplitter()
        self.results = QListWidget()
        self.results.currentRowChanged.connect(self._show)
        self.results.itemDoubleClicked.connect(lambda _i: self.accept())
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        split.addWidget(self.results)
        split.addWidget(self.preview)
        split.setSizes([450, 450])
        layout.addWidget(split, 1)

        buttons = QDialogButtonBox()
        self.btn_use = buttons.addButton("Usar esta letra", QDialogButtonBox.AcceptRole)
        self.btn_use.setEnabled(False)
        buttons.addButton("Cancelar", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.worker = _SearchWorker()
        self.worker.done.connect(self._done)
        self._items: list[lyrics_search.LyricsResult] = []
        QTimer.singleShot(0, self.search)

    def search(self) -> None:
        title, artist = self.title.text().strip(), self.artist.text().strip()
        if not title:
            self.status.setText("Escribe al menos el título.")
            return
        self.btn_search.setEnabled(False)
        self.status.setText("Buscando…")
        same = title == lyrics_search.clean_title(self.song.title) and artist == self.song.artist
        self.worker.run(title, artist, self.song.album if same else "",
                        self.song.duration if same else 0, "")

    def _done(self, results: list, error: str) -> None:
        self.btn_search.setEnabled(True)
        self.results.clear()
        self._items = [r for r in results if r.plain or r.synced]
        for r in self._items:
            QListWidgetItem(r.label, self.results)
        if error:
            self.status.setText(error)
        elif not self._items:
            self.status.setText("No se encontró la letra. Prueba a cambiar el título o el artista, "
                                "pégala a mano o deja que la app la transcriba de la voz.")
        else:
            self.status.setText(f"{len(self._items)} resultado(s). Los sincronizados dan mejores tiempos.")
            self.results.setCurrentRow(0)
        self.btn_use.setEnabled(bool(self._items))

    def _show(self, row: int) -> None:
        if 0 <= row < len(self._items):
            r = self._items[row]
            self.preview.setPlainText(r.plain or parse_lrc(r.synced).text)

    def accept(self) -> None:
        row = self.results.currentRow()
        if 0 <= row < len(self._items):
            self.chosen = self._items[row]
            super().accept()

    def to_lyrics(self, language: str = "") -> Lyrics | None:
        r = self.chosen
        if r is None:
            return None
        lyr = parse_lrc(r.synced, source=r.source) if r.synced else from_text(r.plain, source=r.source)
        lyr.language = language or detect_language(lyr.text)
        return lyr


# ---- vista previa con la palabra actual resaltada ---------------------------------
class LyricsPreview(QLabel):
    """Muestra la línea anterior, la actual (con la palabra que suena resaltada) y la siguiente."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("lyricsPreview")
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(True)
        self.setTextFormat(Qt.RichText)
        self.setMinimumHeight(120)
        self.lyrics: Lyrics | None = None
        self._last = None
        self.set_lyrics(None)

    def set_lyrics(self, lyrics: Lyrics | None) -> None:
        self.lyrics = lyrics
        self._last = None
        if not lyrics or not lyrics.lines:
            self.setText("<span style='color:#888'>Sin letra</span>")
        elif not lyrics.is_synced():
            self.setText("<span style='color:#888'>La letra aún no está sincronizada</span>")
        else:
            self.update_time(0.0)

    def update_time(self, t: float) -> None:
        lyr = self.lyrics
        if not lyr or not lyr.is_synced():
            return
        li = lyr.line_at(t)
        pos = lyr.word_at(t)
        key = (li, pos)
        if key == self._last:
            return
        self._last = key
        if li is None:
            nxt = lyr.lines[0]
            wait = (nxt.start or 0) - t
            self.setText(f"<div style='color:#888'>Empieza en {wait:.0f} s</div>"
                         f"<div style='font-size:20px;color:#bbb'>{html.escape(nxt.text)}</div>")
            return
        line = lyr.lines[li]
        cur_word = pos[1] if pos and pos[0] == li else -1
        sung = t >= (line.end or 0)
        parts = []
        for wi, w in enumerate(line.words):
            color = "#ffd24a" if (wi <= cur_word or sung) else "#ffffff"
            weight = "bold" if wi == cur_word else "normal"
            parts.append(f"<span style='color:{color};font-weight:{weight}'>{html.escape(w.text)}</span>")
        prev = html.escape(lyr.lines[li - 1].text) if li > 0 else "&nbsp;"
        nxt = html.escape(lyr.lines[li + 1].text) if li + 1 < len(lyr.lines) else "&nbsp;"
        self.setText(f"<div style='color:#777'>{prev}</div>"
                     f"<div style='font-size:22px'>{' '.join(parts)}</div>"
                     f"<div style='color:#999'>{nxt}</div>")


# ---- editor de tiempos ---------------------------------------------------------------
class TimingEditor(QDialog):
    """Corrige a mano el inicio y el fin de cada palabra, escuchando la canción.

    - Doble clic en Inicio o Fin para escribir el tiempo.
    - «Escuchar desde aquí» reproduce desde un poco antes de la palabra elegida.
    - Tecla K (o «Marcar»): mientras suena, pone el inicio de la palabra elegida en el instante
      actual y pasa a la siguiente. Así se puede resincronizar un trozo al ritmo de la canción.
    - Teclas , y . : adelantar o retrasar la palabra (o la línea) 50 ms.
    - Tecla R: ir a la siguiente línea que la IA cree que puede estar mal (en naranja).
    - Tecla A («Colocar con IA»): la IA vuelve a colocar las palabras de las líneas elegidas,
      buscándolas cerca de donde están ahora (desde un segundo antes). Sirve después de
      marcar con K dónde empieza la línea, o de moverla con , y .
    """

    COLS = ["Letra", "Inicio", "Fin", "Confianza"]

    def __init__(self, song: lib.Song, lyrics: Lyrics, player, load_player, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Corregir tiempos – {song.display_name}")
        self.resize(820, 720)
        self.lyrics = copy.deepcopy(lyrics)
        self.player = player
        self.load_player = load_player
        self.changed = False
        layout = QVBoxLayout(self)

        help_text = QLabel(
            "Doble clic en <b>Inicio</b> o <b>Fin</b> para escribir el tiempo. Con la canción sonando, "
            "pulsa <b>K</b> justo cuando empieza la palabra marcada para fijarla y pasar a la siguiente. "
            "<b>,</b> y <b>.</b> mueven la selección 50 ms. En naranja, lo que la IA cree que puede "
            "estar mal (pasa el ratón por encima para ver por qué): <b>R</b> salta a la siguiente "
            "y <b>A</b> la vuelve a colocar con la IA cerca de donde está ahora.")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.COLS))
        self.tree.setHeaderLabels(self.COLS)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2, 3):
            self.tree.header().setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.tree.itemChanged.connect(self._item_edited)
        self.tree.itemDoubleClicked.connect(self._double_click)
        layout.addWidget(self.tree, 1)

        row = QHBoxLayout()
        self.btn_listen = QPushButton("Escuchar desde aquí")
        self.btn_listen.clicked.connect(self.listen)
        self.btn_pause = QPushButton("Pausa")
        self.btn_pause.clicked.connect(self._pause)
        self.btn_mark = QPushButton("Marcar inicio (K)")
        self.btn_mark.clicked.connect(self.mark)
        self.btn_earlier = QPushButton("−50 ms (,)")
        self.btn_earlier.setAccessibleName("Adelantar la línea 50 milisegundos")
        self.btn_earlier.clicked.connect(lambda: self.nudge(-0.05))
        self.btn_later = QPushButton("+50 ms (.)")
        self.btn_later.setAccessibleName("Retrasar la línea 50 milisegundos")
        self.btn_later.clicked.connect(lambda: self.nudge(0.05))
        self.now = QLabel("0:00.00")
        for w in (self.btn_listen, self.btn_pause, self.btn_mark, self.btn_earlier, self.btn_later):
            row.addWidget(w)
        row.addStretch(1)
        row.addWidget(self.now)
        layout.addLayout(row)

        review_row = QHBoxLayout()
        self.review_label = QLabel("")
        self.btn_next_review = QPushButton("Siguiente para revisar (R)")
        self.btn_next_review.clicked.connect(self.next_review)
        self.btn_realign = QPushButton("Colocar con IA (A)")
        self.btn_realign.setToolTip("Vuelve a colocar las palabras de las líneas elegidas, buscándolas "
                                    "desde un segundo antes de donde empiezan ahora.")
        self.btn_realign.clicked.connect(self.realign)
        self.btn_realign.setEnabled(song.has_stems())
        review_row.addWidget(self.review_label)
        review_row.addStretch(1)
        review_row.addWidget(self.btn_next_review)
        review_row.addWidget(self.btn_realign)
        layout.addLayout(review_row)

        shift_row = QHBoxLayout()
        shift_row.addWidget(QLabel("Mover desde la línea elegida hasta el final"))
        self.shift = QDoubleSpinBox()
        self.shift.setRange(-30, 30)
        self.shift.setDecimals(2)
        self.shift.setSingleStep(0.1)
        self.shift.setSuffix(" s")
        self.shift.setAccessibleName("Segundos para mover desde la línea elegida hasta el final")
        shift_row.addWidget(self.shift)
        btn_shift = QPushButton("Aplicar")
        btn_shift.clicked.connect(self.apply_shift)
        shift_row.addWidget(btn_shift)
        shift_row.addStretch(1)
        layout.addLayout(shift_row)

        buttons = QDialogButtonBox()
        buttons.addButton("Guardar cambios", QDialogButtonBox.AcceptRole)
        buttons.addButton("Cancelar", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        QShortcut(QKeySequence("K"), self, activated=self.mark)
        QShortcut(QKeySequence(","), self, activated=lambda: self.nudge(-0.05))
        QShortcut(QKeySequence("."), self, activated=lambda: self.nudge(0.05))
        QShortcut(QKeySequence("R"), self, activated=self.next_review)
        QShortcut(QKeySequence("A"), self, activated=self.realign)

        self.song = song
        self._active = None
        self._review: dict[int, list[str]] = {}
        self._worker = _AlignWorker()
        self._worker.activity.connect(self._got_activity)
        self._worker.aligned.connect(self._realigned)
        self._filling = False
        self.populate()
        if song.has_stems():
            self._worker.load_activity(song.vocals_path)
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self._highlighted = None

    # ---- árbol --------------------------------------------------------------
    def populate(self) -> None:
        from .. import alignment

        self._filling = True
        self.tree.clear()
        self._review = alignment.review_lines(self.lyrics, self._active)
        for li, line in enumerate(self.lyrics.lines):
            top = QTreeWidgetItem([line.text, fmt_ts(line.start), fmt_ts(line.end), ""])
            top.setData(0, Qt.UserRole, (li, -1))
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            self._paint_line(top, li)
            for wi, w in enumerate(line.words):
                conf = "" if w.score is None else f"{int(w.score * 100)} %"
                child = QTreeWidgetItem([w.text, fmt_ts(w.start), fmt_ts(w.end), conf])
                child.setData(0, Qt.UserRole, (li, wi))
                child.setFlags(child.flags() | Qt.ItemIsEditable)
                if w.score is not None and w.score < 0.25:
                    for c in range(4):
                        child.setForeground(c, QColor(255, 160, 60))
                top.addChild(child)
            self.tree.addTopLevelItem(top)
        self.tree.expandAll()
        self._filling = False
        self._update_review_label()

    def _paint_line(self, top: QTreeWidgetItem, li: int) -> None:
        """Confianza de la línea y, si conviene revisarla, en naranja con el motivo."""
        from .. import alignment

        conf = alignment.line_confidence(self.lyrics.lines[li])
        top.setText(3, "" if conf is None else f"{int(conf * 100)} %")
        reasons = self._review.get(li)
        color = QColor(255, 160, 60) if reasons else self.tree.palette().text().color()
        for c in range(4):
            top.setForeground(c, color)
            top.setToolTip(c, "Revisar: " + "; ".join(reasons) if reasons else "")

    def _update_review_label(self) -> None:
        n = len(self._review)
        self.review_label.setText("Todo parece bien colocado" if n == 0 else
                                  f"{n} línea{'s' if n != 1 else ''} para revisar")
        self.btn_next_review.setEnabled(n > 0)

    def _recheck(self, lines) -> None:
        from .. import alignment

        self._review = alignment.review_lines(self.lyrics, self._active)
        for li in lines:
            self._paint_line(self.tree.topLevelItem(li), li)
        self._update_review_label()

    def _refresh_line(self, li: int) -> None:
        self._filling = True
        line = self.lyrics.lines[li]
        line.update_bounds()
        top = self.tree.topLevelItem(li)
        top.setText(1, fmt_ts(line.start))
        top.setText(2, fmt_ts(line.end))
        for wi, w in enumerate(line.words):
            child = top.child(wi)
            child.setText(1, fmt_ts(w.start))
            child.setText(2, fmt_ts(w.end))
            child.setText(3, "" if w.score is None else f"{int(w.score * 100)} %")
            for c in range(4):
                child.setForeground(c, self.tree.palette().text().color())
            if w.score is not None and w.score < 0.25:
                for c in range(4):
                    child.setForeground(c, QColor(255, 160, 60))
        self._filling = False
        self._recheck([li])

    def _double_click(self, item: QTreeWidgetItem, column: int) -> None:
        li, wi = item.data(0, Qt.UserRole)
        if wi >= 0 and column in (1, 2):
            self.tree.editItem(item, column)

    def _item_edited(self, item: QTreeWidgetItem, column: int) -> None:
        if self._filling:
            return
        li, wi = item.data(0, Qt.UserRole)
        if wi < 0:
            return
        w = self.lyrics.lines[li].words[wi]
        try:
            if column == 1:
                value = parse_ts(item.text(1))
                dur = (w.end - w.start) if (w.end is not None and w.start is not None) else 0.3
                w.start = value
                if w.end is None or w.end <= value:
                    w.end = value + max(0.1, dur)
            elif column == 2:
                value = parse_ts(item.text(2))
                w.end = max(value, (w.start or 0) + 0.05)
            elif column == 0:
                w.text = item.text(0).strip() or w.text
                line = self.lyrics.lines[li]
                line.text = " ".join(x.text for x in line.words)
                self.tree.topLevelItem(li).setText(0, line.text)
            w.score = None
            w.manual = True
            self.changed = True
        except ValueError as exc:
            QMessageBox.warning(self, "Tiempo no válido", f"{exc}\nEscribe, por ejemplo, 1:23.45")
        self._refresh_line(li)

    def _selected(self) -> list[tuple[int, int]]:
        out = []
        for item in self.tree.selectedItems():
            out.append(item.data(0, Qt.UserRole))
        if not out and self.tree.currentItem() is not None:
            out.append(self.tree.currentItem().data(0, Qt.UserRole))
        return out

    def _select(self, li: int, wi: int) -> None:
        top = self.tree.topLevelItem(li)
        item = top.child(wi) if wi >= 0 else top
        self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item)

    # ---- acciones -------------------------------------------------------------
    def listen(self) -> None:
        sel = self._selected()
        if not sel or not self.load_player():
            return
        li, wi = sel[0]
        line = self.lyrics.lines[li]
        t = line.words[wi].start if wi >= 0 else line.start
        self.player.seek(max(0.0, (t or 0.0) - 1.0))
        if not self.player.playing:
            try:
                self.player.play()
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(self, "No se pudo reproducir", str(exc))

    def _pause(self) -> None:
        if self.player.playing:
            self.player.pause()

    def mark(self) -> None:
        sel = self._selected()
        if not sel:
            return
        li, wi = sel[0]
        if wi < 0:
            wi = 0
        line = self.lyrics.lines[li]
        if not line.words:
            return
        t = self.player.time
        w = line.words[wi]
        w.start = t
        w.score = None
        w.manual = True
        # El fin de la palabra anterior pasa a ser este instante
        flat = [(a, b) for a, l in enumerate(self.lyrics.lines) for b in range(len(l.words))]
        k = flat.index((li, wi))
        if k > 0:
            pa, pb = flat[k - 1]
            prev = self.lyrics.lines[pa].words[pb]
            if prev.start is not None and prev.start < t and (prev.end is None or prev.end > t
                                                               or t - prev.end < 0.6):
                prev.end = t
                self._refresh_line(pa)
        if w.end is None or w.end <= t:
            w.end = t + 0.3
        nxt = flat[k + 1] if k + 1 < len(flat) else None
        if nxt is not None:
            nw = self.lyrics.lines[nxt[0]].words[nxt[1]]
            if nw.start is not None and w.end > nw.start:
                w.end = max(t + 0.05, nw.start)
        self.changed = True
        self._refresh_line(li)
        if nxt is not None:
            self._select(*nxt)

    def nudge(self, delta: float) -> None:
        touched = set()
        for li, wi in self._selected():
            line = self.lyrics.lines[li]
            words = line.words if wi < 0 else [line.words[wi]]
            for w in words:
                if w.start is not None:
                    w.start = max(0.0, w.start + delta)
                if w.end is not None:
                    w.end = max(0.0, w.end + delta)
                w.score = None
                w.manual = True
            touched.add(li)
        for li in touched:
            self._refresh_line(li)
        self.changed = self.changed or bool(touched)

    def next_review(self) -> None:
        if not self._review:
            return
        sel = self._selected()
        cur = sel[0][0] if sel else -1
        order = sorted(self._review)
        li = next((i for i in order if i > cur), order[0])
        self._select(li, -1)

    def realign(self) -> None:
        if not self.btn_realign.isEnabled():
            return
        lines = sorted({li for li, _wi in self._selected()})
        if not lines:
            return
        known = [self.lyrics.lines[i] for i in lines]
        starts = [l.start for l in known if l.start is not None]
        ends = [l.end for l in known if l.end is not None]
        if not starts:
            QMessageBox.information(self, "Colocar con IA",
                                    "Marca antes con K dónde empieza la línea, y vuelve a probar.")
            return
        # Desde un segundo antes del inicio hasta algo después del final, con sitio para todas
        # las palabras aunque ahora estén aplastadas (medio segundo por palabra como mínimo)
        n_words = sum(len(l.words) for l in known)
        start = max(0.0, min(starts) - 1.0)
        end = max(max(ends) if ends else min(starts), min(starts) + 0.5 * n_words) + 1.5
        self.btn_realign.setEnabled(False)
        self.btn_realign.setText("Colocando… (la primera vez carga el modelo)")
        self._pending = lines
        self._worker.realign(self.song.vocals_path, copy.deepcopy(self.lyrics), lines, start, end)

    def _realigned(self, lyrics, score, error: str) -> None:
        self.btn_realign.setEnabled(True)
        self.btn_realign.setText("Colocar con IA (A)")
        lines = getattr(self, "_pending", [])
        if error or lyrics is None:
            QMessageBox.warning(self, "Colocar con IA",
                                f"No se ha podido colocar la línea.\n{error}" if error else
                                "La IA no ha encontrado la línea ahí. Marca con K dónde empieza "
                                "y vuelve a probar.")
            return
        for li in lines:
            self.lyrics.lines[li] = lyrics.lines[li]
            self._refresh_line(li)
        self.changed = True

    def _got_activity(self, active) -> None:
        self._active = active
        self._recheck(range(len(self.lyrics.lines)))

    def apply_shift(self) -> None:
        delta = self.shift.value()
        sel = self._selected()
        if not delta or not sel:
            return
        self.lyrics.shift(delta, from_line=sel[0][0])
        self.changed = True
        for li in range(sel[0][0], len(self.lyrics.lines)):
            self._refresh_line(li)

    def _tick(self) -> None:
        t = self.player.time
        self.now.setText(fmt_ts(t))
        if not self.player.playing:
            return
        pos = self.lyrics.word_at(t)
        if pos == self._highlighted:
            return
        if self._highlighted is not None:
            li, wi = self._highlighted
            item = self.tree.topLevelItem(li).child(wi)
            if item:
                item.setBackground(0, Qt.transparent)
        self._highlighted = pos
        if pos is not None:
            item = self.tree.topLevelItem(pos[0]).child(pos[1])
            if item:
                item.setBackground(0, QColor(70, 90, 40))
                self.tree.scrollToItem(item)

    def accept(self) -> None:
        self.timer.stop()
        for line in self.lyrics.lines:
            line.update_bounds()
        super().accept()

    def reject(self) -> None:
        if self.changed:
            box = QMessageBox(QMessageBox.Question, "Descartar cambios",
                              "Has cambiado tiempos. ¿Salir sin guardarlos?", parent=self)
            btn = box.addButton("Salir sin guardar", QMessageBox.DestructiveRole)
            box.addButton("Seguir editando", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is not btn:
                return
        self.timer.stop()
        super().reject()


# ---- panel de letra en la ventana principal ----------------------------------------
class LyricsPanel(QWidget):
    """Estado de la letra de la canción elegida, botones y vista previa."""

    request_sync = Signal(bool)  # transcribir=True ignora la letra y escucha la voz
    lyrics_changed = Signal()

    def __init__(self, library: lib.Library, parent=None):
        super().__init__(parent)
        self.library = library
        self.song: lib.Song | None = None
        self.lyrics: Lyrics | None = None
        self.player = None
        self.load_player = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 16, 0, 0)

        self.info = QLabel("")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)

        form = QFormLayout()
        self.lang = language_combo(auto=True)
        self.lang.currentIndexChanged.connect(self._language_changed)
        form.addRow("Idioma", self.lang)
        layout.addLayout(form)

        row1 = QHBoxLayout()
        self.btn_edit = QPushButton("Pegar o editar letra…")
        self.btn_edit.clicked.connect(self.edit_text)
        self.btn_search = QPushButton("Buscar en internet…")
        self.btn_search.clicked.connect(self.search)
        row1.addWidget(self.btn_edit)
        row1.addWidget(self.btn_search)
        layout.addLayout(row1)

        row2 = QHBoxLayout()
        self.btn_sync = QPushButton("Sincronizar")
        self.btn_sync.setToolTip("Coloca cada palabra en su sitio escuchando la pista de voz (IA local)")
        self.btn_sync.clicked.connect(lambda: self.request_sync.emit(False))
        self.btn_transcribe = QPushButton("Transcribir de la voz")
        self.btn_transcribe.setToolTip("Crea la letra escuchando la voz con Whisper (para canciones sin letra)")
        self.btn_transcribe.clicked.connect(self._transcribe)
        self.btn_timing = QPushButton("Corregir tiempos…")
        self.btn_timing.clicked.connect(self.edit_timing)
        self.btn_export = QPushButton("Exportar LRC…")
        self.btn_export.clicked.connect(self.export_lrc)
        for b in (self.btn_sync, self.btn_transcribe, self.btn_timing, self.btn_export):
            row2.addWidget(b)
        layout.addLayout(row2)

        self.preview = LyricsPreview()
        layout.addWidget(self.preview, 1000)
        layout.addStretch(1)  # sin letra no hay recuadro: lo demás se queda arriba

    def set_song(self, song: lib.Song | None, busy: bool = False) -> None:
        changed = song is None or self.song is None or song.id != self.song.id \
            or song.updated_at != self.song.updated_at
        self.song = song
        if changed:
            self.lyrics = song.load_lyrics() if song else None
            self.preview.set_lyrics(self.lyrics)
        self.preview.setVisible(bool(self.lyrics and self.lyrics.lines))
        self.lang.blockSignals(True)
        self.lang.setCurrentIndex(max(0, self.lang.findData(song.language if song else "")))
        self.lang.blockSignals(False)
        has = bool(self.lyrics and self.lyrics.lines)
        stems = bool(song and song.has_stems())
        for b in (self.btn_edit, self.btn_search, self.lang):
            b.setEnabled(song is not None and not busy)
        # 0.21: lo que aún no se puede usar se oculta (antes salía gris sin decir por qué);
        # el texto de arriba explica cuándo aparece
        synced = has and bool(self.lyrics and self.lyrics.is_synced())
        self.btn_sync.setVisible(has and stems)
        self.btn_transcribe.setVisible(stems)
        self.btn_timing.setVisible(synced)
        self.btn_export.setVisible(has and bool(self.lyrics and self.lyrics.has_line_times()))
        for b in (self.btn_sync, self.btn_transcribe, self.btn_timing):
            b.setEnabled(not busy)
        self.info.setText(self._info_text(song, has, stems))

    def _info_text(self, song, has: bool, stems: bool) -> str:
        if song is None:
            return ""
        status = song.lyrics_status
        if status == lib.LYR_ERROR:
            return f"Error con la letra: {song.lyrics_error}"
        if status == lib.LYR_MISSING:
            return (f"No hay letra todavía ({song.lyrics_error or 'no se encontró'}). "
                    "Pégala, búscala o transcríbela de la voz.")
        if not has:
            return "Sin letra. Se busca sola al terminar de separar, o pégala tú."
        src = SOURCE_LABELS.get(self.lyrics.source, self.lyrics.source)
        n = len(self.lyrics.words)
        if self.lyrics.is_synced():
            from .. import alignment

            low = len(alignment.review_lines(self.lyrics))
            extra = (f" {low} línea{'s' if low != 1 else ''} para revisar en «Corregir tiempos»."
                     if low else "")
            return f"Letra {src}, {n} palabras sincronizadas.{extra}{self._match_text()}"
        if not stems:
            return f"Letra {src} ({n} palabras). Se sincroniza cuando estén separadas las pistas."
        return f"Letra {src} ({n} palabras), sin sincronizar.{self._match_text()}"

    def _match_text(self) -> str:
        m = getattr(self.lyrics, "match", None)
        if m is None:
            return ""
        if m < 0.5:
            return (f" Solo coincide un {m:.0%} con lo que se canta: puede ser de otra versión."
                    " Prueba «Buscar en internet» o pégala a mano.")
        return f" Coincide un {m:.0%} con lo que se canta."

    def update_time(self, t: float) -> None:
        self.preview.update_time(t)

    # ---- acciones -------------------------------------------------------------
    def _save(self, lyrics: Lyrics | None) -> None:
        self.library.save_lyrics(self.song.id, lyrics)
        self.song = self.library.get(self.song.id)
        self.lyrics = self.song.load_lyrics()
        self.preview.set_lyrics(self.lyrics)
        self.preview.setVisible(bool(self.lyrics and self.lyrics.lines))
        self.lyrics_changed.emit()

    def _language_changed(self) -> None:
        if not self.song:
            return
        code = self.lang.currentData()
        self.library.update(self.song.id, language=code)
        if self.lyrics:
            self.lyrics.language = code
            self.lyrics.save(self.song.folder_path)
        self.song = self.library.get(self.song.id)
        self.lyrics_changed.emit()

    def edit_text(self) -> None:
        dlg = LyricsTextDialog(self.song, self.lyrics, self)
        if dlg.exec() and dlg.result_lyrics is not None:
            new = dlg.result_lyrics
            same_text = self.lyrics is not None and new.text == self.lyrics.text
            self._save(new if new.lines else None)
            if new.lines and not same_text and self.song.has_stems():
                self.request_sync.emit(False)

    def search(self) -> None:
        dlg = LyricsSearchDialog(self.song, self)
        if dlg.exec():
            lyr = dlg.to_lyrics(self.lang.currentData())
            if lyr:
                self._save(lyr)
                if self.song.has_stems():
                    self.request_sync.emit(False)

    def _transcribe(self) -> None:
        if self.lyrics and self.lyrics.lines and self.lyrics.source != "transcripcion":
            box = QMessageBox(QMessageBox.Question, "Transcribir de la voz",
                              "Se cambiará la letra actual por lo que entienda la IA al escuchar la voz. "
                              "¿Seguir?", parent=self)
            btn = box.addButton("Transcribir", QMessageBox.AcceptRole)
            box.addButton("Cancelar", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is not btn:
                return
        self.request_sync.emit(True)

    def edit_timing(self) -> None:
        dlg = TimingEditor(self.song, self.lyrics, self.player, self.load_player, self)
        if dlg.exec() and dlg.changed:
            self._save(dlg.lyrics)

    def export_lrc(self) -> None:
        name = f"{self.song.display_name}.lrc".replace("/", "-").replace("\\", "-")
        path, _ = QFileDialog.getSaveFileName(self, "Exportar letra", str(Path.home() / "Music" / name),
                                              "LRC (*.lrc)")
        if path:
            Path(path).write_text(to_lrc(self.lyrics, self.song.title, self.song.artist), encoding="utf-8")
