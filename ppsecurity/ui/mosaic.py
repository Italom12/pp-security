"""Mosaico de câmeras reutilizável: árvore "Dispositivos" + "Minhas pastas" e o mosaico de vídeo.

Toda função que mostra câmeras (ao vivo, facial, placas, contagem, perímetro...) monta um
CameraMosaic e, se precisar, encaixa um painel ao lado (`side`) ou embaixo (`bottom`).
"""
from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMenu, QMessageBox, QPushButton, QSplitter, QToolButton, QTreeWidget, QTreeWidgetItem,
    QTreeWidgetItemIterator, QVBoxLayout, QWidget,
)

from ..core import auth
from ..core.db import CameraFolder, CameraFolderItem, Channel, all_devices, session
from ..video.stream import wait_all_retired
from . import theme
from .live import LayoutSelector, VideoGrid
from .theme import Icon
from .widgets import CHANNEL_MIME, ROLE_ID, ROLE_KIND, AppState

ROLE_FOLDER = Qt.ItemDataRole.UserRole + 2

KIND_DEVICES = "section_devices"
KIND_FOLDERS = "section_folders"
KIND_DEVICE = "device"
KIND_CHANNEL = "channel"
KIND_FOLDER = "folder"
KIND_FOLDER_ITEM = "folder_item"
KIND_EMPTY = "empty"

_TREE_QSS = f"""
#CameraBrowserTree {{ background: rgba(255, 255, 255, 7); }}
#CameraBrowserTree::item {{ padding: 5px 4px; margin: 1px 2px; }}
#CameraBrowserTree QToolButton {{
    font-family: "{theme.ICON_FONT}"; font-size: 10px; color: {theme.TEXT_2};
    min-width: 20px; max-width: 20px; min-height: 20px; max-height: 20px;
    border-radius: 10px; padding: 0; margin: 0;
}}
#CameraBrowserTree QToolButton:hover {{ color: {theme.ACCENT_HOVER}; }}
#CameraBrowserTree QToolButton#PrimaryPlus {{
    background: rgba(245, 165, 36, 50); border-color: rgba(245, 165, 36, 120); color: {theme.ACCENT_HOVER};
}}
"""


def folders() -> list[CameraFolder]:
    return session().query(CameraFolder).order_by(CameraFolder.position, CameraFolder.id).all()


def folder_channel_ids(folder: CameraFolder) -> list[int]:
    """Canais da pasta, na ordem, pulando os que foram excluídos do cadastro."""
    ids = []
    for it in sorted(folder.items, key=lambda i: (i.position, i.id)):
        if session().get(Channel, it.channel_id) is not None:
            ids.append(it.channel_id)
    return ids


def _can_folders() -> bool:
    roles = getattr(auth, "CAN_CREATE_FOLDERS", None)
    return True if roles is None else auth.can(roles)


class _BrowserTree(QTreeWidget):
    """Árvore que arrasta canais (CHANNEL_MIME) e recebe canais soltos sobre uma pasta."""

    channels_dropped = Signal(int, list)  # pasta, canais

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("CameraBrowserTree")
        self.setStyleSheet(_TREE_QSS)
        self.setColumnCount(2)
        self.setHeaderHidden(True)
        header = self.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.setColumnWidth(1, 30)
        self.setIndentation(16)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    @staticmethod
    def channel_ids(items) -> list[int]:
        ids: list[int] = []
        for it in items:
            kind = it.data(0, ROLE_KIND)
            if kind in (KIND_CHANNEL, KIND_FOLDER_ITEM):
                ids.append(it.data(0, ROLE_ID))
            elif kind in (KIND_DEVICE, KIND_FOLDER):
                ids.extend(it.child(i).data(0, ROLE_ID) for i in range(it.childCount())
                           if it.child(i).data(0, ROLE_KIND) in (KIND_CHANNEL, KIND_FOLDER_ITEM))
        return list(dict.fromkeys(ids))

    def mimeTypes(self):
        return [CHANNEL_MIME]

    def mimeData(self, items):
        md = QMimeData()
        md.setData(CHANNEL_MIME, ",".join(map(str, self.channel_ids(items))).encode("ascii"))
        return md

    def supportedDropActions(self):
        return Qt.DropAction.CopyAction

    def folder_at(self, pos) -> QTreeWidgetItem | None:
        item = self.itemAt(pos)
        if item is None:
            return None
        if item.data(0, ROLE_KIND) == KIND_FOLDER_ITEM:
            item = item.parent()
        return item if item is not None and item.data(0, ROLE_KIND) == KIND_FOLDER else None

    # Sempre "copiar": com "mover" a árvore apagaria o item arrastado.
    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(CHANNEL_MIME):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasFormat(CHANNEL_MIME) and \
                self.folder_at(event.position().toPoint()) is not None:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event) -> None:
        folder = self.folder_at(event.position().toPoint())
        if folder is None or not event.mimeData().hasFormat(CHANNEL_MIME):
            event.ignore()
            return
        raw = bytes(event.mimeData().data(CHANNEL_MIME)).decode("ascii")
        ids = [int(x) for x in raw.split(",") if x]
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        if ids:
            self.channels_dropped.emit(folder.data(0, ROLE_ID), ids)


