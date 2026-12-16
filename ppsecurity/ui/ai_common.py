"""Peças compartilhadas pelas telas de IA."""
import json

import cv2
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox, QHeaderView, QLabel, QMessageBox, QTableWidget, QTableWidgetItem, QWidget,
)
from sqlalchemy import select

from ..core.db import Channel, session
from ..devices.urls import stream_source
from ..licensing import license
from . import theme


def pixmap_from_file(path: str, max_w: int = 160, max_h: int = 120) -> QPixmap | None:
    if not path:
        return None
    pm = QPixmap(path)
    if pm.isNull():
        return None
    return pm.scaled(max_w, max_h, Qt.AspectRatioMode.KeepAspectRatio,
                     Qt.TransformationMode.SmoothTransformation)


def source_for(channel_id: int):
    """Endereço do vídeo (chamar na thread da interface, que é dona do banco)."""
    return stream_source(session().get(Channel, channel_id), sub=False)


def grab_source(source) -> QImage:
    """Tira uma foto da câmera (para desenhar regras). Pode rodar fora da thread da interface."""
    from ..video.stream import open_capture
    cap = open_capture(source, 8000)
    if cap is None:
        raise RuntimeError("A câmera não respondeu na rede.")
    try:
        for _ in range(5):  # descarta os primeiros quadros (podem vir incompletos)
            ok, frame = cap.read()
        if not ok:
            raise RuntimeError("Não foi possível obter imagem da câmera.")
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()
    finally:
        cap.release()


