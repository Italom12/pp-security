from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from sqlalchemy import select

from ..core.db import (
    KINDS, PROTO_FILE, PROTO_INTELBRAS, PROTO_ONVIF, PROTO_RTSP, PROTO_WEBCAM, PROTOCOLS,
    Channel, Device, Organization, organization_by_path, root_organization, session,
)
from ..devices import discovery, onvif_client
from ..devices.importer import DeviceRecord, read_devices
from ..licensing import license
from .widgets import page_header

VIDEO_FILTER = "Vídeos (*.mp4 *.avi *.mkv *.mov *.dav *.h264 *.ts);;Todos os arquivos (*)"


class Worker(QThread):
    """Executa uma função fora da thread da interface."""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *args, parent=None):
        super().__init__(parent)
        self.fn, self.args = fn, args

    def run(self) -> None:
        try:
            self.done.emit(self.fn(*self.args))
        except Exception as e:  # noqa: BLE001 — erro vai para a tela
            self.failed.emit(str(e) or e.__class__.__name__)


def organization_combo(selected_id: int | None = None) -> QComboBox:
    combo = QComboBox()

    def add(org: Organization) -> None:
        combo.addItem(org.path(), org.id)
        for child in org.children:
            add(child)

    add(root_organization())
    if selected_id is not None:
        idx = combo.findData(selected_id)
        if idx >= 0:
            combo.setCurrentIndex(idx)
    return combo


def apply_onvif_channels(device: Device, channels: list[onvif_client.OnvifChannel]) -> None:
    device.channels.clear()
    for i, ch in enumerate(channels, start=1):
        device.channels.append(Channel(
            number=i, name=f"{device.name} - {ch.name}", main_url=ch.main_url, sub_url=ch.sub_url,
        ))


