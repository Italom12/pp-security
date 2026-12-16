"""Diálogo e lista de grupos (usado por faces e por veículos)."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLineEdit,
    QPushButton,
)

from ..core.db import PRIORITIES


class GroupDialog(QDialog):
    def __init__(self, title: str, group=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.name = QLineEdit(group.name if group else "")
        self.color = group.color if group else "#f2a33a"
        self.color_btn = QPushButton()
        self.color_btn.clicked.connect(lambda: self._pick_color())
        self._paint_color()
        self.alarm = QCheckBox("Gerar alarme quando aparecer")
        self.alarm.setChecked(group.alarm if group else True)
        self.priority = QComboBox()
        self.priority.addItems(PRIORITIES)
        self.priority.setCurrentText(group.priority if group else "Média")
        form = QFormLayout(self)
        form.addRow("Nome", self.name)
        form.addRow("Cor", self.color_btn)
        form.addRow("", self.alarm)
        form.addRow("Prioridade do alarme", self.priority)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Salvar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _paint_color(self) -> None:
        self.color_btn.setText(self.color)
        self.color_btn.setStyleSheet(f"background: {self.color}; color: #111;")

    def _pick_color(self) -> None:
        c = QColorDialog.getColor(QColor(self.color), self, "Cor do grupo")
        if c.isValid():
            self.color = c.name()
            self._paint_color()

    def apply_to(self, group) -> bool:
        name = self.name.text().strip()
        if not name:
            return False
        group.name, group.color = name, self.color
        group.alarm, group.priority = self.alarm.isChecked(), self.priority.currentText()
        return True


def color_item_foreground(item, color: str) -> None:
    item.setForeground(QColor(color))
    item.setData(Qt.ItemDataRole.DecorationRole, QColor(color))