class ChannelFeatureTable(QTableWidget):
    """Lista de canais com uma caixa para ligar/desligar uma inteligência."""

    changed = Signal()

    def __init__(self, attr: str, label: str, manager, parent=None):
        super().__init__(0, 4, parent)
        self.attr = attr
        self.manager = manager
        self.setHorizontalHeaderLabels(["Canal", "Dispositivo", label, "Situação da IA"])
        self.verticalHeader().hide()
        self.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.horizontalHeader().setStretchLastSection(True)
        manager.status_changed.connect(self._on_status)
        self.reload()

    def reload(self) -> None:
        channels = list(session().scalars(select(Channel).order_by(Channel.device_id, Channel.number)))
        self.setRowCount(len(channels))
        for r, ch in enumerate(channels):
            name = QTableWidgetItem(ch.name)
            name.setData(Qt.ItemDataRole.UserRole, ch.id)
            self.setItem(r, 0, name)
            self.setItem(r, 1, QTableWidgetItem(ch.device.name))
            box = QCheckBox()
            box.setChecked(bool(getattr(ch, self.attr)))
            box.toggled.connect(lambda on, cid=ch.id, b=box: self._toggle(cid, on, b))
            self.setCellWidget(r, 2, box)
            self.setItem(r, 3, QTableWidgetItem(self.manager.status.get(ch.id, "")))

    def _toggle(self, channel_id: int, on: bool, box: QCheckBox | None = None) -> None:
        if on:
            ok, msg = license.can_enable(self.attr, channel_id)
            if not ok:
                if box is not None:
                    box.blockSignals(True)
                    box.setChecked(False)
                    box.blockSignals(False)
                QMessageBox.warning(self, "Limite da licença", msg)
                return
        ch = session().get(Channel, channel_id)
        setattr(ch, self.attr, on)
        session().commit()
        self.manager.sync()
        self.changed.emit()

    def _on_status(self, channel_id: int, text: str) -> None:
        for r in range(self.rowCount()):
            item = self.item(r, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == channel_id:
                self.item(r, 3).setText(text)


class RuleCanvas(QWidget):
    """Mostra a imagem da câmera e permite desenhar uma linha (2 cliques) ou área (vários cliques,
    duplo clique para fechar). Coordenadas guardadas de 0 a 1, independentes da resolução."""

    drawing_finished = Signal(list)  # pontos normalizados

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(480, 270)
        self.image: QImage | None = None
        self.shapes: list[dict] = []   # {"kind", "points", "selected", "label"}
        self.mode: str | None = None   # "Linha" | "Área" enquanto desenha
        self._draft: list[tuple[float, float]] = []
        self.message = "Escolha um canal e clique em 'Atualizar imagem'."

    def set_image(self, image: QImage | None) -> None:
        self.image = image
        self.update()

    def start(self, mode: str) -> None:
        self.mode = mode
        self._draft = []
        self.update()

    def _frame_rect(self) -> QRectF:
        if self.image is None:
            return QRectF(self.rect())
        size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        r = QRectF(0, 0, size.width(), size.height())
        r.moveCenter(QRectF(self.rect()).center())
        return r

    def _to_widget(self, p) -> QPointF:
        r = self._frame_rect()
        return QPointF(r.left() + p[0] * r.width(), r.top() + p[1] * r.height())

    def _to_norm(self, pos) -> tuple[float, float]:
        r = self._frame_rect()
        x = (pos.x() - r.left()) / max(1, r.width())
        y = (pos.y() - r.top()) / max(1, r.height())
        return round(min(1, max(0, x)), 4), round(min(1, max(0, y)), 4)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#0b0c0e"))
        if self.image is None:
            p.setPen(QColor(theme.MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.message)
            p.end()
            return
        p.drawImage(self._frame_rect(), self.image)
        for shape in self.shapes:
            self._draw_shape(p, shape["kind"], shape["points"], shape.get("selected", False),
                             shape.get("label", ""))
        if self.mode and self._draft:
            self._draw_shape(p, self.mode, self._draft, True, "", draft=True)
        if self.mode:
            p.setPen(QColor(theme.ACCENT))
            tip = ("Clique no ponto A e depois no ponto B." if self.mode == "Linha"
                   else "Clique nos cantos da área; duplo clique para fechar.")
            p.drawText(12, 22, tip)
        p.end()

    def _draw_shape(self, p: QPainter, kind, points, selected, label, draft=False) -> None:
        draw_shape(p, kind, [self._to_widget(pt) for pt in points], selected, label, draft)

    def mousePressEvent(self, event) -> None:
        if not self.mode or event.button() != Qt.MouseButton.LeftButton or self.image is None:
            return
        self._draft.append(self._to_norm(event.position()))
        if self.mode == "Linha" and len(self._draft) == 2:
            self._finish()
        self.update()

    def mouseDoubleClickEvent(self, event) -> None:
        if self.mode == "Área" and len(self._draft) >= 3:
            self._finish()

    def _finish(self) -> None:
        points = list(self._draft)
        self.mode = None
        self._draft = []
        self.update()
        self.drawing_finished.emit(points)


ZONE_COLOR = "#8a94a6"  # zonas ignoradas da contagem


def draw_shape(p: QPainter, kind, pts: list[QPointF], selected, label, draft=False,
               color: str | None = None) -> None:
    """Desenha uma linha (com seta A→B), área ou zona ignorada, já em coordenadas da tela."""
    if kind == "Zona":
        color = color or ZONE_COLOR
    c = QColor(color or (theme.ACCENT if selected else theme.DANGER))
    pen = QPen(c, 3 if selected else 2,
               Qt.PenStyle.DashLine if draft or kind == "Zona" else Qt.PenStyle.SolidLine)
    p.setPen(pen)
    if kind in ("Área", "Zona") and len(pts) >= 3 and not draft:
        fill = QColor(c)
        fill.setAlpha(45 if kind == "Área" else 80)
        p.setBrush(QBrush(fill, Qt.BrushStyle.SolidPattern if kind == "Área"
                          else Qt.BrushStyle.BDiagPattern))
        p.drawPolygon(QPolygonF(pts))
        p.setBrush(Qt.BrushStyle.NoBrush)
    elif len(pts) >= 2:
        for a, b in zip(pts, pts[1:]):
            p.drawLine(a, b)
    for i, pt in enumerate(pts):
        p.drawEllipse(pt, 4, 4)
        if kind not in ("Área", "Zona") and i < 2:
            p.drawText(pt + QPointF(6, -6), "AB"[i])
    if kind not in ("Área", "Zona") and len(pts) >= 2:
        # Seta do sentido A→B: perpendicular, apontando para a direita de quem vai de A a B.
        a, b = pts[0], pts[1]
        mid = (a + b) / 2
        dx, dy = b.x() - a.x(), b.y() - a.y()
        length = max(1.0, (dx * dx + dy * dy) ** 0.5)
        nx, ny = -dy / length, dx / length
        tip = mid + QPointF(nx * 28, ny * 28)
        p.drawLine(mid, tip)
        p.drawLine(tip, tip - QPointF(nx * 9 - ny * 6, ny * 9 + nx * 6))
        p.drawLine(tip, tip - QPointF(nx * 9 + ny * 6, ny * 9 - nx * 6))
        p.drawText(tip + QPointF(4, 4), "A→B")
    if label and pts:
        top = min(pts, key=lambda q: q.y())  # nome acima do desenho, longe da seta
        _pill(p, QPointF(top.x() + 8, top.y() - 30), label, c)


def _pill(p: QPainter, at: QPointF, text: str, color: QColor, fg: str | None = None) -> QRectF:
    """Etiqueta em pílula escura com borda colorida (legível sobre qualquer vídeo)."""
    f = p.font()
    f.setPixelSize(11)
    f.setWeight(f.Weight.DemiBold)
    p.setFont(f)
    fm = p.fontMetrics()
    r = QRectF(at.x(), at.y(), fm.horizontalAdvance(text) + 14, fm.height() + 6)
    p.setPen(QPen(color, 1.2))
    p.setBrush(QColor(8, 12, 20, 200))
    p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
    p.setPen(QColor(fg or theme.TEXT))
    p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
    p.setBrush(Qt.BrushStyle.NoBrush)
    return r


def tile_frame(tile):
    """Último quadro (BGR, resolução original) da janela de vídeo, ou None."""
    reader = getattr(tile, "reader", None)
    frame = reader.last_frame if reader is not None else None
    return None if frame is None else frame.copy()


class TileOverlay(QWidget):
    """Camada transparente sobre uma janela do mosaico (VideoTile).

    Desenha as linhas/áreas da câmera e etiquetas (modo teste). No modo desenho recebe os
    cliques: linha = 2 cliques; área/zona = vários cliques e duplo clique (ou clique no primeiro
    ponto, ou Enter) para fechar; Esc ou botão direito cancela. Pontos de 0 a 1 sobre a imagem.
    """

    drawing_finished = Signal(list)
    drawing_canceled = Signal()

    def __init__(self, tile: QWidget):
        super().__init__(tile)
        self.tile = tile
        self.shapes: list[dict] = []   # {"kind", "points", "selected", "label", "color"}
        self.labels: list[dict] = []   # {"box": (x1, y1, x2, y2) de 0 a 1, "text", "color"}
        self.banner = ""               # aviso no rodapé (ex.: "Modo teste")
        self.mode: str | None = None
        self._draft: list[tuple[float, float]] = []
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        tile.installEventFilter(self)
        self.setGeometry(tile.rect())
        bar = getattr(tile, "bar", None)
        if bar is not None:
            self.stackUnder(bar)  # os botões da janela continuam clicáveis
        self.show()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.tile and event.type() == event.Type.Resize:
            self.setGeometry(self.tile.rect())
        return False

    # geometria: mesma conta da janela de vídeo (imagem centralizada, sem distorcer)
    def frame_rect(self) -> QRectF:
        area = QRectF(self.rect().adjusted(1, 1, -1, -1))
        image = getattr(self.tile, "_image", None)
        if image is not None and not image.isNull():
            size = image.size().scaled(area.size().toSize(), Qt.AspectRatioMode.KeepAspectRatio)
            w, h = size.width(), size.height()
        else:  # sem vídeo: supõe 16:9
            w = min(area.width(), area.height() * 16 / 9)
            h = w * 9 / 16
        r = QRectF(0, 0, w, h)
        r.moveCenter(area.center())
        return r

    def _to_widget(self, pt) -> QPointF:
        r = self.frame_rect()
        return QPointF(r.left() + pt[0] * r.width(), r.top() + pt[1] * r.height())

    def _to_norm(self, pos) -> tuple[float, float]:
        r = self.frame_rect()
        x = (pos.x() - r.left()) / max(1, r.width())
        y = (pos.y() - r.top()) / max(1, r.height())
        return round(min(1, max(0, x)), 4), round(min(1, max(0, y)), 4)

    # modo desenho
    def start(self, mode: str) -> None:
        self.mode = mode
        self._draft = []
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocus()
        self.update()

    def cancel(self) -> None:
        was = self.mode is not None
        self._stop()
        if was:
            self.drawing_canceled.emit()

    def _stop(self) -> None:
        self.mode = None
        self._draft = []
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.unsetCursor()
        self.update()

    def _finish(self) -> None:
        points = list(self._draft)
        self._stop()
        self.drawing_finished.emit(points)

    def click(self, norm: tuple[float, float]) -> None:
        """Um clique em coordenadas 0–1 (usado pelo mouse e pelos testes)."""
        if not self.mode:
            return
        if self.mode != "Linha" and len(self._draft) >= 3:
            a = self._to_widget(self._draft[0])
            b = self._to_widget(norm)
            if (b - a).manhattanLength() < 12:
                self._finish()  # clicou no primeiro ponto: fecha a área
                return
        self._draft.append(norm)
        if self.mode == "Linha" and len(self._draft) == 2:
            self._finish()
        self.update()

    def close_shape(self) -> None:
        if self.mode and self.mode != "Linha" and len(self._draft) >= 3:
            self._finish()

    def mousePressEvent(self, event) -> None:
        if not self.mode:
            return
        if event.button() == Qt.MouseButton.RightButton:
            self.cancel()
        elif event.button() == Qt.MouseButton.LeftButton:
            self.click(self._to_norm(event.position()))

    def mouseDoubleClickEvent(self, event) -> None:
        self.close_shape()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.close_shape()

    # desenho
    def paintEvent(self, event) -> None:
        if not (self.shapes or self.labels or self.mode or self.banner):
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.frame_rect()
        for s in self.shapes:
            draw_shape(p, s["kind"], [self._to_widget(pt) for pt in s["points"]],
                       s.get("selected", False), s.get("label", ""), color=s.get("color"))
        for lab in self.labels:
            x1, y1, x2, y2 = lab["box"]
            c = QColor(lab.get("color") or theme.OK)
            box = QRectF(r.left() + x1 * r.width(), r.top() + y1 * r.height(),
                         (x2 - x1) * r.width(), (y2 - y1) * r.height())
            p.setPen(QPen(c, 2))
            p.drawRoundedRect(box, 4, 4)
            _pill(p, QPointF(box.left(), max(r.top(), box.top() - 22)), lab["text"], c)
        if self.mode and self._draft:
            kind = "Área" if self.mode == "Zona" else self.mode
            draw_shape(p, kind, [self._to_widget(pt) for pt in self._draft], True, "", draft=True,
                       color=ZONE_COLOR if self.mode == "Zona" else None)
        if self.mode or self.banner:
            tip = self.banner
            if self.mode:
                tip = ("Clique no ponto A e depois no ponto B. Esc cancela." if self.mode == "Linha"
                       else "Clique nos cantos; duplo clique ou Enter fecha. Esc cancela.")
            _pill(p, QPointF(r.left() + 10, r.bottom() - 30), tip, QColor(theme.ACCENT),
                  theme.ACCENT_HOVER)
        p.end()


def load_points(text: str) -> list:
    try:
        return json.loads(text or "[]")
    except ValueError:
        return []
