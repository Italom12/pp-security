"""Tela de vídeo ao vivo: mosaico de 1 a 64 janelas sobre o CameraMosaic (árvore + pastas)."""
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPainter, QColor, QFontMetrics, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame,
    QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
    QMessageBox, QPushButton, QSlider, QSpinBox, QStackedLayout, QToolButton,
    QVBoxLayout, QWidget,
)

from ..config import SNAPSHOT_DIR, SUBSTREAM_ABOVE_TILES
from ..core.db import Channel, SavedView, Tour, session
from ..devices import ptz
from ..devices.urls import stream_source
from ..video import stream as streams
from ..video.stream import DISPLAY_FPS, StreamReader, display_fps_for, save_snapshot
from . import theme
from .alarm_bus import alarm_bus
from .theme import Icon
from .widgets import CHANNEL_MIME, AppState

LAYOUTS = [1, 4, 9, 16, 25, 36, 64]

# Glifos Segoe MDL2/Fluent que o tema não tem
GLYPH_VIEWS = "\ue80a"  # ViewAll
GLYPH_TOUR = "\ue895"   # Sync
GLYPH_WALL = "\ue7f4"   # TVMonitor
GLYPH_PLAY = "\ue768"
GLYPH_STOP = "\ue71a"


ALARM_BORDER = 4  # espessura da borda vermelha piscando


def overlay_clock_text(now: datetime | None = None) -> str:
    """Texto do relógio no canto da janela de vídeo: "12/11/2026 14:03:22"."""
    return f"{now or datetime.now():%d/%m/%Y %H:%M:%S}"


class TileTicker(QObject):
    """Um relógio e um pisca-pisca para todas as janelas de vídeo do programa.

    O relógio bate a cada segundo. O pisca só roda enquanto há câmera em alarme.
    """
    clock = Signal(str)
    blink = Signal(bool)

    def __init__(self):
        super().__init__()
        self.phase = False
        self._clock_timer = QTimer(self, interval=1000)
        self._clock_timer.timeout.connect(self.tick_clock)
        self._blink_timer = QTimer(self, interval=450)
        self._blink_timer.timeout.connect(self.tick_blink)
        alarm_bus().alarm_raised.connect(self._on_raised)
        alarm_bus().cleared.connect(lambda _ch, _kind: self.tick_blink())
        self._clock_timer.start()

    def tick_clock(self) -> None:
        self.clock.emit(overlay_clock_text())

    def tick_blink(self) -> None:
        active = alarm_bus().active_channels()
        self.phase = (not self.phase) if active else False
        self.blink.emit(self.phase)
        if not active:
            self._blink_timer.stop()

    def _on_raised(self, _channel_id: int) -> None:
        self.phase = False  # a próxima batida acende a borda na hora
        if not self._blink_timer.isActive():
            self._blink_timer.start()
        self.tick_blink()


_ticker: TileTicker | None = None


def tile_ticker() -> TileTicker:
    global _ticker
    if _ticker is None:
        _ticker = TileTicker()
    return _ticker


