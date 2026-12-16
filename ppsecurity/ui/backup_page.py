"""Tela de backup: copiar e restaurar a configuração do sistema, à mão ou todo dia."""
import os
import shutil
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QProgressBar, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from ..core import auth, backup
from ..core.db import get_setting, set_setting
from . import theme
from .widgets import AppState, icon_chip, page_header

GLYPH_BACKUP = "\ue8f1"    # Library: caixa de arquivos
GLYPH_RESTORE = "\ue777"   # UpdateRestore
GLYPH_CLOCK = "\ue823"     # Recent
GLYPH_WARN = "\ue7ba"      # Warning

COLS = ["Data", "Tipo", "Tamanho", "Arquivo", ""]


def human_size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return ""


def open_folder(path: Path) -> None:
    try:
        os.startfile(str(path))  # noqa: S606 - abre o Explorer na pasta
    except OSError:
        pass


def _card(title: str, glyph: str, color: str, subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("Card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(18, 16, 18, 16)
    lay.setSpacing(10)
    head = QHBoxLayout()
    head.setSpacing(12)
    head.addWidget(icon_chip(glyph, color, 36))
    texts = QVBoxLayout()
    texts.setSpacing(0)
    t = QLabel(title)
    t.setObjectName("SectionTitle")
    texts.addWidget(t)
    if subtitle:
        s = QLabel(subtitle)
        s.setObjectName("Muted")
        s.setWordWrap(True)
        texts.addWidget(s)
    head.addLayout(texts, 1)
    lay.addLayout(head)
    return card, lay


class BackupPage(QWidget):
    def __init__(self, state: AppState, scheduler: backup.BackupScheduler, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.scheduler = scheduler
        self._last_manual: Path | None = None
        self._job = backup.BackupJob(self)
        self._job.done.connect(self._job_done)
        self._job.failed.connect(self._job_failed)
        self._job_kind = ""
        self._staging_zip: Path | None = None

        # --- aviso de restauração em espera ---
        self.pending = QFrame()
        self.pending.setObjectName("Glass")
        self.pending.setStyleSheet(f"#Glass {{ border: 1px solid {theme.ACCENT}; }}")
        pl = QHBoxLayout(self.pending)
        pl.setContentsMargins(14, 10, 14, 10)
        pl.setSpacing(12)
        pl.addWidget(icon_chip(GLYPH_WARN, theme.ACCENT, 30))
        self.pending_text = QLabel("Há uma restauração agendada. Feche e abra o programa para "
                                   "concluí-la. A configuração atual será guardada numa cópia.")
        self.pending_text.setWordWrap(True)
        pl.addWidget(self.pending_text, 1)
        cancel_pending = QPushButton("Cancelar restauração")
        cancel_pending.clicked.connect(lambda: self._cancel_pending())
        pl.addWidget(cancel_pending)

        # --- backup manual ---
        manual, ml = _card("Backup manual", GLYPH_BACKUP, theme.ACCENT,
                           "Copia o banco de dados com dispositivos, canais, usuários, regras e "
                           "cadastros, mais as fotos cadastradas.")
        self.include_photos = QCheckBox("Incluir fotos de faces, veículos e uniformes e as plantas")
        self.include_photos.setChecked(True)
        note = QLabel("Gravações de vídeo, capturas e imagens de eventos não entram no backup "
                      "porque ocupam muito espaço. Copie a pasta de gravações à parte, se precisar.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        self.btn_backup = QPushButton("Fazer backup agora")
        self.btn_backup.setObjectName("Primary")
        self.btn_backup.setIcon(theme.glyph_icon(theme.Icon.SAVE, theme.ON_ACCENT))
        self.btn_backup.clicked.connect(lambda: self._backup_now())
        self.btn_restore = QPushButton("Restaurar backup…")
        self.btn_restore.setIcon(theme.glyph_icon(GLYPH_RESTORE, theme.TEXT_2))
        self.btn_restore.clicked.connect(lambda: self._pick_restore())
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setFixedHeight(6)
        self.busy.hide()
        self.busy_text = QLabel()
        self.busy_text.setObjectName("Muted")
        self.busy_text.hide()
        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.btn_open = QPushButton("Abrir pasta")
        self.btn_open.clicked.connect(lambda: self._last_manual and open_folder(
            self._last_manual.parent))
        self.btn_open.hide()
        actions = QHBoxLayout()
        actions.addWidget(self.btn_backup)
        actions.addWidget(self.btn_restore)
        actions.addStretch(1)
        result_row = QHBoxLayout()
        result_row.addWidget(self.result, 1)
        result_row.addWidget(self.btn_open)
        ml.addWidget(self.include_photos)
        ml.addWidget(note)
        ml.addStretch(1)
        ml.addLayout(actions)
        ml.addWidget(self.busy)
        ml.addWidget(self.busy_text)
        ml.addLayout(result_row)

        # --- backup automático ---
        auto, al = _card("Backup automático", GLYPH_CLOCK, theme.INFO,
                         "Um backup por dia, na hora escolhida, com o programa aberto.")
        self.auto_on = QCheckBox("Fazer backup automático todo dia")
        self.hour = QSpinBox()
        self.hour.setRange(0, 23)
        self.hour.setSuffix(" h")
        self.keep = QSpinBox()
        self.keep.setRange(1, 365)
        self.keep.setSuffix(" backups")
        for spin in (self.hour, self.keep):
            spin.setFixedWidth(150)
        self.folder = QLineEdit()
        browse = QPushButton("Procurar…")
        browse.clicked.connect(lambda: self._browse())
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(browse)
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.addRow("", self.auto_on)
        form.addRow("Horário", self.hour)
        form.addRow("Pasta", folder_row)
        form.addRow("Manter os últimos", self.keep)
        self.last = QLabel()
        self.last.setWordWrap(True)
        self.last.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        save = QPushButton("Salvar backup automático")
        save.setObjectName("Primary")
        save.clicked.connect(lambda: self._save_auto())
        save_row = QHBoxLayout()
        save_row.addWidget(self.last, 1)
        save_row.addWidget(save, 0, Qt.AlignmentFlag.AlignBottom)
        al.addLayout(form)
        al.addStretch(1)
        al.addLayout(save_row)

        top = QHBoxLayout()
        top.setSpacing(16)
        top.addWidget(manual, 1)
        top.addWidget(auto, 1)

        # --- lista de backups ---
        listing, ll = _card("Backups na pasta", theme.Icon.FOLDER, "#a5b4fc")
        self.list_folder = QLabel()
        self.list_folder.setObjectName("Muted")
        refresh = QPushButton("Atualizar lista")
        refresh.clicked.connect(lambda: self.reload())
        open_dir = QPushButton("Abrir pasta")
        open_dir.clicked.connect(lambda: open_folder(backup.backup_dir()))
        bar = QHBoxLayout()
        bar.addWidget(self.list_folder, 1)
        bar.addWidget(refresh)
        bar.addWidget(open_dir)
        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(50)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        header.setStretchLastSection(False)
        self.table.setColumnWidth(4, 170)
        self.empty = QLabel("Nenhum backup nesta pasta ainda. Use \"Fazer backup agora\" ou "
                            "ligue o backup automático.")
        self.empty.setObjectName("Muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(80)
        ll.addLayout(bar)
        ll.addWidget(self.table, 1)
        ll.addWidget(self.empty)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)
        lay.addWidget(page_header("Backup e restauração",
                                  "Guarde a configuração do sistema e recupere-a depois de uma "
                                  "falha ou em outro computador."))
        lay.addWidget(self.pending)
        lay.addLayout(top)
        lay.addWidget(listing, 1)

        scheduler.finished.connect(lambda _p: self._refresh_status())
        scheduler.failed.connect(lambda _m: self._refresh_status())
        self._load_settings()
        self._refresh_status()

    # --- configurações ---

    def _load_settings(self) -> None:
        self.auto_on.setChecked(get_setting("backup_auto", "0") == "1")
        self.hour.setValue(backup.backup_hour())
        self.keep.setValue(backup.backup_keep())
        self.folder.setText(str(backup.backup_dir()))
        self.folder.setCursorPosition(0)

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Pasta dos backups", self.folder.text())
        if d:
            self.folder.setText(d)

    def _save_auto(self) -> None:
        folder = self.folder.text().strip() or str(backup.default_backup_dir())
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, "Pasta inválida",
                                f"Não foi possível usar a pasta {folder}: {e}. Escolha outra pasta.")
            return
        set_setting("backup_auto", "1" if self.auto_on.isChecked() else "0")
        set_setting("backup_hour", self.hour.value())
        set_setting("backup_keep", self.keep.value())
        set_setting("backup_dir", folder)
        self.folder.setText(folder)
        self.state.message.emit("Backup automático salvo.")
        self._refresh_status()

    def _refresh_status(self) -> None:
        self.pending.setVisible(backup.has_pending_restore())
        status, when, info = backup.last_result()
        on = get_setting("backup_auto", "0") == "1"
        if not status:
            text = ("Nenhum backup automático feito ainda." if on
                    else "Backup automático desligado.")
            color = theme.MUTED
        elif status == "ok":
            text = f"Último backup: {when:%d/%m/%Y às %H:%M}, concluído." if when else \
                "Último backup concluído."
            color = theme.OK
        else:
            text = (f"Último backup falhou em {when:%d/%m/%Y às %H:%M}: {info}. "
                    "Confira se a pasta existe e tem espaço livre." if when else info)
            color = theme.DANGER
        if status and not on:
            text += " O backup automático está desligado."
        self.last.setText(text)
        self.last.setStyleSheet(f"color: {color};")
        self.reload()

    # --- lista ---

    def reload(self) -> None:
        folder = backup.backup_dir()
        self.list_folder.setText(str(folder))
        items = backup.list_backups(folder)
        self.table.setRowCount(len(items))
        for r, b in enumerate(items):
            values = [b["date"].strftime("%d/%m/%Y %H:%M"),
                      "Automático" if b["automatic"] else "Manual",
                      human_size(b["size"]), b["path"].name]
            for c, v in enumerate(values):
                item = QTableWidgetItem(v)
                item.setToolTip(backup.manifest_summary(b["manifest"]))
                self.table.setItem(r, c, item)
            btn = QPushButton("Restaurar este")
            btn.setIcon(theme.glyph_icon(GLYPH_RESTORE, theme.TEXT_2))
            btn.clicked.connect(lambda _=False, p=b["path"]: self._confirm_restore(p))
            cell = QWidget()
            cl = QHBoxLayout(cell)
            cl.setContentsMargins(8, 0, 8, 0)
            cl.addWidget(btn)
            self.table.setCellWidget(r, 4, cell)
        self.table.setVisible(bool(items))
        self.empty.setVisible(not items)

    # --- backup manual ---

    def _set_busy(self, text: str) -> None:
        busy = bool(text)
        self.busy.setVisible(busy)
        self.busy_text.setVisible(busy)
        self.busy_text.setText(text)
        self.btn_backup.setEnabled(not busy)
        self.btn_restore.setEnabled(not busy)
        self.table.setEnabled(not busy)

    def _backup_now(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Onde salvar o backup",
                                             str(backup.backup_dir()))
        if d:
            self.start_backup(Path(d))

    def start_backup(self, folder: Path) -> None:
        self._job_kind = "backup"
        self.result.clear()
        self.btn_open.hide()
        self._set_busy("Fazendo backup. Pode continuar usando o programa.")
        self._job.start(backup.create_backup, folder, self.include_photos.isChecked())

    # --- restauração ---

    def _pick_restore(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Escolher backup", str(backup.backup_dir()),
                                              "Backup do PP Security (*.zip)")
        if path:
            self._confirm_restore(Path(path))

    def _confirm_restore(self, path: Path) -> None:
        try:
            manifest = backup.read_manifest(path)
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, "Backup inválido", f"{e}\nEscolha outro arquivo.")
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Restaurar backup")
        box.setText(f"Restaurar o backup {path.name}?")
        box.setInformativeText(
            backup.manifest_summary(manifest) + "\n\n"
            "Toda a configuração atual (dispositivos, usuários, regras, cadastros e fotos) será "
            "substituída pela do backup na próxima vez que o programa for aberto. Uma cópia da "
            "configuração atual fica guardada na pasta de dados, em "
            "\"antes_da_restauracao\".")
        ok = box.addButton("Agendar restauração", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not ok:
            return
        self._job_kind = "restore"
        self._staging_zip = path
        self._set_busy("Preparando a restauração…")
        self._job.start(backup.stage_restore, path)

    def _cancel_pending(self) -> None:
        shutil.rmtree(backup.pending_dir(), ignore_errors=True)
        auth.audit("Restauração cancelada", "")
        self.state.message.emit("Restauração cancelada.")
        self._refresh_status()

    # --- resultado das threads ---

    def _job_done(self, result) -> None:
        self._set_busy("")
        if self._job_kind == "backup":
            path = Path(result)
            self._last_manual = path
            auth.audit("Backup criado", str(path))
            # Só o nome do arquivo: o caminho inteiro alargaria o cartão.
            self.result.setText(f"Backup salvo: {path.name}")
            self.result.setToolTip(str(path))
            self.result.setStyleSheet(f"color: {theme.OK};")
            self.btn_open.show()
            self.state.message.emit("Backup concluído.")
            self.reload()
        else:
            path = self._staging_zip
            auth.audit("Restauração agendada", f"{path} ({result.get('data', '')})")
            self.pending.show()
            QMessageBox.information(
                self, "Restauração agendada",
                "O backup foi preparado. Feche e abra o programa para concluir a restauração.")
            self.state.message.emit("Restauração agendada para a próxima abertura do programa.")

    def _job_failed(self, message: str) -> None:
        self._set_busy("")
        if self._job_kind == "backup":
            self.result.setText(f"O backup não foi concluído: {message}. Confira se a pasta "
                                "existe e tem espaço livre, e tente de novo.")
            self.result.setStyleSheet(f"color: {theme.DANGER};")
        else:
            QMessageBox.warning(self, "Restauração não agendada",
                                f"Não foi possível preparar o backup: {message}\n"
                                "A configuração atual não foi alterada.")
