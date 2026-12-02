"""Cantantes (0.13): perfiles con avatar, tono preferido, historial y récords por canción."""
from __future__ import annotations

import secrets

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import (
    QAbstractItemView,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..profiles import AVATARS, KEY_RANGE, Profile, ProfileBook

PHOTO_PX = 256


def _date(iso: str) -> str:
    """«2026-11-30T21:05:00» -> «30/11/2026»."""
    if not iso or len(iso) < 10:
        return ""
    y, m, d = iso[:10].split("-")
    return f"{d}/{m}/{y}"


def _score(value) -> str:
    return "—" if value is None else f"{int(value):,}".replace(",", ".")


class ProfilesDialog(QDialog):
    changed = Signal()

    def __init__(self, book: ProfileBook, song_label=None, parent=None, select: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Cantantes")
        self.resize(860, 560)
        self.book = book
        self.song_label = song_label or (lambda sid: f"Canción {sid}")
        self.prof: Profile | None = None
        self._loading = False
        layout = QVBoxLayout(self)
        split = QSplitter(Qt.Horizontal)
        layout.addWidget(split, 1)

        # ---- izquierda: la lista ----
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._selected)
        lv.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.btn_new = QPushButton("Nuevo")
        self.btn_new.clicked.connect(self._new)
        self.btn_merge = QPushButton("Unir con…")
        self.btn_merge.setToolTip("Junta dos perfiles de la misma persona (p. ej. «Jose» y «José Luis»)")
        self.btn_merge.clicked.connect(self._merge)
        self.btn_delete = QPushButton("Borrar")
        self.btn_delete.clicked.connect(self._delete)
        for b in (self.btn_new, self.btn_merge, self.btn_delete):
            row.addWidget(b)
        lv.addLayout(row)
        split.addWidget(left)

        # ---- derecha: el perfil ----
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(8, 0, 0, 0)
        self.empty = QLabel("Aún no hay cantantes. Se crean solos al apuntarse a un turno "
                            "(desde la app o desde el móvil), o pulsa «Nuevo».")
        self.empty.setWordWrap(True)
        self.empty.setObjectName("hint")
        rv.addWidget(self.empty)
        self.detail = QWidget()
        dv = QVBoxLayout(self.detail)
        dv.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        dv.addLayout(form)
        self.name = QLineEdit()
        self.name.setMaxLength(24)
        self.name.editingFinished.connect(self._rename)
        form.addRow("Nombre", self.name)
        self.avatar = QComboBox()
        self.avatar.setAccessibleName("Avatar")
        for a in AVATARS:
            self.avatar.addItem(a, a)
        self.avatar.currentIndexChanged.connect(self._avatar_changed)
        self.color = QPushButton()
        self.color.setFixedWidth(64)
        self.color.setAccessibleName("Color del cantante")
        self.color.clicked.connect(self._pick_color)
        self.btn_photo = QPushButton("Foto…")
        self.btn_photo.setToolTip("Una foto para la tele en vez del dibujo")
        self.btn_photo.clicked.connect(self._pick_photo)
        self.btn_nophoto = QPushButton("Quitar foto")
        self.btn_nophoto.clicked.connect(self._remove_photo)
        av_row = QHBoxLayout()
        av_row.addWidget(self.avatar)
        av_row.addWidget(QLabel("Color"))
        av_row.addWidget(self.color)
        av_row.addWidget(self.btn_photo)
        av_row.addWidget(self.btn_nophoto)
        av_row.addStretch(1)
        form.addRow("Avatar", av_row)
        self.key = QSpinBox()
        self.key.setRange(-KEY_RANGE, KEY_RANGE)
        self.key.setSuffix(" semitonos")
        self.key.setAccessibleName("Tono del cantante")
        self.key.valueChanged.connect(self._key_changed)
        self.key.setToolTip("Se aplica al empezar cada turno suyo. Si cambia el tono durante una canción\n"
                            "(Ctrl+↑/↓ en la pantalla de karaoke), se le recuerda solo para esa canción.")
        key_row = QHBoxLayout()
        key_row.addWidget(self.key)
        self.song_keys = QLabel()
        self.song_keys.setObjectName("muted")
        key_row.addWidget(self.song_keys, 1)
        form.addRow("Tono preferido", key_row)
        self.stats = QLabel()
        self.stats.setWordWrap(True)
        form.addRow("Resumen", self.stats)

        dv.addWidget(QLabel("Récords por canción"))
        self.records = QTableWidget(0, 4)
        self.records.setHorizontalHeaderLabels(["Canción", "Récord", "Veces", "Última vez"])
        self.records.verticalHeader().hide()
        self.records.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.records.setSelectionBehavior(QAbstractItemView.SelectRows)
        hh = self.records.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2, 3):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        dv.addWidget(self.records, 1)
        rv.addWidget(self.detail, 1)
        split.addWidget(right)
        split.setSizes([260, 600])

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText("Cerrar")
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.refresh(select)

    # ---- lista ---------------------------------------------------------------
    def refresh(self, select: str = "") -> None:
        keep = select or (self.prof.name if self.prof else "")
        self.list.blockSignals(True)
        self.list.clear()
        for name in self.book.names():
            p = self.book.find(name)
            veces = f"{p.times_sung} vez" if p.times_sung == 1 else f"{p.times_sung} veces"
            item = QListWidgetItem(f"{p.avatar}  {p.name}   ·  {veces}")
            item.setData(Qt.UserRole, p.name)
            self.list.addItem(item)
        self.list.blockSignals(False)
        row = next((i for i in range(self.list.count())
                    if self.book.find(keep) is not None and self.list.item(i).data(Qt.UserRole) == self.book.find(keep).name),
                   0 if self.list.count() else -1)
        self.list.setCurrentRow(row)
        self._selected(row)

    def _selected(self, row: int) -> None:
        item = self.list.item(row) if row >= 0 else None
        self.prof = self.book.find(item.data(Qt.UserRole)) if item else None
        has = self.prof is not None
        self.detail.setVisible(has)
        self.empty.setVisible(not has)
        self.btn_delete.setEnabled(has)
        self.btn_merge.setEnabled(has and len(self.book.profiles) > 1)
        if has:
            self._show(self.prof)

    def _show(self, p: Profile) -> None:
        self._loading = True
        self.name.setText(p.name)
        idx = self.avatar.findData(p.avatar)
        if idx < 0:
            self.avatar.addItem(p.avatar, p.avatar)
            idx = self.avatar.count() - 1
        self.avatar.setCurrentIndex(idx)
        self.color.setStyleSheet(f"background: {p.color}; border: 1px solid #888; min-height: 20px;")
        self.btn_nophoto.setEnabled(bool(p.photo))
        self.key.setValue(int(p.key_shift))
        n = len(p.song_keys)
        general = "0 = el tono de cada canción" if not p.key_shift else "en todas sus canciones"
        self.song_keys.setText(general + (f", salvo {n} con tono propio" if n else ""))
        parts = [f"Ha cantado {p.times_sung} {'vez' if p.times_sung == 1 else 'veces'}"]
        if p.best_score is not None:
            parts.append(f"mejor nota {_score(p.best_score)}, media {_score(p.average)}")
        if p.last_sung:
            parts.append(f"la última el {_date(p.last_sung)}")
        self.stats.setText(", ".join(parts) + ".")
        recs = p.records()
        self.records.setRowCount(len(recs))
        for r, rec in enumerate(recs):
            cells = [self.song_label(rec["song_id"]), _score(rec["score"]), str(rec["times"]), _date(rec["date"])]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.records.setItem(r, c, item)
        self._loading = False

    # ---- cambios ---------------------------------------------------------------
    def _save(self) -> None:
        self.book.save()
        self.changed.emit()

    def _new(self) -> None:
        name, ok = QInputDialog.getText(self, "Nuevo cantante", "Nombre:")
        if ok and name.strip():
            p = self.book.create(name)
            self.changed.emit()
            self.refresh(p.name)

    def _rename(self) -> None:
        if self._loading or self.prof is None:
            return
        new = self.name.text().strip()
        if not new or new == self.prof.name:
            self.name.setText(self.prof.name)
            return
        other = self.book.find(new)
        if other is not None and other is not self.prof:
            ans = QMessageBox.question(self, "Unir perfiles",
                                       f"Ya hay un perfil «{other.name}». ¿Unir «{self.prof.name}» con él?\n"
                                       "Se juntan el historial, los récords y los tonos.")
            if ans != QMessageBox.Yes:
                self.name.setText(self.prof.name)
                return
        kept = self.book.rename(self.prof, new)
        self.changed.emit()
        self.refresh(kept.name)

    def _avatar_changed(self) -> None:
        if self._loading or self.prof is None:
            return
        self.prof.avatar = self.avatar.currentData()
        self._save()
        self.refresh(self.prof.name)

    def _pick_color(self) -> None:
        if self.prof is None:
            return
        c = QColorDialog.getColor(QColor(self.prof.color), self, "Color del avatar")
        if c.isValid():
            self.prof.color = c.name()
            self._save()
            self._show(self.prof)

    def _key_changed(self, value: int) -> None:
        if self._loading or self.prof is None:
            return
        self.prof.key_shift = int(value)
        self._save()

    def _pick_photo(self) -> None:
        if self.prof is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Foto del cantante", "",
                                              "Imágenes (*.png *.jpg *.jpeg *.webp *.bmp)")
        if not path:
            return
        img = QImage(path)
        if img.isNull():
            QMessageBox.warning(self, "Foto", "No se pudo abrir esa imagen.")
            return
        side = min(img.width(), img.height())  # recorte cuadrado del centro
        img = img.copy(QRect((img.width() - side) // 2, (img.height() - side) // 2, side, side))
        img = img.scaled(PHOTO_PX, PHOTO_PX, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self.book.photos_dir.mkdir(parents=True, exist_ok=True)
        name = f"{secrets.token_hex(6)}.png"
        if not img.save(str(self.book.photos_dir / name), "PNG"):
            QMessageBox.warning(self, "Foto", "No se pudo guardar la foto.")
            return
        self._remove_photo(save=False)
        self.prof.photo = name
        self._save()
        self._show(self.prof)

    def _remove_photo(self, save: bool = True) -> None:
        if self.prof is None or not self.prof.photo:
            return
        try:
            (self.book.photos_dir / self.prof.photo).unlink()
        except OSError:
            pass
        self.prof.photo = ""
        if save:
            self._save()
            self._show(self.prof)

    def _merge(self) -> None:
        if self.prof is None:
            return
        others = [n for n in self.book.names() if n != self.prof.name]
        target, ok = QInputDialog.getItem(self, "Unir perfiles",
                                          f"¿Con quién se une «{self.prof.name}»?\n"
                                          "Se queda el nombre que elijas y se juntan historial, récords y tonos.",
                                          others, 0, False)
        if ok and target:
            dst = self.book.find(target)
            self.book.merge(self.prof, dst)
            self.changed.emit()
            self.refresh(dst.name)

    def _delete(self) -> None:
        if self.prof is None:
            return
        ans = QMessageBox.question(self, "Borrar cantante",
                                   f"¿Borrar el perfil de «{self.prof.name}» con su historial y sus récords?\n"
                                   "Las puntuaciones de las canciones se quedan.")
        if ans == QMessageBox.Yes:
            self.book.delete(self.prof)
            self.prof = None
            self.changed.emit()
            self.refresh()
