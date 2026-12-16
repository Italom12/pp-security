"""Backup e restauração da configuração (banco, fotos cadastradas e plantas).

Gravações, capturas e imagens de eventos ficam de fora: são grandes demais.
A restauração é feita em duas etapas porque o banco fica aberto enquanto o programa roda:
stage_restore() extrai o backup numa pasta de espera e apply_pending_restore(), chamada na
próxima abertura antes do init_db(), troca os arquivos.
"""
import json
import platform
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from .. import __version__, config
from .db import get_setting, set_setting

BACKUP_PREFIX = "PPSecurity_backup_"
MANIFEST = "manifest.json"
DB_NAME = "ppsecurity.db"
APP_TAG = "PP Security"


def default_backup_dir() -> Path:
    return config.DATA_DIR / "backups"


def maps_dir() -> Path:
    return config.DATA_DIR / "mapas"


def pending_dir() -> Path:
    return config.DATA_DIR / "restaurar_pendente"


def _photo_dirs() -> list[tuple[str, Path]]:
    """Pastas copiadas no backup: (nome dentro do zip, pasta no disco)."""
    return [(config.FACES_DIR.name, config.FACES_DIR), ("mapas", maps_dir())]


def _count(conn: sqlite3.Connection, table: str) -> int:
    try:
        return conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.Error:
        return 0


def _unique_zip(dest_dir: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = dest_dir / f"{BACKUP_PREFIX}{stamp}.zip"
    n = 2
    while path.exists():
        path = dest_dir / f"{BACKUP_PREFIX}{stamp}_{n}.zip"
        n += 1
    return path


def create_backup(dest_dir: Path, include_photos: bool = True, automatic: bool = False) -> Path:
    """Cria o zip do backup. Não usa a sessão do banco: pode rodar fora da thread da interface."""
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    if not Path(config.DB_PATH).exists():
        raise FileNotFoundError(f"Banco de dados não encontrado em {config.DB_PATH}.")
    target = _unique_zip(dest_dir)
    partial = target.with_suffix(".zip.parcial")
    with tempfile.TemporaryDirectory(prefix="ppsec_backup_") as tmp:
        db_copy = Path(tmp) / DB_NAME
        # A API de backup do SQLite gera uma cópia consistente mesmo com o banco aberto.
        src = sqlite3.connect(str(config.DB_PATH))
        dst = sqlite3.connect(str(db_copy))
        try:
            src.backup(dst)
            counts = {"dispositivos": _count(dst, "devices"), "canais": _count(dst, "channels"),
                      "pessoas": _count(dst, "persons"), "veiculos": _count(dst, "vehicles")}
        finally:
            dst.close()
            src.close()
        manifest = {
            "app": APP_TAG,
            "versao": __version__,
            "data": datetime.now().isoformat(timespec="seconds"),
            "computador": platform.node(),
            "automatico": automatic,
            "com_fotos": include_photos,
            "contagens": counts,
        }
        try:
            with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2))
                z.write(db_copy, DB_NAME)
                if include_photos:
                    for arc_root, folder in _photo_dirs():
                        if not folder.is_dir():
                            continue
                        for f in sorted(folder.rglob("*")):
                            if f.is_file():
                                z.write(f, f"{arc_root}/{f.relative_to(folder).as_posix()}")
            partial.replace(target)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
    return target


def read_manifest(zip_path) -> dict:
    """Lê o manifesto e confere se o arquivo é mesmo um backup do PP Security."""
    zip_path = Path(zip_path)
    try:
        with zipfile.ZipFile(zip_path) as z:
            names = set(z.namelist())
            if MANIFEST not in names or DB_NAME not in names:
                raise ValueError("O arquivo não é um backup do PP Security.")
            manifest = json.loads(z.read(MANIFEST).decode("utf-8"))
    except zipfile.BadZipFile:
        raise ValueError("O arquivo está corrompido ou não é um zip.") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("O manifesto do backup está danificado.") from None
    if not isinstance(manifest, dict) or manifest.get("app") != APP_TAG:
        raise ValueError("O arquivo não é um backup do PP Security.")
    return manifest


def _safe_member(name: str) -> bool:
    p = Path(name)
    if p.is_absolute() or ".." in p.parts or name.startswith(("/", "\\")):
        return False
    roots = {DB_NAME, MANIFEST} | {arc for arc, _ in _photo_dirs()}
    return p.parts[0] in roots if p.parts else False


def stage_restore(zip_path) -> dict:
    """Valida e extrai o backup na pasta de espera. A troca acontece na próxima abertura."""
    manifest = read_manifest(zip_path)
    staging = pending_dir()
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        with zipfile.ZipFile(zip_path) as z:
            for info in z.infolist():
                if info.is_dir() or not _safe_member(info.filename):
                    continue
                z.extract(info, staging)
        conn = sqlite3.connect(str(staging / DB_NAME))
        try:
            ok = conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        except sqlite3.DatabaseError:
            ok = False
        finally:
            conn.close()
        if not ok:
            raise ValueError("O banco de dados dentro do backup está danificado.")
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return manifest


def has_pending_restore() -> bool:
    return (pending_dir() / DB_NAME).exists()