class DeviceDialog(QDialog):
    def __init__(self, device: Device | None = None, initial: dict | None = None,
                 organization_id: int | None = None, parent=None):
        super().__init__(parent)
        self.device = device
        self.setWindowTitle("Editar dispositivo" if device else "Adicionar dispositivo")
        self.setMinimumWidth(480)
        initial = initial or {}

        self.name = QLineEdit()
        self.protocol = QComboBox()
        self.protocol.addItems(PROTOCOLS)
        self.kind = QComboBox()
        self.kind.addItems(KINDS)
        self.host = QLineEdit()
        self.browse = QPushButton("Procurar…")
        self.browse.clicked.connect(self._browse)
        host_row = QHBoxLayout()
        host_row.addWidget(self.host, 1)
        host_row.addWidget(self.browse)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.rtsp_port = QSpinBox()
        self.rtsp_port.setRange(1, 65535)
        self.onvif_port = QSpinBox()
        self.onvif_port.setRange(1, 65535)
        self.onvif_port.setToolTip("Usada para controlar câmeras PTZ (mover, zoom, posições).")
        self.username = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.channels = QSpinBox()
        self.channels.setRange(1, 256)
        self.org = organization_combo(device.organization_id if device else organization_id)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.addRow("Nome", self.name)
        form.addRow("Protocolo", self.protocol)
        form.addRow("Tipo", self.kind)
        self.host_label = QLabel("Endereço")
        form.addRow(self.host_label, host_row)
        self.port_label = QLabel("Porta do dispositivo")
        form.addRow(self.port_label, self.port)
        self.rtsp_label = QLabel("Porta RTSP")
        form.addRow(self.rtsp_label, self.rtsp_port)
        self.onvif_label = QLabel("Porta ONVIF (PTZ)")
        form.addRow(self.onvif_label, self.onvif_port)
        self.user_label = QLabel("Usuário")
        form.addRow(self.user_label, self.username)
        self.pass_label = QLabel("Senha")
        form.addRow(self.pass_label, self.password)
        self.channels_label = QLabel("Nº de canais")
        form.addRow(self.channels_label, self.channels)
        form.addRow("Organização", self.org)
        self.hint = QLabel()
        self.hint.setObjectName("Muted")
        self.hint.setWordWrap(True)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Salvar")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("Primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(self.hint)
        lay.addWidget(buttons)

        if device is not None:
            self.name.setText(device.name)
            self.protocol.setCurrentText(device.protocol)
            self.kind.setCurrentText(device.kind)
            self.host.setText(device.host)
            self.port.setValue(device.port)
            self.rtsp_port.setValue(device.rtsp_port)
            self.onvif_port.setValue(device.onvif_port or 80)
            self.username.setText(device.username)
            self.password.setText(device.password)
            self.channels.setValue(max(1, len(device.channels)))
        else:
            self.protocol.setCurrentText(initial.get("protocol", PROTO_INTELBRAS))
            self.kind.setCurrentText(initial.get("kind", "Câmera IP"))
            self.host.setText(initial.get("host", ""))
            self.name.setText(initial.get("name", ""))
            self.port.setValue(initial.get("port", 37777))
            self.rtsp_port.setValue(554)
            self.onvif_port.setValue(80)
            self.username.setText(initial.get("username", "admin"))
        self.protocol.currentTextChanged.connect(self._protocol_changed)
        self._protocol_changed(self.protocol.currentText(), keep_port=True)

    def _protocol_changed(self, proto: str, keep_port: bool = False) -> None:
        net = proto in (PROTO_INTELBRAS, PROTO_ONVIF)
        for w in (self.port_label, self.port):
            w.setVisible(net)
        for w in (self.rtsp_label, self.rtsp_port, self.onvif_label, self.onvif_port):
            w.setVisible(proto == PROTO_INTELBRAS)
        for w in (self.user_label, self.username, self.pass_label, self.password):
            w.setVisible(proto in (PROTO_INTELBRAS, PROTO_ONVIF, PROTO_RTSP))
        for w in (self.channels_label, self.channels):
            w.setVisible(proto == PROTO_INTELBRAS)
        self.browse.setVisible(proto == PROTO_FILE)
        labels = {
            PROTO_INTELBRAS: "Endereço IP / domínio",
            PROTO_ONVIF: "Endereço IP / domínio",
            PROTO_RTSP: "URL RTSP",
            PROTO_FILE: "Arquivo de vídeo",
            PROTO_WEBCAM: "Nº da webcam (0 = primeira)",
        }
        self.host_label.setText(labels[proto])
        hints = {
            PROTO_INTELBRAS: "Usa o RTSP padrão Intelbras/Dahua (porta 554). A porta 37777 é a do "
                             "cadastro do aparelho e fica guardada para referência.",
            PROTO_ONVIF: "Os canais e endereços de vídeo são lidos do aparelho ao salvar.",
            PROTO_RTSP: "Ex.: rtsp://10.0.0.20:554/stream1 — usuário e senha são inseridos "
                        "automaticamente.",
            PROTO_FILE: "Câmera de teste: o vídeo roda em loop, para testar sem câmeras reais.",
            PROTO_WEBCAM: "Câmera de teste usando a webcam deste PC.",
        }
        self.hint.setText(hints[proto])
        if not keep_port:
            if proto == PROTO_INTELBRAS:
                self.port.setValue(37777)
            elif proto == PROTO_ONVIF:
                self.port.setValue(80)

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Escolher vídeo de teste", "", VIDEO_FILTER)
        if path:
            self.host.setText(path)
            if not self.name.text():
                self.name.setText(Path(path).stem)

    def _save(self) -> None:
        proto = self.protocol.currentText()
        host = self.host.text().strip()
        if proto == PROTO_WEBCAM and not host:
            host = "0"
        if not host:
            QMessageBox.warning(self, "Campo obrigatório", f"Informe: {self.host_label.text()}.")
            return
        name = self.name.text().strip() or host

        # Consulta o ONVIF antes de mexer no dispositivo: se o usuário desistir,
        # nada fica alterado pela metade.
        found = None
        if proto == PROTO_ONVIF:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                found = onvif_client.fetch_channels(host, self.port.value(),
                                                    self.username.text().strip(),
                                                    self.password.text())
            except Exception as e:  # noqa: BLE001
                QApplication.restoreOverrideCursor()
                answer = QMessageBox.question(
                    self, "ONVIF",
                    f"Não foi possível ler os canais do dispositivo:\n{e}\n\nSalvar mesmo assim?")
                if answer != QMessageBox.StandardButton.Yes:
                    return
            else:
                QApplication.restoreOverrideCursor()

        # Limite da licença: confere antes de alterar qualquer coisa.
        old = len(self.device.channels) if self.device else 0
        if found:
            new = len(found)
        elif proto == PROTO_INTELBRAS:
            new = max(1, self.channels.value())
        else:
            new = old or 1
        ok, msg = license.can_add_channels(new - old)
        if not ok:
            QMessageBox.warning(self, "Limite da licença", msg)
            return

        dev = self.device or Device(name=name, host=host)
        dev.name = name
        dev.protocol = proto
        dev.kind = self.kind.currentText()
        dev.host = host
        dev.port = self.port.value()
        dev.rtsp_port = self.rtsp_port.value()
        dev.onvif_port = self.onvif_port.value()
        dev.username = self.username.text().strip()
        dev.password = self.password.text()
        dev.organization = session().get(Organization, self.org.currentData())

        if found:
            apply_onvif_channels(dev, found)
        elif proto == PROTO_INTELBRAS:
            dev.set_channel_count(self.channels.value())
        if not dev.channels:
            dev.set_channel_count(1)  # sem canal o dispositivo nem aparece na árvore

        if self.device is None:
            session().add(dev)
        session().commit()
        self.device = dev
        self.accept()

    def reject(self) -> None:
        session().rollback()  # descarta qualquer alteração não salva
        super().reject()


