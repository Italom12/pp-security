"""Identidade visual do PP Security: noite azul-ardósia, painéis de vidro e destaque âmbar.

O "vidro" é feito com painéis translúcidos sobre um fundo com luzes difusas (Backdrop): o Qt
não desfoca o que está atrás, então o próprio fundo já é suave e o vidro só o deixa passar.
"""
import unicodedata
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontDatabase, QIcon, QLinearGradient, QPainter, QPalette, QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

# Valores sólidos equivalentes ao vidro sobre o fundo (para o que é desenhado à mão)
BG = "#111723"
SURFACE = "#19202d"
SURFACE_2 = "#1f2735"
SURFACE_3 = "#283143"
BORDER = "#2e3749"
BORDER_SOFT = "#242c3b"
# Texto
TEXT = "#edf1f7"
TEXT_2 = "#b8c1d0"
MUTED = "#a0abbd"
FAINT = "#5f6a7d"
# Cores de estado
ACCENT = "#f5a524"
ACCENT_HOVER = "#ffbd4a"
ACCENT_DIM = "#3a2e1a"
ON_ACCENT = "#1d1405"
OK = "#3ddc97"
DANGER = "#ff6b6b"
INFO = "#6ea8fe"
VIDEO_BG = "#0a0e16"

# Vidro (só no estilo; alfa de 0 a 255)
GLASS = "rgba(255, 255, 255, 12)"
GLASS_HOVER = "rgba(255, 255, 255, 22)"
GLASS_STRONG = "rgba(255, 255, 255, 18)"
GLASS_BORDER = "rgba(255, 255, 255, 20)"
GLASS_EDGE = "rgba(255, 255, 255, 38)"  # borda de cima, mais clara: reflexo do vidro
INSET = "rgba(6, 10, 18, 110)"           # campos de texto: vidro escurecido

TEXT_FONT = "Segoe UI Variable Text"
DISPLAY_FONT = "Segoe UI Variable Display"
FALLBACK_FONT = "Segoe UI"
ICON_FONT = "Segoe MDL2 Assets"  # trocado por "Segoe Fluent Icons" no Windows 11 (ver apply)

ASSETS = Path(__file__).resolve().parent / "assets"


class Icon:
    HOME = "\ue80f"
    LIVE = "\ue714"
    PLAYBACK = "\ue768"
    PERIMETER = "\ue7c1"
    PEOPLE = "\ue716"
    RECORD = "\ue7c8"
    DEVICES = "\ue772"
    EVENTS = "\uea8f"
    SEARCH = "\ue721"
    FACE = "\ue77b"
    CAR = "\ue804"
    SETTINGS = "\ue713"
    CAMERA = "\ue722"
    CLOSE = "\ue711"
    ADD = "\ue710"
    EDIT = "\ue70f"
    DELETE = "\ue74d"
    IMPORT = "\ue8b5"
    REFRESH = "\ue72c"
    RADAR = "\ue701"
    HD = "\ue7f4"
    FOLDER = "\ue8b7"
    VIDEO = "\ue714"
    ONLINE = "\ue701"
    OFFLINE = "\ue7ba"
    CHANNELS = "\ue80a"
    LOCK = "\ue72e"
    USERS = "\ue8d7"
    SAVE = "\ue74e"
    DOWNLOAD = "\ue896"
    CHECK = "\ue73e"
    PAUSE = "\ue769"
    PREVIOUS = "\ue892"
    NEXT = "\ue893"
    FILTER = "\ue71c"


def icon_font(size: int = 14) -> QFont:
    f = QFont(ICON_FONT)
    f.setPixelSize(size)
    return f


