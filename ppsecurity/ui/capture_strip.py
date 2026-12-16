"""Faixa de capturas sob uma câmera: rostos ou placas, a mais nova à esquerda, deslizando.

Usada pelo reconhecimento facial e pelas placas. Cada captura vira um cartão com a foto, um
título ("Desconhecido", "ABC1D23"), um subtítulo (hora, detalhe) e, se houver, uma cor de borda
(grupo reconhecido, alarme). Clicar num cartão emite `item_clicked(key)`.
"""
from PySide6.QtCore import QEasingCurve, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from . import theme

CARD_GAP = 10
CARD_MIN_W, CARD_MAX_W = 96, 168
TEXT_H = 54           # área do título e subtítulo, abaixo da foto
SLIDE_MS = 280
THUMB_MAX = 320       # a foto é guardada já reduzida (a faixa não precisa do original)


def _to_pixmap(image) -> QPixmap:
    if isinstance(image, QPixmap):
        pm = image
    elif isinstance(image, QImage):
        pm = QPixmap.fromImage(image)
    elif isinstance(image, str) and image:
        pm = QPixmap(image)
    else:
        pm = QPixmap()
    if not pm.isNull() and max(pm.width(), pm.height()) > THUMB_MAX:
        pm = pm.scaled(THUMB_MAX, THUMB_MAX, Qt.AspectRatioMode.KeepAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
    return pm


class CaptureCard(QWidget):
    """Um cartão da faixa (desenhado à mão para ficar leve)."""

    clicked = Signal(object)

    def __init__(self, key, parent=None):
        super().__init__(parent)
        self.key = key
        self.pixmap = QPixmap()
        self.title = ""
        self.subtitle = ""
        self.color: str | None = None
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def set_content(self, image, title: str, subtitle: str, color: str | None, tooltip: str) -> None:
        pm = _to_pixmap(image)
        if not pm.isNull() or self.pixmap.isNull():
            self.pixmap = pm
        self.title, self.subtitle, self.color = title, subtitle, color
        self.setToolTip(tooltip or "\n".join(x for x in (title, subtitle) if x))
        self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.key)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = 10.0
        shape = QPainterPath()
        shape.addRoundedRect(r, radius, radius)
        p.fillPath(shape, QColor(theme.SURFACE_2 if not self._hover else theme.SURFACE_3))

        img_rect = QRectF(r.left(), r.top(), r.width(), r.height() - TEXT_H)
        p.save()
        p.setClipPath(shape)
        p.fillRect(img_rect, QColor(theme.VIDEO_BG))
        if not self.pixmap.isNull():
            pw, ph = self.pixmap.width(), self.pixmap.height()
            aspect = pw / max(1, ph)
            box = img_rect.width() / max(1.0, img_rect.height())
            if aspect > 1.6 * box:  # imagem bem larga (placa): mostra inteira
                s = min(img_rect.width() / pw, img_rect.height() / ph)
            else:                   # rosto: preenche o quadro
                s = max(img_rect.width() / pw, img_rect.height() / ph)
            w, h = pw * s, ph * s
            target = QRectF(img_rect.center().x() - w / 2, img_rect.center().y() - h / 2, w, h)
            p.setClipRect(img_rect, Qt.ClipOperation.IntersectClip)
            p.drawPixmap(target, self.pixmap, QRectF(self.pixmap.rect()))
        else:
            p.setPen(QColor(theme.FAINT))
            p.drawText(img_rect, Qt.AlignmentFlag.AlignCenter, "Sem foto")
        # sombra suave sob a foto, ligando à área de texto
        grad = QLinearGradient(0, img_rect.bottom() - 24, 0, img_rect.bottom())
        grad.setColorAt(0, QColor(0, 0, 0, 0))
        grad.setColorAt(1, QColor(0, 0, 0, 110))
        p.fillRect(QRectF(img_rect.left(), img_rect.bottom() - 24, img_rect.width(), 24), grad)
        p.restore()

        accent = QColor(self.color) if self.color else None
        if accent is not None:  # faixa colorida entre a foto e o texto
            p.fillRect(QRectF(r.left(), img_rect.bottom(), r.width(), 3), accent)

        text_rect = QRectF(r.left() + 8, img_rect.bottom() + 5, r.width() - 16, TEXT_H - 8)
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(accent.lighter(115) if accent is not None else QColor(theme.TEXT))
        title = p.fontMetrics().elidedText(self.title, Qt.TextElideMode.ElideRight, int(text_rect.width()))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, title)
        f.setWeight(QFont.Weight.Normal)
        f.setPixelSize(11)
        p.setFont(f)
        p.setPen(QColor(theme.MUTED))
        lines = self.subtitle.splitlines()[:2]
        y = text_rect.top() + 17
        for line in lines:
            line = p.fontMetrics().elidedText(line, Qt.TextElideMode.ElideRight, int(text_rect.width()))
            p.drawText(QRectF(text_rect.left(), y, text_rect.width(), 14),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, line)
            y += 13

        if accent is not None:
            border = QPen(accent, 2)
        elif self._hover:
            border = QPen(QColor(theme.ACCENT), 1.5)
        else:
            border = QPen(QColor(255, 255, 255, 30), 1)
        p.setPen(border)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, radius, radius)
        p.end()


