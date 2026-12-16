"""Mapas: plantas do local com as câmeras posicionadas, coloridas pelo estado e com alarmes."""
import math
import shutil
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetricsF, QIcon, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient,
)
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QMessageBox, QPushButton, QSplitter, QToolTip, QVBoxLayout, QWidget,
)
from sqlalchemy import select

from ..config import DATA_DIR
from ..core.db import Channel, MapPin, MapPlan, session
from . import theme
from .widgets import CHANNEL_MIME, AppState, ChannelTree, page_header

MAPS_DIR = DATA_DIR / "mapas"
PIN_R = 17          # raio do selo da câmera, em pixels de tela
CONE_R = 72         # alcance desenhado do cone de visão
CONE_SPAN = 64      # abertura do cone, em graus
FLASH_S = 10.0      # quanto tempo o pino pisca depois de um alarme


def create_map(name: str, image_src: str | Path) -> MapPlan:
    """Copia a imagem para a pasta de mapas e cadastra a planta."""
    MAPS_DIR.mkdir(parents=True, exist_ok=True)
    src = Path(image_src)
    dest = MAPS_DIR / f"{uuid.uuid4().hex[:12]}{src.suffix.lower() or '.png'}"
    shutil.copyfile(src, dest)
    plan = MapPlan(name=name.strip() or src.stem, image_path=str(dest))
    session().add(plan)
    session().commit()
    return plan


def delete_map(map_id: int) -> None:
    plan = session().get(MapPlan, map_id)
    if plan is None:
        return
    path = Path(plan.image_path) if plan.image_path else None
    session().delete(plan)
    session().commit()
    # Só apaga a imagem se foi copiada para a nossa pasta
    if path is not None and path.parent.resolve() == MAPS_DIR.resolve():
        path.unlink(missing_ok=True)