def dot_pixmap(color: str, size: int = 10) -> QPixmap:
    """Bolinha colorida para marcar estado em listas."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return pm


def glyph_pixmap(glyph: str, color: str, size: int = 16, scale: float = 2.0) -> QPixmap:
    px = int(size * scale)
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setFont(icon_font(px))
    p.setPen(QColor(color))
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, glyph)
    p.end()
    pm.setDevicePixelRatio(scale)
    return pm


def glyph_icon(glyph: str, color: str, disabled: str = FAINT, size: int = 16) -> QIcon:
    icon = QIcon(glyph_pixmap(glyph, color, size))
    icon.addPixmap(glyph_pixmap(glyph, disabled, size), QIcon.Mode.Disabled)
    return icon


# --- fundo -------------------------------------------------------------------
def paint_backdrop(p: QPainter, rect, glow: float = 1.0) -> None:
    """Noite azul-ardósia com luzes difusas: âmbar no alto à esquerda, índigo embaixo à direita."""
    w, h = rect.width(), rect.height()
    base = QLinearGradient(0, 0, 0, h)
    base.setColorAt(0, QColor("#151d2c"))
    base.setColorAt(1, QColor("#0e131d"))
    p.fillRect(rect, base)
    for cx, cy, radius, color, alpha in (
        (0.10, -0.10, 0.60, "#f5a524", 36),
        (0.98, 1.05, 0.70, "#6366f1", 52),
        (0.62, 0.30, 0.38, "#2dd4bf", 18),
    ):
        center = QPointF(rect.left() + w * cx, rect.top() + h * cy)
        r = max(w, h) * radius
        g = QRadialGradient(center, r)
        c = QColor(color)
        c.setAlpha(int(alpha * glow))
        g.setColorAt(0, c)
        c.setAlpha(0)
        g.setColorAt(1, c)
        p.fillRect(rect, QBrush(g))


class Backdrop(QWidget):
    """Widget de fundo da janela principal; o desenho fica guardado e só refaz ao redimensionar."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Backdrop")
        self._cache: QPixmap | None = None

    def resizeEvent(self, event) -> None:
        self._cache = None
        super().resizeEvent(event)

    def paintEvent(self, event) -> None:
        if self._cache is None or self._cache.size() != self.size():
            self._cache = QPixmap(self.size())
            p = QPainter(self._cache)
            paint_backdrop(p, self._cache.rect())
            p.end()
        p = QPainter(self)
        p.drawPixmap(0, 0, self._cache)
        p.end()


# --- ícones automáticos nos botões ------------------------------------------------
def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.replace("&", "")).encode("ascii", "ignore").decode()
    return text.lower().strip()


# (início ou trecho do texto do botão, ícone). A ordem importa: o primeiro que casar vale.
BUTTON_ICONS = [
    ("+", Icon.ADD), ("adicionar", Icon.ADD), ("novo", Icon.ADD), ("nova", Icon.ADD),
    ("cadastrar", Icon.ADD), ("criar", Icon.ADD),
    ("importar", Icon.IMPORT), ("exportar", Icon.DOWNLOAD),
    ("excluir", Icon.DELETE), ("remover", Icon.DELETE), ("apagar", Icon.DELETE),
    ("editar", Icon.EDIT), ("renomear", Icon.EDIT), ("alterar", Icon.EDIT),
    ("salvar", Icon.SAVE), ("buscar", Icon.SEARCH), ("pesquisar", Icon.SEARCH),
    ("atualizar", Icon.REFRESH), ("capturar", Icon.CAMERA), ("foto", Icon.CAMERA),
    ("reproduzir", Icon.PLAYBACK), ("pausar", Icon.PAUSE),
    ("ver ao vivo", Icon.LIVE), ("abrir ao vivo", Icon.LIVE), ("ao vivo", Icon.LIVE),
    ("ver gravacao", Icon.RECORD), ("gravacao", Icon.RECORD),
    ("assumir", Icon.FACE), ("marcar como tratado", Icon.CHECK), ("tratar", Icon.CHECK),
    ("procurar", Icon.FOLDER), ("escolher", Icon.FOLDER), ("abrir pasta", Icon.FOLDER),
    ("limpar", Icon.DELETE), ("filtrar", Icon.FILTER), ("entrar", Icon.LOCK),
    ("fechar", Icon.CLOSE), ("cancelar", Icon.CLOSE), ("«", Icon.PREVIOUS), ("30 s »", Icon.NEXT),
    ("quadro a quadro", Icon.NEXT), ("camera de teste", Icon.VIDEO), ("redefinir", Icon.LOCK),
]