class _Track(QWidget):
    """Área onde os cartões ficam lado a lado; avisa quando muda de tamanho."""

    resized = Signal()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resized.emit()


class CaptureStrip(QWidget):
    """Últimas capturas de uma câmera, a mais nova à esquerda, `visible_count` à vista."""

    item_clicked = Signal(object)     # a `key` passada em add()
    history_requested = Signal()      # botão "Ver histórico"

    def __init__(self, title: str, parent=None, *, visible_count: int = 6):
        super().__init__(parent)
        self.visible_count = max(1, visible_count)
        self.animation_ms = SLIDE_MS
        self._cards: list[CaptureCard] = []      # ordem: mais nova primeiro
        self._leaving: list[CaptureCard] = []    # saindo pela direita durante a animação
        self._progress = 1.0

        frame = QFrame()
        frame.setObjectName("Glass")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(14, 10, 14, 12)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("SectionTitle")
        self.count_label = QLabel("")
        self.count_label.setObjectName("Muted")
        self.history_button = QPushButton("Ver histórico")
        self.history_button.setToolTip("Buscar capturas anteriores por dia e horário")
        self.history_button.clicked.connect(self.history_requested)
        head.addWidget(self.title_label)
        head.addWidget(self.count_label)
        head.addStretch(1)
        head.addWidget(self.history_button)
        lay.addLayout(head)

        self.track = _Track()
        self.track.resized.connect(lambda: self._place(1.0))
        self.empty_label = QLabel("Nenhuma captura ainda. Elas aparecem aqui conforme passam pela "
                                  "câmera.", self.track)
        self.empty_label.setObjectName("Muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        lay.addWidget(self.track)

        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(lambda v: self._place(float(v)))
        self._anim.finished.connect(self._finish_slide)
        self._update_height()

    # --- API ---------------------------------------------------------------
    def add(self, key, image, title: str, subtitle: str = "", color: str | None = None,
            tooltip: str = "") -> None:
        """Põe a captura à esquerda e empurra as outras. Se a `key` já está na faixa, só atualiza
        aquele cartão (ex.: um desconhecido que acabou de ser reconhecido)."""
        for card in self._cards:
            if card.key == key:
                card.set_content(image, title, subtitle, color, tooltip)
                return
        self._finish_slide()
        card = CaptureCard(key, self.track)
        card.set_content(image, title, subtitle, color, tooltip)
        card.clicked.connect(self.item_clicked)
        self._cards.insert(0, card)
        while len(self._cards) > self.visible_count:
            self._leaving.append(self._cards.pop())
        card.show()
        self.empty_label.hide()
        if self.animation_ms > 0 and self.isVisible():
            self._anim.stop()
            self._anim.setDuration(self.animation_ms)
            self._anim.start()
            self._place(0.0)
        else:
            self._finish_slide()

    def clear(self) -> None:
        self._anim.stop()
        for card in self._cards + self._leaving:
            card.deleteLater()
        self._cards, self._leaving = [], []
        self.empty_label.show()
        self._place(1.0)

    def set_title(self, title: str) -> None:
        self.title_label.setText(title)

    def set_subtitle(self, text: str) -> None:
        """Texto discreto ao lado do título (ex.: o nome da câmera)."""
        self.count_label.setText(text)

    def set_empty_text(self, text: str) -> None:
        self.empty_label.setText(text)

    def keys(self) -> list:
        """Chaves à vista, da mais nova para a mais antiga."""
        return [c.key for c in self._cards]

    def cards(self) -> list[CaptureCard]:
        return list(self._cards)

    # --- desenho -----------------------------------------------------------
    def card_size(self) -> QSize:
        n = self.visible_count
        w = int((self.track.width() - CARD_GAP * (n - 1)) / n) if self.track.width() > 0 else CARD_MAX_W
        w = max(CARD_MIN_W, min(CARD_MAX_W, w))
        return QSize(w, int(w * 0.92) + TEXT_H)

    def _update_height(self) -> None:
        self.track.setFixedHeight(self.card_size().height())

    def _place(self, progress: float) -> None:
        self._progress = progress
        size = self.card_size()
        if self.track.height() != size.height():
            self.track.setFixedHeight(size.height())
        step = size.width() + CARD_GAP
        shift = (1.0 - progress) * step  # durante a animação, tudo começa um passo à esquerda
        for i, card in enumerate(self._cards + self._leaving):
            card.setGeometry(int(i * step - shift), 0, size.width(), size.height())
        self.empty_label.setGeometry(0, 0, self.track.width(), self.track.height())

    def _finish_slide(self) -> None:
        if self._anim.state() == QVariantAnimation.State.Running:
            self._anim.stop()
        for card in self._leaving:
            card.deleteLater()
        self._leaving = []
        self._place(1.0)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._place(1.0)
