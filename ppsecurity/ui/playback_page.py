"""Tela de reprodução: várias janelas tocando o mesmo horário, com linha do tempo comum.

Cada janela tem o seu canal; relógio, velocidade, saltos e data valem para todas. Capturar e
exportar usam a janela selecionada.
"""
from datetime import date, datetime, time, timedelta

from PySide6.QtCore import QDate, QPoint, QRect, QRectF, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QTextCharFormat
from PySide6.QtWidgets import (
    QButtonGroup, QCalendarWidget, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QSplitter, QTimeEdit, QToolButton, QVBoxLayout, QWidget,
)

from ..config import SNAPSHOT_DIR
from ..core import auth
from ..core.db import Channel, session
from ..recording import storage
from ..recording.recorder import recordings_root
from ..video.playback import SPEEDS, MasterClock, SyncedReader
from ..video.stream import save_snapshot
from . import theme
from .theme import Icon
from .widgets import CHANNEL_MIME, ROLE_ID, ROLE_KIND, AppState, ChannelTree

ZOOM_IN = ""
ZOOM_OUT = ""
FULL_DAY = ""  # calendário
LAYOUTS = [1, 4, 9]
TICK_MS = 100
HINT_EMPTY = "Arraste um canal para cá, ou clique aqui e escolha um canal na lista"
HINT_START = "Clique na linha do tempo ou em Reproduzir."
HINT_NO_RECORDINGS = "Este canal ainda não tem gravações."


def _speed_label(s: float) -> str:
    return f"{s:g}x" if s >= 1 else f"1/{int(round(1 / s))}x"


class PlaybackTile(QFrame):
    """Uma janela de vídeo da reprodução."""

    clicked = Signal(object)
    dropped = Signal(object, list)        # janela, ids de canal
    close_requested = Signal(object)
    snapshot_requested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Tile")
        self.setAcceptDrops(True)
        self.setMinimumSize(80, 45)
        self.channel_id: int | None = None
        self.reader: SyncedReader | None = None
        self._image: QImage | None = None
        self._status = ""

        self.bar = QWidget(self)
        self.bar.setObjectName("TileBar")
        bar = QHBoxLayout(self.bar)
        bar.setContentsMargins(8, 2, 4, 2)
        bar.setSpacing(4)
        self.title = QLabel()
        self.title.setObjectName("TileTitle")
        self.time = QLabel()
        self.time.setObjectName("Muted")
        self.time.setStyleSheet("font-size: 11px;")
        bar.addWidget(self.title, 1)
        bar.addWidget(self.time)
        for glyph, tip, sig in ((Icon.CAMERA, "Capturar imagem", self.snapshot_requested),
                                (Icon.CLOSE, "Fechar vídeo", self.close_requested)):
            b = QToolButton(self.bar)
            b.setText(glyph)
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, s=sig: s.emit(self))
            bar.addWidget(b)
        self.bar.hide()

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", "true" if selected else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def attach(self, channel_id: int, name: str, reader: SyncedReader | None, status: str) -> None:
        self.channel_id = channel_id
        self.reader = reader
        self._image = None
        self._status = status
        self.title.setText(name)
        self.time.setText("")
        self.bar.show()
        if reader is not None:
            reader.target_width = max(320, self.width())
            # Os lambdas conferem a origem: quadros atrasados de um leitor antigo são ignorados.
            reader.frame_ready.connect(lambda r=reader: self._on_frame(r))
            reader.status_changed.connect(lambda text, r=reader: self._on_status(r, text))
            reader.start()
        self.update()

    def detach(self) -> SyncedReader | None:
        """Esvazia a janela e devolve o leitor para ser encerrado."""
        reader, self.reader = self.reader, None
        self.channel_id = None
        self._image = None
        self._status = ""
        self.bar.hide()
        self.update()
        return reader

    def set_hint(self, text: str) -> None:
        if self._image is None and self.channel_id is not None and not (
                self.reader is not None and self.reader.status):
            self._status = text
            self.update()

    def _on_frame(self, reader: SyncedReader) -> None:
        if reader is not self.reader:
            return
        item = reader.take_frame()
        if item is None:
            return
        self._image, when = item
        self._status = ""
        self.time.setText(f"{when:%H:%M:%S}")
        self.update()

    def _on_status(self, reader: SyncedReader, text: str) -> None:
        if reader is not self.reader:
            return
        self._status = text
        if text:
            self._image = None
            self.time.setText("")
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        area = self.rect().adjusted(1, 1, -1, -1)
        if self._image is not None:
            scaled = self._image.size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRect(QPoint(0, 0), scaled)
            target.moveCenter(area.center())
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(target, self._image)
        else:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            empty = self.channel_id is None
            text = HINT_EMPTY if empty else self._status
            glyph_size = 0 if self.height() < 150 else 26
            if glyph_size:
                p.setFont(theme.icon_font(glyph_size))
                p.setPen(QColor(theme.FAINT))
                glyph_box = QRect(area.left(), area.center().y() - glyph_size - 6, area.width(),
                                  glyph_size + 4)
                p.drawText(glyph_box, Qt.AlignmentFlag.AlignCenter,
                           Icon.PLAYBACK if empty else Icon.RECORD)
            f = self.font()
            f.setPixelSize(12)
            p.setFont(f)
            p.setPen(QColor(theme.MUTED))
            flags = Qt.AlignmentFlag.AlignHCenter.value | Qt.AlignmentFlag.AlignTop.value \
                | Qt.TextFlag.TextWordWrap.value
            box = area.adjusted(14, 0, -14, 0)
            box.setTop(area.center().y() + (4 if glyph_size else -8))
            p.drawText(box, flags, text)
        p.end()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.bar.setGeometry(1, 1, self.width() - 2, 26)
        if self.reader is not None:
            self.reader.target_width = max(320, self.width())

    def mousePressEvent(self, event) -> None:
        self.clicked.emit(self)
        super().mousePressEvent(event)

    # Sempre "copiar": com "mover" a árvore apagaria o item arrastado.
    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(CHANNEL_MIME):
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()

    def dropEvent(self, event) -> None:
        raw = bytes(event.mimeData().data(CHANNEL_MIME)).decode("ascii")
        ids = [int(x) for x in raw.split(",") if x]
        if ids:
            self.dropped.emit(self, ids)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()


