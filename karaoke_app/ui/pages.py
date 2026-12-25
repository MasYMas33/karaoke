"""Páginas de la ventana principal desde la 0.20 (rediseño de la interfaz).

La ventana tiene un solo menú a la izquierda con cuatro sitios (Biblioteca, Turnos, Preparación y
Ajustes) y la barra del reproductor abajo. Aquí están las piezas que no son la biblioteca:

- ``TurnsPage``: la noche de karaoke (quién canta y qué), con el QR de los móviles, la música entre
  turnos y los cantantes a la vista.
- ``PrepPage``: lo que la IA está preparando (separar pistas y sincronizar la letra), con los errores.
- ``MicQuickPanel``: el menú rápido del botón Micro (encender, volumen y efecto sin ir a Ajustes).
- ``Segmented``: botones de una sola elección (el filtro de la biblioteca).
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import library as lib


def _title(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("pageTitle")
    return lab


def _muted(text: str = "") -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("muted")
    lab.setWordWrap(True)
    return lab


def card(title: str = "") -> tuple[QFrame, QVBoxLayout]:
    """Recuadro con borde (sin sombras ni degradados) y su título opcional."""
    box = QFrame()
    box.setObjectName("card")
    v = QVBoxLayout(box)
    v.setContentsMargins(16, 14, 16, 14)
    v.setSpacing(10)
    if title:
        t = QLabel(title)
        t.setObjectName("cardTitle")
        v.addWidget(t)
    return box, v


class Segmented(QWidget):
    """Botones pegados de los que solo uno está elegido (como un filtro)."""

    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], name: str, parent=None):
        super().__init__(parent)
        self.setObjectName("segmented")
        self.setAccessibleName(name)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        self.labels = dict(options)
        last = len(options) - 1
        for i, (key, label) in enumerate(options):
            b = QPushButton(label)
            b.setObjectName("segButton")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setProperty("pos", "left" if i == 0 else "right" if i == last else "middle")
            b.setProperty("key", key)
            self.group.addButton(b, i)
            self.buttons[key] = b
            h.addWidget(b)
        self.group.idClicked.connect(lambda i: self.changed.emit(self.value()))
        if options:
            self.buttons[options[0][0]].setChecked(True)

    def value(self) -> str:
        b = self.group.checkedButton()
        return b.property("key") if b is not None else ""

    def set_value(self, key: str, emit: bool = False) -> None:
        b = self.buttons.get(key)
        if b is None or b.isChecked():
            return
        b.setChecked(True)
        if emit:
            self.changed.emit(key)

    def set_count(self, key: str, count: int | None) -> None:
        b = self.buttons.get(key)
        if b is not None:
            base = self.labels[key]
            b.setText(f"{base}  {count}" if count else base)
            b.setAccessibleName(f"{base}: {count or 0}")


# ---------------------------------------------------------------------------------------------
class TurnsPage(QWidget):
    """Turnos: lo que pasa esta noche. A la izquierda quién canta; a la derecha, los móviles, la
    música entre turnos y los cantantes. Las opciones finas siguen en Ajustes."""

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        h = QHBoxLayout(self)
        h.setContentsMargins(28, 22, 28, 16)
        h.setSpacing(24)

        left = QVBoxLayout()
        left.setSpacing(12)
        head = QHBoxLayout()
        head.addWidget(_title("Turnos"))
        head.addStretch(1)
        left.addLayout(head)
        panel = host.turns_panel
        panel.title.hide()           # el título ya lo pone la página
        panel.btn_profiles.hide()    # los cantantes tienen su recuadro a la derecha
        panel.layout().setContentsMargins(0, 0, 0, 0)
        box, bv = card()
        bv.addWidget(panel)
        left.addWidget(box, 1)
        # Canciones que piden los invitados y no están (0.22); solo si se permite o queda alguna
        from .requests_panel import RequestsBox

        self.requests_card, rv = card("Canciones pedidas que no están")
        self.requests_box = RequestsBox(host.requests)
        rv.addWidget(self.requests_box)
        left.addWidget(self.requests_card, 1)
        h.addLayout(left, 1)

        side = QVBoxLayout()
        side.setSpacing(14)
        # Móviles: el QR pequeño y el interruptor
        from .party_panel import QrWidget

        box, v = card("Pedir canciones desde el móvil")
        row = QHBoxLayout()
        row.setSpacing(14)
        self.qr = QrWidget(112)
        self.qr.setAccessibleName("Código QR para apuntarse desde el móvil")
        self.qr.setVisible(False)
        row.addWidget(self.qr, 0, Qt.AlignTop)
        row.addWidget(host.party_box, 1)
        host.party_box.setStyleSheet("#partyBox { border: none; }")
        host.party_box.layout().setContentsMargins(0, 0, 0, 0)
        v.addLayout(row)
        side.addWidget(box)

        # Música entre turnos
        s = host.settings
        box, v = card("Música entre turnos")
        self.bgm_on = QCheckBox("Poner música mientras no canta nadie")
        self.bgm_on.setChecked(bool(s.bgm_enabled))
        self.bgm_on.toggled.connect(self._bgm_changed)
        v.addWidget(self.bgm_on)
        vol = QHBoxLayout()
        vol.addWidget(_muted("Volumen"))
        self.bgm_vol = QSlider(Qt.Horizontal)
        self.bgm_vol.setRange(0, 100)
        self.bgm_vol.setValue(int(round(float(s.bgm_volume) * 100)))
        self.bgm_vol.setAccessibleName("Volumen de la música entre turnos")
        self.bgm_vol.valueChanged.connect(self._bgm_changed)
        vol.addWidget(self.bgm_vol, 1)
        v.addLayout(vol)
        more = QPushButton("Qué música suena…")
        more.setObjectName("linkButton")
        more.setCursor(Qt.PointingHandCursor)
        more.clicked.connect(lambda: host.open_settings("bgm"))
        v.addWidget(more, 0, Qt.AlignLeft)
        side.addWidget(box)

        # Cantantes
        box, v = card("Cantantes")
        self.singers = _muted("")
        v.addWidget(self.singers)
        b = QPushButton("Ver y editar cantantes…")
        b.setToolTip("Foto o emoji, color, tono preferido, historial y récords de cada cantante")
        b.clicked.connect(host.open_profiles)
        v.addWidget(b, 0, Qt.AlignLeft)
        side.addWidget(box)
        side.addStretch(1)

        holder = QWidget()
        holder.setFixedWidth(340)
        holder.setLayout(side)
        side.setContentsMargins(0, 0, 0, 0)
        h.addWidget(holder)
        self.refresh()

    def _bgm_changed(self, *_args) -> None:
        s = self.host.settings
        s.bgm_enabled = self.bgm_on.isChecked()
        s.bgm_volume = self.bgm_vol.value() / 100.0
        s.save()

    def refresh(self) -> None:
        s = self.host.settings
        for w, val in ((self.bgm_on, bool(s.bgm_enabled)),):
            if w.isChecked() != val:
                w.blockSignals(True)
                w.setChecked(val)
                w.blockSignals(False)
        names = self.host.profiles.names()
        self.singers.setText(" · ".join(names[:12]) + (" …" if len(names) > 12 else "") if names else
                             "Aún no hay cantantes. Se crean solos al apuntar a alguien en un turno.")
        matrix, _url = self.host.party_qr()
        self.qr.set_matrix(matrix)
        self.qr.setVisible(matrix is not None)
        self.requests_card.setVisible(bool(s.party_asks) or bool(self.host.requests.list.items))


# ---------------------------------------------------------------------------------------------
class PrepPage(QWidget):
    """Preparación: la cola de la IA (separar pistas y sincronizar la letra) y los errores."""

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        v = QVBoxLayout(self)
        v.setContentsMargins(28, 22, 28, 16)
        v.setSpacing(14)
        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(4)
        col.addWidget(_title("Preparación"))
        self.engine = _muted("")
        col.addWidget(self.engine)
        head.addLayout(col, 1)
        self.btn_pause = QPushButton("Pausar")
        self.btn_pause.setToolTip("Para la preparación después de la canción que está en marcha")
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_all = QPushButton("Preparar todo lo pendiente")
        self.btn_all.setToolTip(host.act_analyze_all.toolTip())
        self.btn_all.clicked.connect(host.act_analyze_all.trigger)
        head.addWidget(self.btn_pause, 0, Qt.AlignTop)
        head.addWidget(self.btn_all, 0, Qt.AlignTop)
        v.addLayout(head)

        box, bv = card()
        bv.addWidget(host.queue_panel)
        host.queue_panel.title.setText("En cola")
        v.addWidget(box, 3)

        self.err_box, ev = card("Con error")
        self.err_box.setObjectName("errorCard")
        self.errors = QListWidget()
        self.errors.setObjectName("errorList")
        self.errors.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.errors.setAccessibleName("Canciones con error")
        self.errors.setWordWrap(True)
        self.errors.itemDoubleClicked.connect(lambda _i: self._show_in_library())
        ev.addWidget(self.errors, 1)
        row = QHBoxLayout()
        self.btn_retry = QPushButton("Reintentar")
        self.btn_retry.setObjectName("primary")
        self.btn_retry.clicked.connect(self._retry)
        self.btn_show = QPushButton("Ver en la biblioteca")
        self.btn_show.clicked.connect(self._show_in_library)
        row.addWidget(self.btn_retry)
        row.addWidget(self.btn_show)
        row.addStretch(1)
        ev.addLayout(row)
        v.addWidget(self.err_box, 2)
        self.refresh()

    def set_engine_text(self, text: str) -> None:
        self.engine.setText(text)

    def _toggle_pause(self) -> None:
        jobs = self.host.jobs
        if jobs.paused:
            jobs.resume()
        else:
            jobs.pause(interrupt_lyrics=False)
        self.refresh()
        self.host._queue_changed()

    def _selected_errors(self) -> list[int]:
        items = self.errors.selectedItems() or [self.errors.item(i) for i in range(self.errors.count())]
        return [it.data(Qt.UserRole) for it in items if it is not None]

    def _retry(self) -> None:
        ids = self._selected_errors()
        if ids:
            self.host.analyze_songs(ids, first=True)

    def _show_in_library(self) -> None:
        ids = self._selected_errors()
        self.host.show_library("error")
        if ids:
            self.host.select_song(ids[0])

    def refresh(self) -> None:
        jobs = self.host.jobs
        self.btn_pause.setText("Seguir" if jobs.paused else "Pausar")
        self.btn_pause.setEnabled(jobs.paused or bool(jobs.pending_jobs() or jobs.current_job))
        selected = {it.data(Qt.UserRole) for it in self.errors.selectedItems()}
        self.errors.clear()
        for song in self.host.library.all_songs():
            if song.status == lib.ERROR:
                why = song.error or "no se pudieron separar las pistas"
            elif song.lyrics_status == lib.LYR_ERROR:
                why = song.lyrics_error or "no se pudo sincronizar la letra"
            else:
                continue
            if jobs.is_busy(song.id):
                continue
            item = QListWidgetItem(f"{song.display_name}\n{why.strip().splitlines()[0][:160]}")
            item.setData(Qt.UserRole, song.id)
            item.setToolTip(why)
            self.errors.addItem(item)
            item.setSelected(song.id in selected)
        n = self.errors.count()
        self.err_box.setVisible(n > 0)
        self.btn_retry.setText("Reintentar" if n <= 1 else "Reintentar las marcadas")


# ---------------------------------------------------------------------------------------------
class MicQuickPanel(QFrame):
    """Lo que se toca del micro mientras se canta: encender, volumen y efecto. Lo demás, en Ajustes."""

    def __init__(self, host, parent=None):
        super().__init__(parent, Qt.Popup)
        self.host = host
        self.setObjectName("micQuick")
        self.setAccessibleName("Micrófono")
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 14)
        v.setSpacing(10)
        t = QLabel("Micrófono")
        t.setObjectName("cardTitle")
        v.addWidget(t)
        self.on = QCheckBox("Encendido")
        self.on.toggled.connect(host.set_mic_enabled)
        v.addWidget(self.on)
        row = QHBoxLayout()
        row.addWidget(_muted("Volumen"))
        self.volume = QSlider(Qt.Horizontal)
        self.volume.setRange(0, 200)
        self.volume.setAccessibleName("Volumen del micro")
        self.volume.valueChanged.connect(self._volume_changed)
        self.vol_label = _muted("")
        self.vol_label.setMinimumWidth(42)
        row.addWidget(self.volume, 1)
        row.addWidget(self.vol_label)
        v.addLayout(row)
        v.addWidget(_muted("Efecto"))
        self.preset = QComboBox()
        self.preset.setAccessibleName("Efecto de voz")
        self.preset.activated.connect(self._preset_chosen)
        v.addWidget(self.preset)
        more = QPushButton("Más ajustes del micro…")
        more.setObjectName("linkButton")
        more.setCursor(Qt.PointingHandCursor)
        more.clicked.connect(lambda: (self.hide(), host.open_settings("micro")))
        v.addWidget(more, 0, Qt.AlignLeft)
        self.setFixedWidth(300)

    def sync(self) -> None:
        mp = self.host.mic_panel
        self.on.blockSignals(True)
        self.on.setChecked(bool(self.host.player.mic_enabled))
        self.on.blockSignals(False)
        self.volume.blockSignals(True)
        self.volume.setValue(int(round(mp.volume.value() * 100)))
        self.volume.blockSignals(False)
        self.vol_label.setText(f"{self.volume.value()} %")
        self.preset.clear()
        for i in range(mp.preset.count()):
            self.preset.addItem(mp.preset.itemText(i), mp.preset.itemData(i))
        self.preset.setCurrentIndex(mp.preset.currentIndex())

    def _volume_changed(self, value: int) -> None:
        self.vol_label.setText(f"{value} %")
        self.host.mic_panel.volume.set_value(value / 100.0)
        self.host.mic_panel._params_changed()

    def _preset_chosen(self, index: int) -> None:
        mp = self.host.mic_panel
        mp.preset.setCurrentIndex(index)
        mp.preset.activated.emit(index)

    def popup_over(self, button: QWidget) -> None:
        self.sync()
        self.adjustSize()
        pos = button.mapToGlobal(button.rect().topRight())
        self.move(pos.x() - self.width(), pos.y() - self.height() - 6)
        self.show()
        self.on.setFocus()
