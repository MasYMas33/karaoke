"""Modo fiesta: interruptor en Turnos y las secciones «Modo fiesta» y «Música entre turnos» de Ajustes."""
from __future__ import annotations

import sys

from PySide6.QtCore import QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import party


class QrWidget(QWidget):
    """Muestra un código QR (matriz de módulos)."""

    def __init__(self, size: int = 220, parent=None):
        super().__init__(parent)
        self.matrix: list[list[bool]] | None = None
        self.setFixedSize(size, size)

    def set_matrix(self, matrix) -> None:
        self.matrix = matrix
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(255, 255, 255))
        m = self.matrix
        if m:
            n = len(m)
            cell = min(self.width(), self.height()) / n
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(20, 18, 28))
            for r, row in enumerate(m):
                for c, dark in enumerate(row):
                    if dark:
                        p.drawRect(QRectF(c * cell, r * cell, cell + 0.5, cell + 0.5))
        p.end()


class PartyBox(QFrame):
    """Recuadro en el panel de Turnos: modo fiesta sí / no y la dirección para los móviles."""

    toggled = Signal(bool)
    options_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("partyBox")
        self.setStyleSheet("#partyBox { border: 1px solid #3a3550; border-radius: 8px; }")
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(6)
        row = QHBoxLayout()
        self.btn = QPushButton("Activar modo fiesta")
        self.btn.setCheckable(True)
        self.btn.setToolTip("Los invitados se apuntan a cantar desde el móvil escaneando un código QR "
                            "en la tele (sin instalar nada y sin conectarse a tu wifi)")
        self.btn.toggled.connect(self.toggled)
        self.btn_opts = QPushButton("Ver el QR…")
        self.btn_opts.setToolTip("Código QR en grande y opciones (Ajustes > Modo fiesta)")
        self.btn_opts.clicked.connect(self.options_requested)
        row.addWidget(self.btn, 1)
        row.addWidget(self.btn_opts)
        v.addLayout(row)
        self.info = QLabel("")
        self.info.setObjectName("muted")
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.info)
        self.set_state(False, "")

    def set_state(self, on: bool, url: str, error: str = "", remote: str = "") -> None:
        self.btn.blockSignals(True)
        self.btn.setChecked(on)
        self.btn.blockSignals(False)
        self.btn.setText("Modo fiesta activado" if on else "Activar modo fiesta")
        self.btn.setObjectName("primary" if on else "")
        self.btn.style().unpolish(self.btn)
        self.btn.style().polish(self.btn)
        if error:
            self.info.setText(error)
        elif on and remote:
            self.info.setText(f"{remote}\nEl código QR sale en la pantalla de karaoke y en «Ver el QR».")
        elif on:
            self.info.setText("Desde el móvil, en la misma wifi. El código QR sale en la pantalla de karaoke "
                              "y en «Ver el QR».")
        else:
            self.info.setText("Tus amigos ponen canciones en la cola desde su móvil: actívalo y que "
                              "escaneen el código QR de la tele.")


