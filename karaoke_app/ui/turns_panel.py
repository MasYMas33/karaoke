"""Panel de turnos: la lista de quién canta qué, en orden. Se reordena arrastrando."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import library as lib
from ..turns import TurnQueue


class TurnsPanel(QWidget):
    start_requested = Signal()  # cantar el primer turno
    add_requested = Signal()    # añadir la canción elegida
    changed = Signal()
    profiles_requested = Signal()  # abrir «Cantantes» (0.13)

    def __init__(self, library: lib.Library, turns: TurnQueue, parent=None, avatar=None):
        super().__init__(parent)
        self.library = library
        self.turns = turns
        self.avatar = avatar or (lambda _name: "")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        self.title = title = QLabel("Turnos para cantar")
        title.setObjectName("queueTitle")
        layout.addWidget(title)
        self.now = QLabel("")
        self.now.setObjectName("queueNow")
        self.now.setWordWrap(True)
        layout.addWidget(self.now)

        self.list = QListWidget()
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.setDefaultDropAction(Qt.MoveAction)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setWordWrap(True)
        self.list.model().rowsMoved.connect(self._rows_moved)
        self.list.itemDoubleClicked.connect(self._double_clicked)
        self.list.currentRowChanged.connect(lambda _r: self._update_buttons())
        layout.addWidget(self.list, 1)

        self.empty = QLabel("Aún no hay turnos. Elige una canción y pulsa «Añadir a turnos» "
                            "para apuntar quién la canta.")
        self.empty.setObjectName("hint")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.empty, 1)

        self.btn_start = QPushButton("Cantar el siguiente")
        self.btn_start.setObjectName("primary")
        self.btn_start.setToolTip("Abre la pantalla de karaoke con el primer turno de la lista")
        self.btn_start.clicked.connect(self.start_requested)
        layout.addWidget(self.btn_start)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.btn_add = QPushButton("Añadir canción")
        self.btn_add.setToolTip("Añade la canción elegida en la biblioteca y apunta quién la canta")
        self.btn_add.clicked.connect(self.add_requested)
        self.btn_remove = QPushButton("Quitar")
        self.btn_remove.clicked.connect(self._remove)
        self.btn_clear = QPushButton("Vaciar")
        self.btn_clear.clicked.connect(self._clear)
        for b in (self.btn_add, self.btn_remove, self.btn_clear):
            b.setStyleSheet("padding: 6px 8px;")
            row.addWidget(b)
        layout.addLayout(row)
        self.btn_profiles = QPushButton("Cantantes…")
        self.btn_profiles.setToolTip("Perfiles de cantante: avatar, tono preferido, historial y récords")
        self.btn_profiles.clicked.connect(self.profiles_requested)
        layout.addWidget(self.btn_profiles)
        self.hint = hint = QLabel("Arrastra los turnos para cambiar el orden.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.now_text = ""
        self.refresh()

    def set_now(self, text: str) -> None:
        self.now_text = text
        self.now.setText(text)
        self.now.setVisible(bool(text))

    def song_label(self, song_id: int) -> str:
        song = self.library.get(song_id)
        return song.display_name if song else "(canción borrada)"

    def refresh(self) -> None:
        self.list.blockSignals(True)
        current = self.list.currentRow()
        self.list.clear()
        for i, turn in enumerate(self.turns.turns):
            song = self.library.get(turn.song_id)
            name = song.display_name if song else "(canción borrada)"
            warn = ""
            if song and not (song.has_stems() and song.lyrics_status == lib.LYR_SYNCED):
                warn = "\n   ⚠ sin preparar" if not song.has_stems() else "\n   ⚠ letra sin sincronizar"
            face = self.avatar(turn.singer) if turn.singer else ""
            who = (f"{face} " if face else "") + (turn.singer or "Sin nombre") + ("  📱" if turn.guest else "")
            item = QListWidgetItem(f"{i + 1}. {who}\n   {name}{warn}")
            item.setData(Qt.UserRole, i)
            item.setToolTip(f"{who} canta {name}")
            self.list.addItem(item)
        if 0 <= current < self.list.count():
            self.list.setCurrentRow(current)
        self.list.blockSignals(False)
        has = bool(self.turns.turns)
        self.list.setVisible(has)
        self.empty.setVisible(not has)
        self.set_now(self.now_text)
        self._update_buttons()

    def _update_buttons(self) -> None:
        has = bool(self.turns.turns)
        self.btn_start.setEnabled(has)
        self.btn_clear.setEnabled(has)
        self.btn_remove.setEnabled(self.list.currentRow() >= 0)
        # sin turnos solo hay una cosa que hacer: añadir una canción
        for w in (self.btn_start, self.btn_remove, self.btn_clear, self.hint):
            w.setVisible(has)
        name = "" if has else "primary"
        if self.btn_add.objectName() != name:
            self.btn_add.setObjectName(name)
            self.btn_add.style().unpolish(self.btn_add)
            self.btn_add.style().polish(self.btn_add)

    def _rows_moved(self, *_args) -> None:
        order = [self.list.item(r).data(Qt.UserRole) for r in range(self.list.count())]
        old = list(self.turns.turns)
        self.turns.set_order([old[i] for i in order if 0 <= i < len(old)])
        self.refresh()
        self.changed.emit()

    def _remove(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            self.turns.remove(row)
            self.refresh()
            self.changed.emit()

    def _clear(self) -> None:
        self.turns.clear()
        self.refresh()
        self.changed.emit()

    def _double_clicked(self, item) -> None:
        """Doble clic: ese turno pasa a ser el primero y empieza."""
        row = self.list.row(item)
        self.turns.move(row, 0)
        self.refresh()
        self.start_requested.emit()
