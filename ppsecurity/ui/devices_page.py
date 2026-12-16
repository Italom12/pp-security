"""Tela de cadastro de dispositivos: organizações à esquerda, lista à direita."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QHBoxLayout, QHeaderView, QLineEdit,
    QMessageBox, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.db import PROTO_FILE, PROTO_ONVIF, Device, Organization, all_devices, root_organization, session
from ..devices import onvif_client
from ..licensing import license
from . import theme
from .dialogs import (
    DeviceDialog, DiscoveryDialog, ImportDialog, OrganizationDialog, apply_onvif_channels,
)
from .widgets import AppState, page_header

COLS = ["Nome", "Endereço", "Protocolo", "Tipo", "Canais", "Organização", "Status", "Motivo offline"]


class DevicesPage(QWidget):
    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state

        # --- organizações ---
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(16, 16, 8, 16)
        self.org_tree = QTreeWidget()
        self.org_tree.setHeaderHidden(True)
        self.org_tree.currentItemChanged.connect(lambda *_: self.reload_table())
        org_add = QPushButton("+ Organização")
        org_add.clicked.connect(self._add_org)
        org_ren = QPushButton("Renomear")
        org_ren.clicked.connect(self._rename_org)
        org_del = QPushButton("Excluir")
        org_del.setObjectName("Danger")
        org_del.clicked.connect(self._delete_org)
        org_buttons = QHBoxLayout()
        for b in (org_add, org_ren, org_del):
            org_buttons.addWidget(b)
        left_lay.addWidget(page_header("Organizações"))
        left_lay.addWidget(self.org_tree, 1)
        left_lay.addLayout(org_buttons)

        # --- dispositivos ---
        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(8, 16, 16, 16)
        add = QPushButton("+ Adicionar")
        add.setObjectName("Primary")
        add.clicked.connect(lambda: self._add_device())
        imp = QPushButton("Importar planilha")
        imp.clicked.connect(self._import)
        disc = QPushButton("Buscar na rede (ONVIF)")
        disc.clicked.connect(self._discover)
        edit = QPushButton("Editar")
        edit.clicked.connect(self._edit_device)
        onvif = QPushButton("Atualizar canais (ONVIF)")
        onvif.clicked.connect(self._refresh_onvif)
        delete = QPushButton("Excluir")
        delete.setObjectName("Danger")
        delete.clicked.connect(self._delete_devices)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Nome ou endereço…")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(220)
        self.search.textChanged.connect(lambda *_: self.reload_table())
        self.include_sub = QCheckBox("Incluir suborganizações")
        self.include_sub.setChecked(True)
        self.include_sub.toggled.connect(lambda *_: self.reload_table())

        bar1 = QHBoxLayout()
        for b in (add, imp, disc):
            bar1.addWidget(b)
        bar1.addStretch(1)
        bar1.addWidget(self.search)
        bar2 = QHBoxLayout()
        for b in (edit, onvif, delete):
            bar2.addWidget(b)
        bar2.addStretch(1)
        bar2.addWidget(self.include_sub)

        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(lambda *_: self._edit_device())

        right_lay.addWidget(page_header("Dispositivos", "NVRs, DVRs e câmeras cadastrados."))
        right_lay.addLayout(bar1)
        right_lay.addLayout(bar2)
        right_lay.addWidget(self.table, 1)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([260, 1000])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(splitter)

        state.devices_changed.connect(self.reload)
        self.reload()

    # --- organizações -----------------------------------------------------
    def reload(self) -> None:
        current = self._current_org_id()
        self.org_tree.clear()

        def add(parent, org: Organization):
            item = QTreeWidgetItem([org.name])
            item.setData(0, Qt.ItemDataRole.UserRole, org.id)
            if parent is None:
                self.org_tree.addTopLevelItem(item)
            else:
                parent.addChild(item)
            for child in org.children:
                add(item, child)
            item.setExpanded(True)
            if org.id == current:
                self.org_tree.setCurrentItem(item)

        add(None, root_organization())
        if self.org_tree.currentItem() is None:
            self.org_tree.setCurrentItem(self.org_tree.topLevelItem(0))
        self.reload_table()

    def _current_org_id(self) -> int | None:
        item = self.org_tree.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else None

    def _current_org(self) -> Organization:
        org_id = self._current_org_id()
        return session().get(Organization, org_id) if org_id else root_organization()

    def _add_org(self) -> None:
        dlg = OrganizationDialog("Nova organização", parent=self)
        if dlg.exec() and dlg.value:
            session().add(Organization(name=dlg.value, parent=self._current_org()))
            session().commit()
            self.state.devices_changed.emit()

    def _rename_org(self) -> None:
        org = self._current_org()
        dlg = OrganizationDialog("Renomear organização", org.name, parent=self)
        if dlg.exec() and dlg.value:
            org.name = dlg.value
            session().commit()
            self.state.devices_changed.emit()

    def _delete_org(self) -> None:
        org = self._current_org()
        if org.parent is None:
            QMessageBox.information(self, "Organizações", "A organização raiz não pode ser excluída.")
            return
        answer = QMessageBox.question(
            self, "Excluir organização",
            f"Excluir '{org.name}'? Os dispositivos e suborganizações dela passam para "
            f"'{org.parent.name}'.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        parent = org.parent
        for dev in list(org.devices):
            dev.organization = parent
        for child in list(org.children):
            child.parent = parent
        session().delete(org)
        session().commit()
        self.state.devices_changed.emit()

    # --- dispositivos -----------------------------------------------------
    def _org_ids(self) -> set[int]:
        org = self._current_org()
        ids, stack = set(), [org]
        while stack:
            o = stack.pop()
            ids.add(o.id)
            if self.include_sub.isChecked():
                stack.extend(o.children)
        return ids

    def reload_table(self) -> None:
        org_ids = self._org_ids()
        text = self.search.text().strip().lower()
        devices = [d for d in all_devices()
                   if d.organization_id in org_ids
                   and (not text or text in d.name.lower() or text in d.host.lower())]
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(devices))
        for r, d in enumerate(devices):
            address = d.host if d.is_test_source else f"{d.host}:{d.port}"
            values = [d.name, address, d.protocol, d.kind, len(d.channels),
                      d.organization.path() if d.organization else "",
                      "Online" if d.online else "Offline", d.offline_reason]
            for c, v in enumerate(values):
                item = QTableWidgetItem(str(v))
                item.setData(Qt.ItemDataRole.UserRole, d.id)
                if c == 6:
                    item.setForeground(QColor(theme.OK if d.online else theme.DANGER))
                self.table.setItem(r, c, item)
        self.table.setSortingEnabled(True)
        self.table.resizeColumnsToContents()

    def update_status(self, device_id: int) -> None:
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == device_id:
                d = session().get(Device, device_id)
                status = self.table.item(r, 6)
                status.setText("Online" if d.online else "Offline")
                status.setForeground(QColor(theme.OK if d.online else theme.DANGER))
                self.table.item(r, 7).setText(d.offline_reason)
                return

    def _selected_devices(self) -> list[Device]:
        ids = {self.table.item(i.row(), 0).data(Qt.ItemDataRole.UserRole)
               for i in self.table.selectionModel().selectedRows()}
        return [d for d in (session().get(Device, i) for i in ids) if d is not None]

    def _add_device(self, initial: dict | None = None) -> None:
        ok, msg = license.can_add_channels(1)  # avisa antes de o usuário preencher o formulário
        if not ok:
            QMessageBox.warning(self, "Limite da licença", msg)
            return
        dlg = DeviceDialog(initial=initial, organization_id=self._current_org_id(), parent=self)
        if dlg.exec():
            self.state.devices_changed.emit()
            self.state.message.emit(f"Dispositivo '{dlg.device.name}' adicionado.")

    def add_test_camera(self) -> None:
        self._add_device({"protocol": PROTO_FILE, "kind": "Câmera IP"})

    def _edit_device(self) -> None:
        devices = self._selected_devices()
        if not devices:
            return
        dlg = DeviceDialog(device=devices[0], parent=self)
        if dlg.exec():
            self.state.devices_changed.emit()

    def _delete_devices(self) -> None:
        devices = self._selected_devices()
        if not devices:
            return
        names = ", ".join(d.name for d in devices[:5]) + ("…" if len(devices) > 5 else "")
        answer = QMessageBox.question(self, "Excluir dispositivos",
                                      f"Excluir {len(devices)} dispositivo(s)?\n{names}")
        if answer != QMessageBox.StandardButton.Yes:
            return
        for d in devices:
            session().delete(d)
        session().commit()
        self.state.devices_changed.emit()

    def _import(self) -> None:
        dlg = ImportDialog(self)
        if dlg.exec():
            self.state.devices_changed.emit()
            self.state.message.emit(f"{dlg.imported} dispositivo(s) importado(s).")

    def _discover(self) -> None:
        dlg = DiscoveryDialog(self)
        if dlg.exec() and dlg.chosen:
            self._add_device({"protocol": PROTO_ONVIF, "host": dlg.chosen.ip,
                              "port": dlg.chosen.port, "name": dlg.chosen.model or dlg.chosen.ip})

    def _refresh_onvif(self) -> None:
        devices = [d for d in self._selected_devices() if d.protocol == PROTO_ONVIF]
        if not devices:
            QMessageBox.information(self, "ONVIF", "Selecione dispositivos com protocolo ONVIF.")
            return
        errors = []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        fetched = []
        try:
            for d in devices:
                try:
                    fetched.append((d, onvif_client.fetch_channels(
                        d.host, d.port, d.username, d.password)))
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{d.name}: {e}")
        finally:
            QApplication.restoreOverrideCursor()
        ok, msg = license.can_add_channels(sum(len(f) - len(d.channels) for d, f in fetched if f))
        if not ok:
            QMessageBox.warning(self, "Limite da licença", msg)
            return
        for d, found in fetched:
            apply_onvif_channels(d, found)
        session().commit()
        self.state.devices_changed.emit()
        if errors:
            QMessageBox.warning(self, "ONVIF", "Alguns dispositivos falharam:\n" + "\n".join(errors))
