"""Usuários e registro de operações (somente a supervisão, dentro da Configuração)."""
from datetime import datetime, timedelta

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateTimeEdit, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
    QTabWidget, QVBoxLayout, QWidget,
)
from sqlalchemy import select

from ..core import auth
from ..core.db import AuditLog, User, session
from . import theme
from .widgets import AppState, page_header


class UserDialog(QDialog):
    def __init__(self, user: User | None = None, parent=None):
        super().__init__(parent)
        self.user = user
        self.setWindowTitle("Editar usuário" if user else "Novo usuário")
        self.username = QLineEdit(user.username if user else "")
        self.username.setEnabled(user is None)
        self.name = QLineEdit(user.full_name if user else "")
        self.role = QComboBox()
        self.role.addItems(auth.ROLES)
        self.role.setCurrentText(auth.normalize_role(user.role) if user else auth.ROLE_OPERATOR)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("deixe em branco para manter" if user else "")
        self.must_change = QCheckBox("Exigir troca de senha no próximo acesso")
        self.must_change.setChecked(user.must_change if user else True)
        self.active = QCheckBox("Usuário ativo")
        self.active.setChecked(user.active if user else True)
        roles_help = QLabel("Supervisão: faz tudo, inclusive a configuração. Operacional: ao vivo, "
                            "reprodução, eventos, IA, mapas e relatórios; cadastra faces e veículos "
                            "e cria pastas de câmeras. Não entra na configuração e, para exportar "
                            "imagem ou vídeo, precisa da senha de um supervisor.")
        roles_help.setObjectName("Muted")
        roles_help.setWordWrap(True)
        form = QFormLayout(self)
        user_hint = QLabel("O nome de usuário é o que se digita para entrar (sem espaços). "
                           "O nome completo só aparece na tela.")
        user_hint.setObjectName("Muted")
        user_hint.setWordWrap(True)
        form.addRow("Nome de usuário*", self.username)
        form.addRow("", user_hint)
        form.addRow("Nome completo", self.name)
        form.addRow("Perfil", self.role)
        form.addRow("", roles_help)
        form.addRow("Senha", self.password)
        form.addRow("", self.must_change)
        form.addRow("", self.active)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Salvar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(lambda: self._save())
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _save(self) -> None:
        username = self.username.text().strip().lower()
        pw = self.password.text()
        if not username:
            QMessageBox.warning(self, "Usuário", "Informe o nome de usuário.")
            return
        if " " in username:
            QMessageBox.warning(self, "Usuário", "O nome de usuário não pode ter espaços. "
                                                 "Coloque o nome completo no campo de baixo.")
            return
        if self.user is None or pw:
            problem = auth.password_problem(pw)
            if problem:
                QMessageBox.warning(self, "Senha", problem)
                return
        if self.user is None:
            if auth.find_user(username) is not None:
                QMessageBox.warning(self, "Usuário", "Este usuário já existe.")
                return
            self.user = auth.create_user(username, pw, self.role.currentText(), self.name.text(),
                                         self.must_change.isChecked())
            auth.audit("Usuário criado", f"{username} ({self.role.currentText()})")
        else:
            demoting_self = (self.user is auth.current()
                             and self.role.currentText() != auth.ROLE_SUPERVISOR)
            if demoting_self or (self.user is auth.current() and not self.active.isChecked()):
                QMessageBox.warning(self, "Usuário", "Você não pode tirar o seu próprio acesso "
                                                     "de supervisão.")
                return
            self.user.full_name = self.name.text().strip()
            self.user.role = self.role.currentText()
            self.user.must_change = self.must_change.isChecked()
            self.user.active = self.active.isChecked()
            if pw:
                self.user.password_hash = auth.hash_password(pw)
                self.user.locked_until = None
            session().commit()
            auth.audit("Usuário alterado", f"{self.user.username} ({self.user.role})")
        self.accept()