class MapCanvas(QWidget):
    """Desenha a planta ajustada à área, com zoom (roda), arrastar para mover e pinos de câmera."""

    open_live = Signal(int)
    open_playback = Signal(int, object)
    zoom_changed = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setMinimumSize(320, 240)
        self.plan: MapPlan | None = None
        self.pixmap = QPixmap()
        self.info: dict[int, tuple[str, str, bool]] = {}   # canal -> (nome, dispositivo, online)
        self.flashes: dict[int, tuple[float, QColor]] = {}  # canal -> (fim, cor)
        self.has_maps = False
        self._scale = 1.0
        self._fit = 1.0
        self._offset = QPointF(0, 0)
        self._user_view = False
        self._drag_pin: MapPin | None = None
        self._pan_from: QPointF | None = None
        self._hover: MapPin | None = None
        # Um só relógio anima todos os pinos em alarme
        self._flash_timer = QTimer(self, interval=40)
        self._flash_timer.timeout.connect(self._tick)

    # --- dados ---------------------------------------------------------------
    def set_plan(self, plan: MapPlan | None) -> None:
        self.plan = plan
        self.pixmap = QPixmap(plan.image_path) if plan and plan.image_path else QPixmap()
        self._drag_pin = self._hover = None
        self.fit_to_view()

    def pins(self) -> list[MapPin]:
        return list(self.plan.pins) if self.plan is not None else []

    def add_pins(self, channel_ids: list[int], x: float, y: float) -> list[MapPin]:
        """Usado ao soltar canais na planta. Se o canal já está no mapa, só muda de lugar."""
        if self.plan is None:
            return []
        existing = {p.channel_id: p for p in self.plan.pins}
        out = []
        for i, cid in enumerate(channel_ids):
            if session().get(Channel, cid) is None:
                continue
            # Vários canais soltos juntos ficam lado a lado, não empilhados
            px = min(1.0, max(0.0, x + i * 0.035))
            pin = existing.get(cid)
            if pin is None:
                pin = MapPin(channel_id=cid, x=px, y=y, angle=0.0)
                self.plan.pins.append(pin)
            else:
                pin.x, pin.y = px, y
            out.append(pin)
        session().commit()
        self.update()
        return out

    def move_pin(self, pin: MapPin, x: float, y: float, save: bool = True) -> None:
        pin.x = min(1.0, max(0.0, x))
        pin.y = min(1.0, max(0.0, y))
        if save:
            session().commit()
        self.update()

    def rotate_pin(self, pin: MapPin, angle: float) -> None:
        pin.angle = angle % 360
        session().commit()
        self.update()

    def remove_pin(self, pin: MapPin) -> None:
        if self.plan is not None and pin in self.plan.pins:
            self.plan.pins.remove(pin)
            session().commit()
            self._hover = None
            self.update()

    def flash(self, channel_id: int, color: QColor) -> None:
        self.flashes[channel_id] = (time.monotonic() + FLASH_S, color)
        if not self._flash_timer.isActive():
            self._flash_timer.start()
        self.update()

    def _tick(self) -> None:
        now = time.monotonic()
        for cid in [c for c, (end, _) in self.flashes.items() if end <= now]:
            del self.flashes[cid]
        if not self.flashes:
            self._flash_timer.stop()
        self.update()

    # --- geometria -------------------------------------------------------------
    def fit_to_view(self) -> None:
        self._user_view = False
        if self.pixmap.isNull():
            self.update()
            return
        m = 28
        w, h = self.pixmap.width(), self.pixmap.height()
        self._fit = max(0.01, min((self.width() - 2 * m) / w, (self.height() - 2 * m) / h))
        self._scale = self._fit
        self._offset = QPointF((self.width() - w * self._scale) / 2,
                               (self.height() - h * self._scale) / 2)
        self.zoom_changed.emit(1.0)
        self.update()

    def _image_rect(self) -> QRectF:
        return QRectF(self._offset.x(), self._offset.y(),
                      self.pixmap.width() * self._scale, self.pixmap.height() * self._scale)

    def to_screen(self, x: float, y: float) -> QPointF:
        r = self._image_rect()
        return QPointF(r.x() + x * r.width(), r.y() + y * r.height())

    def to_relative(self, pt: QPointF) -> tuple[float, float]:
        r = self._image_rect()
        if r.width() <= 0 or r.height() <= 0:
            return 0.5, 0.5
        return (min(1.0, max(0.0, (pt.x() - r.x()) / r.width())),
                min(1.0, max(0.0, (pt.y() - r.y()) / r.height())))

    def pin_at(self, pt: QPointF) -> MapPin | None:
        best, best_d = None, PIN_R + 4
        for pin in self.pins():
            d = math.dist((pt.x(), pt.y()), self._pt(self.to_screen(pin.x, pin.y)))
            if d <= best_d:
                best, best_d = pin, d
        return best

    @staticmethod
    def _pt(p: QPointF) -> tuple[float, float]:
        return p.x(), p.y()

    def resizeEvent(self, e) -> None:
        if not self._user_view:
            self.fit_to_view()
        super().resizeEvent(e)

    # --- mouse -----------------------------------------------------------------
    def wheelEvent(self, e) -> None:
        if self.pixmap.isNull():
            return
        pos = e.position()
        steps = e.angleDelta().y() / 120 or e.angleDelta().x() / 120
        if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            pin = self.pin_at(pos) or self._hover
            if pin is not None:
                self.rotate_pin(pin, pin.angle + 15 * steps)
                e.accept()
                return
        old = self._scale
        new = min(self._fit * 8, max(self._fit * 0.5, old * 1.15 ** steps))
        if new == old:
            return
        self._offset = pos - (pos - self._offset) * (new / old)
        self._scale = new
        self._user_view = True
        self.zoom_changed.emit(new / self._fit)
        self.update()

    def mousePressEvent(self, e) -> None:
        if e.button() != Qt.MouseButton.LeftButton or self.pixmap.isNull():
            return
        pin = self.pin_at(e.position())
        if pin is not None:
            self._drag_pin = pin
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        else:
            self._pan_from = e.position()
            self.setCursor(Qt.CursorShape.SizeAllCursor)

    def mouseMoveEvent(self, e) -> None:
        pos = e.position()
        if self._drag_pin is not None:
            x, y = self.to_relative(pos)
            self.move_pin(self._drag_pin, x, y, save=False)
            return
        if self._pan_from is not None:
            self._offset += pos - self._pan_from
            self._pan_from = pos
            self._user_view = True
            self.update()
            return
        pin = self.pin_at(pos)
        if pin is not self._hover:
            self._hover = pin
            self.update()
            if pin is None:
                QToolTip.hideText()
                self.unsetCursor()
            else:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                QToolTip.showText(e.globalPosition().toPoint(), self.pin_tooltip(pin), self)

    def mouseReleaseEvent(self, e) -> None:
        if self._drag_pin is not None:
            session().commit()  # posição salva na hora
        self._drag_pin = None
        self._pan_from = None
        self.unsetCursor()

    def mouseDoubleClickEvent(self, e) -> None:
        pin = self.pin_at(e.position())
        if pin is not None:
            self.open_live.emit(pin.channel_id)
        elif not self.pixmap.isNull():
            self.fit_to_view()

    def leaveEvent(self, e) -> None:
        if self._hover is not None:
            self._hover = None
            self.update()

    def pin_tooltip(self, pin: MapPin) -> str:
        name, device, online = self.info.get(pin.channel_id, ("Canal removido", "", False))
        status = "Online" if online else "Offline"
        return f"<b>{name}</b><br>{device}<br>{status}"

    def contextMenuEvent(self, e) -> None:
        if self.pixmap.isNull():
            return
        pin = self.pin_at(QPointF(e.pos()))
        menu = QMenu(self)
        if pin is None:
            menu.addAction("Ajustar à tela", self.fit_to_view)
        else:
            cid = pin.channel_id
            menu.addAction(theme.glyph_icon(theme.Icon.LIVE, theme.TEXT_2), "Ver ao vivo",
                           lambda: self.open_live.emit(cid))
            menu.addAction(theme.glyph_icon(theme.Icon.PLAYBACK, theme.TEXT_2),
                           "Ver gravação (últimos 5 min)",
                           lambda: self.open_playback.emit(
                               cid, datetime.now() - timedelta(minutes=5)))
            menu.addAction(theme.glyph_icon(theme.Icon.REFRESH, theme.TEXT_2), "Girar…",
                           lambda: self._ask_angle(pin))
            menu.addSeparator()
            menu.addAction(theme.glyph_icon(theme.Icon.DELETE, theme.DANGER), "Remover do mapa",
                           lambda: self.remove_pin(pin))
        menu.exec(e.globalPos())

    def _ask_angle(self, pin: MapPin) -> None:
        value, ok = QInputDialog.getInt(
            self, "Girar câmera", "Para onde a câmera aponta (graus, 0 = para cima, sentido horário):",
            int(round(pin.angle)) % 360, 0, 359, 5)
        if ok:
            self.rotate_pin(pin, value)

    # --- arrastar da árvore ----------------------------------------------------
    def dragEnterEvent(self, e) -> None:
        if self.plan is not None and e.mimeData().hasFormat(CHANNEL_MIME):
            e.acceptProposedAction()

    def dragMoveEvent(self, e) -> None:
        if self.plan is not None and e.mimeData().hasFormat(CHANNEL_MIME):
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        raw = bytes(e.mimeData().data(CHANNEL_MIME)).decode("ascii")
        ids = [int(v) for v in raw.split(",") if v.strip().isdigit()]
        if ids:
            x, y = self.to_relative(e.position())
            self.add_pins(ids, x, y)
            e.acceptProposedAction()

    # --- desenho ---------------------------------------------------------------
    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        area = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        frame = QPainterPath()
        frame.addRoundedRect(area, 14, 14)
        p.fillPath(frame, QColor(6, 10, 18, 150))
        p.setClipPath(frame)
        self._paint_grid(p)

        if self.pixmap.isNull():
            self._paint_empty(p)
        else:
            r = self._image_rect()
            shadow = QPainterPath()
            shadow.addRoundedRect(r.adjusted(-2, 2, 2, 8), 8, 8)
            p.fillPath(shadow, QColor(0, 0, 0, 90))
            img = QPainterPath()
            img.addRoundedRect(r, 6, 6)
            p.save()
            p.setClipPath(img, Qt.ClipOperation.IntersectClip)
            p.drawPixmap(r, self.pixmap, QRectF(self.pixmap.rect()))
            p.restore()
            p.setPen(QPen(QColor(255, 255, 255, 30), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(img)
            now = time.monotonic()
            for pin in self.pins():
                if pin is not self._hover and pin is not self._drag_pin:
                    self._paint_pin(p, pin, now)
            for pin in (self._hover, self._drag_pin):  # o ativo fica por cima
                if pin is not None and pin in self.plan.pins:
                    self._paint_pin(p, pin, now)
            if not self.plan.pins:
                self._paint_hint(p, "Arraste câmeras da lista à esquerda e solte no lugar delas "
                                    "na planta.")
        p.setClipping(False)
        p.setPen(QPen(QColor(255, 255, 255, 26), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(area, 14, 14)

    def _paint_grid(self, p: QPainter) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 10))
        step = 22
        for gx in range(step // 2, self.width(), step):
            for gy in range(step // 2, self.height(), step):
                p.drawEllipse(QPointF(gx, gy), 1, 1)

    def _paint_empty(self, p: QPainter) -> None:
        cx, cy = self.width() / 2, self.height() / 2
        chip = QRectF(cx - 34, cy - 92, 68, 68)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(245, 165, 36, 30))
        p.drawRoundedRect(chip, 18, 18)
        p.setPen(QColor(theme.ACCENT))
        p.setFont(theme.icon_font(30))
        p.drawText(chip, Qt.AlignmentFlag.AlignCenter, MAP_GLYPH)
        title = QFont(theme.DISPLAY_FONT)
        title.setPixelSize(19)
        title.setWeight(QFont.Weight.DemiBold)
        p.setFont(title)
        p.setPen(QColor(theme.TEXT))
        if self.has_maps and self.plan is not None:
            head = "A imagem desta planta não foi encontrada"
            body = ("O arquivo foi movido ou apagado. Exclua este mapa e crie outro com a imagem "
                    "da planta.")
        elif self.has_maps:
            head = "Escolha um mapa na lista"
            body = "Clique em um mapa à esquerda para ver as câmeras na planta."
        else:
            head = "Nenhum mapa cadastrado"
            body = ("Clique em “Novo mapa…”, dê um nome e escolha a imagem da planta "
                    "(PNG ou JPG). Depois arraste as câmeras da lista para o lugar delas.")
        p.drawText(QRectF(0, cy - 10, self.width(), 28), Qt.AlignmentFlag.AlignHCenter, head)
        f = QFont(theme.TEXT_FONT)
        f.setPixelSize(13)
        p.setFont(f)
        p.setPen(QColor(theme.MUTED))
        w = min(440, self.width() - 40)
        p.drawText(QRectF(cx - w / 2, cy + 24, w, 60),
                   Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap, body)

    def _paint_hint(self, p: QPainter, text: str) -> None:
        f = QFont(theme.TEXT_FONT)
        f.setPixelSize(12)
        p.setFont(f)
        fm = QFontMetricsF(f)
        w = fm.horizontalAdvance(text) + 28
        r = QRectF((self.width() - w) / 2, self.height() - 52, w, 30)
        p.setPen(QPen(QColor(255, 255, 255, 36), 1))
        p.setBrush(QColor(17, 23, 35, 215))
        p.drawRoundedRect(r, 15, 15)
        p.setPen(QColor(theme.TEXT_2))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_pin(self, p: QPainter, pin: MapPin, now: float) -> None:
        name, _device, online = self.info.get(pin.channel_id, ("Canal removido", "", False))
        color = QColor(theme.ACCENT if online else theme.DANGER)
        c = self.to_screen(pin.x, pin.y)
        active = pin is self._hover or pin is self._drag_pin

        # Cone de visão (0° = para cima, sentido horário)
        start = 90 - pin.angle - CONE_SPAN / 2
        cone = QPainterPath(c)
        cone.arcTo(QRectF(c.x() - CONE_R, c.y() - CONE_R, 2 * CONE_R, 2 * CONE_R), start, CONE_SPAN)
        cone.closeSubpath()
        g = QRadialGradient(c, CONE_R)
        g.setColorAt(0, QColor(color.red(), color.green(), color.blue(), 190 if active else 160))
        g.setColorAt(0.7, QColor(color.red(), color.green(), color.blue(), 70))
        g.setColorAt(1, QColor(color.red(), color.green(), color.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        p.drawPath(cone)
        # Bordas do cone, para ler bem sobre plantas claras
        edge = QRadialGradient(c, CONE_R)
        edge.setColorAt(0, QColor(color.red(), color.green(), color.blue(), 230))
        edge.setColorAt(1, QColor(color.red(), color.green(), color.blue(), 0))
        p.setPen(QPen(edge, 1.6))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(cone)

        # Alarme: anéis que se expandem e somem
        flash = self.flashes.get(pin.channel_id)
        if flash is not None and flash[0] > now:
            fc = flash[1]
            for k in (0.0, 0.5):
                t = ((now * 1.2) + k) % 1.0
                rr = PIN_R + 4 + t * 26
                ring = QColor(fc)
                ring.setAlpha(int(220 * (1 - t)))
                p.setPen(QPen(ring, 2.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(c, rr, rr)
            pulse = 0.5 + 0.5 * math.sin(now * 2 * math.pi * 1.2)
            color = QColor(fc)
            glow = QColor(fc)
            glow.setAlpha(int(70 + 90 * pulse))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(c, PIN_R + 3, PIN_R + 3)

        # Selo de vidro
        r = PIN_R + (2 if active else 0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 110))
        p.drawEllipse(c + QPointF(0, 2), r + 1, r + 1)
        body = QRadialGradient(c - QPointF(0, r * 0.6), r * 1.6)
        body.setColorAt(0, QColor(58, 68, 88, 245))
        body.setColorAt(1, QColor(17, 23, 35, 245))
        p.setBrush(body)
        p.setPen(QPen(color, 2))
        p.drawEllipse(c, r, r)
        p.setPen(QPen(QColor(255, 255, 255, 50), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(c.x() - r + 3, c.y() - r + 3, 2 * r - 6, 2 * r - 6), 30 * 16, 120 * 16)
        p.setPen(color if online else QColor(theme.DANGER))
        p.setFont(theme.icon_font(14))
        p.drawText(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), Qt.AlignmentFlag.AlignCenter,
                   theme.Icon.CAMERA)
        # Bolinha de estado
        dot = c + QPointF(r * 0.72, r * 0.72)
        p.setPen(QPen(QColor(17, 23, 35), 2))
        p.setBrush(QColor(theme.OK if online else theme.DANGER))
        p.drawEllipse(dot, 4, 4)

        # Nome
        f = QFont(theme.TEXT_FONT)
        f.setPixelSize(11)
        f.setWeight(QFont.Weight.DemiBold if active else QFont.Weight.Medium)
        p.setFont(f)
        fm = QFontMetricsF(f)
        label = fm.elidedText(name, Qt.TextElideMode.ElideRight, 150)
        w = fm.horizontalAdvance(label) + 14
        lr = QRectF(c.x() - w / 2, c.y() + r + 6, w, 19)
        p.setPen(QPen(QColor(255, 255, 255, 34), 1))
        p.setBrush(QColor(12, 17, 27, 220))
        p.drawRoundedRect(lr, 9.5, 9.5)
        p.setPen(QColor(theme.TEXT if online else theme.MUTED))
        p.drawText(lr, Qt.AlignmentFlag.AlignCenter, label)


MAP_GLYPH = "\ue707"  # MapPin (Segoe MDL2/Fluent)


class MapsPage(QWidget):
    open_live = Signal(int)
    open_playback = Signal(int, object)

    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self._alert_maps: set[int] = set()

        # Coluna esquerda: mapas e câmeras
        maps_card = QFrame()
        maps_card.setObjectName("Card")
        ml = QVBoxLayout(maps_card)
        ml.setContentsMargins(14, 12, 14, 12)
        ml.setSpacing(8)
        t = QLabel("Mapas")
        t.setObjectName("SectionTitle")
        ml.addWidget(t)
        self.map_list = QListWidget()
        self.map_list.setMinimumHeight(110)
        self.map_list.currentItemChanged.connect(self._on_map_selected)
        ml.addWidget(self.map_list, 1)
        new_btn = QPushButton("Novo mapa…")
        new_btn.setObjectName("Primary")
        new_btn.clicked.connect(self._new_map)
        self.rename_btn = QPushButton("Renomear")
        self.rename_btn.clicked.connect(self._rename_map)
        self.delete_btn = QPushButton("Excluir mapa")
        self.delete_btn.setObjectName("Danger")
        self.delete_btn.clicked.connect(self._delete_map)
        ml.addWidget(new_btn)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        btns.addWidget(self.rename_btn)
        btns.addWidget(self.delete_btn)
        ml.addLayout(btns)

        cams_card = QFrame()
        cams_card.setObjectName("Card")
        cl = QVBoxLayout(cams_card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(8)
        t2 = QLabel("Câmeras")
        t2.setObjectName("SectionTitle")
        cl.addWidget(t2)
        search = QLineEdit()
        search.setPlaceholderText("Buscar câmera ou canal…")
        search.setClearButtonEnabled(True)
        self.tree = ChannelTree()
        search.textChanged.connect(self.tree.set_filter)
        hint = QLabel("Arraste uma câmera e solte no lugar dela na planta.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        cl.addWidget(search)
        cl.addWidget(self.tree, 1)
        cl.addWidget(hint)

        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 8, 0)
        left_lay.setSpacing(12)
        left_lay.addWidget(maps_card, 2)
        left_lay.addWidget(cams_card, 3)

        # Centro: a planta
        self.canvas = MapCanvas()
        self.canvas.open_live.connect(self.open_live)
        self.canvas.open_playback.connect(self.open_playback)
        self.title = QLabel("")
        self.title.setObjectName("SectionTitle")
        self.zoom_label = QLabel("")
        self.zoom_label.setObjectName("Muted")
        self.canvas.zoom_changed.connect(lambda z: self.zoom_label.setText(f"Zoom {z * 100:.0f}%"))
        self.fit_btn = QPushButton("Ajustar à tela")
        self.fit_btn.setIcon(theme.glyph_icon(FIT_GLYPH, theme.TEXT_2))
        self.fit_btn.clicked.connect(self.canvas.fit_to_view)
        self.help_lbl = help_lbl = QLabel("Roda: zoom. Shift + roda sobre a câmera: girar. Clique direito: opções.")
        help_lbl.setObjectName("Muted")
        bar = QHBoxLayout()
        bar.setSpacing(12)
        bar.addWidget(self.title)
        bar.addStretch(1)
        bar.addWidget(help_lbl)
        bar.addWidget(self.zoom_label)
        bar.addWidget(self.fit_btn)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        rl.setSpacing(10)
        rl.addLayout(bar)
        rl.addWidget(self.canvas, 1)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([290, 1000])

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)
        lay.addWidget(page_header("Mapas", "Plantas do local com cada câmera no seu lugar. "
                                           "Alarmes piscam no mapa."))
        lay.addWidget(splitter, 1)

        state.devices_changed.connect(self._on_devices_changed)
        self.tree.reload()
        self._load_info()
        self.reload_maps()

    # --- dados ---------------------------------------------------------------
    def _load_info(self) -> None:
        self.canvas.info = {
            ch.id: (ch.name, ch.device.name if ch.device else "", bool(ch.device and ch.device.online))
            for ch in session().scalars(select(Channel))
        }

    def _on_devices_changed(self) -> None:
        self.tree.reload()
        self._load_info()
        self.canvas.update()

    def reload_maps(self, select_id: int | None = None) -> None:
        if select_id is None and self.map_list.currentItem() is not None:
            select_id = self.map_list.currentItem().data(Qt.ItemDataRole.UserRole)
        plans = list(session().scalars(select(MapPlan).order_by(MapPlan.name)))
        self.map_list.blockSignals(True)
        self.map_list.clear()
        current = None
        for plan in plans:
            item = QListWidgetItem(plan.name)
            item.setData(Qt.ItemDataRole.UserRole, plan.id)
            self.map_list.addItem(item)
            if plan.id == select_id or current is None:
                current = item
        self.map_list.blockSignals(False)
        self.canvas.has_maps = bool(plans)
        if current is not None:
            self.map_list.setCurrentItem(current)
            self._on_map_selected(current, None)
        else:
            self._on_map_selected(None, None)
        self._update_dots()

    def current_plan(self) -> MapPlan | None:
        return self.canvas.plan

    def _on_map_selected(self, item, _prev) -> None:
        plan = session().get(MapPlan, item.data(Qt.ItemDataRole.UserRole)) if item else None
        if plan is not None:
            self._alert_maps.discard(plan.id)
        self.canvas.set_plan(plan)
        self.title.setText(plan.name if plan else "")
        self.rename_btn.setEnabled(plan is not None)
        self.delete_btn.setEnabled(plan is not None)
        self.fit_btn.setEnabled(plan is not None)
        self.zoom_label.setVisible(plan is not None)
        self.help_lbl.setVisible(plan is not None)
        self._update_dots()

    def _update_dots(self) -> None:
        for i in range(self.map_list.count()):
            item = self.map_list.item(i)
            mid = item.data(Qt.ItemDataRole.UserRole)
            if mid in self._alert_maps:
                item.setIcon(QIcon(theme.dot_pixmap(theme.DANGER, 12)))
                item.setToolTip("Alarme em uma câmera deste mapa")
            else:
                item.setIcon(QIcon(theme.dot_pixmap(theme.FAINT, 12)))
                item.setToolTip("")

    # --- ações ---------------------------------------------------------------
    def _new_map(self) -> None:
        name, ok = QInputDialog.getText(self, "Novo mapa", "Nome do mapa (ex.: Térreo, Estacionamento):")
        if not ok or not name.strip():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Imagem da planta", "",
                                              "Imagens (*.png *.jpg *.jpeg)")
        if not path:
            return
        if QPixmap(path).isNull():
            QMessageBox.warning(self, "Novo mapa", "Não foi possível abrir essa imagem. "
                                "Escolha um arquivo PNG ou JPG.")
            return
        plan = create_map(name, path)
        self.reload_maps(plan.id)
        self.state.message.emit(f"Mapa “{plan.name}” criado. Arraste as câmeras para a planta.")

    def _rename_map(self) -> None:
        plan = self.canvas.plan
        if plan is None:
            return
        name, ok = QInputDialog.getText(self, "Renomear mapa", "Novo nome:", text=plan.name)
        if ok and name.strip():
            plan.name = name.strip()
            session().commit()
            self.reload_maps(plan.id)

    def _delete_map(self) -> None:
        plan = self.canvas.plan
        if plan is None:
            return
        if QMessageBox.question(
                self, "Excluir mapa",
                f"Excluir o mapa “{plan.name}”? As câmeras continuam cadastradas; só "
                "saem deste mapa.") != QMessageBox.StandardButton.Yes:
            return
        self.delete_current()

    def delete_current(self) -> None:
        plan = self.canvas.plan
        if plan is None:
            return
        self.canvas.set_plan(None)
        self._alert_maps.discard(plan.id)
        delete_map(plan.id)
        self.reload_maps()

    # --- chamados pela janela principal ---------------------------------------
    def refresh_status(self) -> None:
        self._load_info()
        self.canvas.update()

    def flash_channel(self, channel_id: int, priority: str) -> None:
        color = QColor(theme.DANGER if priority == "Alta" else theme.ACCENT)
        self.canvas.flash(channel_id, color)
        current = self.canvas.plan.id if self.canvas.plan is not None else None
        for map_id in session().scalars(
                select(MapPin.map_id).where(MapPin.channel_id == channel_id)).all():
            if map_id != current:
                self._alert_maps.add(map_id)
        self._update_dots()


FIT_GLYPH = "\ue9a6"  # FitPage