class Timeline(QWidget):
    """Linha do tempo de um dia. Clique para ir ao horário; roda do mouse para aproximar.

    Em destaque os trechos do canal da janela selecionada; em tom fraco, os das outras janelas.
    """

    seek_requested = Signal(object)  # datetime

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(64)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.day = date.today()
        self.segments: list[storage.Segment] = []
        self.others: list[storage.Segment] = []
        self.position: datetime | None = None
        self.view_start = 0.0   # segundos desde 00:00
        self.view_span = 86400.0
        self._fitted = False
        self._hover_x: int | None = None

    def set_day(self, day: date, segments: list[storage.Segment],
                others: list[storage.Segment] | None = None) -> None:
        if day != self.day:
            self.view_start, self.view_span = 0.0, 86400.0
            self._fitted = False
        self.day = day
        self.segments = segments
        self.others = others or []
        if not self._fitted and (segments or self.others):
            self._fit()
        self.update()

    def _fit(self) -> None:
        """Aproxima a visão no período do dia que tem gravação (com uma folga)."""
        both = self.segments + self.others
        lo = max(0.0, min(self._sec(s.start) for s in both))
        hi = min(86400.0, max(self._sec(s.end) for s in both))
        self.view_span = min(86400.0, max(7200.0, (hi - lo) * 1.3))
        self.view_start = max(0.0, min(86400 - self.view_span, (lo + hi - self.view_span) / 2))
        self._fitted = True

    def set_position(self, when: datetime | None) -> None:
        self.position = when
        if when is not None and when.date() == self.day:
            sec = self._sec(when)
            if not self.view_start <= sec <= self.view_start + self.view_span:
                self.view_start = max(0.0, min(86400 - self.view_span, sec - self.view_span / 2))
        self.update()

    def _sec(self, when: datetime) -> float:
        return (when - datetime.combine(self.day, time.min)).total_seconds()

    def _x(self, sec: float) -> float:
        return (sec - self.view_start) / self.view_span * self.width()

    def _time_at(self, x: float) -> datetime:
        sec = self.view_start + x / max(1, self.width()) * self.view_span
        return datetime.combine(self.day, time.min) + timedelta(seconds=max(0.0, min(86399.0, sec)))

    def _fill(self, p: QPainter, segments, top: int, height: int, color: QColor) -> None:
        w = self.width()
        for s in segments:
            x1 = self._x(self._sec(s.start))
            x2 = self._x(self._sec(s.end))
            if x2 < 0 or x1 > w:
                continue
            p.fillRect(QRect(int(x1), top, max(1, int(x2 - x1)), height), color)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        bar_top, bar_h = 26, 22
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 14))
        p.drawRoundedRect(QRectF(0, bar_top, w, bar_h), 6, 6)

        faint = QColor(theme.ACCENT)
        faint.setAlpha(60)
        self._fill(p, self.others, bar_top, bar_h, faint)
        self._fill(p, self.segments, bar_top + 3, bar_h - 6, QColor(theme.ACCENT))

        # Marcas de hora com espaçamento conforme o zoom.
        hours = self.view_span / 3600
        step = 3600 if hours <= 8 else (7200 if hours <= 16 else 10800)
        if hours <= 2:
            step = 900
        f = QFont(self.font())
        f.setPixelSize(11)
        p.setFont(f)
        first = int(self.view_start // step + 1) * step
        for sec in range(int(first), int(self.view_start + self.view_span) + 1, step):
            x = int(self._x(sec))
            p.setPen(QColor(255, 255, 255, 30))
            p.drawLine(x, bar_top - 4, x, bar_top + bar_h)
            p.setPen(QColor(theme.MUTED))
            p.drawText(x + 3, 16, f"{sec // 3600:02d}:{sec % 3600 // 60:02d}")

        if self.position is not None and self.position.date() == self.day:
            x = int(self._x(self._sec(self.position)))
            p.setPen(QColor(theme.TEXT))
            p.drawLine(x, 4, x, h - 4)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.TEXT))
            p.drawEllipse(QRectF(x - 4, 0, 8, 8))
        if self._hover_x is not None:
            p.setPen(QColor(theme.MUTED))
            p.drawLine(self._hover_x, bar_top, self._hover_x, bar_top + bar_h)
            p.drawText(min(self._hover_x + 4, w - 60), h - 4, f"{self._time_at(self._hover_x):%H:%M:%S}")
        p.end()

    def mouseMoveEvent(self, event) -> None:
        self._hover_x = int(event.position().x())
        self.update()

    def leaveEvent(self, event) -> None:
        self._hover_x = None
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.seek_requested.emit(self._time_at(event.position().x()))

    def wheelEvent(self, event) -> None:
        self.zoom(0.8 if event.angleDelta().y() > 0 else 1.25, event.position().x())

    def zoom(self, factor: float, x: float | None = None) -> None:
        """Aproxima (<1) ou afasta (>1) mantendo fixo o ponto `x` (padrão: o cursor de reprodução
        ou o centro)."""
        if x is None:
            if self.position is not None and self.position.date() == self.day:
                x = self._x(self._sec(self.position))
            else:
                x = self.width() / 2
        x = max(0.0, min(float(self.width()), x))
        anchor = self.view_start + x / max(1, self.width()) * self.view_span
        span = max(300.0, min(86400.0, self.view_span * factor))
        ratio = x / max(1, self.width())
        self.view_span = span
        self.view_start = max(0.0, min(86400 - span, anchor - ratio * span))
        self.update()

    def show_full_day(self) -> None:
        self.view_start, self.view_span = 0.0, 86400.0
        self.update()