class FolderPickerDialog(QDialog):
    """Lista de marcação das câmeras, agrupadas por NVR, para escolher as de uma pasta."""

    def __init__(self, folder: CameraFolder, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Câmeras da pasta \"{folder.name}\"")
        self.setMinimumSize(440, 460)
        chosen = set(folder_channel_ids(folder))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar câmera…")
        self.search.setClearButtonEnabled(True)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(18)
        # Caixas de marcação no mesmo estilo dos QCheckBox do tema (o padrão fica preto no escuro).
        check = (theme.ASSETS / "check.svg").as_posix()
        self.tree.setStyleSheet(
            "QTreeWidget::indicator { width: 15px; height: 15px; border-radius: 4px;"
            " border: 1px solid rgba(255, 255, 255, 60); background: rgba(255, 255, 255, 10); }"
            f"QTreeWidget::indicator:hover {{ border-color: {theme.ACCENT_HOVER}; }}"
            f"QTreeWidget::indicator:checked {{ background: {theme.ACCENT}; border-color: {theme.ACCENT};"
            f" image: url({check}); }}"
            "QTreeWidget::indicator:indeterminate { background: rgba(245, 165, 36, 90);"
            " border-color: rgba(245, 165, 36, 160); }")
        self._items: list[tuple[QTreeWidgetItem, QTreeWidgetItem, str]] = []
        for dev in all_devices():
            d_item = QTreeWidgetItem([dev.name])
            d_item.setFlags(d_item.flags() | Qt.ItemFlag.ItemIsAutoTristate | Qt.ItemFlag.ItemIsUserCheckable)
            d_item.setIcon(0, QIcon(theme.dot_pixmap(theme.OK if dev.online else theme.DANGER)))
            f = d_item.font(0)
            f.setBold(True)
            d_item.setFont(0, f)
            for ch in dev.channels:
                c_item = QTreeWidgetItem([ch.name])
                c_item.setData(0, ROLE_ID, ch.id)
                c_item.setFlags(c_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                c_item.setCheckState(0, Qt.CheckState.Checked if ch.id in chosen
                                     else Qt.CheckState.Unchecked)
                c_item.setIcon(0, theme.glyph_icon(Icon.CAMERA, theme.TEXT_2, size=14))
                d_item.addChild(c_item)
                self._items.append((d_item, c_item, f"{dev.name} {ch.name}".lower()))
            if d_item.childCount():
                self.tree.addTopLevelItem(d_item)
        self.tree.expandAll()
        self.search.textChanged.connect(self._filter)
        hint = QLabel("Marque as câmeras que entram na pasta. Marcar o NVR marca todas as dele.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        save = QPushButton("Salvar pasta")
        save.setObjectName("Primary")
        save.clicked.connect(self.accept)
        cancel = QPushButton("Cancelar")
        cancel.clicked.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.addWidget(self.search)
        lay.addWidget(self.tree, 1)
        lay.addWidget(hint)
        lay.addLayout(buttons)

    def _filter(self, text: str) -> None:
        text = text.strip().lower()
        for d_item, c_item, key in self._items:
            c_item.setHidden(bool(text) and text not in key)
        for i in range(self.tree.topLevelItemCount()):
            d_item = self.tree.topLevelItem(i)
            d_item.setHidden(all(d_item.child(j).isHidden() for j in range(d_item.childCount())))

    def selected_ids(self) -> list[int]:
        return [c.data(0, ROLE_ID) for _d, c, _k in self._items
                if c.checkState(0) == Qt.CheckState.Checked]


class CameraBrowser(QWidget):
    """Árvore lateral: "Dispositivos" (NVR > câmeras, só renomear) e "Minhas pastas"."""

    channels_activated = Signal(list)  # canais para abrir no mosaico

    def __init__(self, state: AppState | None = None, parent=None):
        super().__init__(parent)
        self.setObjectName("CameraBrowser")
        self.state = state
        self._filter = ""
        self._collapsed: set[tuple[str, int]] = set()

        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar câmera ou NVR…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.set_filter)
        self.tree = _BrowserTree()
        self.hint = QLabel("Arraste para o mosaico ou para uma pasta. Clique na pasta para abrir "
                           "as câmeras dela.")
        self.hint.setObjectName("Muted")
        self.hint.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(self.search)
        lay.addWidget(self.tree, 1)
        lay.addWidget(self.hint)

        self.tree.itemClicked.connect(self._on_click)
        self.tree.itemDoubleClicked.connect(self._on_double_click)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.tree.channels_dropped.connect(self.add_to_folder)
        self.tree.itemCollapsed.connect(lambda it: self._remember(it, True))
        self.tree.itemExpanded.connect(lambda it: self._remember(it, False))
        QShortcut(QKeySequence(Qt.Key.Key_F2), self.tree, activated=self._rename_current,
                  context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        if state is not None:
            state.devices_changed.connect(self.reload)
        self.reload()

    # --- montagem ----------------------------------------------------------------
    def set_filter(self, text: str) -> None:
        self._filter = text.strip().lower()
        self.reload()

    def _key(self, item: QTreeWidgetItem) -> tuple[str, int] | None:
        kind = item.data(0, ROLE_KIND)
        if kind in (KIND_DEVICE, KIND_FOLDER):
            return kind, item.data(0, ROLE_ID)
        return None

    def _remember(self, item: QTreeWidgetItem, collapsed: bool) -> None:
        key = self._key(item)
        if key is not None:
            (self._collapsed.add if collapsed else self._collapsed.discard)(key)

    def _section(self, title: str, glyph: str, kind: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([title])
        item.setData(0, ROLE_KIND, kind)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setIcon(0, theme.glyph_icon(glyph, theme.ACCENT, size=14))
        f = item.font(0)
        f.setBold(True)
        item.setFont(0, f)
        self.tree.addTopLevelItem(item)
        return item

    def _plus_button(self, tip: str, slot, primary: bool = False) -> QToolButton:
        b = QToolButton()
        b.setText(Icon.ADD)
        b.setToolTip(tip)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        if primary:
            b.setObjectName("PrimaryPlus")
        b.clicked.connect(lambda: slot())
        return b

    def reload(self) -> None:
        self.tree.clear()
        f = self._filter
        # Pastas primeiro: são o atalho do operador e não podem sumir abaixo de muitos NVRs.
        section = self._section("Minhas pastas", Icon.FOLDER, KIND_FOLDERS)
        if _can_folders():
            self.tree.setItemWidget(section, 1, self._plus_button("Nova pasta", self.ask_new_folder,
                                                                  primary=True))
        count = 0
        for folder in folders():
            members = [(cid, session().get(Channel, cid)) for cid in folder_channel_ids(folder)]
            name_match = not f or f in folder.name.lower()
            members = [(cid, ch) for cid, ch in members if name_match or f in ch.name.lower()]
            if f and not members and not name_match:
                continue
            f_item = QTreeWidgetItem([folder.name])
            f_item.setData(0, ROLE_KIND, KIND_FOLDER)
            f_item.setData(0, ROLE_ID, folder.id)
            f_item.setIcon(0, theme.glyph_icon(Icon.FOLDER, theme.ACCENT_HOVER, size=14))
            f_item.setToolTip(0, "Clique para abrir as câmeras desta pasta no mosaico")
            for cid, ch in members:
                c_item = self._channel_item(ch, ch.device.online if ch.device else True,
                                            KIND_FOLDER_ITEM)
                c_item.setData(0, ROLE_FOLDER, folder.id)
                f_item.addChild(c_item)
            section.addChild(f_item)
            self.tree.setItemWidget(f_item, 1, self._plus_button(
                "Adicionar câmeras a esta pasta", lambda fid=folder.id: self.ask_add_cameras(fid)))
            f_item.setExpanded((KIND_FOLDER, folder.id) not in self._collapsed)
            count += 1
        if not count:
            section.addChild(self._empty_item("Nenhuma pasta ainda. Clique em + para criar uma."))
        devices = self._section("Dispositivos", Icon.DEVICES, KIND_DEVICES)
        for dev in all_devices():
            dev_match = not f or f in dev.name.lower() or f in dev.host.lower()
            chans = [ch for ch in dev.channels if dev_match or f in ch.name.lower()]
            if f and not chans:
                continue
            d_item = QTreeWidgetItem([dev.name])
            d_item.setData(0, ROLE_KIND, KIND_DEVICE)
            d_item.setData(0, ROLE_ID, dev.id)
            d_item.setIcon(0, QIcon(theme.dot_pixmap(theme.OK if dev.online else theme.DANGER)))
            d_item.setForeground(0, QColor(theme.TEXT if dev.online else theme.MUTED))
            d_item.setToolTip(0, f"{dev.host}\n{'Online' if dev.online else 'Offline'}"
                                 f"{' — ' + dev.offline_reason if dev.offline_reason else ''}")
            for ch in chans:
                d_item.addChild(self._channel_item(ch, dev.online, KIND_CHANNEL))
            devices.addChild(d_item)
            d_item.setExpanded((KIND_DEVICE, dev.id) not in self._collapsed)
        if not devices.childCount():
            devices.addChild(self._empty_item("Nenhuma câmera encontrada." if f else
                                              "Cadastre um NVR ou câmera em Dispositivos."))

        devices.setExpanded(True)
        section.setExpanded(True)

    def _channel_item(self, ch: Channel, online: bool, kind: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([ch.name])
        item.setData(0, ROLE_KIND, kind)
        item.setData(0, ROLE_ID, ch.id)
        item.setIcon(0, theme.glyph_icon(Icon.CAMERA, theme.TEXT_2 if online else theme.FAINT, size=14))
        if not online:
            item.setForeground(0, QColor(theme.MUTED))
        if kind == KIND_FOLDER_ITEM and ch.device is not None:
            item.setToolTip(0, f"{ch.device.name} — canal {ch.number}")
        return item

    @staticmethod
    def _empty_item(text: str) -> QTreeWidgetItem:
        item = QTreeWidgetItem([text])
        item.setData(0, ROLE_KIND, KIND_EMPTY)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setForeground(0, QColor(theme.MUTED))
        return item

    def item_for(self, kind: str, item_id: int) -> QTreeWidgetItem | None:
        it = QTreeWidgetItemIterator(self.tree)
        while it.value():
            item = it.value()
            if item.data(0, ROLE_KIND) == kind and item.data(0, ROLE_ID) == item_id:
                return item
            it += 1
        return None

    # --- cliques -------------------------------------------------------------------
    def _on_click(self, item: QTreeWidgetItem, _col: int) -> None:
        if item.data(0, ROLE_KIND) == KIND_FOLDER:
            self.activate_folder(item.data(0, ROLE_ID))

    def _on_double_click(self, item: QTreeWidgetItem, _col: int) -> None:
        kind = item.data(0, ROLE_KIND)
        if kind == KIND_FOLDER:
            return  # o clique simples já abriu
        ids = self.tree.channel_ids([item])
        if ids:
            self.channels_activated.emit(ids)

    def activate_folder(self, folder_id: int) -> None:
        folder = session().get(CameraFolder, folder_id)
        if folder is None:
            return
        ids = folder_channel_ids(folder)
        if ids:
            self.channels_activated.emit(ids)
        else:
            self._say("Esta pasta está vazia. Clique no + ao lado dela para adicionar câmeras.")

    def _say(self, text: str) -> None:
        if self.state is not None:
            self.state.message.emit(text)

    def _menu(self, pos) -> None:
        item = self.tree.itemAt(pos)
        if item is None:
            return
        kind = item.data(0, ROLE_KIND)
        menu = QMenu(self)
        icon = theme.glyph_icon
        if kind == KIND_CHANNEL:
            cid = item.data(0, ROLE_ID)
            menu.addAction(icon(Icon.LIVE, theme.TEXT_2), "Abrir no mosaico",
                           lambda: self.channels_activated.emit([cid]))
            menu.addAction(icon(Icon.EDIT, theme.TEXT_2), "Renomear câmera…\tF2",
                           lambda: self.ask_rename_channel(cid))
            folder_menu = menu.addMenu(icon(Icon.FOLDER, theme.TEXT_2), "Adicionar à pasta")
            items = folders()
            for folder in items:
                folder_menu.addAction(folder.name, lambda fid=folder.id: self.add_to_folder(fid, [cid]))
            if items:
                folder_menu.addSeparator()
            folder_menu.addAction(icon(Icon.ADD, theme.TEXT_2), "Nova pasta…",
                                  lambda: self.ask_new_folder([cid]))
        elif kind == KIND_DEVICE:
            menu.addAction(icon(Icon.LIVE, theme.TEXT_2), "Abrir todas as câmeras",
                           lambda: self.channels_activated.emit(self.tree.channel_ids([item])))
        elif kind == KIND_FOLDER:
            fid = item.data(0, ROLE_ID)
            menu.addAction(icon(Icon.LIVE, theme.TEXT_2), "Abrir no mosaico",
                           lambda: self.activate_folder(fid))
            menu.addAction(icon(Icon.ADD, theme.TEXT_2), "Adicionar câmeras…",
                           lambda: self.ask_add_cameras(fid))
            menu.addAction(icon(Icon.EDIT, theme.TEXT_2), "Renomear pasta…\tF2",
                           lambda: self.ask_rename_folder(fid))
            menu.addSeparator()
            menu.addAction(icon(Icon.DELETE, theme.DANGER), "Excluir pasta",
                           lambda: self.ask_delete_folder(fid))
        elif kind == KIND_FOLDER_ITEM:
            cid, fid = item.data(0, ROLE_ID), item.data(0, ROLE_FOLDER)
            menu.addAction(icon(Icon.LIVE, theme.TEXT_2), "Abrir no mosaico",
                           lambda: self.channels_activated.emit([cid]))
            menu.addAction(icon(Icon.EDIT, theme.TEXT_2), "Renomear câmera…\tF2",
                           lambda: self.ask_rename_channel(cid))
            menu.addSeparator()
            menu.addAction(icon(Icon.CLOSE, theme.DANGER), "Remover da pasta",
                           lambda: self.remove_from_folder(fid, cid))
        elif kind == KIND_FOLDERS:
            menu.addAction(icon(Icon.ADD, theme.TEXT_2), "Nova pasta…", lambda: self.ask_new_folder())
        else:
            return
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _rename_current(self) -> None:
        item = self.tree.currentItem()
        if item is None:
            return
        kind = item.data(0, ROLE_KIND)
        if kind in (KIND_CHANNEL, KIND_FOLDER_ITEM):
            self.ask_rename_channel(item.data(0, ROLE_ID))
        elif kind == KIND_FOLDER:
            self.ask_rename_folder(item.data(0, ROLE_ID))

    # --- câmeras: só o nome muda -----------------------------------------------------
    def rename_channel(self, channel_id: int, name: str) -> bool:
        ch = session().get(Channel, channel_id)
        name = name.strip()
        if ch is None or not name or name == ch.name:
            return False
        old = ch.name
        ch.name = name
        session().commit()
        auth.audit("Câmera renomeada", f"de '{old}' para '{name}' ({ch.device.name if ch.device else ''})")
        if self.state is not None:
            self.state.devices_changed.emit()  # também recarrega esta árvore
        else:
            self.reload()
        return True

    def ask_rename_channel(self, channel_id: int) -> None:
        ch = session().get(Channel, channel_id)
        if ch is None:
            return
        name, ok = QInputDialog.getText(self, "Renomear câmera", "Novo nome da câmera:", text=ch.name)
        if ok and name.strip():
            self.rename_channel(channel_id, name)

    # --- pastas -------------------------------------------------------------------------
    def create_folder(self, name: str, channel_ids: list[int] | None = None) -> CameraFolder | None:
        if not _can_folders():
            self._say("Seu usuário não pode criar pastas de câmeras.")
            return None
        name = name.strip()
        if not name:
            return None
        folder = CameraFolder(name=name, position=len(folders()), created_by=auth.current_name())
        session().add(folder)
        session().commit()
        if channel_ids:
            self.add_to_folder(folder.id, channel_ids, reload=False)
        self.reload()
        return folder

    def rename_folder(self, folder_id: int, name: str) -> bool:
        folder = session().get(CameraFolder, folder_id)
        name = name.strip()
        if folder is None or not name or not _can_folders():
            return False
        folder.name = name
        session().commit()
        self.reload()
        return True

    def delete_folder(self, folder_id: int) -> bool:
        folder = session().get(CameraFolder, folder_id)
        if folder is None or not _can_folders():
            return False
        session().delete(folder)
        session().commit()
        self._collapsed.discard((KIND_FOLDER, folder_id))
        self.reload()
        return True

    def add_to_folder(self, folder_id: int, channel_ids: list[int], reload: bool = True) -> int:
        """Põe os canais no fim da pasta (os que já estão lá ficam onde estão). Devolve quantos entraram."""
        folder = session().get(CameraFolder, folder_id)
        if folder is None or not _can_folders():
            return 0
        present = {it.channel_id for it in folder.items}
        pos = max((it.position for it in folder.items), default=-1) + 1
        added = 0
        for cid in dict.fromkeys(channel_ids):
            if cid in present or session().get(Channel, cid) is None:
                continue
            folder.items.append(CameraFolderItem(channel_id=cid, position=pos))
            pos += 1
            added += 1
        session().commit()
        if reload:
            self.reload()
        if added and reload:
            self._say(f"{added} câmera(s) adicionada(s) à pasta \"{folder.name}\".")
        return added

    def set_folder_channels(self, folder_id: int, channel_ids: list[int]) -> None:
        """Deixa a pasta exatamente com estes canais, mantendo a ordem dos que já estavam."""
        folder = session().get(CameraFolder, folder_id)
        if folder is None or not _can_folders():
            return
        wanted = list(dict.fromkeys(channel_ids))
        for it in list(folder.items):
            if it.channel_id not in wanted:
                folder.items.remove(it)
        present = {it.channel_id for it in folder.items}
        pos = max((it.position for it in folder.items), default=-1) + 1
        for cid in wanted:
            if cid not in present:
                folder.items.append(CameraFolderItem(channel_id=cid, position=pos))
                pos += 1
        session().commit()
        self.reload()

    def remove_from_folder(self, folder_id: int, channel_id: int) -> bool:
        folder = session().get(CameraFolder, folder_id)
        if folder is None or not _can_folders():
            return False
        before = len(folder.items)
        for it in list(folder.items):
            if it.channel_id == channel_id:
                folder.items.remove(it)
        session().commit()
        self.reload()
        return len(folder.items) < before

    def folder_channel_ids(self, folder_id: int) -> list[int]:
        folder = session().get(CameraFolder, folder_id)
        return folder_channel_ids(folder) if folder is not None else []

    def ask_new_folder(self, channel_ids: list[int] | None = None) -> None:
        if not _can_folders():
            self._say("Seu usuário não pode criar pastas de câmeras.")
            return
        name, ok = QInputDialog.getText(self, "Nova pasta", "Nome da pasta (ex.: Salão de loja L1):",
                                        text=f"Pasta {len(folders()) + 1}")
        if ok and name.strip():
            folder = self.create_folder(name, channel_ids)
            if folder is not None and not channel_ids:
                self.ask_add_cameras(folder.id)

    def ask_add_cameras(self, folder_id: int) -> None:
        folder = session().get(CameraFolder, folder_id)
        if folder is None:
            return
        dlg = FolderPickerDialog(folder, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.set_folder_channels(folder_id, dlg.selected_ids())

    def ask_rename_folder(self, folder_id: int) -> None:
        folder = session().get(CameraFolder, folder_id)
        if folder is None:
            return
        name, ok = QInputDialog.getText(self, "Renomear pasta", "Novo nome da pasta:", text=folder.name)
        if ok and name.strip():
            self.rename_folder(folder_id, name)

    def ask_delete_folder(self, folder_id: int) -> None:
        folder = session().get(CameraFolder, folder_id)
        if folder is None:
            return
        if QMessageBox.question(self, "Excluir pasta",
                                f"Excluir a pasta \"{folder.name}\"? As câmeras continuam cadastradas.") \
                == QMessageBox.StandardButton.Yes:
            self.delete_folder(folder_id)


class CameraMosaic(QWidget):
    """Árvore de câmeras + mosaico de vídeo, com lugar para um painel ao lado e outro embaixo."""

    selected_channel = Signal(int)   # janela selecionada (0 = nenhuma ou vazia)
    channels_changed = Signal(list)  # canais mostrados, na ordem do mosaico (0 = janela vazia)

    def __init__(self, state: AppState, parent=None, *, side: QWidget | None = None,
                 bottom: QWidget | None = None, default_layout: int = 4, show_browser: bool = True,
                 alarm_kinds=None):
        super().__init__(parent)
        self.setObjectName("CameraMosaic")
        self.state = state
        self.side = side
        self.bottom = bottom

        self.browser = CameraBrowser(state)
        self.grid = VideoGrid(state=state)
        self.grid.set_alarm_kinds(alarm_kinds)  # quais alarmes piscam aqui (nenhum por padrão)
        self.layout_bar = QWidget()
        bar = QHBoxLayout(self.layout_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        self.layout_selector = LayoutSelector()
        bar.addWidget(self.layout_selector)
        bar.addStretch(1)

        left = QWidget()
        self.left_box = QVBoxLayout(left)
        self.left_box.setContentsMargins(12, 12, 6, 12)
        self.left_box.addWidget(self.browser, 1)
        center = QWidget()
        self.grid_box = QVBoxLayout(center)
        self.grid_box.setContentsMargins(6, 12, 6 if side is not None else 12, 12)
        self.grid_box.addWidget(self.layout_bar)
        self.grid_box.addWidget(self.grid, 1)
        if bottom is not None:
            self.grid_box.addWidget(bottom)

        self.splitter = QSplitter()
        self.splitter.addWidget(left)
        self.splitter.addWidget(center)
        self.splitter.setStretchFactor(1, 1)
        sizes = [260, 1000]
        if side is not None:
            side_host = QWidget()
            side_lay = QVBoxLayout(side_host)
            side_lay.setContentsMargins(6, 12, 12, 12)
            side_lay.addWidget(side)
            self.splitter.addWidget(side_host)
            self.splitter.setStretchFactor(2, 0)
            sizes.append(max(260, side.sizeHint().width()))
        self.splitter.setSizes(sizes)
        left.setVisible(show_browser)
        self._left = left
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.splitter)

        self.browser.channels_activated.connect(self.grid.open_channels)
        self.grid.message.connect(state.message)
        self.grid.selected_channel.connect(lambda cid: self.selected_channel.emit(cid or 0))
        self.grid.channels_changed.connect(self.channels_changed)
        self.layout_selector.changed.connect(self._set_layout)
        state.devices_changed.connect(self.grid.close_missing)
        self.grid.set_layout(default_layout if default_layout in (1, 4, 9, 16, 25, 36, 64) else 4)
        self.layout_selector.sync(self.grid.count)

    def _set_layout(self, n: int) -> None:
        self.grid.set_layout(n)
        self.grid.interacted.emit()

    def set_alarm_kinds(self, kinds) -> None:
        self.grid.set_alarm_kinds(kinds)

    @property
    def alarm_kinds(self) -> frozenset:
        return self.grid.alarm_kinds

    def set_browser_visible(self, on: bool) -> None:
        self._left.setVisible(on)

    def set_layout_bar_visible(self, on: bool) -> None:
        self.layout_bar.setVisible(on)

    def open_channels(self, ids: list[int]) -> None:
        self.grid.open_channels(ids)

    def channel_ids(self) -> list[int]:
        """Só os canais com vídeo aberto, na ordem do mosaico."""
        return [c for c in self.grid.channel_ids() if c]

    def set_bottom_visible(self, on: bool) -> None:
        if self.bottom is not None:
            self.bottom.setVisible(on)

    def refresh_status(self) -> None:
        self.browser.reload()
        self.layout_selector.sync(self.grid.count)

    def shutdown(self) -> None:
        self.grid.shutdown()
        wait_all_retired()
