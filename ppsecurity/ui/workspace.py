"""Abas de trabalho no estilo do navegador.

Cada tela aberta vira uma aba. As abas podem ser reordenadas, arrastadas para fora (viram
uma janela solta) e arrastadas de volta para a barra de qualquer janela.

Quando um alarme toca, a aba da função dona do alarme pulsa (brilho vermelho/âmbar) até o
operador abrir a aba ou clicar na câmera que pisca.
"""
import math
import time

from PySide6.QtCore import QEvent, QMimeData, QObject, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QDrag, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout, QMenu, QStackedWidget, QTabBar, QToolButton, QVBoxLayout, QWidget,
)

from . import theme
from .theme import Icon

TAB_MIME = "application/x-ppsec-tab"
DETACH_MARGIN = 28  # quanto o mouse precisa sair da barra (em pixels) para soltar a aba
PULSE_PERIOD_S = 1.1   # uma batida do pulso de alarme


class PulseClock(QObject):
    """Uma batida para todas as abas e atalhos em alarme. Só roda enquanto alguém pulsa."""

    tick = Signal(float)   # 0 (apagado, âmbar) a 1 (aceso, vermelho)

    def __init__(self):
        super().__init__()
        self.phase = 1.0
        self.frozen = False  # testes e capturas de tela fixam a fase
        self._users: set = set()
        self._timer = QTimer(self, interval=40)
        self._timer.timeout.connect(self._step)

    def hold(self, key, on: bool) -> None:
        """`key`: quem está pulsando (qualquer valor que sirva de chave)."""
        if on:
            self._users.add(key)
        else:
            self._users.discard(key)
        if self._users and not self._timer.isActive():
            self._timer.start()
        elif not self._users:
            self._timer.stop()

    @property
    def running(self) -> bool:
        return self._timer.isActive()

    def set_phase(self, phase: float) -> None:
        self.phase = max(0.0, min(1.0, phase))
        self.tick.emit(self.phase)

    def _step(self) -> None:
        if not self.frozen:
            t = (time.monotonic() % PULSE_PERIOD_S) / PULSE_PERIOD_S
            self.set_phase(0.5 - 0.5 * math.cos(2 * math.pi * t))


_clock: PulseClock | None = None


def pulse_clock() -> PulseClock:
    global _clock
    if _clock is None:
        _clock = PulseClock()
    return _clock


def pulse_color(phase: float, alpha: int = 255) -> QColor:
    """Do âmbar (fase 0) ao vermelho (fase 1)."""
    a, b = QColor(theme.ACCENT), QColor(theme.DANGER)
    return QColor(round(a.red() + (b.red() - a.red()) * phase),
                  round(a.green() + (b.green() - a.green()) * phase),
                  round(a.blue() + (b.blue() - a.blue()) * phase), alpha)