class PlaybackPage(QWidget):
    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.clock = MasterClock()
        self.tiles: list[PlaybackTile] = []
        self.count = 0
        self.selected: PlaybackTile | None = None
        self.segments: dict[int, list[storage.Segment]] = {}  # trechos de cada canal aberto
        self._retiring: list[SyncedReader] = []
        self._tick_day: date | None = None

        # --- esquerda: canais e dia ---
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(16, 16, 6, 16)
        left_lay.setSpacing(8)
        channels_title = QLabel("Canais")
        channels_title.setObjectName("SectionTitle")
        self.tree = ChannelTree()
        self.tree.setSelectionMode(ChannelTree.SelectionMode.SingleSelection)
        self.tree.itemClicked.connect(self._on_tree_item)
        tip = QLabel("Clique numa janela e escolha o canal, ou arraste o canal até a janela.")
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        day_title = QLabel("Dia")
        day_title.setObjectName("SectionTitle")
        self.calendar = QCalendarWidget()
        self.calendar.setGridVisible(False)
        self.calendar.setMaximumDate(QDate.currentDate())
        self.calendar.selectionChanged.connect(lambda: self._refresh_timeline())
        left_lay.addWidget(channels_title)
        left_lay.addWidget(self.tree, 1)
        left_lay.addWidget(tip)
        left_lay.addSpacing(6)
        left_lay.addWidget(day_title)
        left_lay.addWidget(self.calendar)

        # --- direita: janelas, linha do tempo, controles ---
        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(6, 16, 16, 16)
        right_lay.setSpacing(10)
        self.title = QLabel("Reprodução")
        self.title.setObjectName("PageTitle")
        self.clock_label = QLabel("--:--:--")
        self.clock_label.setObjectName("StatusLine")
        segmented = QFrame()
        segmented.setObjectName("Segmented")
        seg_lay = QHBoxLayout(segmented)
        seg_lay.setContentsMargins(3, 3, 3, 3)
        seg_lay.setSpacing(2)
        self.layout_buttons = QButtonGroup(self)
        for n in LAYOUTS:
            b = QPushButton(f"{n}")
            b.setCheckable(True)
            b.setFixedWidth(40)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(f"Reproduzir {n} canal ao mesmo tempo" if n == 1
                         else f"Reproduzir {n} canais ao mesmo tempo")
            self.layout_buttons.addButton(b, n)
            seg_lay.addWidget(b)
        self.layout_buttons.idClicked.connect(self.set_layout)
        layout_label = QLabel("Janelas")
        layout_label.setObjectName("Muted")
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(self.title, 1)
        head.addWidget(self.clock_label)
        head.addSpacing(12)
        goto_label = QLabel("Ir para")
        goto_label.setObjectName("Muted")
        self.goto_time = QTimeEdit()
        self.goto_time.setDisplayFormat("HH:mm:ss")
        self.goto_time.setToolTip("Hora do dia escolhido no calendário")
        self.goto_time.setFixedWidth(96)
        goto = QPushButton("Ir")
        goto.setProperty("noIcon", True)
        goto.setToolTip("Leva todas as janelas a esta hora")
        goto.clicked.connect(lambda: self.go_to_time())
        head.addWidget(goto_label)
        head.addWidget(self.goto_time)
        head.addWidget(goto)
        head.addSpacing(12)
        head.addWidget(layout_label)
        head.addWidget(segmented)

        grid_host = QWidget()
        self.grid = QGridLayout(grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(4)
        self.timeline = Timeline()
        self.timeline.seek_requested.connect(self.seek)
        timeline_row = QHBoxLayout()
        timeline_row.setSpacing(4)
        timeline_row.addWidget(self.timeline, 1)
        for glyph, tip, action in ((ZOOM_OUT, "Afastar a linha do tempo", lambda: self.timeline.zoom(1.6)),
                                   (ZOOM_IN, "Aproximar a linha do tempo (ou use a roda do mouse)",
                                    lambda: self.timeline.zoom(0.6)),
                                   (FULL_DAY, "Ver o dia inteiro", self.timeline.show_full_day)):
            b = QToolButton()
            b.setText(glyph)
            b.setFont(theme.icon_font(14))
            b.setFixedSize(32, 32)
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, a=action: a())
            timeline_row.addWidget(b, 0, Qt.AlignmentFlag.AlignBottom)

        self.btn_back = QPushButton("« 30 s")
        self.btn_back.clicked.connect(lambda: self._jump(-30))
        self.btn_play = QPushButton("Reproduzir")
        self.btn_play.setObjectName("Primary")
        self.btn_play.setFixedWidth(124)
        self.btn_play.clicked.connect(lambda: self.toggle_play())
        self.btn_fwd = QPushButton("30 s »")
        self.btn_fwd.clicked.connect(lambda: self._jump(30))
        self.btn_step = QPushButton("Quadro a quadro")
        self.btn_step.clicked.connect(lambda: self.step())
        self.speed = QComboBox()
        for s in SPEEDS:
            self.speed.addItem(_speed_label(s), s)
        self.speed.setCurrentIndex(SPEEDS.index(1.0))
        self.speed.currentIndexChanged.connect(lambda *_: self.clock.set_speed(self.speed.currentData()))
        snap = QPushButton("Capturar imagem")
        snap.setToolTip("Salva a imagem da janela selecionada")
        snap.clicked.connect(lambda: self._snapshot(self.selected))
        export = QPushButton("Exportar vídeo…")
        export.setToolTip("Escolhe o período, confere no player e exporta em MP4")
        export.clicked.connect(lambda: self._export())
        speed_label = QLabel("Velocidade")
        speed_label.setObjectName("Muted")
        controls = QHBoxLayout()
        controls.setSpacing(8)
        for w in (self.btn_back, self.btn_play, self.btn_fwd, self.btn_step):
            controls.addWidget(w)
        controls.addSpacing(8)
        controls.addWidget(speed_label)
        controls.addWidget(self.speed)
        controls.addStretch(1)
        controls.addWidget(snap)
        controls.addWidget(export)

        right_lay.addLayout(head)
        right_lay.addWidget(grid_host, 1)
        right_lay.addLayout(timeline_row)
        right_lay.addLayout(controls)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([290, 1000])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(splitter)

        self.layout_buttons.button(1).setChecked(True)
        self.set_layout(1)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(TICK_MS)

        state.devices_changed.connect(self._on_devices_changed)
        self.tree.reload()

    # --- API pública -------------------------------------------------------
    def open_at(self, channel_id: int, when: datetime) -> None:
        """Abre o canal na janela selecionada (ou na única) e leva todas as janelas a `when`."""
        tile = self.tiles[0] if self.count == 1 else (self.selected or self.tiles[0])
        if not self.open_channel(channel_id, tile):
            return
        self.seek(when)
        self.set_playing(True)

    def shutdown(self) -> None:
        self.timer.stop()
        readers = [r for t in self.tiles if (r := t.detach()) is not None] + self._retiring
        self._retiring = []
        for r in readers:
            r.request_stop()
        for r in readers:
            r.wait(5000)
            r.deleteLater()

    # --- janelas -----------------------------------------------------------
    def _tile(self, i: int) -> PlaybackTile:
        while len(self.tiles) <= i:
            t = PlaybackTile()
            t.clicked.connect(self.select)
            t.dropped.connect(self._on_drop)
            t.close_requested.connect(self.close_tile)
            t.snapshot_requested.connect(self._snapshot)
            self.tiles.append(t)
        return self.tiles[i]

    def set_layout(self, count: int) -> None:
        self.count = count
        side = {1: 1, 4: 2, 9: 3}[count]
        for t in self.tiles:
            self.grid.removeWidget(t)
            t.hide()
        for i in range(count):
            t = self._tile(i)
            self.grid.addWidget(t, i // side, i % side)
            t.show()
        for r in range(3):
            self.grid.setRowStretch(r, 1 if r < side else 0)
            self.grid.setColumnStretch(r, 1 if r < side else 0)
        hidden = [t for t in self.tiles[count:] if t.channel_id is not None]
        for t in hidden:
            self._retire(t.detach())  # janelas escondidas não ficam decodificando
        button = self.layout_buttons.button(count)
        if button is not None and not button.isChecked():
            button.setChecked(True)
        if self.selected is None or self.selected not in self.tiles[:count]:
            self.select(self.tiles[0])
        elif hidden:
            self._channels_changed()

    def select(self, tile: PlaybackTile) -> None:
        if self.selected is not None:
            self.selected.set_selected(False)
        self.selected = tile
        tile.set_selected(True)
        self._update_title()
        self._refresh_timeline()

    def open_channel(self, channel_id: int, tile: PlaybackTile | None = None) -> bool:
        """Põe o canal na janela (padrão: a selecionada). Devolve False se o canal não existe."""
        channel = session().get(Channel, channel_id)
        if channel is None:
            return False
        tile = tile or self.selected or self.tiles[0]
        self._retire(tile.detach())
        segments = storage.list_segments(recordings_root(), channel_id)
        self.segments[channel_id] = segments
        if not segments:
            tile.attach(channel_id, channel.name, None, HINT_NO_RECORDINGS)
        else:
            reader = SyncedReader(segments, self.clock)
            tile.attach(channel_id, channel.name, reader,
                        HINT_START if self.clock.now() is None else "Carregando…")
        if self.clock.now() is None and segments:
            # Primeiro canal aberto: mostra o dia mais recente com gravação.
            day = self.calendar.selectedDate().toPython()
            if not any(s.start.date() <= day <= s.end.date() for s in segments):
                last = segments[-1].start
                self._set_calendar_day(last.date())
        self._channels_changed()
        return True

    def close_tile(self, tile: PlaybackTile) -> None:
        if tile.channel_id is None:
            return
        self._retire(tile.detach())
        self._channels_changed()

    def _on_drop(self, tile: PlaybackTile, ids: list[int]) -> None:
        visible = self.tiles[:self.count]
        idx = visible.index(tile)
        for k, ch_id in enumerate(ids[:self.count]):
            self.open_channel(ch_id, visible[(idx + k) % len(visible)])
        self.select(tile)

    def _on_tree_item(self, item, _col) -> None:
        if item is not None and item.data(0, ROLE_KIND) == "channel":
            self.open_channel(item.data(0, ROLE_ID))

    def _on_devices_changed(self) -> None:
        self.tree.reload()
        gone = [t for t in self.tiles if t.channel_id is not None
                and session().get(Channel, t.channel_id) is None]
        for t in gone:
            self._retire(t.detach())
        if gone:
            self._channels_changed()

    def _retire(self, reader: SyncedReader | None) -> None:
        """Encerra o leitor sem travar a tela; ele é apagado quando a thread terminar."""
        if reader is not None:
            reader.request_stop()
            self._retiring.append(reader)

    def _open_channels(self) -> list[int]:
        return list(dict.fromkeys(t.channel_id for t in self.tiles[:self.count]
                                  if t.channel_id is not None))

    def _channels_changed(self) -> None:
        open_ids = set(self._open_channels())
        self.segments = {k: v for k, v in self.segments.items() if k in open_ids}
        self._update_title()
        self._mark_calendar()
        self.timeline._fitted = False  # reenquadra com os trechos dos canais agora abertos
        self._refresh_timeline()

    def _update_title(self) -> None:
        tile = self.selected
        self.title.setText(tile.title.text() if tile is not None and tile.channel_id is not None
                           else "Reprodução")

    # --- calendário e linha do tempo --------------------------------------------
    def _set_calendar_day(self, day: date) -> None:
        self.calendar.blockSignals(True)
        self.calendar.setSelectedDate(QDate(day.year, day.month, day.day))
        self.calendar.blockSignals(False)
        self._refresh_timeline()

    def _mark_calendar(self) -> None:
        self.calendar.setDateTextFormat(QDate(), QTextCharFormat())  # limpa marcações antigas
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(theme.ACCENT))
        fmt.setFontWeight(QFont.Weight.Bold)
        days: set[date] = set()
        for ch_id in self._open_channels():
            days |= storage.days_with_recordings(recordings_root(), ch_id)
        for d in days:
            self.calendar.setDateTextFormat(QDate(d.year, d.month, d.day), fmt)

    def _refresh_timeline(self) -> None:
        day = self.calendar.selectedDate().toPython()

        def of_day(segments):
            return [s for s in segments if s.end.date() >= day >= s.start.date()]

        sel = self.selected.channel_id if self.selected is not None else None
        main = of_day(self.segments.get(sel, [])) if sel is not None else []
        others = [s for ch, segs in self.segments.items() if ch != sel for s in of_day(segs)]
        self.timeline.set_day(day, main, others)
        self.timeline.set_position(self.clock.now())

    def _first_recording(self, day: date) -> datetime | None:
        """Início da primeira gravação do dia, preferindo o canal da janela selecionada."""
        sel = self.selected.channel_id if self.selected is not None else None
        ordered = sorted(self.segments.items(), key=lambda kv: kv[0] != sel)
        day_start = datetime.combine(day, time.min)
        for _, segments in ordered:
            for s in segments:
                if s.end > day_start and s.start.date() <= day:
                    return max(s.start, day_start)
        return None

    def _refresh_segments(self) -> None:
        """Relê a lista de trechos (o gravador pode ter criado novos) e repassa aos leitores."""
        for ch_id in self._open_channels():
            self.segments[ch_id] = storage.list_segments(recordings_root(), ch_id)
        for t in self.tiles[:self.count]:
            if t.reader is not None and t.channel_id in self.segments:
                t.reader.set_segments(self.segments[t.channel_id])

    # --- controle comum --------------------------------------------------------
    def seek(self, when: datetime) -> None:
        """Leva todas as janelas ao mesmo horário."""
        self._refresh_segments()
        for t in self.tiles[:self.count]:
            if t.channel_id is not None and t.reader is None and self.segments.get(t.channel_id):
                # Canal sem gravação quando foi aberto e que agora tem: cria o leitor.
                self.open_channel(t.channel_id, t)
        self.clock.seek(when)
        if when.date() != self.calendar.selectedDate().toPython():
            self._set_calendar_day(when.date())
        else:
            self._refresh_timeline()
        for t in self.tiles[:self.count]:
            t.set_hint("Carregando…")
        self._tick()

    def set_playing(self, playing: bool) -> None:
        self.clock.set_paused(not playing)
        self.btn_play.setText("Pausar" if playing else "Reproduzir")

    def toggle_play(self) -> None:
        now = self.clock.now()
        day = self.calendar.selectedDate().toPython()
        if now is None or (self.clock.paused and now.date() != day):
            # Ainda sem horário, ou outro dia escolhido no calendário: começa na primeira gravação.
            start = self._first_recording(day)
            if start is None:
                self.state.message.emit("Nenhum canal aberto tem gravação neste dia.")
                return
            self.seek(start)
            self.set_playing(True)
            return
        self.set_playing(self.clock.paused)

    def _jump(self, seconds: int) -> None:
        now = self.clock.now()
        if now is not None:
            self.seek(now + timedelta(seconds=seconds))

    def step(self) -> None:
        """Avança um quadro em todas as janelas (pelo ritmo da janela selecionada)."""
        if self.clock.now() is None:
            return
        reader = self.selected.reader if self.selected is not None else None
        self.set_playing(False)
        self.clock.advance(1.0 / (reader.fps if reader is not None else 25.0))
        self._tick()

    def _tick(self) -> None:
        self._retiring = [r for r in self._retiring if not self._reap(r)]
        now = self.clock.now()
        if now is None:
            self.clock_label.setText("--:--:--")
            return
        self.clock_label.setText(f"{now:%d/%m/%Y %H:%M:%S}")
        if self._tick_day is not None and now.date() != self._tick_day == self.timeline.day:
            self._set_calendar_day(now.date())  # passou da meia-noite
        self._tick_day = now.date()
        self.timeline.set_position(now)
        if not self.clock.paused:
            ends = [segs[-1].end for segs in self.segments.values() if segs]
            if not ends or now > max(ends) + timedelta(seconds=1):
                self.set_playing(False)
                self.state.message.emit("Fim das gravações dos canais abertos.")

    @staticmethod
    def _reap(reader: SyncedReader) -> bool:
        if reader.isFinished():
            reader.deleteLater()
            return True
        return False


    # --- janela selecionada: captura e exportação ----------------------------------
    def go_to_time(self) -> None:
        """Leva todas as janelas à hora digitada, no dia do calendário."""
        day = self.calendar.selectedDate().toPython()
        when = datetime.combine(day, self.goto_time.time().toPython())
        if not self._open_channels():
            self.state.message.emit("Abra um canal antes de escolher a hora.")
            return
        self.seek(when)

    def _snapshot(self, tile: PlaybackTile | None) -> None:
        reader = tile.reader if tile is not None else None
        if reader is None or reader.last_frame is None or reader.position is None:
            self.state.message.emit("A janela selecionada não está mostrando imagem.")
            return
        # Guarda o quadro do clique: a autorização pode demorar e o vídeo seguir.
        frame, when, channel_id = reader.last_frame.copy(), reader.position, tile.channel_id
        from .authorize import require_supervisor
        if not require_supervisor(self, "Exportar imagem"):
            self.state.message.emit("Imagem não salva: falta a autorização da supervisão.")
            return
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        path = SNAPSHOT_DIR / f"reproducao_{channel_id}_{when:%Y%m%d_%H%M%S}.jpg"
        save_snapshot(frame, path)
        auth.audit("Imagem exportada", f"{tile.title.text()} às {when:%d/%m/%Y %H:%M:%S}: {path.name}")
        self.state.message.emit(f"Imagem salva em {path}")

    def _export(self) -> None:
        """Abre a exportação já com o canal da janela selecionada e o horário atual."""
        from .playback_window import ExportDialog
        channel_id = self.selected.channel_id if self.selected is not None else None
        self.set_playing(False)
        dlg = ExportDialog(self.state, channel_id, self.clock.now(), self)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.open()
        self.export_dialog = dlg
