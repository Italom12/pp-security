"""Tela de entrada e criação do usuário mestre (primeiro acesso)."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout,
)

from . import theme
from .. import __version__
from ..config import APP_NAME
from ..core import auth
from ..core.db import session


def _password_field() -> QLineEdit:
    e = QLineEdit()
    e.setEchoMode(QLineEdit.EchoMode.Password)
    return e


class _Base(QDialog):
    def __init__(self, subtitle: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)
        self.setObjectName("Login")
        self.setFixedWidth(420)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(40, 36, 40, 28)
        self.lay.setSpacing(10)
        mark = QLabel("PP")
        mark.setObjectName("Brand")
        mark.setFixedSize(52, 52)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setStyleSheet("font-size: 18px; border-radius: 14px;")
        brand = QLabel(APP_NAME)
        brand.setObjectName("PageTitle")
        brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub = QLabel(subtitle)
        sub.setObjectName("Muted")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setWordWrap(True)
        self.lay.addWidget(mark, 0, Qt.AlignmentFlag.AlignHCenter)
        self.lay.addSpacing(6)
        self.lay.addWidget(brand)
        self.lay.addWidget(sub)
        self.lay.addSpacing(14)
        self.form = QFormLayout()
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        self.form.setVerticalSpacing(6)
        self.lay.addLayout(self.form)
        self.error = QLabel()
        self.error.setObjectName("LoginError")
        self.error.setWordWrap(True)
        self.lay.addWidget(self.error)
        self.ok = QPushButton()
        self.ok.setObjectName("Primary")
        self.ok.setDefault(True)
        self.lay.addWidget(self.ok)
        self.lay.addSpacing(8)
        version = QLabel(f"versão {__version__}")
        version.setObjectName("Muted")
        version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lay.addWidget(version)


    def paintEvent(self, event) -> None:
        p = QPainter(self)
        theme.paint_backdrop(p, self.rect(), glow=1.3)
        p.end()


class FirstAdminDialog(_Base):
    """Primeiro acesso: cria o usuário mestre (perfil Supervisão)."""

    def __init__(self, parent=None):
        super().__init__("Primeiro acesso: crie o usuário mestre. Ele é da supervisão e pode "
                         "fazer tudo, inclusive cadastrar os outros usuários.", parent)
        self.username = QLineEdit("admin")
        self.username.setPlaceholderText("ex.: admin")
        self.name = QLineEdit()
        self.name.setPlaceholderText("ex.: Maria da Silva")
        self.pw1 = _password_field()
        self.pw2 = _password_field()
        user_hint = QLabel("É o que você vai digitar para entrar. Use uma palavra curta, sem "
                           "espaços. Maiúsculas e minúsculas não fazem diferença.")
        user_hint.setObjectName("Muted")
        user_hint.setWordWrap(True)
        name_hint = QLabel("Só aparece na tela e nos registros. Não serve para entrar.")
        name_hint.setObjectName("Muted")
        name_hint.setWordWrap(True)
        self.form.addRow("Nome de usuário (para entrar)", self.username)
        self.form.addRow(user_hint)
        self.form.addRow("Nome completo (opcional)", self.name)
        self.form.addRow(name_hint)
        self.form.addRow("Senha", self.pw1)
        self.form.addRow("Confirmar senha", self.pw2)
        self.ok.setText("Criar usuário mestre e entrar")
        self.ok.clicked.connect(lambda: self._create())

    def _create(self) -> None:
        username = self.username.text().strip()
        if not username:
            self.error.setText("Informe o nome de usuário.")
            return
        if " " in username:
            self.error.setText("O nome de usuário não pode ter espaços. Coloque o nome completo "
                               "no campo de baixo.")
            return
        if self.pw1.text() != self.pw2.text():
            self.error.setText("As senhas não conferem.")
            return
        problem = auth.password_problem(self.pw1.text())
        if problem:
            self.error.setText(problem)
            return
        user = auth.create_user(username, self.pw1.text(), auth.ROLE_SUPERVISOR,
                                self.name.text())
        auth.set_current(user)
        auth.audit("Usuário mestre criado", f"{user.username} ({user.role})")
        QMessageBox.information(self, "Usuário mestre criado",
                                f"Para entrar, use o nome de usuário \"{user.username}\" "
                                "e a senha que você definiu.")
        self.accept()


class LoginDialog(_Base):
    def __init__(self, parent=None):
        super().__init__("Entre com seu nome de usuário e senha.", parent)
        self.username = QLineEdit()
        self.username.setPlaceholderText("Nome de usuário (não o nome completo)")
        self.password = _password_field()
        self.form.addRow("Nome de usuário", self.username)
        self.form.addRow("Senha", self.password)
        self.ok.setText("Entrar")
        self.ok.clicked.connect(lambda: self._login())
        self.password.returnPressed.connect(lambda: self._login())
        self.username.setFocus()

    def _login(self) -> None:
        user, reason = auth.login(self.username.text(), self.password.text())
        if user is None:
            self.error.setText(reason)
            self.password.clear()
            return
        if user.must_change and not ChangePasswordDialog(user, self).exec():
            auth.set_current(None)
            return
        self.accept()


class ChangePasswordDialog(_Base):
    def __init__(self, user, parent=None):
        super().__init__(f"Defina uma nova senha para '{user.username}'.", parent)
        self.user = user
        self.pw1 = _password_field()
        self.pw2 = _password_field()
        self.form.addRow("Nova senha", self.pw1)
        self.form.addRow("Confirmar", self.pw2)
        self.ok.setText("Salvar senha")
        self.ok.clicked.connect(lambda: self._save())

    def _save(self) -> None:
        if self.pw1.text() != self.pw2.text():
            self.error.setText("As senhas não conferem.")
            return
        problem = auth.password_problem(self.pw1.text())
        if problem:
            self.error.setText(problem)
            return
        self.user.password_hash = auth.hash_password(self.pw1.text())
        self.user.must_change = False
        session().commit()
        auth.audit("Senha alterada", self.user.username)
        self.accept()


def ask_login() -> bool:
    """Mostra o primeiro acesso ou o login. Devolve False se o usuário desistir."""
    dlg = LoginDialog() if auth.has_users() else FirstAdminDialog()
    ok = bool(dlg.exec())
    dlg.deleteLater()
    if not ok and auth.current() is None:
        return False
    return auth.current() is not None


def confirm_logout(parent) -> bool:
    return QMessageBox.question(parent, "Sair", "Trocar de usuário?") == QMessageBox.StandardButton.Yes