def paint_pulse(p: QPainter, rect: QRectF, radius: float, phase: float) -> None:
    """Brilho de alarme: fundo tingido, halo e contorno, batendo com a fase."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    p.fillPath(path, pulse_color(phase, round(26 + 62 * phase)))
    p.setBrush(Qt.BrushStyle.NoBrush)
    for width, alpha in ((7, 26), (4, 52)):  # halo
        p.setPen(QPen(pulse_color(phase, round(alpha * phase)), width))
        p.drawPath(path)
    p.setPen(QPen(pulse_color(phase, round(130 + 125 * phase)), 1.6))
    p.drawPath(path)
    p.restore()


class PulseGlow(QWidget):
    """Camada por cima de um widget qualquer (ex.: atalho da função na tela inicial) que pulsa
    enquanto ligada. Não pega cliques."""

    def __init__(self, target: QWidget, radius: float = 16):
        super().__init__(target)
        self.radius = radius
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.hide()
        target.installEventFilter(self)
        pulse_clock().tick.connect(self._on_tick)

    @property
    def active(self) -> bool:
        return not self.isHidden()

    def set_active(self, on: bool) -> None:
        if on == self.active:
            return
        self.setVisible(on)
        if on:
            self.setGeometry(self.parentWidget().rect())
            self.raise_()
        pulse_clock().hold(("glow", id(self)), on)

    def _on_tick(self, _phase: float) -> None:
        if self.active:
            self.update()

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Resize and self.active:
            self.setGeometry(obj.rect())
        return False

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        paint_pulse(p, QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), self.radius,
                    pulse_clock().phase)
        p.end()


class TabBar(QTabBar):
    """Barra de abas: reordena dentro dela; puxada para fora, começa um arraste entre janelas."""

    detach_requested = Signal(int, QPoint)   # índice, posição do mouse na tela

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("WorkTabs")
        self.setMovable(True)
        self.setTabsClosable(True)
        self.setDocumentMode(True)
        self.setExpanding(False)
        self.setElideMode(Qt.TextElideMode.ElideRight)
        self.setUsesScrollButtons(True)
        self.setDrawBase(False)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._press: QPoint | None = None
        self.alerts: set[int] = set()  # id() das telas cuja aba pulsa
        pulse_clock().tick.connect(self._on_pulse)

    # --- pulso de alarme ----------------------------------------------------
    def _on_pulse(self, _phase: float) -> None:
        if self.alerts:
            self.update()

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        ws = self.parent_workspace()
        if not self.alerts or ws is None:
            return
        p = QPainter(self)
        for i in range(self.count()):
            page = ws.page_at(i)
            if page is not None and id(page) in self.alerts:
                r = QRectF(self.tabRect(i)).adjusted(2.5, 4.5, -5.5, -1)
                paint_pulse(p, r, 10, pulse_clock().phase)
        p.end()

    def mousePressEvent(self, e) -> None:
        self._press = e.position().toPoint() if e.button() == Qt.MouseButton.LeftButton else None
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        self._press = None
        super().mouseReleaseEvent(e)

    def mouseMoveEvent(self, e) -> None:
        pos = e.position().toPoint()
        outside = pos.y() < -DETACH_MARGIN or pos.y() > self.height() + DETACH_MARGIN
        ws = self.parent_workspace()
        page = ws.page_at(self.currentIndex()) if ws else None
        movable = page is not None and page_meta(page).get("closable", True)
        if self._press is not None and outside and movable:
            index = self.currentIndex()
            self._press = None
            # encerra o arraste interno (reordenar) antes de começar o arraste entre janelas
            release = QMouseEvent(QMouseEvent.Type.MouseButtonRelease, e.position(),
                                  e.globalPosition(), Qt.MouseButton.LeftButton,
                                  Qt.MouseButton.NoButton, e.modifiers())
            super().mouseReleaseEvent(release)
            self._drag(index)
            return
        super().mouseMoveEvent(e)

    def _drag(self, index: int) -> None:
        ws = self.parent_workspace()
        page = ws.page_at(index) if ws else None
        if page is None:
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(TAB_MIME, str(index).encode("ascii"))
        drag.setMimeData(mime)
        drag.setPixmap(_preview(page))
        drag.setHotSpot(QPoint(24, 16))
        result = drag.exec(Qt.DropAction.MoveAction)
        if result == Qt.DropAction.IgnoreAction:  # soltou fora de qualquer barra: janela solta
            self.detach_requested.emit(index, QCursor.pos())

    def parent_workspace(self) -> "Workspace | None":
        w = self.parentWidget()
        while w is not None and not isinstance(w, Workspace):
            w = w.parentWidget()
        return w


def _preview(page: QWidget) -> QPixmap:
    """Miniatura da tela que acompanha o mouse durante o arraste."""
    shot = page.grab()
    if shot.isNull() or shot.width() == 0:
        shot = QPixmap(320, 200)
        shot.fill(Qt.GlobalColor.darkGray)
    shot = shot.scaledToWidth(min(340, max(shot.width(), 1)),
                              Qt.TransformationMode.SmoothTransformation)
    out = QPixmap(shot.size())
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setOpacity(0.85)
    p.drawPixmap(0, 0, shot)
    p.end()
    return out


class TabStrip(QWidget):
    """Faixa do topo: [marca] [abas] [+] ... [extras]. Recebe abas arrastadas de outras janelas."""

    dropped = Signal(object, int, int)   # barra de origem, índice de origem, posição de destino

    def __init__(self, bar: TabBar, leading: QWidget | None = None,
                 trailing: list[QWidget] | None = None, new_tab: QToolButton | None = None,
                 parent=None):
        super().__init__(parent)
        self.setObjectName("TabStrip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAcceptDrops(True)
        self.bar = bar
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(6)
        if leading is not None:
            lay.addWidget(leading, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addSpacing(6)
        lay.addWidget(bar, 0, Qt.AlignmentFlag.AlignBottom)
        if new_tab is not None:
            lay.addWidget(new_tab, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch(1)
        for w in trailing or []:
            lay.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter)
        self.setFixedHeight(48)

    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasFormat(TAB_MIME) and isinstance(e.source(), TabBar):
            e.acceptProposedAction()

    def dragMoveEvent(self, e) -> None:
        if e.mimeData().hasFormat(TAB_MIME) and isinstance(e.source(), TabBar):
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        src = e.source()
        if not isinstance(src, TabBar):
            return
        index = int(bytes(e.mimeData().data(TAB_MIME)).decode("ascii"))
        pos = self.bar.mapFrom(self, e.position().toPoint())
        target = self.bar.tabAt(pos)
        if target < 0:
            target = 0 if pos.x() < 0 else self.bar.count()
        e.acceptProposedAction()
        self.dropped.emit(src, index, target)


class Workspace(QWidget):
    """Barra de abas + área das telas. Quem decide abrir/fechar é o PageHost (janela principal)."""

    close_requested = Signal(object)          # tela
    detach_requested = Signal(object, QPoint)  # tela, posição do mouse
    attach_requested = Signal(object)          # tela (voltar para a janela principal)
    current_changed = Signal(object)          # tela ou None
    emptied = Signal()

    def __init__(self, leading: QWidget | None = None, trailing: list[QWidget] | None = None,
                 new_tab: QToolButton | None = None, floating: bool = False, parent=None):
        super().__init__(parent)
        self.floating = floating
        self.bar = TabBar()
        self.stack = QStackedWidget()
        self.strip = TabStrip(self.bar, leading, trailing, new_tab)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.strip)
        lay.addWidget(self.stack, 1)
        self.bar.currentChanged.connect(self._on_current)
        self.bar.tabCloseRequested.connect(lambda i: self.close_requested.emit(self.page_at(i)))
        self.bar.detach_requested.connect(self._on_detach)
        self.bar.customContextMenuRequested.connect(self._menu)
        self.strip.dropped.connect(self._on_drop)

    # --- consulta -----------------------------------------------------------
    def pages(self) -> list[QWidget]:
        return [self.page_at(i) for i in range(self.bar.count())]

    def page_at(self, index: int) -> QWidget | None:
        return self.bar.tabData(index) if 0 <= index < self.bar.count() else None

    def index_of(self, page: QWidget) -> int:
        for i in range(self.bar.count()):
            if self.bar.tabData(i) is page:
                return i
        return -1

    def current(self) -> QWidget | None:
        return self.page_at(self.bar.currentIndex())

    # --- alteração -------------------------------------------------------------
    def add_page(self, page: QWidget, index: int = -1, select: bool = True) -> None:
        self.stack.addWidget(page)
        meta = page_meta(page)
        self.bar.blockSignals(True)  # a aba só "existe" depois de saber qual tela ela mostra
        pinned = not meta.get("closable", True)  # aba fixa (Início): só o ícone, como no navegador
        i = self.bar.insertTab(index if index >= 0 else self.bar.count(),
                               "" if pinned else meta["title"])
        self.bar.setTabData(i, page)
        self.bar.blockSignals(False)
        self.bar.setTabToolTip(i, meta["title"])
        if pinned:
            self.bar.setTabButton(i, QTabBar.ButtonPosition.RightSide, None)
        if select or self.bar.count() == 1:
            if self.bar.currentIndex() == i:
                self._on_current(i)
            else:
                self.bar.setCurrentIndex(i)
        else:
            self.stack.setCurrentWidget(self.current())
        self._paint_icons()

    def remove_page(self, page: QWidget) -> bool:
        i = self.index_of(page)
        if i < 0:
            return False
        self.set_alert(page, False)
        self.bar.removeTab(i)
        self.stack.removeWidget(page)
        page.hide()
        page.setParent(None)  # a tela não pode morrer junto com uma janela solta que fechar
        self._paint_icons()
        if self.bar.count() == 0:
            self.emptied.emit()
        return True

    def set_current(self, page: QWidget) -> None:
        i = self.index_of(page)
        if i >= 0:
            self.bar.setCurrentIndex(i)

    def set_alert(self, page: QWidget, on: bool) -> None:
        """Faz a aba da tela pulsar (alarme) ou parar."""
        key = id(page)
        on = on and self.index_of(page) >= 0
        if on == (key in self.bar.alerts):
            return
        if on:
            self.bar.alerts.add(key)
        else:
            self.bar.alerts.discard(key)
        pulse_clock().hold(("tab", id(self), key), on)
        self._paint_icons()
        self.bar.update()

    def is_alerting(self, page: QWidget) -> bool:
        return id(page) in self.bar.alerts

    def set_title(self, page: QWidget, title: str) -> None:
        i = self.index_of(page)
        if i >= 0:
            self.bar.setTabText(i, title if page_meta(page).get("closable", True) else "")
            self.bar.setTabToolTip(i, title)

    def _paint_icons(self) -> None:
        """A aba ativa mostra o ícone na cor da função; as demais, em cinza."""
        for i in range(self.bar.count()):
            page = self.page_at(i)
            meta = page_meta(page)
            color = meta["color"] if i == self.bar.currentIndex() else theme.MUTED
            if id(page) in self.bar.alerts:
                color = theme.DANGER  # aba com alarme: ícone vermelho
            self.bar.setTabIcon(i, theme.glyph_icon(meta["glyph"], color))

    # --- reações ------------------------------------------------------------
    def _on_current(self, index: int) -> None:
        page = self.page_at(index)
        if page is not None:
            self.stack.setCurrentWidget(page)
        self._paint_icons()
        self.current_changed.emit(page)

    def _on_detach(self, index: int, pos: QPoint) -> None:
        page = self.page_at(index)
        if page is not None and not (self.floating and self.bar.count() == 1):
            self.detach_requested.emit(page, pos)
        elif page is not None:  # a única aba de uma janela solta: arrastar só move a janela
            self.window().move(pos - QPoint(60, 20))

    def _on_drop(self, src_bar: TabBar, index: int, target: int) -> None:
        src = src_bar.parent_workspace()
        if src is None:
            return
        page = src.page_at(index)
        if page is None:
            return
        if src is self:
            if target >= self.bar.count():
                target = self.bar.count() - 1
            if target != index:
                self.bar.moveTab(index, target)
            return
        src.remove_page(page)
        self.add_page(page, target)
        self.window().raise_()
        self.window().activateWindow()

    def _menu(self, pos: QPoint) -> None:
        page = self.page_at(self.bar.tabAt(pos))
        if page is None:
            return
        menu = QMenu(self)
        if self.floating:
            back = menu.addAction(theme.glyph_icon(Icon.PREVIOUS, theme.TEXT_2),
                                  "Voltar para a janela principal")
            back.triggered.connect(lambda: self.attach_requested.emit(page))
        if not (self.floating and self.bar.count() == 1):
            out = menu.addAction(theme.glyph_icon(Icon.NEXT, theme.TEXT_2),
                                 "Abrir em janela separada")
            out.triggered.connect(lambda: self.detach_requested.emit(
                page, self.mapToGlobal(QPoint(80, 60))))
        if page_meta(page).get("closable", True):
            menu.addSeparator()
            close = menu.addAction(theme.glyph_icon(Icon.CLOSE, theme.TEXT_2), "Fechar aba")
            close.triggered.connect(lambda: self.close_requested.emit(page))
        menu.exec(self.bar.mapToGlobal(pos))


def page_meta(page: QWidget) -> dict:
    return getattr(page, "_pp_meta", None) or {
        "title": page.windowTitle() or "Tela", "glyph": Icon.HOME, "color": theme.TEXT_2}


def set_page_meta(page: QWidget, key: str, title: str, glyph: str, color: str,
                  closable: bool = True) -> None:
    page._pp_meta = {"key": key, "title": title, "glyph": glyph, "color": color,
                     "closable": closable}


class FloatingWindow(QWidget):
    """Janela solta com as abas que foram puxadas para fora da janela principal."""

    closing = Signal(object)  # a própria janela

    def __init__(self, title: str, parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.base_title = title
        self.setWindowTitle(title)
        self.backdrop = theme.Backdrop()
        self.workspace = Workspace(floating=True)
        inner = QVBoxLayout(self.backdrop)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.addWidget(self.workspace)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.backdrop)
        self.workspace.current_changed.connect(self._retitle)
        self._closing = False

    def _retitle(self, page) -> None:
        if page is not None:
            self.setWindowTitle(f"{page_meta(page)['title']} — {self.base_title}")

    def closeEvent(self, e) -> None:
        if not self._closing:
            self._closing = True
            self.closing.emit(self)
        super().closeEvent(e)
