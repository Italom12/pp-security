"""Janela para conferir e recortar uma foto antes de cadastrar (rosto, placa, fardamento)."""
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from . import theme

IMAGE_FILTER = "Imagens (*.jpg *.jpeg *.png *.bmp *.webp)"
HANDLE = 7


def read_image(path: str) -> np.ndarray | None:
    data = np.fromfile(path, dtype=np.uint8)  # funciona com caminhos acentuados
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def write_jpg(img: np.ndarray, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 94])
    if ok:
        buf.tofile(str(path))


def to_qimage(img: np.ndarray) -> QImage:
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class CropArea(QWidget):
    """Mostra a imagem; arrastar desenha a área, as alças e o miolo ajustam/movem."""

    changed = Signal()

    def __init__(self, image: QImage, parent=None):
        super().__init__(parent)
        self.image = image
        self.pixmap = QPixmap.fromImage(image)
        self.sel: QRectF | None = None  # em coordenadas da imagem
        self._mode = None
        self._anchor = QPointF()
        self._start_sel = QRectF()
        self.setMouseTracking(True)
        self.setMinimumSize(560, 400)
        self.setCursor(Qt.CursorShape.CrossCursor)

    # conversão tela <-> imagem
    def _view(self) -> QRectF:
        iw, ih = self.image.width(), self.image.height()
        s = min(self.width() / iw, self.height() / ih)
        w, h = iw * s, ih * s
        return QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)

    def _scale(self) -> float:
        return self._view().width() / self.image.width()

    def _to_img(self, p: QPointF) -> QPointF:
        v, s = self._view(), self._scale()
        x = min(max((p.x() - v.left()) / s, 0), self.image.width())
        y = min(max((p.y() - v.top()) / s, 0), self.image.height())
        return QPointF(x, y)

    def _to_view(self, r: QRectF) -> QRectF:
        v, s = self._view(), self._scale()
        return QRectF(v.left() + r.left() * s, v.top() + r.top() * s, r.width() * s, r.height() * s)

    def _hit(self, pos: QPointF) -> str | None:
        if self.sel is None:
            return None
        r = self._to_view(self.sel)
        corners = {"tl": r.topLeft(), "tr": r.topRight(), "bl": r.bottomLeft(), "br": r.bottomRight()}
        for name, c in corners.items():
            if abs(pos.x() - c.x()) <= HANDLE + 3 and abs(pos.y() - c.y()) <= HANDLE + 3:
                return name
        return "move" if r.contains(pos) else None

    def mousePressEvent(self, e) -> None:
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position()
        self._mode = self._hit(pos) or "new"
        self._anchor = self._to_img(pos)
        self._start_sel = QRectF(self.sel) if self.sel else QRectF()
        if self._mode == "new":
            self.sel = QRectF(self._anchor, self._anchor)

    def mouseMoveEvent(self, e) -> None:
        pos = e.position()
        if self._mode is None:
            hit = self._hit(pos)
            shapes = {"tl": Qt.CursorShape.SizeFDiagCursor, "br": Qt.CursorShape.SizeFDiagCursor,
                      "tr": Qt.CursorShape.SizeBDiagCursor, "bl": Qt.CursorShape.SizeBDiagCursor,
                      "move": Qt.CursorShape.SizeAllCursor}
            self.setCursor(shapes.get(hit, Qt.CursorShape.CrossCursor))
            return
        p = self._to_img(pos)
        r = QRectF(self._start_sel)
        if self._mode == "new":
            r = QRectF(self._anchor, p)
        elif self._mode == "move":
            d = p - self._anchor
            r.translate(d)
            r.moveLeft(min(max(r.left(), 0), self.image.width() - r.width()))
            r.moveTop(min(max(r.top(), 0), self.image.height() - r.height()))
        else:
            if "l" in self._mode:
                r.setLeft(p.x())
            if "r" in self._mode:
                r.setRight(p.x())
            if "t" in self._mode:
                r.setTop(p.y())
            if "b" in self._mode:
                r.setBottom(p.y())
        self.sel = r.normalized()
        self.update()
        self.changed.emit()

    def mouseReleaseEvent(self, e) -> None:
        self._mode = None
        if self.sel is not None and (self.sel.width() < 8 or self.sel.height() < 8):
            self.sel = None  # um clique sem arrastar desfaz o recorte
        self.update()
        self.changed.emit()

    def clear(self) -> None:
        self.sel = None
        self.update()
        self.changed.emit()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        v = self._view()
        p.fillRect(self.rect(), QColor(theme.VIDEO_BG))
        p.drawPixmap(v.toRect(), self.pixmap)
        if self.sel is None:
            return
        r = self._to_view(self.sel)
        shade = QPainterPath()
        shade.addRect(v)
        hole = QPainterPath()
        hole.addRect(r)
        p.fillPath(shade.subtracted(hole), QColor(0, 0, 0, 150))
        p.setPen(QPen(QColor(theme.ACCENT), 2))
        p.drawRect(r)
        p.setPen(QPen(QColor(255, 255, 255, 70), 1, Qt.PenStyle.DashLine))
        for i in (1, 2):  # regra dos terços
            x = r.left() + r.width() * i / 3
            y = r.top() + r.height() * i / 3
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.ACCENT))
        for c in (r.topLeft(), r.topRight(), r.bottomLeft(), r.bottomRight()):
            p.drawRoundedRect(QRectF(c.x() - HANDLE / 2 - 1, c.y() - HANDLE / 2 - 1,
                                     HANDLE + 2, HANDLE + 2), 2, 2)


