"""Autorização da supervisão: o operacional pede a senha de um supervisor para ações sensíveis.

A senha é conferida sem trocar o usuário logado; o registro fica no nome do operador.
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

from ..core import auth
from . import theme
from .theme import Icon
from .widgets import icon_chip


def is_supervisor(user=None) -> bool:
    """O usuário (ou o logado, se None) é da supervisão? Sem ninguém logado vale como sim."""
    if user is None:
        return auth.current_role() == auth.ROLE_SUPERVISOR
    return auth.is_supervisor_role(user.role)


def check_credentials(username: str, password: str) -> tuple[str | None, str]:
    """Confere a senha de um supervisor. Devolve (usuário do supervisor, "") ou (None, motivo).
    Usa o mesmo bloqueio por tentativas do login, mas não muda quem está logado."""
    if not username.strip() or not password:
        return None, "Informe o usuário e a senha do supervisor."
    user, reason = auth.verify(username, password)
    if user is None:
        auth.audit("Autorização recusada", f"usuário '{username.strip().lower()}': {reason}")
        return None, reason
    if not is_supervisor(user):
        auth.audit("Autorização recusada", f"'{user.username}' não é da supervisão")
        return None, "Este usuário não é da supervisão. Peça a um supervisor."
    return user.username, ""


def _reason_text(action: str) -> str:
    verb = action[:1].lower() + action[1:] if action else "continuar"
    return f"Para {verb} é preciso a senha da supervisão."


class SupervisorDialog(QDialog):
    """Pede usuário e senha de um supervisor. `supervisor` fica com o usuário que autorizou."""

    def __init__(self, action: str, parent=None, *, title: str = "Autorização da supervisão",
                 reason: str = "", button: str = "Autorizar"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setObjectName("Login")
        self.setModal(True)
        self.setFixedWidth(420)
        self.action = action
        self.supervisor: str | None = None

        lock = icon_chip(Icon.LOCK, theme.ACCENT, 56)
        lock.setStyleSheet(lock.styleSheet() + "font-size: 24px; border-radius: 16px;")
        head = QLabel(title)
        head.setObjectName("PageTitle")
        head.setStyleSheet("font-size: 21px;")
        head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.reason = QLabel(reason or _reason_text(action))
        self.reason.setObjectName("Muted")
        self.reason.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.reason.setWordWrap(True)

        self.username = QLineEdit()
        self.username.setPlaceholderText("Nome de usuário do supervisor")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("Senha")
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setVerticalSpacing(6)
        form.addRow("Usuário da supervisão", self.username)
        form.addRow("Senha", self.password)
        self.error = QLabel()
        self.error.setObjectName("LoginError")
        self.error.setWordWrap(True)
        self.error.hide()

        cancel = QPushButton("Cancelar")
        cancel.setProperty("noIcon", True)
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton(button)
        self.ok.setObjectName("Primary")
        self.ok.setDefault(True)
        self.ok.clicked.connect(lambda: self.submit())
        self.password.returnPressed.connect(lambda: self.submit())
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addWidget(cancel, 1)
        buttons.addWidget(self.ok, 1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(36, 32, 36, 26)
        lay.setSpacing(10)
        lay.addWidget(lock, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(4)
        lay.addWidget(head)
        lay.addWidget(self.reason)
        lay.addSpacing(10)
        lay.addLayout(form)
        lay.addWidget(self.error)
        lay.addSpacing(6)
        lay.addLayout(buttons)
        self.username.setFocus()

    def check_credentials(self, username: str, password: str) -> bool:
        """Confere sem abrir a janela (usado por submit e nos testes)."""
        self.supervisor, reason = check_credentials(username, password)
        self.error.setText(reason)
        self.error.setVisible(bool(reason))
        return self.supervisor is not None

    def submit(self) -> None:
        if self.check_credentials(self.username.text(), self.password.text()):
            self.accept()
        else:
            self.password.clear()
            self.password.setFocus()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        theme.paint_backdrop(p, self.rect(), glow=1.2)
        p.end()


def ask_supervisor(parent, action: str, **kwargs) -> str | None:
    """Abre a janela e devolve o usuário do supervisor que autorizou, ou None."""
    dlg = SupervisorDialog(action, parent, **kwargs)
    try:
        return dlg.supervisor if dlg.exec() else None
    finally:
        dlg.deleteLater()


def require_supervisor(parent, action: str) -> bool:
    """True de imediato para a supervisão; o operacional precisa da senha de um supervisor."""
    if is_supervisor():
        return True
    supervisor = ask_supervisor(parent, action)
    if supervisor is None:
        return False
    auth.audit("Autorizado pela supervisão", f"{action} — por {supervisor}")
    return True