class VideoTile(QFrame):
    clicked = Signal(object)
    double_clicked = Signal(object)
    dropped = Signal(object, list)  # tile, ids de canal
    message = Signal(str)
    channel_changed = Signal(object)  # tile
    playback_requested = Signal(int)  # canal: abrir a reprodução dos últimos minutos

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Tile")
        self.setAcceptDrops(True)
        self.setMinimumSize(80, 45)
        self.channel_id: int | None = None
        self.sub_stream = False
        self.display_fps = DISPLAY_FPS
        self.reader: StreamReader | None = None
        self._image: QImage | None = None
        self._status = ""
        self.clock_text = overlay_clock_text()
        self._alarm_border = False  # borda vermelha desenhada neste instante do pisca
        self.alarm_kinds: frozenset[str] = frozenset()  # tipos de alarme que piscam aqui

        self.bar = QWidget(self)
        self.bar.setObjectName("TileBar")
        # A barra fica um pouco para dentro: a borda de alarme precisa aparecer em volta dela.
        self.bar.setStyleSheet("#TileBar { border-radius: 7px; }")
        bar = QHBoxLayout(self.bar)
        bar.setContentsMargins(8, 2, 4, 2)
        bar.setSpacing(2)
        self.title = QLabel()
        self.title.setObjectName("TileTitle")
        self.quality = QLabel()
        self.quality.setObjectName("TileStatus")
        bar.addWidget(self.title, 1)
        bar.addWidget(self.quality)
        self.btn_play = self._bar_button(GLYPH_PLAY, "Reproduzir os últimos 5 minutos",
                                         self.request_playback)
        self.btn_hd = self._bar_button(Icon.HD, "Alternar fluxo principal/secundário", self.toggle_stream)
        self.btn_snap = self._bar_button(Icon.CAMERA, "Capturar imagem", self.snapshot)
        self.btn_close = self._bar_button(Icon.CLOSE, "Fechar vídeo", self.close_stream)
        for b in (self.btn_play, self.btn_hd, self.btn_snap, self.btn_close):
            bar.addWidget(b)
        self.bar.hide()
        ticker = tile_ticker()
        ticker.clock.connect(self._on_clock)
        ticker.blink.connect(self._on_blink)

    def _bar_button(self, glyph, tip, slot) -> QToolButton:
        b = QToolButton(self.bar)
        b.setText(glyph)
        b.setToolTip(tip)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda: slot())
        return b

    # --- estado -----------------------------------------------------------
    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", "true" if selected else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def open_channel(self, channel: Channel, sub: bool) -> None:
        self.close_stream()
        self.channel_id = channel.id
        self.sub_stream = sub
        self.title.setText(channel.name)
        self.bar.show()
        try:
            source = stream_source(channel, sub=sub)
        except ValueError as e:
            self.quality.setText("SD" if sub else "HD")
            self._status = str(e)
            self.update()
            return
        # Sem fluxo secundário a câmera abre o principal: mostra HD (é o que pesa).
        self.quality.setText("SD" if sub and source != stream_source(channel) else "HD")
        reader = streams.acquire(source)
        # Os lambdas conferem a origem: quadros atrasados de um leitor antigo são ignorados.
        self._conns = [
            reader.frame_ready.connect(lambda r=reader: self._on_frame(r, r.take_frame())),
            reader.status_changed.connect(lambda text, r=reader: self._on_status(r, text))]
        self.reader = reader
        self._update_viewer()
        self._status = reader.status if reader.status != "Conectando…" else ""
        self._image = reader.take_frame() if not reader.status else None
        self.update()
        self.channel_changed.emit(self)

    def _update_viewer(self) -> None:
        if self.reader is not None:
            self.reader.set_viewer(id(self), self.isVisible(), max(320, self.width()),
                                   self.display_fps)

    def close_stream(self) -> None:
        if self.reader is not None:
            for conn in getattr(self, "_conns", ()):
                QObject.disconnect(conn)
            self._conns = []
            streams.release(self.reader, id(self))
            self.reader = None
        self.channel_id = None
        self._image = None
        self._status = ""
        self._alarm_border = False
        self.bar.hide()
        self.update()
        self.channel_changed.emit(self)

    # --- alarme e relógio ---------------------------------------------------
    @property
    def alarming(self) -> bool:
        """A câmera desta janela tem alarme de um tipo que este mosaico mostra."""
        return self.channel_id is not None and alarm_bus().is_active(self.channel_id, self.alarm_kinds)

    @property
    def alarm_border_visible(self) -> bool:
        return self._alarm_border

    def acknowledge_alarm(self) -> None:
        if self.alarming:
            alarm_bus().acknowledge(self.channel_id, self.alarm_kinds)

    def _on_blink(self, on: bool) -> None:
        show = on and self.alarming
        if show != self._alarm_border:
            self._alarm_border = show
            self.update()

    def _on_clock(self, text: str) -> None:
        self.clock_text = text
        if self.channel_id is not None:
            self.update()

    def request_playback(self) -> None:
        if self.channel_id is not None:
            self.playback_requested.emit(self.channel_id)

    def set_stream(self, sub: bool) -> None:
        if self.channel_id is None or sub == self.sub_stream:
            return
        channel = session().get(Channel, self.channel_id)
        if channel is not None:
            self.open_channel(channel, sub)

    def set_display_fps(self, fps: int) -> None:
        self.display_fps = fps
        self._update_viewer()

    def toggle_stream(self) -> None:
        self.set_stream(not self.sub_stream)

    def snapshot(self) -> str | None:
        if self.reader is None or self.reader.last_frame is None:
            return None
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        name = "".join(c if c.isalnum() or c in "-_" else "_" for c in self.title.text())
        path = SNAPSHOT_DIR / f"{name}_{datetime.now():%Y%m%d_%H%M%S_%f}.jpg"
        save_snapshot(self.reader.last_frame, path)
        self.message.emit(f"Imagem salva em {path}")
        return str(path)

    def _on_frame(self, reader: StreamReader, image: QImage | None) -> None:
        if reader is not self.reader or image is None:
            return
        self._image = image
        self.update()

    def _on_status(self, reader: StreamReader, text: str) -> None:
        if reader is not self.reader:
            return
        self._status = text
        if text:
            self._image = None
        self.update()

    # --- desenho e eventos ------------------------------------------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_viewer()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._update_viewer()  # aba escondida: continua recebendo, sem desenhar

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
            text = self._status if self.channel_id is not None else "Arraste um canal para cá"
            small = self.height() < 150
            glyph_size = 0 if small else 26
            if glyph_size:
                p.setFont(theme.icon_font(glyph_size))
                p.setPen(QColor(theme.FAINT))
                glyph_box = QRect(area.left(), area.center().y() - glyph_size - 6, area.width(),
                                  glyph_size + 4)
                p.drawText(glyph_box, Qt.AlignmentFlag.AlignCenter,
                           theme.Icon.LIVE if self.channel_id is None else theme.Icon.REFRESH)
            f = self.font()
            f.setPixelSize(12)
            p.setFont(f)
            p.setPen(QColor(theme.MUTED))
            flags = Qt.AlignmentFlag.AlignHCenter.value | Qt.TextFlag.TextWordWrap.value
            text_box = area.adjusted(10, 0, -10, 0)
            text_box.setTop(area.center().y() + (4 if glyph_size else -8))
            p.drawText(text_box, flags | (Qt.AlignmentFlag.AlignTop.value), text)
        if self.channel_id is not None and self.width() >= 130:
            self._paint_clock(p, area)
        if self._alarm_border:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(QColor(theme.DANGER), ALARM_BORDER))
            p.setBrush(Qt.BrushStyle.NoBrush)
            half = ALARM_BORDER / 2
            p.drawRoundedRect(QRectF(self.rect()).adjusted(half, half, -half, -half), 9, 9)
        p.end()

    def _paint_clock(self, p: QPainter, area: QRect) -> None:
        """Data e hora no canto superior direito, numa pílula escura discreta."""
        f = self.font()
        f.setPixelSize(11)
        f.setWeight(f.Weight.DemiBold)
        p.setFont(f)
        fm = QFontMetrics(f)
        w = fm.horizontalAdvance(self.clock_text) + 16
        h = fm.height() + 6
        pill = QRect(area.right() - w - 5, area.top() + 31, w, h)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(255, 255, 255, 28), 1))
        p.setBrush(QColor(8, 12, 20, 170))
        p.drawRoundedRect(pill, h / 2, h / 2)
        p.setPen(QColor(theme.TEXT))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, self.clock_text)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.bar.setGeometry(4, 4, self.width() - 8, 24)
        self._update_viewer()

    def mousePressEvent(self, event) -> None:
        self.acknowledge_alarm()  # clicar na janela para de piscar em todos os mosaicos
        self.clicked.emit(self)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_clicked.emit(self)

    # Sempre "copiar": com "mover" (Shift) a árvore apagaria o item arrastado.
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