class CropDialog(QDialog):
    """Mostra a foto; o usuário recorta se quiser e conclui."""

    def __init__(self, img: np.ndarray, title: str, hint: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.img = img
        self.area = CropArea(to_qimage(img))
        h, w = img.shape[:2]
        tip = QLabel(hint)
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        self.size_label = QLabel()
        self.size_label.setObjectName("Muted")
        reset = QPushButton("Usar a foto inteira")
        reset.clicked.connect(self.area.clear)
        cancel = QPushButton("Cancelar")
        cancel.clicked.connect(self.reject)
        done = QPushButton("Concluir")
        done.setObjectName("Primary")
        done.setDefault(True)
        done.clicked.connect(self.accept)
        bar = QHBoxLayout()
        bar.addWidget(self.size_label, 1)
        bar.addWidget(reset)
        bar.addWidget(cancel)
        bar.addWidget(done)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)
        lay.addWidget(tip)
        lay.addWidget(self.area, 1)
        lay.addLayout(bar)
        self.area.changed.connect(self._update_size)
        self._update_size()
        scale = min(900 / w, 620 / h, 1.0)
        self.resize(max(600, int(w * scale) + 36), max(480, int(h * scale) + 140))

    def _update_size(self) -> None:
        r = self.area.sel
        h, w = self.img.shape[:2]
        if r is None:
            self.size_label.setText(f"Foto inteira, {w} × {h} pixels. Arraste sobre a imagem "
                                    "para recortar.")
        else:
            self.size_label.setText(f"Recorte de {int(r.width())} × {int(r.height())} pixels")

    def result_image(self) -> np.ndarray:
        r = self.area.sel
        if r is None:
            return self.img
        x1, y1 = int(r.left()), int(r.top())
        x2, y2 = int(np.ceil(r.right())), int(np.ceil(r.bottom()))
        return self.img[y1:y2, x1:x2].copy()


def crop_image(img: np.ndarray, title: str, hint: str, parent=None) -> np.ndarray | None:
    dlg = CropDialog(img, title, hint, parent)
    return dlg.result_image() if dlg.exec() else None


def pick_and_crop(parent, title: str, hint: str, multiple: bool = False) -> list[np.ndarray]:
    """Escolhe foto(s) e passa cada uma pela janela de recorte. Devolve as imagens aceitas."""
    if multiple:
        files, _ = QFileDialog.getOpenFileNames(parent, title, "", IMAGE_FILTER)
    else:
        path, _ = QFileDialog.getOpenFileName(parent, title, "", IMAGE_FILTER)
        files = [path] if path else []
    out = []
    for i, path in enumerate(files, start=1):
        img = read_image(path)
        if img is None:
            continue
        step = f" ({i} de {len(files)})" if len(files) > 1 else ""
        cropped = crop_image(img, title + step, hint, parent)
        if cropped is not None and cropped.size:
            out.append(cropped)
    return out
