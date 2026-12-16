from PySide6.QtCore import QMimeData, QObject, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame, QLabel, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QHBoxLayout, QWidget,
)

from ..core.db import Organization, root_organization
from . import theme

CHANNEL_MIME = "application/x-ppsec-channels"
ROLE_KIND = Qt.ItemDataRole.UserRole
ROLE_ID = Qt.ItemDataRole.UserRole + 1


class AppState(QObject):
    """Canal de avisos entre as telas."""

    devices_changed = Signal()               # cadastro alterado
    device_status = Signal(int, bool, str)   # id, online, motivo
    message = Signal(str)                    # aviso curto na barra de status
    open_channels = Signal(list)             # pedir para abrir canais no ao vivo


def page_header(title: str, subtitle: str = "") -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(2)
    t = QLabel(title)
    t.setObjectName("PageTitle")
    lay.addWidget(t)
    if subtitle:
        s = QLabel(subtitle)
        s.setObjectName("PageSubtitle")
        lay.addWidget(s)
    return w


def icon_chip(glyph: str, color: str, size: int = 34) -> QLabel:
    """Ícone dentro de um quadrado arredondado com fundo na cor do ícone, bem suave."""
    chip = QLabel(glyph)
    chip.setObjectName("Chip")
    chip.setFixedSize(size, size)
    chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
    c = QColor(color)
    chip.setStyleSheet(f"color: {color}; font-family: '{theme.ICON_FONT}';"
                       f"background: rgba({c.red()}, {c.green()}, {c.blue()}, 34);")
    return chip


class StatCard(QFrame):
    """Indicador: ícone, número e rótulo. flat=True para usar dentro de um painel de vidro."""

    def __init__(self, label: str, value_style: str = "CardValue", glyph: str = "",
                 color: str = theme.TEXT_2, flat: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("Metric" if flat else "Card")
        lay = QHBoxLayout(self)
        if flat:
            lay.setContentsMargins(4, 4, 4, 4)
        else:
            lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(14)
        self.value = QLabel("0")
        self.value.setObjectName(value_style)
        cap = QLabel(label)
        cap.setObjectName("CardLabel")
        if glyph:
            lay.addWidget(icon_chip(glyph, color, 42), 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(0)
        text.addWidget(self.value)
        text.addWidget(cap)
        lay.addLayout(text, 1)

    def set_value(self, v) -> None:
        self.value.setText(str(v))


class ChannelTree(QTreeWidget):
    """Árvore Organização > Dispositivo > Canal. Arrastar ou dar duplo clique abre o vídeo."""

    channels_activated = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QTreeWidget.DragDropMode.DragOnly)
        self.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.itemDoubleClicked.connect(self._on_double_click)
        self._filter = ""

    def set_filter(self, text: str) -> None:
        self._filter = text.strip().lower()
        self.reload()

    def reload(self) -> None:
        self.clear()
        self._add_org(None, root_organization())
        self.expandAll()

    def _add_org(self, parent: QTreeWidgetItem | None, org: Organization) -> bool:
        item = QTreeWidgetItem([org.name])
        item.setData(0, ROLE_KIND, "org")
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
        f = item.font(0)
        f.setBold(True)
        item.setFont(0, f)

        has_content = False
        for child in org.children:
            has_content |= self._add_org(item, child)
        for dev in org.devices:
            d_item = QTreeWidgetItem([dev.name])
            d_item.setData(0, ROLE_KIND, "device")
            d_item.setData(0, ROLE_ID, dev.id)
            d_item.setForeground(0, QColor(theme.TEXT if dev.online else theme.MUTED))
            d_item.setToolTip(0, f"{dev.host}\n{'Online' if dev.online else 'Offline'}"
                                 f"{' — ' + dev.offline_reason if dev.offline_reason else ''}")
            dev_match = self._filter in dev.name.lower() or self._filter in dev.host.lower()
            for ch in dev.channels:
                if self._filter and not dev_match and self._filter not in ch.name.lower():
                    continue
                c_item = QTreeWidgetItem([ch.name])
                c_item.setData(0, ROLE_KIND, "channel")
                c_item.setData(0, ROLE_ID, ch.id)
                if not dev.online:
                    c_item.setForeground(0, QColor(theme.MUTED))
                d_item.addChild(c_item)
            if d_item.childCount():
                item.addChild(d_item)
                has_content = True

        keep = has_content or not self._filter
        if keep:
            if parent is None:
                self.addTopLevelItem(item)
            else:
                parent.addChild(item)
        return keep

    def _channel_ids(self, items) -> list[int]:
        ids: list[int] = []
        for it in items:
            kind = it.data(0, ROLE_KIND)
            if kind == "channel":
                ids.append(it.data(0, ROLE_ID))
            elif kind == "device":
                ids.extend(it.child(i).data(0, ROLE_ID) for i in range(it.childCount()))
        return list(dict.fromkeys(ids))

    def _on_double_click(self, item, _col) -> None:
        if item.data(0, ROLE_KIND) == "channel":
            self.channels_activated.emit([item.data(0, ROLE_ID)])

    def mimeTypes(self):
        return [CHANNEL_MIME]

    def mimeData(self, items):
        md = QMimeData()
        md.setData(CHANNEL_MIME, ",".join(map(str, self._channel_ids(items))).encode("ascii"))
        return md


def hline() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet(f"color: {theme.BORDER};")
    return line


def row(*widgets, spacing: int = 8) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    for w in widgets:
        if w is None:
            lay.addStretch(1)
        else:
            lay.addWidget(w)
    return lay
