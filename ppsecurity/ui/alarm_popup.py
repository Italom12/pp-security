"""Aviso de alarme na tela: cartão de vidro no canto superior direito da janela em uso.

Cada alarme diz o que é (reconhecimento facial, placa, perímetro…), a câmera, a hora e o
detalhe. Clicar no cartão abre a função dona do alarme já com a câmera. Somem sozinhos em
10 s, menos os de prioridade alta (ficam até dispensar). Vários se empilham.
"""
import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..core.db import Channel, Event, session
from . import theme
from .ai_common import pixmap_from_file
from .alarm_bus import K_OFFLINE, kind_of_event, kind_page, kind_title
from .catalog import BY_KEY
from .theme import Icon
from .widgets import icon_chip

PRIORITY_COLOR = {"Alta": theme.DANGER, "Média": theme.ACCENT, "Baixa": theme.INFO}
OPEN_TEXT = {"faces": "Abrir reconhecimento", "plates": "Abrir placas",
             "perimeter": "Abrir perímetro", "parking": "Abrir estacionamento",
             "events": "Abrir eventos"}

AUTO_CLOSE_MS = 10_000
WIDTH = 400
MARGIN = 18    # distância da borda da janela
TOP_GAP = 56   # abaixo da barra de abas (onde fica o "Desligar alarme sonoro")
GAP = 10       # entre um aviso e outro
MAX_VISIBLE = 4
RADIUS = 16


def kind_look(kind: str) -> tuple[str, str]:
    """Ícone e cor do tipo de alarme (os mesmos da função dona dele)."""
    if kind == K_OFFLINE:
        return Icon.OFFLINE, theme.DANGER
    f = BY_KEY.get(kind_page(kind))
    return (f.glyph, f.color) if f is not None else (Icon.EVENTS, theme.ACCENT)


class AlarmToast(QWidget):
    """Um aviso. Clicar nele abre a função do alarme com a câmera."""

    closed = Signal(object)              # o próprio aviso
    open_requested = Signal(str, int)    # função (catálogo), canal (0 = nenhum)

    def __init__(self, ev: Event, parent_window: QWidget):
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                 | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(parent_window, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.event_id = ev.id
        self.channel_id = ev.channel_id
        self.kind = kind_of_event(ev.kind)
        self.page_key = kind_page(self.kind)
        self.sticky = ev.priority == "Alta"
        self.color = PRIORITY_COLOR.get(ev.priority, theme.ACCENT)
        glyph, self.kind_color = kind_look(self.kind)
        self.setFixedWidth(WIDTH)
        self.setToolTip("Clique para abrir")

        chip = icon_chip(glyph, self.kind_color, 40)
        self.kind_label = QLabel(kind_title(self.kind))
        self.kind_label.setStyleSheet(f"color: {self.kind_color}; font-size: 12px; font-weight: 700;")
        prio = QLabel(f"Prioridade {(ev.priority or 'média').lower()}")
        c = QColor(self.color)
        prio.setStyleSheet(
            f"color: {self.color}; font-size: 11px; font-weight: 600; padding: 1px 8px;"
            f"border-radius: 8px; background: rgba({c.red()}, {c.green()}, {c.blue()}, 38);")
        self.title = QLabel(ev.title)
        self.title.setWordWrap(True)
        self.title.setStyleSheet(f"font-family: '{theme.DISPLAY_FONT}'; font-size: 15px; font-weight: 600;")
        ch = session().get(Channel, ev.channel_id) if ev.channel_id is not None else None
        where = ch.name if ch is not None else ("" if self.kind == K_OFFLINE else "Sem câmera")
        when = f"{ev.created_at:%H:%M:%S}" if ev.created_at else ""
        meta = ", ".join(x for x in (where, f"às {when}" if when else "") if x)
        self.meta = QLabel(meta)
        self.meta.setObjectName("Muted")
        self.meta.setWordWrap(True)
        self.meta.setVisible(bool(meta))
        self.detail = QLabel(ev.detail or "")
        self.detail.setWordWrap(True)
        self.detail.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12px;")
        self.detail.setVisible(bool(ev.detail))

        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.kind_label)
        text.addWidget(self.title)
        text.addWidget(self.meta)
        text.addWidget(self.detail)
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(chip, 0, Qt.AlignmentFlag.AlignTop)
        top.addLayout(text, 1)
        pm = pixmap_from_file(ev.image_path, 104, 78)
        if pm is not None:
            thumb = QLabel()
            thumb.setPixmap(pm)
            thumb.setFixedSize(pm.size())
            thumb.setStyleSheet("border-radius: 8px;")
            top.addWidget(thumb, 0, Qt.AlignmentFlag.AlignTop)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        if self.sticky:
            prio.setToolTip("Fica aqui até você dispensar")
        buttons.addWidget(prio, 0, Qt.AlignmentFlag.AlignVCenter)
        buttons.addStretch(1)
        dismiss = QPushButton("Dispensar")
        dismiss.setProperty("noIcon", True)
        dismiss.clicked.connect(self.close)
        buttons.addWidget(dismiss)
        self.open_button = QPushButton(OPEN_TEXT.get(self.page_key, "Abrir"))
        self.open_button.setObjectName("Primary")
        self.open_button.setProperty("noIcon", True)
        self.open_button.clicked.connect(self.open_target)
        buttons.addWidget(self.open_button)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 16, 14)
        lay.setSpacing(12)
        lay.addLayout(top)
        lay.addLayout(buttons)

        self.timer = QTimer(self, singleShot=True, interval=AUTO_CLOSE_MS)
        self.timer.timeout.connect(self.close)
        if not self.sticky:
            self.timer.start()
        # altura certa já na criação (textos que quebram linha), para empilhar sem sobrepor
        self.setFixedHeight(lay.totalHeightForWidth(WIDTH))

    def open_target(self) -> None:
        self.open_requested.emit(self.page_key, self.channel_id or 0)
        self.close()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_target()
            return
        super().mouseReleaseEvent(event)

    # o tempo para enquanto o mouse está em cima, para dar tempo de ler
    def enterEvent(self, event) -> None:
        if self.rect().contains(self.mapFromGlobal(QCursor.pos())):
            self.timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if not self.sticky:
            self.timer.start(6000)
        super().leaveEvent(event)

    def closeEvent(self, event) -> None:
        self.timer.stop()
        self.closed.emit(self)
        super().closeEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, RADIUS, RADIUS)
        bg = QLinearGradient(0, 0, 0, r.height())
        bg.setColorAt(0, QColor(38, 47, 66, 248))
        bg.setColorAt(1, QColor(21, 27, 39, 248))
        p.fillPath(path, bg)
        # brilho da cor do tipo de alarme vindo da esquerda
        glow = QLinearGradient(0, 0, r.width() * 0.65, 0)
        c = QColor(self.kind_color)
        c.setAlpha(40)
        glow.setColorAt(0, c)
        c.setAlpha(0)
        glow.setColorAt(1, c)
        p.fillPath(path, glow)
        p.setPen(QPen(QColor(255, 255, 255, 36), 1))
        p.drawPath(path)
        # faixa da prioridade
        p.save()
        p.setClipPath(path)
        p.fillRect(QRectF(0, 0, 5, r.height() + 1), QColor(self.color))
        p.restore()
        p.end()