class VideoGrid(QWidget):
    message = Signal(str)
    selected_channel = Signal(object)  # id do canal da janela selecionada, ou None
    interacted = Signal()  # usuário ampliou ou soltou canais (a ronda espera)
    channels_changed = Signal(list)  # canais das janelas visíveis mudaram (0 = janela vazia)
    playback_requested = Signal(int)  # "Reproduzir" numa janela (canal)

    def __init__(self, parent=None, *, state: AppState | None = None):
        super().__init__(parent)
        self.state = state  # necessário para abrir a janela de reprodução
        self._playback_windows: list[QWidget] = []
        self._changed_timer = QTimer(self, singleShot=True, interval=0)
        self._changed_timer.timeout.connect(lambda: self.channels_changed.emit(self.channel_ids()))
        self.stack = QStackedLayout(self)
        grid_host = QWidget()
        self.grid = QGridLayout(grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(2)
        max_host = QWidget()
        self.max_layout = QVBoxLayout(max_host)
        self.max_layout.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(grid_host)
        self.stack.addWidget(max_host)

        self.tiles: list[VideoTile] = []
        self.count = 0
        self.selected: VideoTile | None = None
        self.maximized: VideoTile | None = None
        self.alarm_kinds: frozenset[str] = frozenset()  # nenhum: o ao vivo não pisca
        self.set_layout(4)

    def _tile(self, i: int) -> VideoTile:
        while len(self.tiles) <= i:
            t = VideoTile()
            t.alarm_kinds = self.alarm_kinds
            t.clicked.connect(self.select)
            t.double_clicked.connect(self.toggle_maximize)
            t.dropped.connect(self._on_drop)
            t.message.connect(self.message)
            t.channel_changed.connect(self._on_tile_channel)
            t.playback_requested.connect(self.open_playback)
            self.tiles.append(t)
        return self.tiles[i]

    def set_alarm_kinds(self, kinds) -> None:
        """Tipos de alarme (alarm_bus.K_*) que fazem as janelas deste mosaico piscar."""
        self.alarm_kinds = frozenset(kinds or ())
        for t in self.tiles:
            t.alarm_kinds = self.alarm_kinds
            t._on_blink(tile_ticker().phase)

    @property
    def use_sub(self) -> bool:
        return self.count > SUBSTREAM_ABOVE_TILES

    def _restore_maximized(self) -> None:
        if self.maximized is None:
            return
        tile, self.maximized = self.maximized, None
        self.max_layout.removeWidget(tile)
        i = self.tiles.index(tile)
        side = int(math.sqrt(self.count))
        self.grid.addWidget(tile, i // side, i % side)
        self.stack.setCurrentIndex(0)

    def set_layout(self, count: int) -> None:
        self._restore_maximized()
        self.count = count
        side = int(math.sqrt(count))
        for t in self.tiles:
            self.grid.removeWidget(t)
            t.hide()
        for i in range(count):
            t = self._tile(i)
            self.grid.addWidget(t, i // side, i % side)
            t.show()
            t.set_display_fps(display_fps_for(count))
            t.set_stream(self.use_sub)
        for t in self.tiles[count:]:
            t.close_stream()  # janelas escondidas não ficam consumindo rede
        for r in range(8):
            self.grid.setRowStretch(r, 1 if r < side else 0)
            self.grid.setColumnStretch(r, 1 if r < side else 0)
        if self.selected is None or self.selected not in self.tiles[:count]:
            self.select(self.tiles[0])
        self._changed_timer.start()

    def select(self, tile: VideoTile) -> None:
        if self.selected is not None:
            self.selected.set_selected(False)
        self.selected = tile
        tile.set_selected(True)
        self.selected_channel.emit(tile.channel_id)

    def _on_tile_channel(self, tile: VideoTile) -> None:
        if tile is self.selected:
            self.selected_channel.emit(tile.channel_id)
        self._changed_timer.start()  # junta várias trocas num único aviso

    def open_playback(self, channel_id: int) -> None:
        """Abre a janela solta de reprodução do canal, começando 5 minutos atrás."""
        self.playback_requested.emit(channel_id)
        if self.state is None:
            self.message.emit("Abra a reprodução pela aba Ao vivo.")
            return
        try:
            from .playback_window import open_playback_window
        except ImportError:
            self.message.emit("A janela de reprodução ainda não está disponível nesta versão.")
            return
        win = open_playback_window(self.state, channel_id, None)
        if win is not None:
            self._playback_windows.append(win)
            win.destroyed.connect(lambda *_: self._forget_playback(win))

    def _forget_playback(self, win) -> None:
        if win in self._playback_windows:
            self._playback_windows.remove(win)

    def toggle_maximize(self, tile: VideoTile) -> None:
        if self.maximized is None:
            self.grid.removeWidget(tile)
            self.max_layout.addWidget(tile)
            tile.show()
            self.maximized = tile
            self.stack.setCurrentIndex(1)
            tile.set_stream(False)  # janela ampliada usa o fluxo principal
        else:
            restored = self.maximized
            self._restore_maximized()
            restored.set_stream(self.use_sub)
        self.select(tile)
        self.interacted.emit()

    def open_channels(self, ids: list[int], start: VideoTile | None = None) -> None:
        if start is None and self.maximized is not None:
            self.toggle_maximize(self.maximized)  # volta ao mosaico para o vídeo aparecer
        visible = self.tiles[:self.count]
        if start is None:
            free = [t for t in visible if t.channel_id is None]
            start = free[0] if free else (self.selected or visible[0])
        idx = visible.index(start)
        for ch_id in ids:
            channel = session().get(Channel, ch_id)
            if channel is None:
                continue
            tile = visible[idx % len(visible)]
            tile.open_channel(channel, sub=self.use_sub and self.maximized is None)
            idx += 1
        self.select(visible[idx % len(visible)] if len(ids) > 1 else start)

    def _on_drop(self, tile: VideoTile, ids: list[int]) -> None:
        self.open_channels(ids, start=tile)
        self.interacted.emit()

    def channel_ids(self) -> list[int]:
        """Canal de cada janela visível, na ordem do mosaico (0 = janela vazia)."""
        return [t.channel_id or 0 for t in self.tiles[:self.count]]

    def apply_view(self, layout: int, ids: list[int]) -> None:
        """Monta o mosaico com o canal certo em cada janela; janelas que já mostram o canal
        certo não reconectam (a ronda troca de visualização sem piscar o vídeo repetido)."""
        if layout not in LAYOUTS:
            layout = next((n for n in LAYOUTS if n >= len(ids)), LAYOUTS[-1])
        self.set_layout(layout)  # também desfaz a janela ampliada
        for i, tile in enumerate(self.tiles[:self.count]):
            ch_id = ids[i] if i < len(ids) else 0
            channel = session().get(Channel, ch_id) if ch_id else None
            if channel is None:
                if tile.channel_id is not None:
                    tile.close_stream()
            elif tile.channel_id != channel.id or tile.reader is None:
                tile.open_channel(channel, sub=self.use_sub)
        self.select(self.selected or self.tiles[0])

    def close_all(self) -> None:
        for t in self.tiles:
            t.close_stream()

    def close_missing(self) -> None:
        """Fecha janelas cujo canal foi excluído ou recriado (ex.: atualização ONVIF) e
        atualiza o título das que continuam (câmera renomeada)."""
        for t in self.tiles:
            if t.channel_id is None:
                continue
            channel = session().get(Channel, t.channel_id)
            if channel is None:
                t.close_stream()
            elif t.title.text() != channel.name:
                t.title.setText(channel.name)

    def snapshot_all(self) -> int:
        return sum(1 for t in self.tiles[:self.count] if t.snapshot())

    def shutdown(self) -> None:
        """Fecha os vídeos e as janelas de reprodução abertas a partir daqui."""
        for win in list(self._playback_windows):
            try:
                win.close()
            except RuntimeError:  # a janela já foi destruída pelo Qt
                pass
        self._playback_windows.clear()
        self.close_all()


class _PtzSignals(QObject):
    presets = Signal(object, list)  # alvo, [(token, nome)]
    failed = Signal(object, str)    # alvo, mensagem
    info = Signal(object, str)


class PtzPanel(QFrame):
    """Mover, zoom e posições salvas da câmera da janela selecionada (ONVIF).

    Os comandos vão para uma única thread, em ordem: assim o "parar" nunca chega antes do "mover".
    """

    # (texto, pan, tilt) — linha a linha, como as setas aparecem
    ARROWS = [("↖", -1, 1), ("↑", 0, 1), ("↗", 1, 1),
              ("←", -1, 0), (None, 0, 0), ("→", 1, 0),
              ("↙", -1, -1), ("↓", 0, -1), ("↘", 1, -1)]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.target: ptz.PtzTarget | None = None
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ptz")
        self._sig = _PtzSignals(self)
        self._sig.presets.connect(self._on_presets)
        self._sig.failed.connect(self._on_failed)
        self._sig.info.connect(self._on_info)

        self.title = QLabel("PTZ")
        self.title.setObjectName("CardLabel")
        self.status = QLabel()
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)

        pad = QGridLayout()
        pad.setSpacing(2)
        self.controls: list[QWidget] = []
        for i, (text, pan, tilt) in enumerate(self.ARROWS):
            if text is None:
                continue
            b = self._hold_button(text, lambda p=pan, t=tilt: self._move(p, t, 0))
            pad.addWidget(b, i // 3, i % 3)
        zoom_in = self._hold_button("+", lambda: self._move(0, 0, 1), "Aproximar")
        zoom_out = self._hold_button("−", lambda: self._move(0, 0, -1), "Afastar")
        pad.addWidget(zoom_in, 0, 3)
        pad.addWidget(zoom_out, 2, 3)

        self.speed = QSlider(Qt.Orientation.Horizontal)
        self.speed.setRange(1, 10)
        self.speed.setValue(5)
        self.speed.setToolTip("Velocidade")
        self.presets = QComboBox()
        self.presets.setPlaceholderText("Posições salvas")
        go = QPushButton("Ir")
        go.clicked.connect(lambda: self._goto())
        save = QPushButton("Salvar posição…")
        save.clicked.connect(lambda: self._save_preset())
        self.controls += [self.speed, self.presets, go, save]

        preset_row = QHBoxLayout()
        preset_row.addWidget(self.presets, 1)
        preset_row.addWidget(go)
        speed_row = QHBoxLayout()
        speed_row.addWidget(QLabel("Velocidade"))
        speed_row.addWidget(self.speed, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.addWidget(self.title)
        lay.addLayout(pad)
        lay.addLayout(speed_row)
        lay.addLayout(preset_row)
        lay.addWidget(save)
        lay.addWidget(self.status)
        self.set_channel(None)

    def _hold_button(self, text: str, on_press, tip: str = "") -> QToolButton:
        b = QToolButton()
        b.setText(text)
        b.setFixedSize(34, 30)
        b.setToolTip(tip or "Segure para mover")
        b.pressed.connect(on_press)
        b.released.connect(lambda: self._stop())
        self.controls.append(b)
        return b

    def set_channel(self, channel_id) -> None:
        channel = session().get(Channel, channel_id) if channel_id is not None else None
        target = ptz.target_for_channel(channel) if channel is not None else None
        if target == self.target and target is not None:
            return
        self.target = target
        self.presets.clear()
        for w in self.controls:
            w.setEnabled(target is not None)
        if channel is None:
            self.title.setText("PTZ")
            self.status.setText("Selecione uma janela com vídeo aberto.")
        elif target is None:
            self.title.setText(f"PTZ — {channel.name}")
            self.status.setText("Este tipo de câmera não tem controle PTZ.")
        else:
            self.title.setText(f"PTZ — {channel.name}")
            self.status.setText("")
            self._run(lambda c: self._sig.presets.emit(target, c.presets()), target)

    def _run(self, fn, target=None) -> None:
        target = target or self.target
        if target is None:
            return

        def job():
            try:
                fn(ptz.client(target))
            except Exception as e:  # noqa: BLE001 — erro vai para o painel
                ptz.forget(target)
                self._sig.failed.emit(target, str(e) or e.__class__.__name__)

        self._pool.submit(job)

    def _move(self, pan: int, tilt: int, zoom: int) -> None:
        v = self.speed.value() / 10
        self._run(lambda c: c.move(pan * v, tilt * v, zoom * v))

    def _stop(self) -> None:
        self._run(lambda c: c.stop())

    def _goto(self) -> None:
        token = self.presets.currentData()
        if token is not None:
            self._run(lambda c: c.goto(token))

    def _save_preset(self) -> None:
        if self.target is None:
            return
        name, ok = QInputDialog.getText(self, "Salvar posição", "Nome da posição:")
        if not ok or not name.strip():
            return
        target, name = self.target, name.strip()

        def job(c):
            c.save_preset(name)
            self._sig.presets.emit(target, c.presets())
            self._sig.info.emit(target, f"Posição '{name}' salva.")

        self._run(job)

    def _on_presets(self, target, items: list) -> None:
        if target != self.target:
            return
        current = self.presets.currentData()
        self.presets.clear()
        for token, name in items:
            self.presets.addItem(name, token)
        idx = self.presets.findData(current)
        if idx >= 0:
            self.presets.setCurrentIndex(idx)

    def _on_info(self, target, msg: str) -> None:
        if target == self.target:
            self.status.setText(msg)

    def _on_failed(self, target, msg: str) -> None:
        if target == self.target:
            self.status.setText(f"PTZ indisponível: {msg}")

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


def parse_ids(csv: str) -> list[int]:
    return [int(x) for x in (csv or "").split(",") if x.strip().lstrip("-").isdigit()]


def _janelas(n: int) -> str:
    return "1 janela" if n == 1 else f"{n} janelas"


def _tour_info(t: Tour) -> str:
    n = len(parse_ids(t.view_ids))
    views = "1 visualização" if n == 1 else f"{n} visualizações"
    return f"{views}, {t.interval_s} s"


def saved_views() -> list[SavedView]:
    return session().query(SavedView).order_by(SavedView.name).all()


def tours() -> list[Tour]:
    return session().query(Tour).order_by(Tour.name).all()


class TourRunner(QObject):
    """Ronda de uma aba Ao vivo: troca de visualização a cada intervalo.

    Espera enquanto há janela ampliada e recomeça a contagem quando o usuário mexe no mosaico.
    """
    changed = Signal()  # começou, avançou, pausou ou parou

    def __init__(self, grid: VideoGrid, parent=None):
        super().__init__(parent)
        self.grid = grid
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.tick)
        self.tour_id: int | None = None
        self.name = ""
        self.view_ids: list[int] = []
        self.index = -1
        grid.interacted.connect(self._on_interaction)

    @property
    def running(self) -> bool:
        return self.tour_id is not None

    @property
    def paused(self) -> bool:
        return self.running and self.grid.maximized is not None

    def start(self, tour: Tour) -> bool:
        ids = [i for i in parse_ids(tour.view_ids) if session().get(SavedView, i) is not None]
        if not ids:
            return False
        self.tour_id, self.name, self.view_ids = tour.id, tour.name, ids
        self.timer.setInterval(max(3, tour.interval_s or 20) * 1000)
        self.index = -1
        if self.grid.maximized is not None:  # começa mostrando a primeira visualização
            self.grid.toggle_maximize(self.grid.maximized)
        self.tick()
        return True

    def stop(self) -> None:
        if not self.running:
            return
        self.timer.stop()
        self.tour_id, self.view_ids, self.index = None, [], -1
        self.changed.emit()

    def tick(self) -> None:
        """Vai para a próxima visualização (ou espera, se houver janela ampliada)."""
        if not self.running:
            return
        if self.grid.maximized is None:
            for _ in range(len(self.view_ids)):
                self.index = (self.index + 1) % len(self.view_ids)
                view = session().get(SavedView, self.view_ids[self.index])
                if view is not None:
                    self.grid.apply_view(view.layout, parse_ids(view.channel_ids))
                    break
            else:  # todas as visualizações foram excluídas
                self.stop()
                return
        self.timer.start()
        self.changed.emit()

    def _on_interaction(self) -> None:
        if self.running:
            self.timer.start()  # recomeça a contagem: o usuário está olhando
            self.changed.emit()

    def label(self) -> str:
        if not self.running:
            return ""
        pos = f"{self.name} ({self.index + 1}/{len(self.view_ids)})"
        return f"Ronda pausada: {pos}" if self.paused else f"Ronda: {pos}"


class _ManageDialog(QDialog):
    """Lista com ações sobre o item escolhido (renomear, editar, excluir)."""

    def __init__(self, title: str, empty: str, load, actions, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(420, 320)
        self._load = load
        self.list = QListWidget()
        self.empty = QLabel(empty)
        self.empty.setObjectName("Muted")
        self.empty.setWordWrap(True)
        side = QVBoxLayout()
        for text, fn, role in actions:
            b = QPushButton(text)
            if role:
                b.setObjectName(role)
            b.clicked.connect(lambda _=False, f=fn: self._run(f))
            side.addWidget(b)
        side.addStretch(1)
        close = QPushButton("Fechar")
        close.clicked.connect(self.accept)
        side.addWidget(close)
        body = QHBoxLayout()
        left = QVBoxLayout()
        left.addWidget(self.list, 1)
        left.addWidget(self.empty)
        body.addLayout(left, 1)
        body.addLayout(side)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.addLayout(body)
        self.list.itemDoubleClicked.connect(lambda _: self._run(actions[0][1]))
        self.reload()

    def reload(self) -> None:
        self.list.clear()
        for item_id, text in self._load():
            it = QListWidgetItem(text)
            it.setData(Qt.ItemDataRole.UserRole, item_id)
            self.list.addItem(it)
        if self.list.count():
            self.list.setCurrentRow(0)
        self.empty.setVisible(self.list.count() == 0)

    def _run(self, fn) -> None:
        it = self.list.currentItem()
        if it is not None:
            fn(self, it.data(Qt.ItemDataRole.UserRole))
            self.reload()


class TourDialog(QDialog):
    """Cria ou edita uma ronda: nome, visualizações (na ordem da lista) e tempo de cada uma."""

    def __init__(self, tour: Tour | None = None, parent=None):
        super().__init__(parent)
        self.tour = tour
        self.setWindowTitle("Editar ronda" if tour else "Nova ronda")
        self.setMinimumWidth(440)
        self.name = QLineEdit(tour.name if tour else f"Ronda {len(tours()) + 1}")
        self.views = QListWidget()
        self.views.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        chosen = parse_ids(tour.view_ids) if tour else []
        by_id = {v.id: v for v in saved_views()}
        # As já escolhidas primeiro, na ordem da ronda; depois as demais.
        for vid in chosen + [i for i in by_id if i not in chosen]:
            view = by_id.get(vid)
            if view is None:
                continue
            it = QListWidgetItem(f"{view.name}  ({_janelas(view.layout)})")
            it.setData(Qt.ItemDataRole.UserRole, view.id)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if vid in chosen or not tour
                             else Qt.CheckState.Unchecked)
            self.views.addItem(it)
        self.interval = QSpinBox()
        self.interval.setRange(5, 3600)
        self.interval.setSuffix(" s")
        self.interval.setValue(tour.interval_s if tour else 20)
        self.error = QLabel()
        self.error.setObjectName("Muted")
        self.error.setStyleSheet(f"color: {theme.DANGER};")
        self.error.hide()

        form = QFormLayout()
        form.addRow("Nome", self.name)
        form.addRow("Tempo em cada visualização", self.interval)
        hint = QLabel("Marque as visualizações da ronda. Arraste para mudar a ordem.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setText("Salvar ronda" if tour else "Salvar e iniciar ronda")
        save.setObjectName("Primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.addLayout(form)
        lay.addWidget(hint)
        lay.addWidget(self.views, 1)
        lay.addWidget(self.error)
        lay.addWidget(buttons)

    def selected_ids(self) -> list[int]:
        return [self.views.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.views.count())
                if self.views.item(i).checkState() == Qt.CheckState.Checked]

    def _save(self) -> None:
        name, ids = self.name.text().strip(), self.selected_ids()
        if not name:
            return self._fail("Dê um nome para a ronda.")
        if not ids:
            return self._fail("Marque ao menos uma visualização.")
        if self.tour is None:
            self.tour = Tour()
            session().add(self.tour)
        self.tour.name = name
        self.tour.view_ids = ",".join(map(str, ids))
        self.tour.interval_s = self.interval.value()
        session().commit()
        self.accept()

    def _fail(self, text: str) -> None:
        self.error.setText(text)
        self.error.show()


class LayoutSelector(QWidget):
    """Rótulo "Janelas" + controle segmentado com os tamanhos do mosaico (1 a 64)."""
    changed = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        label = QLabel("Janelas")
        label.setObjectName("Muted")
        segmented = QFrame()
        segmented.setObjectName("Segmented")
        seg_lay = QHBoxLayout(segmented)
        seg_lay.setContentsMargins(3, 3, 3, 3)
        seg_lay.setSpacing(2)
        self.buttons = QButtonGroup(self)
        for n in LAYOUTS:
            b = QPushButton(f"{n}")
            b.setCheckable(True)
            b.setFixedWidth(40)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(f"Mosaico com {n} janela(s)")
            self.buttons.addButton(b, n)
            seg_lay.addWidget(b)
        lay.addWidget(label)
        lay.addWidget(segmented)
        self.buttons.idClicked.connect(self.changed)

    def sync(self, count: int) -> None:
        b = self.buttons.button(count)
        if b is not None:
            b.setChecked(True)


def _menu_button(text: str, glyph: str, tip: str) -> QPushButton:
    """Botão da barra com ícone próprio (claro, âmbar ao passar o mouse) e menu."""
    b = QPushButton()
    b._pp_icons = (theme.glyph_icon(glyph, theme.TEXT_2), theme.glyph_icon(glyph, theme.ACCENT_HOVER))
    b.setIcon(b._pp_icons[0])
    b.setText(" " + text)
    b.setToolTip(tip)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setStyleSheet("QPushButton::menu-indicator { width: 0; image: none; }")
    menu = QMenu(b)
    b.setMenu(menu)
    return b


class LivePage(QWidget):
    """Ao vivo: CameraMosaic (árvore de dispositivos + pastas + mosaico) com a barra de
    visualizações, ronda, parede de vídeo e o painel PTZ."""

    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        from .mosaic import CameraMosaic  # o mosaic.py usa o VideoGrid daqui

        self.mosaic = CameraMosaic(state, self, default_layout=4)
        self.mosaic.layout_bar.hide()  # a barra desta tela tem o seletor de janelas
        self.browser = self.mosaic.browser
        self.tree = self.browser  # nome antigo, usado por quem conhecia a ChannelTree
        self.grid = self.mosaic.grid
        self.ptz = PtzPanel()
        self.mosaic.left_box.addWidget(self.ptz)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.layout_selector = LayoutSelector()
        self.layout_buttons = self.layout_selector.buttons
        toolbar.addWidget(self.layout_selector)
        self.layout_buttons.button(4).setChecked(True)
        self.layout_selector.changed.connect(self._set_layout)
        toolbar.addStretch(1)

        self.tour_badge = QFrame()
        self.tour_badge.setObjectName("TourBadge")
        self.tour_badge.setStyleSheet(
            "#TourBadge { background: rgba(245, 165, 36, 34); border: 1px solid rgba(245, 165, 36, 150);"
            " border-radius: 12px; }"
            f"#TourBadge QLabel {{ color: {theme.ACCENT_HOVER}; font-weight: 600; background: transparent; }}"
            f"#TourBadge QLabel#TourGlyph {{ font-family: '{theme.ICON_FONT}'; font-size: 13px; }}"
            f"#TourBadge QToolButton {{ font-family: '{theme.ICON_FONT}'; font-size: 10px; border: none;"
            f" background: transparent; color: {theme.ACCENT_HOVER}; border-radius: 8px; padding: 4px; }}"
            "#TourBadge QToolButton:hover { background: rgba(245, 165, 36, 60); }")
        badge_lay = QHBoxLayout(self.tour_badge)
        badge_lay.setContentsMargins(10, 2, 3, 2)
        badge_lay.setSpacing(6)
        glyph = QLabel(GLYPH_TOUR)
        glyph.setObjectName("TourGlyph")
        self.tour_label = QLabel()
        stop_tour = QToolButton()
        stop_tour.setText(GLYPH_STOP)
        stop_tour.setToolTip("Parar ronda")
        stop_tour.setCursor(Qt.CursorShape.PointingHandCursor)
        stop_tour.clicked.connect(lambda: self.stop_tour())
        badge_lay.addWidget(glyph)
        badge_lay.addWidget(self.tour_label)
        badge_lay.addWidget(stop_tour)
        self.tour_badge.hide()
        toolbar.addWidget(self.tour_badge)

        self.views_button = _menu_button("Visualizações", GLYPH_VIEWS,
                                         "Salvar e abrir mosaicos prontos")
        self.views_button.menu().aboutToShow.connect(self._fill_views_menu)
        self.tour_button = _menu_button("Ronda", GLYPH_TOUR,
                                        "Passar pelas visualizações salvas automaticamente")
        self.tour_button.menu().aboutToShow.connect(self._fill_tour_menu)
        self.wall_button = _menu_button("Enviar para monitor", GLYPH_WALL,
                                        "Abrir o mosaico em tela cheia em outro monitor")
        self.wall_button.menu().aboutToShow.connect(self._fill_wall_menu)
        for b in (self.views_button, self.tour_button, self.wall_button):
            toolbar.addWidget(b)
        sep = QFrame()
        sep.setFixedSize(1, 22)
        sep.setStyleSheet("background: rgba(255, 255, 255, 30);")
        toolbar.addWidget(sep)
        snap = QPushButton("Capturar todas")
        snap.clicked.connect(lambda: self._snapshot_all())
        close = QPushButton("Fechar todas")
        close.clicked.connect(lambda: self._close_all())
        toolbar.addWidget(snap)
        toolbar.addWidget(close)
        self.mosaic.grid_box.insertLayout(0, toolbar)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.mosaic)
        self.grid.selected_channel.connect(self.ptz.set_channel)

        self.tour = TourRunner(self.grid, self)
        self.tour.changed.connect(self._on_tour_changed)
        self.walls: list = []  # paredes de vídeo abertas por esta aba

    def _set_layout(self, n: int) -> None:
        self.grid.set_layout(n)
        self.grid.interacted.emit()

    def _sync_layout_buttons(self) -> None:
        b = self.layout_buttons.button(self.grid.count)
        if b is not None:
            b.setChecked(True)

    # --- visualizações salvas ------------------------------------------------
    def save_view(self, name: str) -> SavedView | None:
        """Salva o mosaico atual; um nome repetido substitui a visualização antiga."""
        ids = self.grid.channel_ids()
        if not any(ids):
            self.state.message.emit("Abra ao menos um canal no mosaico antes de salvar.")
            return None
        view = session().query(SavedView).filter_by(name=name).first()
        if view is None:
            view = SavedView(name=name)
            session().add(view)
        view.layout = self.grid.count
        view.channel_ids = ",".join(map(str, ids))
        session().commit()
        self.state.message.emit(f"Visualização \"{name}\" salva.")
        return view

    def apply_view(self, view_id: int) -> bool:
        view = session().get(SavedView, view_id)
        if view is None:
            return False
        self.grid.apply_view(view.layout, parse_ids(view.channel_ids))
        self._sync_layout_buttons()
        return True

    def _ask_save_view(self) -> None:
        if not any(self.grid.channel_ids()):
            self.state.message.emit("Abra ao menos um canal no mosaico antes de salvar.")
            return
        name, ok = QInputDialog.getText(self, "Salvar visualização", "Nome da visualização:",
                                        text=f"Visualização {len(saved_views()) + 1}")
        if ok and name.strip():
            self.save_view(name.strip())

    def _fill_views_menu(self) -> None:
        menu = self.views_button.menu()
        menu.clear()
        menu.addAction(theme.glyph_icon(theme.Icon.SAVE, theme.TEXT_2), "Salvar visualização atual…",
                       self._ask_save_view)
        views = saved_views()
        if views:
            menu.addSection("Abrir")
            for v in views:
                menu.addAction(theme.glyph_icon(GLYPH_VIEWS, theme.MUTED),
                               f"{v.name}  ({_janelas(v.layout)})",
                               lambda vid=v.id: self._open_view_from_menu(vid))
        else:
            empty = menu.addAction("Nenhuma visualização salva ainda")
            empty.setEnabled(False)
        menu.addSeparator()
        manage = menu.addAction(theme.glyph_icon(theme.Icon.EDIT, theme.TEXT_2), "Gerenciar…",
                                self._manage_views)
        manage.setEnabled(bool(views))

    def _open_view_from_menu(self, view_id: int) -> None:
        self.stop_tour()  # escolher uma visualização à mão encerra a ronda
        self.apply_view(view_id)

    def _manage_views(self) -> None:
        def rename(dlg, vid):
            view = session().get(SavedView, vid)
            name, ok = QInputDialog.getText(dlg, "Renomear visualização", "Novo nome:", text=view.name)
            if ok and name.strip():
                view.name = name.strip()
                session().commit()

        def delete(dlg, vid):
            view = session().get(SavedView, vid)
            if QMessageBox.question(dlg, "Excluir visualização",
                                    f"Excluir a visualização \"{view.name}\"?") \
                    != QMessageBox.StandardButton.Yes:
                return
            for t in tours():  # tira das rondas que a usavam
                t.view_ids = ",".join(str(i) for i in parse_ids(t.view_ids) if i != vid)
            session().delete(view)
            session().commit()

        _ManageDialog("Visualizações salvas", "Nenhuma visualização salva.",
                      lambda: [(v.id, f"{v.name}  ({_janelas(v.layout)})") for v in saved_views()],
                      [("Renomear…", rename, ""), ("Excluir", delete, "Danger")], self).exec()

    # --- ronda ----------------------------------------------------------------
    def start_tour(self, tour_id: int) -> bool:
        tour = session().get(Tour, tour_id)
        if tour is None or not self.tour.start(tour):
            self.state.message.emit("Esta ronda não tem visualizações salvas. Edite a ronda.")
            return False
        return True

    def stop_tour(self) -> None:
        self.tour.stop()

    def _on_tour_changed(self) -> None:
        self.tour_badge.setVisible(self.tour.running)
        self.tour_label.setText(self.tour.label())
        self._sync_layout_buttons()

    def _fill_tour_menu(self) -> None:
        menu = self.tour_button.menu()
        menu.clear()
        if self.tour.running:
            menu.addAction(theme.glyph_icon(GLYPH_STOP, theme.ACCENT_HOVER),
                           f"Parar ronda \"{self.tour.name}\"", self.stop_tour)
            menu.addSeparator()
        items = tours()
        if items:
            menu.addSection("Iniciar")
            for t in items:
                menu.addAction(theme.glyph_icon(GLYPH_PLAY, theme.MUTED),
                               f"{t.name}  ({_tour_info(t)})",
                               lambda tid=t.id: self.start_tour(tid))
            menu.addSeparator()
        new = menu.addAction(theme.glyph_icon(theme.Icon.ADD, theme.TEXT_2), "Nova ronda…",
                             self._new_tour)
        if not saved_views():
            new.setEnabled(False)
            new.setText("Nova ronda… (salve uma visualização antes)")
        manage = menu.addAction(theme.glyph_icon(theme.Icon.EDIT, theme.TEXT_2), "Gerenciar…",
                                self._manage_tours)
        manage.setEnabled(bool(items))

    def _new_tour(self) -> None:
        dlg = TourDialog(None, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.tour is not None:
            self.start_tour(dlg.tour.id)

    def _manage_tours(self) -> None:
        def edit(dlg, tid):
            TourDialog(session().get(Tour, tid), dlg).exec()

        def delete(dlg, tid):
            tour = session().get(Tour, tid)
            if QMessageBox.question(dlg, "Excluir ronda", f"Excluir a ronda \"{tour.name}\"?") \
                    != QMessageBox.StandardButton.Yes:
                return
            if self.tour.tour_id == tid:
                self.stop_tour()
            session().delete(tour)
            session().commit()

        _ManageDialog("Rondas", "Nenhuma ronda criada.",
                      lambda: [(t.id, f"{t.name}  ({_tour_info(t)})") for t in tours()],
                      [("Editar…", edit, ""), ("Excluir", delete, "Danger")], self).exec()

    # --- parede de vídeo ----------------------------------------------------------
    def send_to_screen(self, screen, view_id: int | None = None):
        """Mostra o mosaico atual (ou uma visualização salva) em tela cheia no monitor."""
        from . import videowall
        if view_id is not None:
            view = session().get(SavedView, view_id)
            if view is None:
                return None
            layout, ids = view.layout, parse_ids(view.channel_ids)
        else:
            layout, ids = self.grid.count, self.grid.channel_ids()
        wall = videowall.send_to_screen(screen, layout, ids, owner=self)
        if wall.grid.state is None:
            wall.grid.state = self.state  # "Reproduzir" funciona também na parede
        if wall not in self.walls:
            self.walls.append(wall)
            wall.closed.connect(self._on_wall_closed)
            wall.grid.message.connect(self.state.message)
            self.state.devices_changed.connect(wall.grid.close_missing)
        return wall

    def _on_wall_closed(self, wall) -> None:
        if wall in self.walls:
            self.walls.remove(wall)

    def _fill_wall_menu(self) -> None:
        from . import videowall
        menu = self.wall_button.menu()
        menu.clear()
        views = saved_views()
        for i, screen in enumerate(videowall.screens()):
            sub = menu.addMenu(theme.glyph_icon(GLYPH_WALL, theme.TEXT_2),
                               videowall.screen_label(screen, i))
            sub.addAction(theme.glyph_icon(theme.Icon.LIVE, theme.TEXT_2), "Mosaico atual",
                          lambda s=screen: self.send_to_screen(s))
            if views:
                sub.addSection("Visualização salva")
                for v in views:
                    sub.addAction(theme.glyph_icon(GLYPH_VIEWS, theme.MUTED), v.name,
                                  lambda s=screen, vid=v.id: self.send_to_screen(s, vid))
            wall = videowall.wall_on(screen)
            if wall is not None:
                sub.addSeparator()
                sub.addAction(theme.glyph_icon(theme.Icon.CLOSE, theme.TEXT_2),
                              "Fechar parede deste monitor", wall.close)

    def close_walls(self) -> None:
        for wall in list(self.walls):
            if wall.owner is self:
                wall.close()
        self.walls.clear()

    def _close_all(self) -> None:
        self.grid.close_all()

    def _snapshot_all(self) -> None:
        n = self.grid.snapshot_all()
        self.state.message.emit(f"{n} imagem(ns) salva(s) em {SNAPSHOT_DIR}" if n
                                else "Nenhum vídeo aberto para capturar.")

    def refresh_status(self) -> None:
        self.mosaic.refresh_status()

    def shutdown(self) -> None:
        self.stop_tour()
        self.close_walls()
        self.ptz.shutdown()
        self.mosaic.shutdown()