class ImportDialog(QDialog):
    """Importa a planilha de dispositivos (mesmo formato da exportação do sistema anterior)."""

    COLS = ["Linha", "Nome", "Endereço", "Protocolo", "Tipo", "Canais", "Organização", "Avisos"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Importar planilha")
        self.resize(980, 560)
        self.records: list[DeviceRecord] = []
        self.imported = 0

        pick = QPushButton("Escolher planilha (.xlsx)…")
        pick.setObjectName("Primary")
        pick.clicked.connect(self._pick)
        self.file_label = QLabel("Nenhum arquivo escolhido.")
        self.file_label.setObjectName("Muted")
        top = QHBoxLayout()
        top.addWidget(pick)
        top.addWidget(self.file_label, 1)

        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)

        self.default_user = QLineEdit("admin")
        self.default_pass = QLineEdit()
        self.default_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.skip_existing = QCheckBox("Ignorar dispositivos que já estão cadastrados (mesmo endereço)")
        self.skip_existing.setChecked(True)
        creds = QFormLayout()
        creds.addRow("Usuário para quem não tiver", self.default_user)
        creds.addRow("Senha para quem não tiver", self.default_pass)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                        | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Importar")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("Primary")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        self.buttons.accepted.connect(self._import)
        self.buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addWidget(page_header("Importar dispositivos",
                                  "Use a planilha de dispositivos exportada do seu sistema "
                                  "atual (.xlsx)."))
        lay.addLayout(top)
        lay.addWidget(self.table, 1)
        lay.addLayout(creds)
        lay.addWidget(self.skip_existing)
        lay.addWidget(self.buttons)

    def _pick(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Planilha de dispositivos", "",
                                              "Planilhas Excel (*.xlsx *.xlsm)")
        if not path:
            return
        try:
            self.records = read_devices(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Erro ao ler planilha", str(e))
            return
        self.file_label.setText(f"{Path(path).name}: {len(self.records)} dispositivo(s) encontrado(s)")
        self.table.setRowCount(len(self.records))
        for r, rec in enumerate(self.records):
            values = [rec.row, rec.name, f"{rec.host}:{rec.port}", rec.protocol, rec.kind,
                      rec.channels, rec.organization, " ".join(rec.warnings)]
            for c, v in enumerate(values):
                self.table.setItem(r, c, QTableWidgetItem(str(v)))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(self.records))
        if not self.records:
            QMessageBox.information(
                self, "Nada encontrado",
                "Não encontrei a tabela de dispositivos nesta planilha. Ela precisa ter as colunas "
                "de Protocolo, Endereço IP e Porta.")

    def _import(self) -> None:
        s = session()
        existing = {(d.host, d.port) for d in s.scalars(select(Device))}
        seen, total = set(existing), 0
        for rec in self.records:
            if self.skip_existing.isChecked() and (rec.host, rec.port) in seen:
                continue
            seen.add((rec.host, rec.port))
            total += 1 if rec.protocol == PROTO_ONVIF else max(1, rec.channels)
        ok, msg = license.can_add_channels(total)
        if not ok:
            QMessageBox.warning(self, "Limite da licença", msg)
            return
        for rec in self.records:
            if self.skip_existing.isChecked() and (rec.host, rec.port) in existing:
                continue
            dev = Device(name=rec.name, host=rec.host, port=rec.port, protocol=rec.protocol,
                         kind=rec.kind, rtsp_port=554,
                         username=rec.username or self.default_user.text().strip())
            dev.password = rec.password or self.default_pass.text()
            dev.organization = (organization_by_path(rec.organization) if rec.organization
                                else root_organization())
            # ONVIF: os canais reais vêm depois, em "Atualizar canais (ONVIF)".
            dev.set_channel_count(1 if rec.protocol == PROTO_ONVIF else rec.channels)
            s.add(dev)
            existing.add((rec.host, rec.port))
            self.imported += 1
        s.commit()
        self.accept()