class AlarmCenter(QObject):
    """Mostra e empilha os avisos. Ligue open_requested à janela principal (abre a função)."""

    open_requested = Signal(str, int)   # função, canal

    def __init__(self, parent=None):
        super().__init__(parent)
        self.toasts: list[AlarmToast] = []
        self._watched: set[int] = set()

    def show(self, ev: Event, parent_window: QWidget) -> AlarmToast | None:
        window = parent_window.window()
        while isinstance(window, AlarmToast) and window.parentWidget() is not None:
            window = window.parentWidget().window()  # nunca um aviso dentro de outro aviso
        if any(t.event_id == ev.id and ev.id is not None for t in self.toasts):
            return None
        toast = AlarmToast(ev, window)
        toast.closed.connect(self._closed)
        toast.open_requested.connect(self.open_requested)
        # janela fechada leva os avisos junto (sem closeEvent). Método e não lambda: o Qt
        # desliga sozinho se a central for destruída antes (evita travar ao fechar o programa).
        toast.destroyed.connect(self._prune)
        self.toasts.append(toast)
        # muitos avisos de uma vez: os mais antigos que somem sozinhos saem primeiro
        while len(self.toasts) > MAX_VISIBLE:
            old = next((t for t in self.toasts if not t.sticky), self.toasts[0])
            old.close()
        if id(window) not in self._watched:
            self._watched.add(id(window))
            window.installEventFilter(self)
        toast.show()
        self._restack()
        return toast

    def dismiss_all(self) -> None:
        for t in list(self.toasts):
            t.close()

    def _prune(self, *_args) -> None:
        self.toasts = [t for t in self.toasts if shiboken6.isValid(t) and t.parentWidget()]

    def _closed(self, toast: AlarmToast) -> None:
        if toast in self.toasts:
            self.toasts.remove(toast)
        self._restack()

    def _restack(self) -> None:
        """Canto superior direito; o mais novo em cima, os anteriores descem."""
        by_window: dict[int, int] = {}
        for t in reversed(self.toasts):
            if not shiboken6.isValid(t):
                continue
            win = t.parentWidget()
            if win is None:
                continue
            geo = win.geometry()
            used = by_window.get(id(win), 0)
            x = geo.right() - MARGIN - t.width()
            y = geo.top() + TOP_GAP + used
            t.move(QPoint(x, y))
            by_window[id(win)] = used + t.height() + GAP

    def eventFilter(self, obj, event) -> bool:
        if event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            self._restack()
        return False
