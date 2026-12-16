"""Tela de licença: código do computador, uso x limites e instalação de arquivos de licença."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QMessageBox, QProgressBar, QPushButton, QStackedWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core import auth
from ..licensing import license
from . import theme
from .widgets import AppState, icon_chip, page_header

COPY_GLYPH = "\ue8c8"
SHIELD_GLYPH = "\ue83d"
COLS = ["Licença", "Cliente", "Emitida em", "Câmeras", "Facial", "Placas", "Perímetro",
        "Observação"]
# (campo em Limits, rótulo, ícone, cor)
ITEMS = [
    ("cameras", "Câmeras", theme.Icon.CAMERA, theme.INFO),
    ("face", "Reconhecimento facial", theme.Icon.FACE, theme.ACCENT),
    ("plate", "Leitura de placas", theme.Icon.CAR, theme.OK),
    ("perimeter", "Perímetro", theme.Icon.PERIMETER, theme.DANGER),
]


def _br_date(iso: str) -> str:
    parts = iso.split("-")
    return "/".join(reversed(parts)) if len(parts) == 3 else iso


def _card() -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("Card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(22, 18, 22, 20)
    lay.setSpacing(10)
    return card, lay


def _title(text: str) -> QLabel:
    t = QLabel(text)
    t.setObjectName("SectionTitle")
    return t


def _muted(text: str) -> QLabel:
    m = QLabel(text)
    m.setObjectName("Muted")
    m.setWordWrap(True)
    return m


class LicensePage(QWidget):
    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state

        # --- Código do computador
        code_card, code_lay = _card()
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(icon_chip(theme.Icon.LOCK, theme.ACCENT, 38))
        head.addWidget(_title("Código deste computador"), 1)
        code_lay.addLayout(head)
        self.code = QLabel(license.current_machine())
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code.setStyleSheet(
            f"font-family: 'Cascadia Mono', Consolas, monospace; font-size: 26px; "
            f"font-weight: 600; letter-spacing: 2px; color: {theme.TEXT}; padding: 6px 0;")
        code_lay.addWidget(self.code)
        copy = QPushButton(" Copiar código")
        copy.setIcon(theme.glyph_icon(COPY_GLYPH, theme.TEXT_2))
        copy.clicked.connect(self._copy)
        self.copied = _muted("")
        code_lay.addLayout(self._hrow(copy, self.copied))
        code_lay.addWidget(_muted("A licença fica presa a este código. Se trocar o computador "
                                  "ou formatar o disco, peça ao fornecedor uma nova licença."))
        code_lay.addStretch(1)

        # --- Situação
        mode_card, mode_lay = _card()
        head = QHBoxLayout()
        head.setSpacing(12)
        self.mode_chip = QStackedWidget()
        self.mode_chip.setFixedSize(38, 38)
        self.mode_chip.addWidget(icon_chip(SHIELD_GLYPH, theme.ACCENT, 38))
        self.mode_chip.addWidget(icon_chip(theme.Icon.CHECK, theme.OK, 38))
        head.addWidget(self.mode_chip)
        head.addWidget(_title("Situação"), 1)
        mode_lay.addLayout(head)
        self.mode = QLabel()
        self.mode.setWordWrap(True)
        mode_lay.addWidget(self.mode)
        self.mode_detail = _muted("")
        mode_lay.addWidget(self.mode_detail)
        install = QPushButton(" Instalar licença…")
        install.setObjectName("Primary")
        install.setIcon(theme.glyph_icon(theme.Icon.IMPORT, theme.ON_ACCENT))
        install.clicked.connect(self._install)
        mode_lay.addLayout(self._hrow(install))
        mode_lay.addStretch(1)

        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(code_card, 1)
        top.addWidget(mode_card, 1)

        # --- Uso x limites
        use_card, use_lay = _card()
        use_lay.addWidget(_title("Uso da licença"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        grid.setColumnStretch(2, 1)
        self.bars: dict[str, tuple[QProgressBar, QLabel]] = {}
        for r, (field, label, glyph, color) in enumerate(ITEMS):
            grid.setRowMinimumHeight(r, 34)
            grid.addWidget(icon_chip(glyph, color, 32), r, 0)
            name = QLabel(label)
            name.setMinimumWidth(170)
            grid.addWidget(name, r, 1)
            bar = QProgressBar()
            bar.setTextVisible(False)
            bar.setFixedHeight(8)
            grid.addWidget(bar, r, 2)
            value = QLabel()
            value.setMinimumWidth(110)
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(value, r, 3)
            self.bars[field] = (bar, value)
        use_lay.addLayout(grid)
        use_lay.addWidget(_muted("Câmeras contam todos os canais cadastrados. Contagem de pessoas, "
                                 "mapa de calor e busca por cor não têm limite."))

        # --- Licenças instaladas
        list_card, list_lay = _card()
        list_lay.addWidget(_title("Licenças instaladas"))
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.empty = _muted("Nenhuma licença instalada. O programa está em modo de demonstração. "
                            "Clique em \"Instalar licença…\" e escolha o arquivo .ppslic recebido "
                            "do fornecedor.")
        list_lay.addWidget(self.table, 1)
        list_lay.addWidget(self.empty)
        list_lay.addWidget(_muted(
            "Para liberar mais câmeras ou inteligências, envie o código deste computador ao "
            "fornecedor junto com as quantidades desejadas. Você receberá um novo arquivo de "
            "licença; instale-o aqui. As licenças se somam e não expiram."))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)
        lay.addWidget(page_header("Licença", "Câmeras e inteligências liberadas neste computador."))
        lay.addLayout(top)
        lay.addWidget(use_card)
        lay.addWidget(list_card, 1)

        state.devices_changed.connect(self.refresh)
        self.refresh()

    @staticmethod
    def _hrow(*widgets) -> QHBoxLayout:
        h = QHBoxLayout()
        h.setSpacing(12)
        for w in widgets:
            h.addWidget(w)
        h.addStretch(1)
        return h

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.refresh()

    def refresh(self) -> None:
        lim = license.limits()
        use = license.usage()
        if license.SEM_LICENCA:
            self.mode_chip.setCurrentIndex(1)
            self.mode.setText("Edição sem licença")
            self.mode.setStyleSheet(f"font-size: 20px; font-weight: 600; color: {theme.OK};")
            self.mode_detail.setText("Tudo liberado: câmeras e inteligências sem limite.")
        elif lim.demo:
            self.mode_chip.setCurrentIndex(0)
            self.mode.setText("Demonstração")
            self.mode.setStyleSheet(f"font-size: 20px; font-weight: 600; color: {theme.ACCENT};")
            self.mode_detail.setText(
                f"Sem licença instalada, o programa libera {lim.cameras} câmeras, {lim.face} com "
                f"reconhecimento facial, {lim.plate} com leitura de placas e {lim.perimeter} com "
                f"perímetro.")
        else:
            self.mode_chip.setCurrentIndex(1)
            self.mode.setText(f"Licenciado para {license.customer_name() or 'este computador'}")
            self.mode.setStyleSheet(f"font-size: 20px; font-weight: 600; color: {theme.OK};")
            n = len(license.installed())
            self.mode_detail.setText(
                "1 licença instalada. Licença vitalícia, sem data de expiração." if n == 1 else
                f"{n} licenças instaladas, somadas. Licenças vitalícias, sem data de expiração.")

        for field, _label, _glyph, color in ITEMS:
            bar, value = self.bars[field]
            used, total = getattr(use, field), getattr(lim, field)
            bar.setRange(0, max(1, total))
            bar.setValue(min(used, max(1, total)))
            full = total > 0 and used >= total
            chunk = theme.DANGER if used > total else (theme.ACCENT if full else color)
            bar.setStyleSheet(f"QProgressBar::chunk {{ background: {chunk}; border-radius: 4px; }}")
            value.setText(f"{used} em uso, sem limite" if license.SEM_LICENCA
                          else f"{used} de {total} em uso")
            value.setStyleSheet(f"color: {theme.DANGER if used > total else theme.TEXT_2};")

        lics = license.installed()
        self.table.setRowCount(len(lics))
        for r, lic in enumerate(lics):
            values = [lic.id, lic.customer, _br_date(lic.issued), lic.cameras, lic.face,
                      lic.plate, lic.perimeter, lic.note]
            for c, v in enumerate(values):
                item = QTableWidgetItem(str(v))
                if 3 <= c <= 6:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(r, c, item)
        self.table.setVisible(bool(lics))
        self.empty.setVisible(not lics)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.code.text())
        self.copied.setText("Código copiado.")

    def _install(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Arquivo de licença", "",
                                              "Licença do PP Security (*.ppslic);;"
                                              "Todos os arquivos (*)")
        if not path:
            return
        try:
            lic = license.install(path)
        except ValueError as e:
            QMessageBox.warning(self, "Licença não instalada", str(e))
            return
        auth.audit("Licença instalada", lic.id)
        self.refresh()
        self.state.message.emit(f"Licença {lic.id} instalada.")
        QMessageBox.information(
            self, "Licença instalada",
            f"Licença {lic.id} instalada para {lic.customer or 'este computador'}: "
            f"{lic.cameras} câmeras, {lic.face} com reconhecimento facial, {lic.plate} com "
            f"leitura de placas e {lic.perimeter} com perímetro.")
