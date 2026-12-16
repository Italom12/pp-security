"""Tela inicial: situação do sistema e todas as funções em ícones."""
from datetime import datetime

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from ..core import auth
from ..core.db import all_devices
from . import theme
from .catalog import FEATURES, GROUPS, Feature
from .theme import Icon
from .widgets import AppState, StatCard, icon_chip, page_header

MONTHS = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
          "setembro", "outubro", "novembro", "dezembro"]
WEEKDAYS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira",
            "sábado", "domingo"]
TILE_COLUMNS = 4


def _panel_header(glyph: str, color: str, title: str) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(10)
    row.addWidget(icon_chip(glyph, color, 30))
    label = QLabel(title)
    label.setObjectName("SectionTitle")
    row.addWidget(label, 1)
    return row


class HealthBar(QWidget):
    """Barra proporcional: parte verde = online, parte vermelha = offline."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(10)
        self.online = 0
        self.offline = 0

    def set_counts(self, online: int, offline: int) -> None:
        self.online, self.offline = online, offline
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(r, 5, 5)
        p.setClipPath(clip)
        p.fillRect(r, QColor(255, 255, 255, 22))
        total = self.online + self.offline
        if total:
            split = r.width() * self.online / total
            p.fillRect(QRectF(r.left(), r.top(), split, r.height()), QColor(theme.OK))
            if self.offline:
                gap = 2 if self.online else 0
                p.fillRect(QRectF(r.left() + split + gap, r.top(), r.width() - split - gap,
                                  r.height()), QColor(theme.DANGER))
        p.end()


def _divider() -> QFrame:
    line = QFrame()
    line.setObjectName("MetricSep")
    line.setFixedWidth(1)
    return line


class LaunchTile(QFrame):
    """Atalho de uma função: ícone, nome e o que ela faz. O clique abre a função numa aba."""

    clicked = Signal(str)

    def __init__(self, feature: Feature, parent=None):
        super().__init__(parent)
        self.feature = feature
        self.setObjectName("Launch")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(88)
        self.setToolTip(f"Abrir {feature.title.lower()} numa aba nova" if feature.multi
                        else f"Abrir {feature.title.lower()}")
        self.chip = icon_chip(feature.glyph, feature.color, 46)
        title = QLabel(feature.title)
        title.setObjectName("LaunchTitle")
        self.text = QLabel(feature.text)
        self.text.setObjectName("LaunchText")
        self.text.setWordWrap(True)
        self.badge = QLabel()
        self.badge.setObjectName("LaunchBadge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.hide()
        top = QHBoxLayout()
        top.addWidget(title, 1)
        top.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(3)
        words.addLayout(top)
        words.addWidget(self.text)
        words.addStretch(1)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 14, 14, 14)
        lay.setSpacing(14)
        lay.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(words, 1)
        self._set_chip(False)

    def _set_chip(self, hover: bool) -> None:
        c = QColor(self.feature.color)
        alpha = 72 if hover else 34
        self.chip.setStyleSheet(
            f"color: {self.feature.color}; font-family: '{theme.ICON_FONT}'; font-size: 20px;"
            f"border-radius: 13px; background: rgba({c.red()}, {c.green()}, {c.blue()}, {alpha});")

    def set_status(self, count: int, text: str | None = None) -> None:
        self.badge.setText(str(count))
        self.badge.setVisible(count > 0)
        self.text.setText(text or self.feature.text)

    def enterEvent(self, e) -> None:
        self._set_chip(True)
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:
        self._set_chip(False)
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self.feature.key)
        super().mouseReleaseEvent(e)


class HomePage(QWidget):
    open_requested = Signal(str)
    import_requested = Signal()
    add_requested = Signal()
    test_camera_requested = Signal()

    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        content = QWidget()
        content.setObjectName("Page")
        lay = QVBoxLayout(content)
        lay.setContentsMargins(36, 28, 36, 28)
        lay.setSpacing(16)

        # Cabeçalho: saudação à esquerda, data à direita
        self.greeting = page_header("Visão geral", "Clique numa função para abrir numa aba. "
                                                   "Arraste a aba para fora da barra para "
                                                   "usá-la numa janela separada.")
        self.date = QLabel()
        self.date.setObjectName("DateLabel")
        head = QHBoxLayout()
        head.addWidget(self.greeting, 1)
        head.addWidget(self.date, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(head)

        # Saúde do sistema: frase, barra online/offline e indicadores num único painel de vidro
        health = QFrame()
        health.setObjectName("Glass")
        hl = QVBoxLayout(health)
        hl.setContentsMargins(24, 18, 24, 18)
        hl.setSpacing(12)
        self.status_line = QLabel()
        self.status_line.setObjectName("StatusLine")
        self.health_bar = HealthBar()
        hl.addWidget(self.status_line)
        hl.addWidget(self.health_bar)
        metrics = QHBoxLayout()
        metrics.setSpacing(20)
        self.card_online = StatCard("Dispositivos online", "ValueOk", Icon.ONLINE, theme.OK, True)
        self.card_offline = StatCard("Dispositivos offline", "ValueDanger", Icon.OFFLINE,
                                     theme.DANGER, True)
        self.card_channels = StatCard("Canais de vídeo", glyph=Icon.LIVE, color=theme.INFO, flat=True)
        self.card_events = StatCard("Eventos aguardando", glyph=Icon.EVENTS, color=theme.ACCENT,
                                    flat=True)
        for i, card in enumerate((self.card_online, self.card_offline, self.card_channels,
                                  self.card_events)):
            if i:
                metrics.addWidget(_divider())
            metrics.addWidget(card, 1)
        hl.addLayout(metrics)
        lay.addWidget(health)

        # Primeiros passos (aparece enquanto não há dispositivos)
        self.onboarding = QFrame()
        self.onboarding.setObjectName("Card")
        ob = QVBoxLayout(self.onboarding)
        ob.setContentsMargins(22, 18, 22, 18)
        ob.addLayout(_panel_header(Icon.DEVICES, theme.ACCENT, "Comece cadastrando as câmeras"))
        hint = QLabel("Importe a planilha de dispositivos, cadastre um aparelho pelo IP ou "
                      "teste o programa com um arquivo de vídeo.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        ob.addWidget(hint)
        b_import = QPushButton("Importar planilha")
        b_import.setObjectName("Primary")
        b_import.clicked.connect(lambda: self.import_requested.emit())
        b_add = QPushButton("Adicionar dispositivo")
        b_add.clicked.connect(lambda: self.add_requested.emit())
        b_test = QPushButton("Câmera de teste com vídeo")
        b_test.clicked.connect(lambda: self.test_camera_requested.emit())
        row = QHBoxLayout()
        for b in (b_import, b_add, b_test):
            row.addWidget(b)
        row.addStretch(1)
        ob.addLayout(row)
        lay.addWidget(self.onboarding)

        # Funções, agrupadas pelo tipo de trabalho
        self.tiles: dict[str, LaunchTile] = {}
        self.group_titles: dict[str, QLabel] = {}
        self.grids: dict[str, QGridLayout] = {}
        for group in GROUPS:
            title = QLabel(group)
            title.setObjectName("GroupTitle")
            grid = QGridLayout()
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(14)
            for c in range(TILE_COLUMNS):
                grid.setColumnStretch(c, 1)
            self.group_titles[group] = title
            self.grids[group] = grid
            lay.addSpacing(6)
            lay.addWidget(title)
            lay.addLayout(grid)
            for f in FEATURES:
                if f.group == group:
                    tile = LaunchTile(f)
                    tile.clicked.connect(self.open_requested)
                    self.tiles[f.key] = tile
        lay.addStretch(1)
        self._layout_tiles()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        state.devices_changed.connect(self.refresh)
        self.refresh()

    def _layout_tiles(self) -> None:
        """Reposiciona só as funções visíveis (as escondidas pela permissão não deixam buraco)."""
        for group, grid in self.grids.items():
            visible = [t for t in self.tiles.values()
                       if t.feature.group == group and not t.isHidden()]
            for t in visible:
                grid.removeWidget(t)
            for i, t in enumerate(visible):
                grid.addWidget(t, i // TILE_COLUMNS, i % TILE_COLUMNS)
            self.group_titles[group].setVisible(bool(visible))

    def apply_permissions(self, can_open) -> None:
        for key, tile in self.tiles.items():
            tile.setHidden(not can_open(key))
        self._layout_tiles()

    def _update_greeting(self) -> None:
        now = datetime.now()
        self.date.setText(f"{WEEKDAYS[now.weekday()]}, {now.day} de {MONTHS[now.month - 1]}")
        hello = "Bom dia" if now.hour < 12 else "Boa tarde" if now.hour < 18 else "Boa noite"
        user = auth.current()
        name = (user.full_name or user.username).split()[0] if user else ""
        title = self.greeting.findChild(QLabel, "PageTitle")
        title.setText(f"{hello}, {name}" if name else hello)

    def showEvent(self, event) -> None:
        self._update_greeting()
        super().showEvent(event)

    def refresh(self) -> None:
        self._update_greeting()
        devices = all_devices()
        online = [d for d in devices if d.online]
        offline = [d for d in devices if not d.online]
        self.card_online.set_value(len(online))
        self.card_offline.set_value(len(offline))
        self.card_channels.set_value(sum(len(d.channels) for d in devices))
        self.health_bar.set_counts(len(online), len(offline))
        if not devices:
            self.status_line.setText("Nenhum dispositivo cadastrado ainda.")
        elif not offline:
            self.status_line.setText(f"Tudo funcionando: os {len(devices)} dispositivos estão online.")
        else:
            self.status_line.setText(
                f"{len(online)} de {len(devices)} dispositivos online. "
                f"{len(offline)} sem conexão precisa{'m' if len(offline) > 1 else ''} de atenção.")
        self.onboarding.setVisible(not devices)
        names = ", ".join(d.name for d in offline[:2]) + ("…" if len(offline) > 2 else "")
        tile = self.tiles.get("settings") or self.tiles.get("devices")
        if tile is not None:
            tile.set_status(len(offline), f"Sem conexão: {names}" if offline else None)

    def set_pending_events(self, pending: int) -> None:
        self.card_events.set_value(pending)
        self.tiles["events"].set_status(
            pending, f"{pending} alerta{'s' if pending > 1 else ''} aguardando atendimento."
            if pending else None)
