"""Canciones pedidas por los invitados que no están en la biblioteca (0.22).

- ``Requests``: lleva cada petición de «pedida» a «lista» (descargar, importar, preparar, apuntar el turno).
- ``RequestsBox``: la lista en la página de Turnos. Nada se descarga hasta pulsar «Descargar».
- ``AccountBox``: el interruptor y la cuenta de Soulseek en Ajustes > Modo fiesta.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import library as lib
from .. import soulseek
from ..song_requests import (
    FAILED,
    GUEST_LABELS,
    LABELS,
    MAX_TEXT,
    OPEN,
    ORDERED,
    PREPARING,
    READY,
    REJECTED,
    WAITING,
    RequestList,
    clean_text,
    same_song,
)

TICKS = 5          # la ventana llama cada 100 ms; esto se mira cada medio segundo
LOST_AFTER = 10    # medios segundos sin trabajo en la cola para dar una preparación por perdida


class Requests:
    def __init__(self, host, downloader: soulseek.Downloader | None = None):
        self.host = host
        self.list = RequestList()
        self.downloader = downloader or soulseek.Downloader()
        self.apply_share()
        self.box: RequestsBox | None = None
        self._ticks = 0
        self._idle: dict[str, int] = {}  # petición -> veces seguidas sin trabajo en la cola
        self._used_breaks = False

    def apply_share(self) -> None:
        """Comparte la carpeta elegida mientras se puedan pedir canciones."""
        s = self.host.settings
        self.downloader.engine.share = s.soulseek_share if s.party_asks else ""

    # -- órdenes del dueño --
    def order(self, uids: list[str]) -> None:
        for uid in uids:
            r = self.list.get(uid)
            if r is None or r.state not in (WAITING, FAILED):
                continue
            if r.song_id and self.host.library.get(r.song_id) is not None:  # ya se bajó: solo falta prepararla
                self._prepare(uid, r.song_id)
            else:
                self.list.set(uid, state=ORDERED, detail="En espera")
                self.downloader.order(uid, r.artist, r.title)
        self.changed()

    def reject(self, uids: list[str]) -> None:
        for uid in uids:
            r = self.list.get(uid)
            if r is not None and r.state in (WAITING, FAILED, ORDERED):
                self.downloader.cancel(uid)
                self.list.set(uid, state=REJECTED, detail="")
        self.changed()

    def edit(self, uid: str, artist: str, title: str) -> None:
        r = self.list.get(uid)
        if r is not None and r.state in (WAITING, FAILED):
            self.list.set(uid, artist=artist, title=title, state=WAITING, detail="", song_id=0)
            self.changed()

    def add(self, artist: str, title: str, singer: str = "", guest: str = "") -> bool:
        ok = self.list.add(artist, title, singer, guest) is not None
        self.changed()
        return ok

    def clear_finished(self) -> None:
        for r in [r for r in self.list.items if r.state not in OPEN]:
            self.list.remove(r.uid)
        self.changed()

    # -- desde los móviles --
    def handle(self, req) -> None:
        if req.kind == "ask" and self.host.settings.party_asks:
            singer = self.host.singer_name(req.singer, req.guest)
            if self.add(req.artist, req.title, singer, req.guest):
                self.host.statusBar().showMessage(
                    f"Desde el móvil: {singer} pide «{req.title}» ({req.artist}). Está en Turnos.", 15000)
        elif req.kind == "unask":
            r = self.list.get(req.uid)
            if r is not None and r.guest == req.guest and r.state == WAITING:
                self.list.remove(req.uid)
        self.changed()

    # -- lo que va pasando --
    def tick(self) -> None:
        preparing = self.list.count(PREPARING) > 0
        if preparing or self._used_breaks:  # sin peticiones, la cola funciona como siempre
            self._used_breaks = preparing
            self.host.update_queue_pause()
        self._ticks += 1
        if self._ticks % TICKS:
            return
        events = self.downloader.take_events()
        for uid, state, text, path in events:
            self._download_event(uid, state, text, path)
        if any([self._check_ready(r) for r in self.list.items if r.state == PREPARING]) or events:
            self.changed()

    def _download_event(self, uid: str, state: str, text: str, path: str) -> None:
        r = self.list.get(uid)
        if r is None or r.state != ORDERED:  # se rechazó mientras bajaba
            if path:
                soulseek.clean_download(path)
            return
        if state != "descargada":
            self.list.set(uid, state=FAILED if state == "error" else ORDERED, detail=text)
            return
        library = self.host.library
        try:
            song = library.import_file(Path(path))
        except Exception as exc:  # noqa: BLE001 - disco lleno, archivo dañado…
            self.list.set(uid, state=FAILED, detail=f"No se pudo guardar: {exc}")
            return
        finally:
            soulseek.clean_download(path)
        # Las etiquetas de un desconocido pueden estar mal, y con ellas se busca la letra
        if not (set(soulseek.words(r.title)) <= set(soulseek.words(song.title))
                and set(soulseek.words(r.artist)) <= set(soulseek.words(song.artist or ""))):
            library.update(song.id, title=r.title, artist=r.artist)
        self._prepare(uid, song.id)
        self.host.refresh()

    def _prepare(self, uid: str, song_id: int) -> None:
        self._idle.pop(uid, None)
        self.list.set(uid, state=PREPARING, detail="", song_id=song_id)
        if not self.host._is_analyzed(self.host.library.get(song_id)):
            self.host.jobs.enqueue_analysis(song_id)
            self.host.jobs.move_song(song_id, 0)

    def _check_ready(self, r) -> bool:
        host = self.host
        song = host.library.get(r.song_id)
        if song is not None and host._is_analyzed(song):
            self.list.set(r.uid, state=READY, detail="")
            if r.guest:
                host.turns.add(song.id, r.singer, guest=r.guest)
                host._turns_changed()
            host._publish_catalog()
            return True
        if song is not None and host.jobs.is_busy(song.id):
            self._idle.pop(r.uid, None)
            return False
        self._idle[r.uid] = self._idle.get(r.uid, 0) + 1
        if self._idle[r.uid] < LOST_AFTER:
            return False
        why = "La canción ya no está en la biblioteca." if song is None else \
            (song.error if song.status == lib.ERROR else song.lyrics_error) or "No se terminó de preparar."
        self.list.set(r.uid, state=FAILED, detail=why)
        return True

    def needs_breaks(self) -> bool:
        return self.list.count(PREPARING) > 0

    def changed(self) -> None:
        self.publish()
        if self.box is not None:
            self.box.refresh()
        self.host.update_turns_badge()

    def publish(self) -> None:
        self.host.party_state.publish_asks(bool(self.host.settings.party_asks), [
            {"uid": r.uid, "cancion": r.label, "clave": same_song(r.artist, r.title), "estado": r.state,
             "texto": GUEST_LABELS.get(r.state, ""), "guest": r.guest, "abierta": r.state in OPEN}
            for r in self.list.items])

    def shutdown(self) -> None:
        self.downloader.shutdown()


class SongDialog(QDialog):
    """Artista y título (para corregir una petición o añadir una)."""

    def __init__(self, title: str, artist: str = "", song: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        form = QFormLayout(self)
        self.song, self.artist = QLineEdit(song), QLineEdit(artist)
        for w in (self.song, self.artist):
            w.setMaxLength(MAX_TEXT)
            w.setMinimumWidth(320)
            w.textChanged.connect(self._check)
        form.addRow("Título:", self.song)
        form.addRow("Artista:", self.artist)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Save).setText("Guardar")
        self.buttons.button(QDialogButtonBox.Cancel).setText("Cancelar")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form.addRow(self.buttons)
        self._check()

    def values(self) -> tuple[str, str]:
        return clean_text(self.artist.text()), clean_text(self.song.text())

    def _check(self, *_args) -> None:
        self.buttons.button(QDialogButtonBox.Save).setEnabled(all(soulseek.words(t) for t in self.values()))


class RequestsBox(QWidget):
    def __init__(self, requests: Requests, parent=None):
        super().__init__(parent)
        self.requests = requests
        requests.box = self
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.all = QCheckBox("Marcar todas las que esperan")
        self.all.clicked.connect(self._mark_all)
        v.addWidget(self.all)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setAccessibleName("Canciones pedidas por los invitados")
        self.list.itemChanged.connect(lambda _i: self._update_buttons())
        self.list.currentRowChanged.connect(lambda _r: self._update_buttons())
        self.list.itemDoubleClicked.connect(lambda _i: self._edit())
        v.addWidget(self.list, 1)
        self.hint = QLabel("")
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        v.addWidget(self.hint)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.btn_get = QPushButton("Descargar")
        self.btn_get.setObjectName("primary")
        self.btn_get.setToolTip("Busca y descarga las marcadas con tu cuenta de Soulseek, y luego las prepara")
        self.btn_get.clicked.connect(lambda: self.requests.order(self.checked((WAITING, FAILED))))
        self.btn_no = QPushButton("Rechazar")
        self.btn_no.setToolTip("Rechaza las marcadas (y para su descarga si ya había empezado)")
        self.btn_no.clicked.connect(lambda: self.requests.reject(self.checked((WAITING, FAILED, ORDERED))))
        self.btn_edit = QPushButton("Corregir…")
        self.btn_edit.setToolTip("Cambia el título o el artista de la petición elegida")
        self.btn_edit.clicked.connect(self._edit)
        self.btn_add = QPushButton("Añadir…")
        self.btn_add.setToolTip("Apunta tú una canción para descargarla")
        self.btn_add.clicked.connect(self._add)
        self.btn_clear = QPushButton("Quitar terminadas")
        self.btn_clear.clicked.connect(self.requests.clear_finished)
        for b in (self.btn_get, self.btn_no, self.btn_edit, self.btn_add, self.btn_clear):
            b.setStyleSheet("padding: 6px 8px;")
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        self.refresh()

    def _rows(self):
        return [self.list.item(i) for i in range(self.list.count())]

    def checked(self, states) -> list[str]:
        uids = [i.data(Qt.UserRole) for i in self._rows() if i.checkState() == Qt.Checked]
        return [u for u in uids if (r := self.requests.list.get(u)) is not None and r.state in states]

    def refresh(self) -> None:
        marked = {i.data(Qt.UserRole) for i in self._rows() if i.checkState() == Qt.Checked}
        cur = self.list.currentItem().data(Qt.UserRole) if self.list.currentItem() else None
        self.list.blockSignals(True)
        self.list.clear()
        for r in self.requests.list.items:
            who = f"{r.singer or 'Sin nombre'} 📱" if r.guest else "Tú"
            item = QListWidgetItem(f"{r.label}\n   {who} · {r.detail or LABELS.get(r.state, r.state)}")
            item.setData(Qt.UserRole, r.uid)
            if r.state in (WAITING, FAILED, ORDERED):
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if r.uid in marked and r.state == WAITING else Qt.Unchecked)
            self.list.addItem(item)
            if r.uid == cur:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self._update_buttons()

    def _update_buttons(self) -> None:
        reqs = self.requests.list
        waiting = [r.uid for r in reqs.items if r.state == WAITING]
        get = self.checked((WAITING, FAILED))
        self.btn_get.setText(f"Descargar ({len(get)})" if get else "Descargar")
        self.btn_get.setEnabled(bool(get))
        self.btn_no.setEnabled(bool(self.checked((WAITING, FAILED, ORDERED))))
        r = self._current()
        self.btn_edit.setEnabled(r is not None and r.state in (WAITING, FAILED))
        self.btn_clear.setEnabled(any(r.state not in OPEN for r in reqs.items))
        self.all.setVisible(len(waiting) > 1)
        self.all.setChecked(bool(waiting) and set(waiting) <= set(get))
        self.hint.setText("Nada se busca ni se descarga hasta que marques canciones y pulses «Descargar»."
                          if reqs.items else "Aún no hay peticiones. Aquí saldrán las canciones que pidan desde el móvil.")

    def _mark_all(self, on: bool) -> None:
        for i in self._rows():
            r = self.requests.list.get(i.data(Qt.UserRole))
            if r is not None and r.state == WAITING:
                i.setCheckState(Qt.Checked if on else Qt.Unchecked)
        self._update_buttons()

    def _current(self):
        item = self.list.currentItem()
        return self.requests.list.get(item.data(Qt.UserRole)) if item else None

    def _edit(self) -> None:
        r = self._current()
        if r is None or r.state not in (WAITING, FAILED):
            return
        dlg = SongDialog("Corregir la petición", r.artist, r.title, self)
        if dlg.exec() == QDialog.Accepted:
            self.requests.edit(r.uid, *dlg.values())

    def _add(self) -> None:
        dlg = SongDialog("Añadir una canción", parent=self)
        if dlg.exec() == QDialog.Accepted:
            self.requests.add(*dlg.values())


class AccountBox(QWidget):
    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        self.on = QCheckBox("Los invitados pueden pedir canciones que no están en la biblioteca")
        self.on.setChecked(bool(host.settings.party_asks))
        self.on.toggled.connect(self._toggle)
        v.addWidget(self.on)
        text = QLabel("Las peticiones salen en Turnos y no se descarga nada hasta que tú lo ordenas. Se descargan "
                      "de Soulseek con slskd, un programa libre que va dentro de la app.<br><br>"
                      "<b>Usa una cuenta solo para el karaoke</b>: si es la de tu Soulseek de siempre, se "
                      "desconectan el uno al otro. Si escribes un nombre que no existe, Soulseek crea la cuenta. "
                      "Sus normas no admiten programas automáticos y pueden cerrarla. Descarga solo música que "
                      "tengas permiso para usar.")
        text.setTextFormat(Qt.RichText)
        text.setWordWrap(True)
        text.setObjectName("muted")
        v.addWidget(text)
        form = QFormLayout()
        self.user, self.password = QLineEdit(), QLineEdit()
        self.user.setMaxLength(30)
        self.password.setEchoMode(QLineEdit.Password)
        for w in (self.user, self.password):
            w.setMaximumWidth(280)
            w.textChanged.connect(self._buttons)
        form.addRow("Usuario de Soulseek:", self.user)
        form.addRow("Contraseña:", self.password)
        v.addLayout(form)
        row = QHBoxLayout()
        self.btn_save = QPushButton("Guardar cuenta")
        self.btn_save.clicked.connect(self._save)
        self.btn_forget = QPushButton("Olvidar cuenta")
        self.btn_forget.clicked.connect(self._forget)
        self.state = QLabel("")
        self.state.setWordWrap(True)
        row.addWidget(self.btn_save)
        row.addWidget(self.btn_forget)
        row.addWidget(self.state, 1)
        v.addLayout(row)
        share = QHBoxLayout()
        self.share = QLabel("")
        self.share.setWordWrap(True)
        self.btn_share = QPushButton("Elegir carpeta…")
        self.btn_share.setAccessibleName("Elegir la carpeta que se comparte en Soulseek")
        self.btn_share.clicked.connect(self._pick_share)
        self.btn_unshare = QPushButton("No compartir")
        self.btn_unshare.clicked.connect(lambda: self._set_share(""))
        share.addWidget(self.share, 1)
        share.addWidget(self.btn_share)
        share.addWidget(self.btn_unshare)
        v.addLayout(share)
        note = QLabel("Cualquiera en Soulseek podrá ver y descargar los MP3 y FLAC de esa carpeta y sus subcarpetas: "
                      "pon solo música que puedas distribuir. Se comparte desde la primera descarga hasta que cierres "
                      "la app. Hay usuarios que no dejan descargar a quien no comparte, pero compartir no evita que "
                      "Soulseek cierre la cuenta.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        v.addWidget(note)
        self.refresh()

    def refresh(self) -> None:
        folder = self.host.settings.soulseek_share
        problem = soulseek.share_problem(folder) if folder else ""
        self.share.setText(f"Carpeta compartida: {folder}" + (f"\nNo se comparte: {problem}" if problem else "")
                           if folder else "Carpeta compartida: ninguna")
        self.btn_unshare.setEnabled(bool(folder))
        account = soulseek.load_account()
        self.user.setText(account[0] if account else "")
        self.password.clear()
        self.password.setPlaceholderText("Guardada" if account else "")
        self.btn_forget.setEnabled(account is not None)
        self.state.setText("Cuenta guardada, cifrada en este equipo." if account else "Sin cuenta: no se puede descargar.")
        self._buttons()

    def _buttons(self, *_args) -> None:
        self.btn_save.setEnabled(bool(self.user.text().strip() and self.password.text()))

    def _toggle(self, on: bool) -> None:
        self.host.settings.party_asks = bool(on)
        self.host.settings.save()
        self.host.requests.apply_share()
        self.host.requests.changed()
        self.host.turns_page.refresh()

    def _pick_share(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Carpeta para compartir en Soulseek",
                                                  self.host.settings.soulseek_share)
        if folder:
            problem = soulseek.share_problem(folder)
            if problem:
                self.share.setText(problem)
            else:
                self._set_share(folder)

    def _set_share(self, folder: str) -> None:
        self.host.settings.soulseek_share = folder
        self.host.settings.save()
        self.host.requests.apply_share()
        self.host.requests.downloader.engine.stop()  # la próxima descarga arranca ya con la carpeta nueva
        self.refresh()

    def _save(self) -> None:
        try:
            soulseek.save_account(self.user.text().strip(), self.password.text())
        except OSError as exc:
            self.state.setText(f"No se pudo guardar la cuenta: {exc}")
            return
        self.host.requests.downloader.engine.stop()  # la próxima descarga entra con la cuenta nueva
        self.refresh()

    def _forget(self) -> None:
        soulseek.forget_account()
        self.host.requests.downloader.engine.stop()
        self.refresh()
