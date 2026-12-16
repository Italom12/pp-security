"""Parede de vídeo: mosaico em tela cheia, sem moldura, num monitor escolhido."""
import time

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QKeySequence, QScreen, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from . import theme
from .live import VideoGrid

# Uma parede por monitor, valendo para todas as abas Ao vivo: mandar de novo troca o conteúdo.
_walls: dict[QScreen, "VideoWallWindow"] = {}


def screens() -> list[QScreen]:
    return list(QGuiApplication.screens())


def screen_label(screen: QScreen, index: int) -> str:
    g = screen.geometry()
    main = " (principal)" if screen is QGuiApplication.primaryScreen() else ""
    return f"Monitor {index + 1}{main}: {g.width()}×{g.height()}"


def wall_on(screen: QScreen) -> "VideoWallWindow | None":
    return _walls.get(screen)


def open_walls() -> list["VideoWallWindow"]:
    return list(_walls.values())


class _CloseHint(QWidget):
    """Aviso discreto no canto: duplo clique fecha a parede."""
    activated = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("WallHint")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Duplo clique para fechar esta parede de vídeo")
        self.setStyleSheet(
            "#WallHint { background: rgba(10, 14, 22, 190); border: 1px solid rgba(255, 255, 255, 30);"
            " border-radius: 10px; }"
            f"#WallHint QLabel {{ color: {theme.MUTED}; font-size: 12px; background: transparent; }}"
            f"#WallHint QLabel#WallHintGlyph {{ font-family: '{theme.ICON_FONT}'; font-size: 11px; }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 5, 12, 5)
        lay.setSpacing(8)
        glyph = QLabel(theme.Icon.CLOSE)
        glyph.setObjectName("WallHintGlyph")
        lay.addWidget(glyph)
        lay.addWidget(QLabel("Esc ou duplo clique aqui para fechar"))

    def mouseDoubleClickEvent(self, event) -> None:
        self.activated.emit()


class VideoWallWindow(QWidget):
    closed = Signal(object)

    def __init__(self, screen: QScreen):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setObjectName("VideoWall")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(f"#VideoWall {{ background: {theme.VIDEO_BG}; }}")
        self.setWindowTitle("PP Security: parede de vídeo")
        self.target_screen = screen
        self.owner = None  # LivePage que mandou o conteúdo por último

        self.grid = VideoGrid()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(self.grid)
        self.hint = _CloseHint(self)
        self.hint.activated.connect(self.close)
        self.hint.adjustSize()
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self.close)
        # O aviso cobre a barra da janela de vídeo: aparece ao abrir e quando o mouse vai ao canto.
        self._hint_until = time.monotonic() + 5
        self._hint_timer = QTimer(self)
        self._hint_timer.setInterval(300)
        self._hint_timer.timeout.connect(self._update_hint)
        self._hint_timer.start()

    def _update_hint(self) -> None:
        pos = self.mapFromGlobal(QCursor.pos())
        corner = QRect(self.width() - 420, 0, 420, 90)
        self.hint.setVisible(time.monotonic() < self._hint_until or corner.contains(pos))

    def show_on_screen(self) -> None:
        self.setScreen(self.target_screen)
        self.setGeometry(self.target_screen.geometry())
        self.showFullScreen()
        self.hint.raise_()

    def show_view(self, layout: int, ids: list[int]) -> None:
        self.grid.apply_view(layout, ids)
        self._hint_until = time.monotonic() + 5

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.hint.adjustSize()
        self.hint.move(self.width() - self.hint.width() - 14, 14)
        self.hint.raise_()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        self._hint_timer.stop()
        self.grid.close_all()  # libera as conexões; o programa espera as threads ao sair
        if _walls.get(self.target_screen) is self:
            del _walls[self.target_screen]
        self.closed.emit(self)
        super().closeEvent(event)


def send_to_screen(screen: QScreen, layout: int, ids: list[int], owner=None) -> VideoWallWindow:
    """Abre (ou reaproveita) a parede do monitor e mostra o mosaico pedido."""
    wall = _walls.get(screen)
    if wall is None:
        wall = VideoWallWindow(screen)
        _walls[screen] = wall
        wall.show_on_screen()
    wall.owner = owner
    wall.show_view(layout, ids)
    wall.raise_()
    return wall