def icon_for_text(text: str) -> str | None:
    t = _plain(text)
    for key, glyph in BUTTON_ICONS:
        if t.startswith(key) or (len(key) > 4 and key in t):
            return glyph
    return None


class ButtonIcons(QObject):
    """Põe ícone nos botões pelo texto e troca a cor do ícone ao passar o mouse."""

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Polish and isinstance(obj, QPushButton):
            self._decorate(obj)
        elif kind in (QEvent.Type.Enter, QEvent.Type.Leave) and isinstance(obj, QPushButton):
            icons = getattr(obj, "_pp_icons", None)
            if icons:
                obj.setIcon(icons[1] if kind == QEvent.Type.Enter else icons[0])
        return False

    @staticmethod
    def _decorate(b: QPushButton) -> None:
        if getattr(b, "_pp_icons", None) is not None or b.property("noIcon"):
            return
        parent = b.parentWidget()
        if parent is not None and parent.objectName() == "Segmented":
            return
        text = b.text()
        glyph = icon_for_text(text) if b.icon().isNull() else None
        if glyph is None:
            b._pp_icons = ()  # já analisado
            return
        role = b.objectName()
        if role == "Primary":
            normal, hover = ON_ACCENT, ON_ACCENT
        elif role == "Danger":
            normal, hover = DANGER, "#ff8f8f"
        else:
            normal, hover = TEXT_2, ACCENT_HOVER
        b._pp_icons = (glyph_icon(glyph, normal), glyph_icon(glyph, hover))
        if text.startswith("+ "):
            text = text[2:]
        b.setText("\u2002" + text)  # respiro entre o ícone e o texto
        b.setIcon(b._pp_icons[1] if b.underMouse() else b._pp_icons[0])


def _asset(name: str) -> str:
    return (ASSETS / name).as_posix()