class PartyPage(QWidget):
    """Ajustes > Modo fiesta: QR grande, dirección y opciones para apuntarse desde el móvil."""

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        s = host.settings
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)

        how = QLabel("<b>Cómo funciona</b><br>"
                     "1. Enciende el modo fiesta aquí o en el panel de Turnos.<br>"
                     "2. Tus amigos escanean el código con la cámara del móvil (sin instalar nada y, con "
                     "«Entrar por internet», sin conectarse a tu wifi). "
                     "El código sale aquí y en la pantalla de karaoke entre canciones (tecla Q durante la "
                     "canción).<br>"
                     "3. Escriben su nombre, buscan una canción ya analizada y la ponen en la cola de turnos. "
                     "Desde el móvil ven la cola, en qué puesto van y pueden quitar su turno.<br><br>"
                     "<b>Privacidad</b>: la página solo se abre con el código secreto del QR, que es nuevo en "
                     "cada fiesta y caduca solo. Sin él no se ve nada, ni siquiera que hay un karaoke. "
                     "No se pide ningún dato: solo el nombre con el que se apunta cada uno.")
        how.setWordWrap(True)
        how.setTextFormat(Qt.RichText)
        v.addWidget(how)

        top = QHBoxLayout()
        self.qr = QrWidget(220)
        top.addWidget(self.qr)
        side = QVBoxLayout()
        self.state = QLabel("")
        self.state.setWordWrap(True)
        self.url = QLabel("")
        self.url.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.url.setStyleSheet("font-size: 16px; font-weight: 600;")
        self.btn_open = QPushButton("Abrir la página en este equipo")
        self.btn_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.host.party_url(local=True))))
        side.addWidget(self.state)
        side.addWidget(self.url)
        side.addWidget(self.btn_open, 0, Qt.AlignLeft)
        side.addStretch(1)
        top.addLayout(side, 1)
        v.addLayout(top)

        form = QFormLayout()
        self.on = QCheckBox("Modo fiesta encendido (los móviles pueden entrar)")
        self.on.setChecked(bool(host.party_running()))
        self.on.toggled.connect(self._toggle)
        form.addRow(self.on)
        self.remote = QCheckBox("Entrar por internet, sin conectarse a la wifi de casa")
        self.remote.setToolTip("Usa una conexión gratuita y cifrada de Cloudflare (trycloudflare.com), sin "
                               "cuenta ni puertos abiertos. La dirección es nueva y al azar en cada fiesta.")
        self.remote.setChecked(bool(s.party_remote))
        self.remote.toggled.connect(self._remote_changed)
        form.addRow(self.remote)
        code_row = QHBoxLayout()
        self.hours = QSpinBox()
        self.hours.setRange(1, 48)
        self.hours.setSuffix(" h")
        self.hours.setAccessibleName("Horas que vale el código")
        self.hours.setValue(int(s.party_hours))
        self.hours.setToolTip("Pasado ese tiempo el código deja de valer y sale uno nuevo en la tele")
        self.hours.valueChanged.connect(self._options_changed)
        self.btn_code = QPushButton("Cambiar el código ahora")
        self.btn_code.setToolTip("Los móviles que ya entraron tendrán que volver a escanear el QR "
                                 "(por ejemplo, si el enlace se ha compartido fuera de la fiesta)")
        self.btn_code.clicked.connect(self._renew)
        code_row.addWidget(self.hours)
        code_row.addWidget(self.btn_code)
        code_row.addStretch(1)
        form.addRow("El código del QR vale:", code_row)
        self.ip = QComboBox()
        self.ip.setToolTip("Si el móvil no carga la página, prueba otra dirección (el equipo puede tener varias redes)")
        ips = party.lan_ips() or ["127.0.0.1"]
        for ip in ips:
            self.ip.addItem(ip)
        if s.party_ip in ips:
            self.ip.setCurrentText(s.party_ip)
        self.ip.currentTextChanged.connect(self._ip_changed)
        form.addRow("Dirección en la wifi:", self.ip)
        self.open_ = QCheckBox("Aceptar turnos nuevos desde los móviles")
        self.open_.setToolTip("Desmárcalo para cerrar la lista (p. ej. al final de la noche) sin apagar el modo fiesta")
        self.open_.setChecked(bool(s.party_open))
        self.open_.toggled.connect(self._options_changed)
        form.addRow(self.open_)
        self.max_turns = QSpinBox()
        self.max_turns.setRange(0, 10)
        self.max_turns.setSpecialValueText("Sin límite")
        self.max_turns.setValue(int(s.party_max_turns))
        self.max_turns.setToolTip("Cuántas canciones puede tener esperando cada móvil a la vez")
        self.max_turns.valueChanged.connect(self._options_changed)
        form.addRow("Turnos esperando por móvil:", self.max_turns)

        fw = QHBoxLayout()
        self.fw_label = QLabel("")
        self.fw_label.setWordWrap(True)
        self.btn_fw = QPushButton("Permitir en el firewall")
        self.btn_fw.setToolTip("Crea una regla en el firewall de Windows para que los móviles de tu red "
                               "puedan entrar. Windows pedirá permiso de administrador.")
        self.btn_fw.clicked.connect(self._firewall)
        fw.addWidget(self.fw_label, 1)
        fw.addWidget(self.btn_fw)
        form.addRow("Firewall:", fw)
        v.addLayout(form)
        from .requests_panel import AccountBox

        title = QLabel("<b>Canciones que no están en la biblioteca</b>")
        v.addWidget(title)
        self.asks = AccountBox(host)
        v.addWidget(self.asks)
        v.addStretch(1)
        self.refresh()

    def refresh(self) -> None:
        running = self.host.party_running()
        self.on.blockSignals(True)
        self.on.setChecked(running)
        self.on.blockSignals(False)
        url = self.host.party_url()
        qr, _ = self.host.party_qr()
        self.qr.set_matrix(qr)
        self.qr.setVisible(qr is not None)
        # El código secreto no se enseña en texto: solo va dentro del QR
        self.url.setText(party.url_without_token(url) if running else "")
        err = self.host.party_error()
        remote = self.host.party_remote_status() if running else ""
        wifi = "Escanea el código con la cámara del móvil (misma wifi) para apuntarte."
        self.state.setText(err or (remote + ("\nMientras tanto, solo en la misma wifi." if remote and
                                             not url.startswith("https") else "")
                                   if remote else wifi if running else
                                   "El modo fiesta está apagado. Márcalo abajo para que aparezca el código QR."))
        self.btn_open.setEnabled(running)
        self.btn_code.setEnabled(running)
        exists = party.firewall_rule_exists()
        if sys.platform != "win32":
            self.fw_label.setText("Solo hace falta en Windows.")
            self.btn_fw.setEnabled(False)
        elif exists:
            self.fw_label.setText("Permitido: los móviles de tu red pueden entrar.")
            self.btn_fw.setText("Volver a crear la regla")
        else:
            self.fw_label.setText("Sin regla. Si el móvil no carga la página, pulsa el botón.")

    def _toggle(self, on: bool) -> None:
        self.host.set_party(on)
        self.refresh()

    def _remote_changed(self, on: bool) -> None:
        self.host.set_party_remote(on)
        self.refresh()

    def _renew(self) -> None:
        self.host.renew_party_code()
        self.refresh()

    def _ip_changed(self, ip: str) -> None:
        self.host.settings.party_ip = ip
        self.host.settings.save()
        self.host.party_settings_changed()
        self.refresh()

    def _options_changed(self, *_args) -> None:
        s = self.host.settings
        s.party_open = self.open_.isChecked()
        s.party_max_turns = self.max_turns.value()
        s.party_hours = self.hours.value()
        s.save()
        self.host.party_settings_changed()

    def _firewall(self) -> None:
        ok = party.allow_in_firewall(int(self.host.settings.party_port))
        self.refresh()
        if not ok:
            self.fw_label.setText("No se creó la regla (¿se canceló el aviso de Windows?).")