class DiscoveryDialog(QDialog):
    """Busca câmeras e NVRs ONVIF na rede local."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Buscar dispositivos na rede")
        self.resize(640, 420)
        self.found: list[discovery.FoundDevice] = []
        self.chosen: discovery.FoundDevice | None = None
        self.worker: Worker | None = None

        self.search_btn = QPushButton("Buscar agora")
        self.search_btn.setObjectName("Primary")
        self.search_btn.clicked.connect(self._search)
        self.status = QLabel("Encontra aparelhos ONVIF na mesma rede deste PC.")
        self.status.setObjectName("Muted")
        top = QHBoxLayout()
        top.addWidget(self.search_btn)
        top.addWidget(self.status, 1)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Endereço IP", "Porta", "Modelo"])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(self._choose)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Adicionar selecionado")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Fechar")
        buttons.accepted.connect(self._choose)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.table, 1)
        lay.addWidget(buttons)

    def _search(self) -> None:
        self.search_btn.setEnabled(False)
        self.status.setText("Buscando…")
        self.worker = Worker(discovery.discover, 4.0, parent=self)
        self.worker.done.connect(self._show)
        self.worker.failed.connect(self._failed)
        self.worker.start()

    def _show(self, found) -> None:
        self.found = found
        self.search_btn.setEnabled(True)
        self.status.setText(f"{len(found)} dispositivo(s) encontrado(s).")
        self.table.setRowCount(len(found))
        for r, d in enumerate(found):
            for c, v in enumerate([d.ip, d.port, d.model]):
                self.table.setItem(r, c, QTableWidgetItem(str(v)))

    def _failed(self, msg: str) -> None:
        self.search_btn.setEnabled(True)
        self.status.setText(f"Falha na busca: {msg}")

    def _choose(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self.found):
            self.chosen = self.found[row]
            self.accept()

    def done(self, result: int) -> None:
        # Cobre Fechar, Esc e o X: a busca precisa terminar antes de a janela sumir.
        if self.worker is not None:
            self.worker.wait(6000)
        super().done(result)


class OrganizationDialog(QDialog):
    def __init__(self, title: str, name: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.edit = QLineEdit(name)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Nome da organização"))
        lay.addWidget(self.edit)
        lay.addWidget(buttons)

    @property
    def value(self) -> str:
        return self.edit.text().strip()