def _qss() -> str:
    text_font = f'"{TEXT_FONT}", "{FALLBACK_FONT}"'
    display_font = f'"{DISPLAY_FONT}", "{FALLBACK_FONT}"'
    return f"""
* {{
    font-family: {text_font};
    font-size: 13px;
    color: {TEXT};
}}
QMainWindow {{ background: {BG}; }}
QDialog {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #1a2232, stop:1 #111723);
}}
#Page, QStackedWidget, QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QWidget:disabled {{ color: {FAINT}; }}
QToolTip {{
    background: #222b3b; color: {TEXT}; border: 1px solid {BORDER};
    border-radius: 8px; padding: 6px 9px;
}}
QLabel {{ background: transparent; }}

/* ---------- abas de trabalho (como no navegador) ---------- */
#TabStrip {{
    background: rgba(6, 10, 18, 120); border-bottom: 1px solid rgba(255, 255, 255, 16);
}}
QTabBar#WorkTabs {{ background: transparent; }}
QTabBar#WorkTabs::tab {{
    background: transparent; color: {MUTED}; font-weight: 500;
    padding: 0 8px 0 12px; height: 36px; min-width: 20px; max-width: 230px;
    margin: 0 3px 0 0; border: 1px solid transparent; border-bottom: none;
    border-top-left-radius: 11px; border-top-right-radius: 11px;
}}
QTabBar#WorkTabs::tab:hover {{ background: {GLASS}; color: {TEXT}; }}
QTabBar#WorkTabs::tab:selected {{
    color: {TEXT}; border-color: {GLASS_BORDER}; border-top: 2px solid {ACCENT};
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 30), stop:1 rgba(255, 255, 255, 12));
}}
QTabBar#WorkTabs::close-button {{
    image: url({_asset("close.svg")}); subcontrol-position: right; border-radius: 6px;
    margin: 2px;
}}
QTabBar#WorkTabs::close-button:hover {{ background: rgba(255, 107, 107, 70); }}
QTabBar#WorkTabs QToolButton {{ background: {GLASS_STRONG}; border-radius: 8px; }}
#NewTab {{
    font-family: "{ICON_FONT}"; font-size: 13px; color: {TEXT_2};
    background: transparent; border: 1px solid transparent; border-radius: 9px;
}}
#NewTab:hover {{ color: {ACCENT_HOVER}; background: {GLASS_HOVER}; border-color: {GLASS_BORDER}; }}
#Brand {{
    color: {ON_ACCENT}; font-family: {display_font}; font-weight: 800; font-size: 13px;
    border-radius: 10px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {ACCENT_HOVER}, stop:1 #e0860b);
}}
QToolButton#Avatar {{
    font-family: {display_font}; font-size: 12px; font-weight: 700; color: {TEXT};
    background: {GLASS_STRONG}; border: 1px solid {GLASS_EDGE}; border-radius: 16px;
}}
QToolButton#Avatar:hover {{ border-color: {ACCENT}; color: {ACCENT_HOVER}; }}

/* ---------- atalhos da tela inicial ---------- */
#GroupTitle {{ color: {TEXT_2}; font-family: {display_font}; font-size: 14px; font-weight: 600; }}
#Launch {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 17), stop:1 rgba(255, 255, 255, 7));
    border: 1px solid {GLASS_BORDER}; border-top-color: {GLASS_EDGE}; border-radius: 16px;
}}
#Launch:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 30), stop:1 rgba(255, 255, 255, 14));
    border-color: rgba(255, 189, 74, 120);
}}
#LaunchTitle {{ font-family: {display_font}; font-size: 15px; font-weight: 600; }}
#LaunchText {{ color: {MUTED}; font-size: 12px; }}
#LaunchBadge {{
    background: {DANGER}; color: #2a0b0b; font-size: 11px; font-weight: 700;
    border-radius: 9px; min-width: 18px; min-height: 18px; padding: 0 5px;
}}

/* ---------- tipografia ---------- */
#PageTitle {{ font-family: {display_font}; font-size: 26px; font-weight: 600; }}
#PageSubtitle {{ color: {MUTED}; font-size: 13px; }}
#SectionTitle {{ font-family: {display_font}; font-size: 15px; font-weight: 600; }}
#Muted {{ color: {MUTED}; }}
#DateLabel {{ color: {TEXT_2}; font-size: 13px; }}
#StatusLine {{ font-family: {display_font}; font-size: 17px; font-weight: 500; color: {TEXT}; }}

/* ---------- vidro ---------- */
#Card, #Glass {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(255, 255, 255, 17), stop:1 rgba(255, 255, 255, 7));
    border: 1px solid {GLASS_BORDER}; border-top-color: {GLASS_EDGE}; border-radius: 16px;
}}
#Card QListWidget, #Card QTreeView, #Glass QListWidget {{ background: transparent; border: none; }}
#Metric {{ background: transparent; border: none; }}
#MetricSep {{ background: rgba(255, 255, 255, 16); }}
#CardLabel {{ color: {MUTED}; font-size: 12px; font-weight: 500; }}
#CardValue, #ValueOk, #ValueDanger {{
    font-family: {display_font}; font-size: 28px; font-weight: 600;
}}
#ValueOk {{ color: {OK}; }}
#ValueDanger {{ color: {DANGER}; }}
#Chip {{ font-family: "{ICON_FONT}"; font-size: 15px; border-radius: 11px; }}

/* ---------- botões ---------- */
QPushButton {{
    background: {GLASS}; border: 1px solid {GLASS_BORDER}; border-top-color: {GLASS_EDGE};
    border-radius: 10px; padding: 0 14px; min-height: 32px; color: {TEXT};
}}
QPushButton:hover {{ background: {GLASS_HOVER}; border-color: rgba(255, 189, 74, 110); }}
QPushButton:pressed {{ background: rgba(255, 255, 255, 8); }}
QPushButton:focus {{ border-color: rgba(245, 165, 36, 150); }}
QPushButton:disabled {{
    color: {FAINT}; background: rgba(255, 255, 255, 5); border-color: rgba(255, 255, 255, 10);
}}
QPushButton:flat {{ background: transparent; border: none; color: {TEXT_2}; }}
QPushButton:flat:hover {{ color: {ACCENT_HOVER}; }}
QPushButton#Primary {{
    color: {ON_ACCENT}; border: 1px solid rgba(255, 214, 140, 160); font-weight: 600;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {ACCENT_HOVER}, stop:1 {ACCENT});
}}
QPushButton#Primary:hover {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #ffcb6b, stop:1 {ACCENT_HOVER});
}}
QPushButton#Primary:pressed {{ background: #e0920f; }}
QPushButton#Primary:disabled {{
    background: rgba(245, 165, 36, 40); color: rgba(255, 210, 140, 110); border-color: transparent;
}}
QPushButton#Danger {{ color: {DANGER}; }}
QPushButton#Danger:hover {{ border-color: rgba(255, 107, 107, 140); background: rgba(255, 107, 107, 22); }}
QPushButton:checked {{
    background: rgba(245, 165, 36, 40); border-color: {ACCENT}; color: {ACCENT_HOVER};
}}

QToolButton {{
    background: {GLASS}; border: 1px solid {GLASS_BORDER}; border-radius: 10px; color: {TEXT_2};
}}
QToolButton:hover {{ background: {GLASS_HOVER}; color: {ACCENT_HOVER}; border-color: rgba(255, 189, 74, 110); }}
QToolButton:pressed {{ background: rgba(245, 165, 36, 45); color: {ACCENT}; border-color: {ACCENT}; }}

/* controle segmentado (ex.: tamanhos do mosaico) */
#Segmented {{
    background: {INSET}; border: 1px solid {GLASS_BORDER}; border-radius: 12px;
}}
#Segmented QPushButton {{
    background: transparent; border: 1px solid transparent; border-radius: 9px; min-height: 26px;
    padding: 0 6px; color: {MUTED}; font-weight: 600;
}}
#Segmented QPushButton:hover {{ color: {ACCENT_HOVER}; background: {GLASS}; }}
#Segmented QPushButton:checked {{
    background: {GLASS_STRONG}; border-color: {GLASS_EDGE}; color: {ACCENT_HOVER};
}}

/* ---------- campos ---------- */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateTimeEdit, QDateEdit, QTimeEdit {{
    background: {INSET}; border: 1px solid {GLASS_BORDER}; border-radius: 10px;
    padding: 0 10px; min-height: 32px;
    selection-background-color: {ACCENT}; selection-color: {ON_ACCENT};
}}
QPlainTextEdit, QTextEdit {{
    background: {INSET}; border: 1px solid {GLASS_BORDER}; border-radius: 10px; padding: 6px 8px;
    selection-background-color: {ACCENT}; selection-color: {ON_ACCENT};
}}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover, QDateTimeEdit:hover, QPlainTextEdit:hover {{
    border-color: rgba(255, 255, 255, 40);
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QDateTimeEdit:focus,
QPlainTextEdit:focus, QTextEdit:focus {{
    border-color: {ACCENT}; background: rgba(6, 10, 18, 150);
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ background: rgba(6, 10, 18, 60); }}
QComboBox::drop-down, QDateTimeEdit::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow, QDateTimeEdit::down-arrow {{ image: url({_asset("chevron_down.svg")}); }}
QComboBox QAbstractItemView {{
    background: #1d2534; border: 1px solid {BORDER}; border-radius: 10px; padding: 4px;
    outline: none; selection-background-color: {SURFACE_3}; selection-color: {TEXT};
}}
QAbstractSpinBox {{ padding-left: 10px; padding-right: 4px; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button,
QDoubleSpinBox::down-button {{ border: none; width: 20px; background: transparent; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({_asset("chevron_up.svg")}); }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({_asset("chevron_down.svg")}); }}

QCheckBox, QRadioButton {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 16px; height: 16px; border: 1px solid rgba(255, 255, 255, 45); background: {INSET};
}}
QCheckBox::indicator {{ border-radius: 5px; }}
QRadioButton::indicator {{ border-radius: 9px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{ border-color: {ACCENT_HOVER}; }}
QCheckBox::indicator:checked {{
    background: {ACCENT}; border-color: {ACCENT}; image: url({_asset("check.svg")});
}}
QRadioButton::indicator:checked {{ background: {ACCENT}; border: 4px solid #2a3344; }}

QSlider::groove:horizontal {{ height: 4px; background: rgba(255, 255, 255, 26); border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:horizontal {{
    width: 14px; height: 14px; margin: -6px 0; border-radius: 8px;
    background: {TEXT}; border: 1px solid rgba(0, 0, 0, 60);
}}
QSlider::handle:horizontal:hover {{ background: {ACCENT_HOVER}; }}

QProgressBar {{
    background: rgba(255, 255, 255, 18); border: none; border-radius: 4px; height: 8px;
    text-align: center; color: transparent;
}}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}

QGroupBox {{
    border: 1px solid {GLASS_BORDER}; border-top-color: {GLASS_EDGE}; border-radius: 14px;
    margin-top: 14px; padding-top: 10px; background: {GLASS};
}}
QGroupBox::title {{
    subcontrol-origin: margin; left: 14px; padding: 0 6px; color: {TEXT_2}; font-weight: 600;
}}

/* ---------- listas, árvores e tabelas ---------- */
QTreeView, QTableView, QListWidget, QListView {{
    background: rgba(255, 255, 255, 9); border: 1px solid {GLASS_BORDER};
    border-top-color: {GLASS_EDGE}; border-radius: 14px;
    alternate-background-color: rgba(255, 255, 255, 6); outline: none;
    gridline-color: transparent;
    selection-background-color: rgba(245, 165, 36, 45); selection-color: {TEXT};
}}
QTreeView::item, QListWidget::item, QListView::item {{
    padding: 6px 6px; border-radius: 8px; margin: 1px 4px;
}}
QTableView::item {{ padding: 6px 8px; border-bottom: 1px solid rgba(255, 255, 255, 10); }}
QTreeView::item:hover, QListWidget::item:hover, QListView::item:hover, QTableView::item:hover {{
    background: rgba(255, 255, 255, 16);
}}
QTreeView::item:selected, QTableView::item:selected, QListWidget::item:selected,
QListView::item:selected {{
    background: rgba(245, 165, 36, 45); color: {TEXT};
}}
QTreeView::branch, QTreeView::branch:selected, QTreeView::branch:hover {{ background: transparent; }}
QTreeView::branch:has-children:closed {{ image: url({_asset("branch_closed.svg")}); }}
QTreeView::branch:has-children:open {{ image: url({_asset("branch_open.svg")}); }}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{
    background: transparent; color: {MUTED}; border: none;
    border-bottom: 1px solid rgba(255, 255, 255, 22);
    padding: 9px 8px; font-size: 12px; font-weight: 600;
}}
QTableCornerButton::section {{ background: transparent; border: none; }}

/* ---------- abas ---------- */
QTabWidget::pane {{ border: none; border-top: 1px solid rgba(255, 255, 255, 16); top: -1px; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{
    background: transparent; color: {MUTED}; padding: 9px 16px; margin-right: 2px;
    border: none; border-bottom: 2px solid transparent; font-weight: 600;
}}
QTabBar::tab:hover {{ color: {ACCENT_HOVER}; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}

/* ---------- barras de rolagem ---------- */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: rgba(255, 255, 255, 34); border-radius: 3px; min-height: 30px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: rgba(255, 255, 255, 34); border-radius: 3px; min-width: 30px; }}
QScrollBar::handle:hover {{ background: rgba(255, 189, 74, 140); }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---------- menus, barras e divisórias ---------- */
QMenu {{
    background: #1d2534; border: 1px solid {BORDER}; border-radius: 12px; padding: 6px;
}}
QMenu::item {{ padding: 7px 18px; border-radius: 7px; }}
QMenu::item:selected {{ background: {SURFACE_3}; color: {ACCENT_HOVER}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 6px; }}

QStatusBar {{
    background: rgba(255, 255, 255, 6); border-top: 1px solid rgba(255, 255, 255, 14);
    color: {MUTED};
}}
QStatusBar QLabel {{ color: {MUTED}; font-size: 12px; padding: 0 8px; }}
QStatusBar::item {{ border: none; }}
QSplitter::handle {{ background: rgba(255, 255, 255, 12); }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
QSplitter::handle:hover {{ background: {ACCENT}; }}

QCalendarWidget QWidget {{ alternate-background-color: rgba(255, 255, 255, 8); }}
QCalendarWidget QAbstractItemView {{
    background: transparent; selection-background-color: {ACCENT}; selection-color: {ON_ACCENT};
    border-radius: 0;
}}
QCalendarWidget QTableView {{ border: none; border-radius: 0; }}
QCalendarWidget QTableView::item {{ padding: 0; margin: 0; border: none; border-radius: 6px; }}
QCalendarWidget QToolButton {{ border: none; background: transparent; padding: 4px 8px; }}
QCalendarWidget QToolButton:hover {{ color: {ACCENT_HOVER}; }}
#qt_calendar_navigationbar {{ background: rgba(255, 255, 255, 10); border-radius: 10px; }}

/* ---------- vídeo ---------- */
#Tile {{
    background: {VIDEO_BG}; border: 1px solid rgba(255, 255, 255, 16); border-radius: 10px;
}}
#Tile[selected="true"] {{ border: 1px solid {ACCENT}; }}
#TileBar {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 rgba(10, 14, 22, 235), stop:1 rgba(10, 14, 22, 150));
    border-top-left-radius: 10px; border-top-right-radius: 10px;
}}
#TileTitle {{ font-size: 12px; font-weight: 600; }}
#TileStatus {{
    color: {ACCENT_HOVER}; font-size: 10px; font-weight: 700; padding: 1px 5px;
    border: 1px solid rgba(245, 165, 36, 100); border-radius: 5px;
}}
#TileBar QToolButton {{
    font-family: "{ICON_FONT}"; font-size: 12px; color: {TEXT_2};
    border: none; border-radius: 6px; padding: 3px; background: transparent;
}}
#TileBar QToolButton:hover {{ color: {ACCENT_HOVER}; background: rgba(255, 255, 255, 26); }}

/* ---------- busca rápida e entrada ---------- */
#Palette {{
    background: #1b2332; border: 1px solid {BORDER}; border-top-color: #3a4558;
    border-radius: 16px;
}}
#Palette QLineEdit {{ font-size: 16px; min-height: 42px; border-radius: 12px; }}
#Palette QListWidget {{ background: transparent; border: none; }}
#Login {{ background: transparent; }}
#Login QLineEdit {{ min-height: 40px; font-size: 14px; }}
#Login QPushButton#Primary {{ min-height: 42px; font-size: 14px; }}
#LoginError {{ color: {DANGER}; }}
"""


_button_icons: ButtonIcons | None = None


def apply(app: QApplication) -> None:
    global ICON_FONT, _button_icons
    families = set(QFontDatabase.families())
    if "Segoe Fluent Icons" in families:  # Windows 11: mesmos códigos, desenho mais moderno
        ICON_FONT = "Segoe Fluent Icons"
    app.setStyle("Fusion")
    font = QFont(TEXT_FONT if TEXT_FONT in families else FALLBACK_FONT)
    font.setPixelSize(13)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(BG))
    pal.setColor(QPalette.ColorRole.Base, QColor(SURFACE))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(SURFACE_2))
    pal.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Button, QColor(SURFACE_2))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(ON_ACCENT))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(MUTED))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#222b3b"))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    app.setPalette(pal)
    app.setStyleSheet(_qss())
    if _button_icons is None:
        _button_icons = ButtonIcons(app)
        app.installEventFilter(_button_icons)