class BgmPage(QWidget):
    """Ajustes > Música entre turnos."""

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self.host = host
        s = host.settings
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        form2 = QFormLayout()
        self.bgm_on = QCheckBox("Música de fondo entre turnos, con fundido")
        self.bgm_on.setChecked(bool(s.bgm_enabled))
        self.bgm_on.toggled.connect(self._bgm_changed)
        form2.addRow(self.bgm_on)
        self.bgm_vol = QSlider(Qt.Horizontal)
        self.bgm_vol.setRange(0, 100)
        self.bgm_vol.setValue(int(round(float(s.bgm_volume) * 100)))
        self.bgm_vol.valueChanged.connect(self._bgm_changed)
        self.bgm_vol.setAccessibleName("Volumen de la música de fondo")
        form2.addRow("Volumen:", self.bgm_vol)
        frow = QHBoxLayout()
        self.bgm_folder = QLabel("")
        self.bgm_folder.setWordWrap(True)
        b1 = QPushButton("Elegir carpeta…")
        b1.clicked.connect(self._pick_folder)
        b2 = QPushButton("Usar la biblioteca")
        b2.clicked.connect(lambda: self._set_folder(""))
        frow.addWidget(self.bgm_folder, 1)
        frow.addWidget(b1)
        frow.addWidget(b2)
        form2.addRow("Qué suena:", frow)
        v.addLayout(form2)
        hint = QLabel("La música suena con la pantalla de karaoke abierta mientras no canta nadie, y baja "
                      "sola al empezar la siguiente canción. En la pantalla de karaoke: Ctrl+B la quita o "
                      "la pone y Mayús+B pasa al siguiente tema.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        v.addWidget(hint)
        v.addStretch(1)
        self._set_folder(s.bgm_folder, save=False)

    def _bgm_changed(self, *_args) -> None:
        s = self.host.settings
        s.bgm_enabled = self.bgm_on.isChecked()
        s.bgm_volume = self.bgm_vol.value() / 100.0
        s.save()

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Carpeta con la música de fondo",
                                                  self.host.settings.bgm_folder or "")
        if folder:
            self._set_folder(folder)

    def _set_folder(self, folder: str, save: bool = True) -> None:
        self.bgm_folder.setText(folder or "Canciones de la biblioteca, al azar")
        if save:
            self.host.settings.bgm_folder = folder
            self.host.settings.save()
            if getattr(self.host, "bgm", None) is not None:
                self.host.bgm.skip()
