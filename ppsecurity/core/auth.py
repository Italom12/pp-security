"""Usuários, senhas, perfis (permissões) e registro de operações.

Só existem dois perfis: Supervisão (faz tudo) e Operacional (opera, mas não entra na
configuração; exportar imagem ou vídeo pede a senha de um supervisor).
"""
import hashlib
import hmac
import os
from datetime import datetime, timedelta

from sqlalchemy import func, select, update

from .db import AuditLog, User, session

ROLE_SUPERVISOR = "Supervisão"
ROLE_OPERATOR = "Operacional"
ROLE_ADMIN = ROLE_SUPERVISOR  # nome antigo, mantido para o código existente
ROLES = [ROLE_SUPERVISOR, ROLE_OPERATOR]

# Perfis das versões anteriores e o perfil novo correspondente
LEGACY_ROLES = {"Administrador": ROLE_SUPERVISOR, "Operador": ROLE_OPERATOR,
                "Visualizador": ROLE_OPERATOR}

# Telas que ficam dentro da Configuração (só a supervisão abre)
SETTINGS_PAGES = {"settings", "devices", "recording", "users", "backup", "license", "alarm_rules"}

# Telas que cada perfil pode abrir (chaves de MainWindow.pages).
PAGE_ACCESS = {
    ROLE_SUPERVISOR: None,  # todas
    ROLE_OPERATOR: {"home", "live", "playback", "events", "maps", "faces", "plates",
                    "perimeter", "counting", "search", "parking", "heatmap", "reports"},
}
# Ações sensíveis fora das telas.
# Exportar: o operacional vê o botão, mas a exportação pede a senha da supervisão
# (ppsecurity.ui.authorize.require_supervisor).
CAN_EXPORT = {ROLE_SUPERVISOR, ROLE_OPERATOR}
CAN_HANDLE_EVENTS = {ROLE_SUPERVISOR, ROLE_OPERATOR}
CAN_EDIT_REGISTRY = {ROLE_SUPERVISOR, ROLE_OPERATOR}  # pessoas, veículos
CAN_CREATE_FOLDERS = {ROLE_SUPERVISOR, ROLE_OPERATOR}  # "Minhas pastas" do mosaico
CAN_CONFIGURE = {ROLE_SUPERVISOR}

MAX_ATTEMPTS = 5
LOCK_MINUTES = 5
MIN_PASSWORD = 6
_ITERATIONS = 240_000

_current: User | None = None


def normalize_role(role: str) -> str:
    return LEGACY_ROLES.get(role, role if role in ROLES else ROLE_OPERATOR)


def migrate_roles() -> int:
    """Troca os perfis antigos (Administrador, Operador, Visualizador) pelos novos."""
    changed = 0
    for old, new in LEGACY_ROLES.items():
        changed += session().execute(
            update(User).where(User.role == old).values(role=new)).rowcount or 0
    if changed:
        session().commit()
    return changed


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _algo, iterations, salt, digest = stored.split("$")
        test = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt),
                                   int(iterations))
        return hmac.compare_digest(test.hex(), digest)
    except (ValueError, TypeError):
        return False


def password_problem(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        return f"A senha precisa ter pelo menos {MIN_PASSWORD} caracteres."
    if password.isdigit() or password.isalpha():
        return "Use letras e números na senha."
    return ""


def has_users() -> bool:
    migrate_roles()  # chamado na abertura, antes do login
    return (session().scalar(select(func.count(User.id))) or 0) > 0


def create_user(username: str, password: str, role: str, full_name: str = "",
                must_change: bool = False) -> User:
    user = User(username=username.strip().lower(), full_name=full_name.strip(),
                password_hash=hash_password(password), role=normalize_role(role),
                must_change=must_change)
    session().add(user)
    session().commit()
    return user


def find_user(username: str) -> User | None:
    """Busca pelo nome de usuário (login), sem diferenciar maiúsculas."""
    name = username.strip().lower()
    if not name:
        return None
    return session().scalars(select(User).where(func.lower(User.username) == name)).first()


def verify(username: str, password: str) -> tuple[User | None, str]:
    """Confere usuário e senha com o bloqueio por tentativas, sem trocar o usuário logado."""
    migrate_roles()
    user = find_user(username)
    if user is None or not user.active:
        return None, "Usuário ou senha incorretos."
    now = datetime.now()
    if user.locked_until and user.locked_until > now:
        minutes = int((user.locked_until - now).total_seconds() // 60) + 1
        return None, f"Usuário bloqueado por excesso de tentativas. Tente em {minutes} min."
    if not check_password(password, user.password_hash):
        user.failed_attempts += 1
        if user.failed_attempts >= MAX_ATTEMPTS:
            user.locked_until = now + timedelta(minutes=LOCK_MINUTES)
            user.failed_attempts = 0
        session().commit()
        return None, "Usuário ou senha incorretos."
    user.failed_attempts = 0
    user.locked_until = None
    session().commit()
    return user, ""


def login(username: str, password: str) -> tuple[User | None, str]:
    """Devolve (usuário, "") ou (None, motivo)."""
    user, reason = verify(username, password)
    if user is None:
        audit("Login recusado", f"usuário '{username.strip()}'", who=username.strip().lower())
        return None, reason
    user.last_login = datetime.now()
    session().commit()
    set_current(user)
    audit("Login", "")
    return user, ""


def set_current(user: User | None) -> None:
    global _current
    _current = user


def current() -> User | None:
    return _current


def current_name() -> str:
    return _current.username if _current else "sistema"


def current_role() -> str:
    return normalize_role(_current.role) if _current else ROLE_SUPERVISOR


def is_supervisor_role(role: str) -> bool:
    return normalize_role(role) == ROLE_SUPERVISOR


def can_open(page_key: str) -> bool:
    allowed = PAGE_ACCESS.get(current_role(), set())
    return allowed is None or page_key in allowed


def can(action_roles: set[str]) -> bool:
    return current_role() in action_roles


def audit(action: str, detail: str = "", who: str | None = None) -> None:
    session().add(AuditLog(username=who if who is not None else current_name(),
                           action=action, detail=detail[:500]))
    session().commit()
