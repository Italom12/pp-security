"""Peças das telas de função montadas sobre o mosaico (placas, estacionamento, mapa de calor):
barra do topo com a troca de visão, painel lateral da câmera selecionada e o liga/desliga."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from ..core.db import Channel, session
from ..licensing import license
from . import theme
from .widgets import icon_chip

# Texto do liga/desliga de cada inteligência: curto, dizendo o que o clique faz.
SWITCH_TEXT = {
    "face_enabled": "Ligar reconhecimento",
    "plate_enabled": "Ligar leitura de placas",
    "perimeter_enabled": "Ligar perímetro",
    "counting_enabled": "Ligar contagem",
    "heatmap_enabled": "Ligar mapa de calor",
    "attributes_enabled": "Ligar busca por cor",
}


def switch_text(attr: str, fallback: str = "") -> str:
    return SWITCH_TEXT.get(attr, fallback)


def clear_disabled_alarms(attr: str) -> None:
    """Câmeras em que a função foi desligada param de piscar (e o som, se não sobrar alarme)."""
    from .alarm_bus import alarm_bus
    bus = alarm_bus()
    for cid in list(bus.active_channels()):
        ch = session().get(Channel, cid)
        if ch is None or not getattr(ch, attr, True):
            bus.feature_off(cid, attr)


def resolve_channel(selected: int, open_ids: list[int]) -> int:
    """Câmera que o painel mostra: a janela selecionada; sem seleção, a única aberta."""
    if selected:
        return selected
    return open_ids[0] if len(open_ids) == 1 else 0


class ViewSwitch(QFrame):
    """Controle segmentado para trocar a visão da tela (ex.: Câmeras / Leituras)."""

    changed = Signal(int)

    def __init__(self, labels: list[str], parent=None):
        super().__init__(parent)
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        for i, text in enumerate(labels):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setProperty("noIcon", True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setMinimumWidth(96)
            self.group.addButton(b, i)
            lay.addWidget(b)
        self.group.button(0).setChecked(True)
        self.group.idClicked.connect(self.changed)

    def set_current(self, index: int) -> None:
        b = self.group.button(index)
        if b is not None and not b.isChecked():
            b.setChecked(True)
        self.changed.emit(index)

    def current(self) -> int:
        return self.group.checkedId()


def top_bar(title: str, switch: ViewSwitch | None, *widgets: QWidget) -> QWidget:
    """Título curto à esquerda, troca de visão e botões da tela à direita."""
    bar = QWidget()
    lay = QHBoxLayout(bar)
    lay.setContentsMargins(18, 14, 18, 2)
    lay.setSpacing(10)
    t = QLabel(title)
    t.setObjectName("StatusLine")
    lay.addWidget(t)
    if switch is not None:
        lay.addSpacing(10)
        lay.addWidget(switch)
    lay.addStretch(1)
    for w in widgets:
        lay.addWidget(w)
    return bar


class SidePanel(QFrame):
    """Painel de vidro à direita do mosaico, com rolagem quando o conteúdo não cabe."""

    def __init__(self, glyph: str, color: str, title: str, subtitle: str = "", parent=None,
                 width: int = 336):
        super().__init__(parent)
        self.setObjectName("Glass")
        self.setFixedWidth(width)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        head = QHBoxLayout()
        head.setContentsMargins(16, 14, 16, 4)
        head.setSpacing(10)
        head.addWidget(icon_chip(glyph, color, 34))
        texts = QVBoxLayout()
        texts.setSpacing(0)
        t = QLabel(title)
        t.setObjectName("SectionTitle")
        texts.addWidget(t)
        if subtitle:
            s = QLabel(subtitle)
            s.setObjectName("Muted")
            s.setWordWrap(True)
            texts.addWidget(s)
        head.addLayout(texts, 1)
        outer.addLayout(head)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        inner = QWidget()
        self.body = QVBoxLayout(inner)
        self.body.setContentsMargins(16, 8, 16, 16)
        self.body.setSpacing(12)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self.body.addWidget(widget, stretch)
        return widget


def section_label(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("CardLabel")
    return lab


def muted(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("Muted")
    lab.setWordWrap(True)
    return lab


class CameraCard(QFrame):
    """Câmera escolhida no mosaico: nome, aparelho e a situação da IA nela."""

    def __init__(self, empty_text: str, parent=None):
        super().__init__(parent)
        self.setObjectName("CameraCard")
        self.setStyleSheet(
            f"#CameraCard {{ background: {theme.INSET}; border: 1px solid {theme.GLASS_BORDER};"
            " border-radius: 12px; }"
            "#CameraCard QLabel { background: transparent; }")
        self.channel_id = 0
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)
        self.chip = icon_chip(theme.Icon.CAMERA, theme.ACCENT, 30)
        lay.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        self.name = QLabel()
        self.name.setStyleSheet("font-weight: 600;")
        self.name.setWordWrap(True)
        self.device = QLabel()
        self.device.setObjectName("Muted")
        self.device.setWordWrap(True)
        self.status = QLabel()
        self.status.setWordWrap(True)
        texts.addWidget(self.name)
        texts.addWidget(self.device)
        texts.addWidget(self.status)
        lay.addLayout(texts, 1)
        self.empty_text = empty_text
        self.set_channel(0)

    def set_channel(self, channel_id: int, status: str = "") -> None:
        ch = session().get(Channel, channel_id) if channel_id else None
        self.channel_id = ch.id if ch else 0
        if ch is None:
            self.name.setText("Nenhuma câmera selecionada")
            self.device.setText(self.empty_text)
            self.status.hide()
            return
        self.name.setText(ch.name)
        online = ch.device.online
        self.device.setText(f"{ch.device.name}, {'online' if online else 'offline'}")
        self.set_status(status)

    def set_status(self, text: str) -> None:
        if not self.channel_id:
            return
        color = (theme.OK if text.startswith(("Analisando", "Ativa", "Rodando"))
                 else theme.DANGER if text.startswith("Erro") else theme.MUTED)
        self.status.setText(f"Inteligência: {text}" if text else "Inteligência desligada")
        self.status.setStyleSheet(f"color: {color}; font-size: 12px;")
        self.status.show()


class FeatureSwitch(QCheckBox):
    """Liga/desliga uma inteligência (coluna do Channel) na câmera, respeitando a licença."""

    feature_changed = Signal(int, bool)  # canal, ligado

    def __init__(self, attr: str, text: str, manager, parent=None):
        super().__init__(switch_text(attr, text), parent)
        self.attr = attr
        self.manager = manager
        self.channel_id = 0
        self.setEnabled(False)
        self.toggled.connect(self._on_toggled)

    def set_channel(self, channel_id: int) -> None:
        ch = session().get(Channel, channel_id) if channel_id else None
        self.channel_id = ch.id if ch else 0
        self.blockSignals(True)
        self.setChecked(bool(ch is not None and getattr(ch, self.attr)))
        self.blockSignals(False)
        self.setEnabled(ch is not None)

    def _revert(self, on: bool) -> None:
        self.blockSignals(True)
        self.setChecked(on)
        self.blockSignals(False)

    def _on_toggled(self, on: bool) -> None:
        ch = session().get(Channel, self.channel_id) if self.channel_id else None
        if ch is None:
            self._revert(False)
            return
        if on:
            ok, msg = license.can_enable(self.attr, ch.id)
            if not ok:
                self._revert(False)
                QMessageBox.warning(self, "Limite da licença", msg)
                return
        setattr(ch, self.attr, on)
        session().commit()
        if self.manager is not None:
            self.manager.sync()  # para (ou reinicia sem a função) a análise desta câmera
        if not on:
            clear_disabled_alarms(self.attr)
        self.feature_changed.emit(ch.id, on)


class ChannelListDialog(QDialog):
    """Todas as câmeras com a caixa da inteligência (a lista que existia antes do mosaico)."""

    def __init__(self, title: str, attr: str, label: str, manager, parent=None):
        super().__init__(parent)
        from .ai_common import ChannelFeatureTable
        self.setWindowTitle(title)
        self.resize(720, 460)
        lay = QVBoxLayout(self)
        self.table = ChannelFeatureTable(attr, label, manager)
        self.table.changed.connect(lambda: clear_disabled_alarms(attr))
        lay.addWidget(self.table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Fechar")
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