class UsersPage(QWidget):
    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        tabs = QTabWidget()
        tabs.addTab(self._users_tab(), "Usuários")
        tabs.addTab(self._audit_tab(), "Registro de operações")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.addWidget(page_header("Usuários e permissões", "Quem pode entrar no sistema e o que "
                                                           "cada um fez."))
        lay.addWidget(tabs, 1)

    def _users_tab(self) -> QWidget:
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Usuário", "Nome", "Perfil", "Situação",
                                              "Último acesso", "Criado em"])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(lambda *_: self._edit())
        add = QPushButton("+ Novo usuário")
        add.setObjectName("Primary")
        add.clicked.connect(lambda: self._open(None))
        edit = QPushButton("Editar / redefinir senha")
        edit.clicked.connect(lambda: self._edit())
        bar = QHBoxLayout()
        bar.addWidget(add)
        bar.addWidget(edit)
        bar.addStretch(1)
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addLayout(bar)
        lay.addWidget(self.table, 1)
        self.reload()
        return w

    def reload(self) -> None:
        auth.migrate_roles()
        users = list(session().scalars(select(User).order_by(User.username)))
        self.table.setRowCount(len(users))
        now = datetime.now()
        for r, u in enumerate(users):
            if not u.active:
                status = "Desativado"
            elif u.locked_until and u.locked_until > now:
                status = "Bloqueado (tentativas)"
            else:
                status = "Ativo"
            values = [u.username, u.full_name, auth.normalize_role(u.role), status,
                      f"{u.last_login:%d/%m/%Y %H:%M}" if u.last_login else "—",
                      f"{u.created_at:%d/%m/%Y}"]
            for c, v in enumerate(values):
                item = QTableWidgetItem(v)
                item.setData(Qt.ItemDataRole.UserRole, u.id)
                if c == 3 and status != "Ativo":
                    item.setForeground(QColor(theme.DANGER))
                self.table.setItem(r, c, item)

    def _edit(self) -> None:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        if item:
            self._open(session().get(User, item.data(Qt.ItemDataRole.UserRole)))

    def _open(self, user) -> None:
        dlg = UserDialog(user, self)
        if dlg.exec():
            self.reload()
        else:
            session().rollback()
        dlg.deleteLater()

    def _audit_tab(self) -> QWidget:
        self.a_start = QDateTimeEdit(QDateTime(datetime.now() - timedelta(days=7)))
        self.a_end = QDateTimeEdit(QDateTime(datetime.now() + timedelta(minutes=1)))
        for e in (self.a_start, self.a_end):
            e.setDisplayFormat("dd/MM/yyyy HH:mm")
            e.setCalendarPopup(True)
        self.a_text = QLineEdit()
        self.a_text.setPlaceholderText("Usuário ou ação…")
        search = QPushButton("Buscar")
        search.clicked.connect(lambda: self._search_audit())
        bar = QHBoxLayout()
        for w_ in (QLabel("de"), self.a_start, QLabel("até"), self.a_end, self.a_text, search):
            bar.addWidget(w_)
        bar.addStretch(1)
        self.audit = QTableWidget(0, 4)
        self.audit.setHorizontalHeaderLabels(["Data e hora", "Usuário", "Ação", "Detalhe"])
        self.audit.verticalHeader().hide()
        self.audit.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.audit.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.audit.horizontalHeader().setStretchLastSection(True)
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addLayout(bar)
        lay.addWidget(self.audit, 1)
        return w

    def _search_audit(self) -> None:
        q = select(AuditLog).where(AuditLog.created_at >= self.a_start.dateTime().toPython(),
                                   AuditLog.created_at <= self.a_end.dateTime().toPython())
        text = self.a_text.text().strip().lower()
        rows = [a for a in session().scalars(q.order_by(AuditLog.created_at.desc()).limit(5000))
                if not text or text in a.username.lower() or text in a.action.lower()]
        self.audit.setRowCount(len(rows))
        for r, a in enumerate(rows):
            for c, v in enumerate([f"{a.created_at:%d/%m/%Y %H:%M:%S}", a.username, a.action, a.detail]):
                self.audit.setItem(r, c, QTableWidgetItem(v))