def apply_pending_restore() -> bool:
    """Troca a configuração pela do backup em espera. Chamar antes do init_db()."""
    staging = pending_dir()
    if not (staging / DB_NAME).exists():
        return False
    db_path = Path(config.DB_PATH)
    keep = config.DATA_DIR / f"antes_da_restauracao_{datetime.now():%Y%m%d_%H%M%S}"
    keep.mkdir(parents=True, exist_ok=True)
    # Guarda a configuração atual: nada se perde se o backup for o errado.
    for suffix in ("", "-journal", "-wal", "-shm"):
        f = db_path.with_name(db_path.name + suffix)
        if f.exists():
            shutil.move(str(f), str(keep / f.name))
    for arc_root, folder in _photo_dirs():
        if folder.exists():
            shutil.move(str(folder), str(keep / arc_root))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(staging / DB_NAME), str(db_path))
    for arc_root, folder in _photo_dirs():
        if (staging / arc_root).exists():
            shutil.move(str(staging / arc_root), str(folder))
    shutil.rmtree(staging, ignore_errors=True)
    return True


def list_backups(folder) -> list[dict]:
    """Backups válidos da pasta, do mais novo para o mais antigo."""
    folder = Path(folder)
    found = []
    if not folder.is_dir():
        return found
    for f in folder.glob(f"{BACKUP_PREFIX}*.zip"):
        try:
            manifest = read_manifest(f)
            when = datetime.fromisoformat(manifest.get("data", ""))
        except (ValueError, OSError):
            continue
        found.append({"path": f, "date": when, "size": f.stat().st_size,
                      "automatic": bool(manifest.get("automatico")), "manifest": manifest})
    found.sort(key=lambda b: b["date"], reverse=True)
    return found


def prune_backups(folder, keep: int) -> list[Path]:
    """Apaga os backups automáticos mais antigos, deixando só os `keep` mais novos."""
    autos = [b for b in list_backups(folder) if b["automatic"]]
    removed = []
    for b in autos[max(keep, 1):]:
        try:
            b["path"].unlink()
            removed.append(b["path"])
        except OSError:
            pass
    return removed


def manifest_summary(manifest: dict) -> str:
    c = manifest.get("contagens", {})
    try:
        when = datetime.fromisoformat(manifest.get("data", "")).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        when = "data desconhecida"
    return (f"Feito em {when} no computador {manifest.get('computador') or 'desconhecido'} "
            f"(versão {manifest.get('versao', '?')}).\n"
            f"{c.get('dispositivos', 0)} dispositivos, {c.get('canais', 0)} canais, "
            f"{c.get('pessoas', 0)} pessoas e {c.get('veiculos', 0)} veículos cadastrados.")


class BackupJob(QObject):
    """Roda uma função numa thread e devolve o resultado por sinal (na thread da interface)."""

    done = Signal(object)
    failed = Signal(str)

    def start(self, fn, *args, **kwargs) -> None:
        def run():
            try:
                result = fn(*args, **kwargs)
            except Exception as e:  # noqa: BLE001 - qualquer falha vira mensagem para o usuário
                self.failed.emit(str(e) or e.__class__.__name__)
            else:
                self.done.emit(result)
        threading.Thread(target=run, daemon=True, name="ppsec-backup").start()


class BackupScheduler(QObject):
    """Backup automático uma vez por dia, na hora configurada."""

    finished = Signal(str)   # caminho do zip
    failed = Signal(str)     # mensagem de erro
    RETRY_S = 3600           # depois de uma falha, tenta de novo em 1 hora

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = False
        self._last_try: datetime | None = None
        self._job = BackupJob(self)
        self._job.done.connect(self._on_done)
        self._job.failed.connect(self._on_failed)
        self._timer = QTimer(self)
        self._timer.setInterval(60_000)
        self._timer.timeout.connect(self.check)
        self._timer.start()
        QTimer.singleShot(10_000, self.check)

    def stop(self) -> None:
        self._timer.stop()

    def check(self) -> None:
        if self.running or get_setting("backup_auto", "0") != "1":
            return
        now = datetime.now()
        if get_setting("backup_last", "") == date.today().isoformat():
            return
        if now.hour < backup_hour():
            return
        if self._last_try and (now - self._last_try).total_seconds() < self.RETRY_S:
            return
        self.run_now()

    def run_now(self) -> None:
        if self.running:
            return
        # Configurações lidas aqui, na thread da interface; a thread só mexe em arquivos.
        folder, keep = backup_dir(), backup_keep()
        self.running = True
        self._last_try = datetime.now()

        def work():
            path = create_backup(folder, include_photos=True, automatic=True)
            prune_backups(folder, keep)
            return path
        self._job.start(work)

    def _on_done(self, path) -> None:
        self.running = False
        set_setting("backup_last", date.today().isoformat())
        set_setting("backup_last_result", f"ok|{datetime.now().isoformat(timespec='seconds')}|{path}")
        self.finished.emit(str(path))

    def _on_failed(self, message: str) -> None:
        self.running = False
        set_setting("backup_last_result",
                    f"erro|{datetime.now().isoformat(timespec='seconds')}|{message}")
        self.failed.emit(message)


# --- configurações (só na thread da interface) ---

def backup_dir() -> Path:
    return Path(get_setting("backup_dir", "") or default_backup_dir())


def backup_hour() -> int:
    try:
        return min(max(int(get_setting("backup_hour", "2")), 0), 23)
    except ValueError:
        return 2


def backup_keep() -> int:
    try:
        return max(int(get_setting("backup_keep", "14")), 1)
    except ValueError:
        return 14


def last_result() -> tuple[str, datetime | None, str]:
    """(situação "ok"/"erro"/"", quando, caminho ou mensagem) do último backup automático."""
    raw = get_setting("backup_last_result", "")
    parts = raw.split("|", 2)
    if len(parts) != 3:
        return "", None, ""
    try:
        when = datetime.fromisoformat(parts[1])
    except ValueError:
        when = None
    return parts[0], when, parts[2]
