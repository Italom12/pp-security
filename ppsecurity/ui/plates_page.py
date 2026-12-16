"""Placas e veículos: mosaico de câmeras com a leitura de placas, faixa das últimas placas,
histórico de leituras e o cadastro de veículos e grupos."""
import csv
import re
from datetime import datetime

from PySide6.QtCore import QDate, QDateTime, QSize, Qt, QTime
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDateTimeEdit, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMenu, QMessageBox, QPushButton, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)
from sqlalchemy import select

from ..ai.plates import display, normalize
from ..config import EXPORT_DIR, FACES_DIR
from ..core import auth
from ..core.db import Channel, ParkingLot, PlateRead, Vehicle, VehicleGroup, session
from ..licensing import license
from . import theme
from .ai_common import pixmap_from_file
from .function_panel import (
    CameraCard, ChannelListDialog, FeatureSwitch, SidePanel, ViewSwitch, muted, resolve_channel,
    section_label, top_bar,
)
from .groups import GroupDialog, color_item_foreground
from .widgets import AppState, row


def read_plate_in_photo(img) -> str | None:
    """Placa mais provável na foto, ou None (sem modelo instalado ou ilegível)."""
    try:
        from ..ai import plates
        reads = plates.shared().read(img)
    except Exception:  # modelo ausente ou falha do OCR: o usuário digita a placa
        return None
    best = [(normalize(text), conf) for _box, text, conf in reads]
    best = [b for b in best if b[0]]
    return max(best, key=lambda b: b[1])[0] if best else None


class VehicleDialog(QDialog):
    def __init__(self, vehicle: Vehicle | None = None, plate: str = "", parent=None,
                 photo_path: str = ""):
        super().__init__(parent)
        self.vehicle = vehicle
        self.setWindowTitle("Editar veículo" if vehicle else "Cadastrar veículo")
        self.plate = QLineEdit(vehicle.plate if vehicle else plate)
        self.plate.setPlaceholderText("ABC1D23 ou ABC-1234")
        self.group = QComboBox()
        for g in session().scalars(select(VehicleGroup).order_by(VehicleGroup.name)):
            self.group.addItem(g.name, g.id)
        if vehicle and vehicle.group_id:
            self.group.setCurrentIndex(max(0, self.group.findData(vehicle.group_id)))
        self.owner = QLineEdit(vehicle.owner if vehicle else "")
        self.brand = QLineEdit(vehicle.brand if vehicle else "")
        self.color = QLineEdit(vehicle.color if vehicle else "")
        self.notes = QLineEdit(vehicle.notes if vehicle else "")
        self.new_photo = None
        self.photo = QLabel("Sem foto")
        self.photo.setObjectName("Muted")
        self.photo.setFixedSize(240, 135)
        self.photo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.photo.setStyleSheet(f"background: {theme.INSET}; border-radius: 8px;")
        pm = pixmap_from_file(vehicle.photo_path, 240, 135) if vehicle else None
        if pm:
            self.photo.setPixmap(pm)
        elif photo_path:  # cadastro a partir de uma leitura: já traz a foto da câmera
            from .crop import read_image
            img = read_image(photo_path)
            if img is not None:
                self._set_photo(img)
        add_photo = QPushButton("Adicionar foto…")
        add_photo.clicked.connect(lambda: self._add_photo())
        self.photo_hint = QLabel("Opcional. Placa legível é preenchida sozinha.")
        self.photo_hint.setObjectName("Muted")
        self.photo_hint.setWordWrap(True)
        photo_box = QVBoxLayout()
        photo_box.addWidget(self.photo)
        photo_box.addWidget(add_photo, 0, Qt.AlignmentFlag.AlignLeft)
        photo_box.addWidget(self.photo_hint)
        form = QFormLayout(self)
        form.addRow("Foto", photo_box)
        form.addRow("Placa*", self.plate)
        form.addRow("Grupo", self.group)
        form.addRow("Proprietário", self.owner)
        form.addRow("Marca / modelo", self.brand)
        form.addRow("Cor", self.color)
        form.addRow("Observações", self.notes)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Salvar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(lambda: self._save())
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _set_photo(self, img) -> None:
        from .crop import to_qimage
        self.new_photo = img
        self.photo.setPixmap(QPixmap.fromImage(to_qimage(img)).scaled(
            240, 135, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def _add_photo(self) -> None:
        from .crop import pick_and_crop
        photos = pick_and_crop(self, "Foto da placa ou do veículo",
                               "Arraste para deixar a placa (ou o veículo) em destaque e clique "
                               "em Concluir.")
        if not photos:
            return
        self._set_photo(photos[0])
        read = read_plate_in_photo(self.new_photo)
        if read and not normalize(self.plate.text()):
            self.plate.setText(display(read))
            self.photo_hint.setText(f"Placa lida na foto: {display(read)}. Confira antes de salvar.")
        elif not read:
            self.photo_hint.setText("Não foi possível ler a placa na foto; digite-a no campo Placa.")

    def _save(self) -> None:
        plate = normalize(self.plate.text())
        if plate is None:
            QMessageBox.warning(self, "Placa", "Placa inválida. Use o formato ABC1D23 ou ABC-1234.")
            return
        other = session().scalars(select(Vehicle).where(Vehicle.plate == plate)).first()
        if other is not None and other is not self.vehicle:
            QMessageBox.warning(self, "Placa", "Esta placa já está cadastrada.")
            return
        v = self.vehicle or Vehicle(plate=plate)
        v.plate, v.group_id = plate, self.group.currentData()
        v.owner, v.brand = self.owner.text().strip(), self.brand.text().strip()
        v.color, v.notes = self.color.text().strip(), self.notes.text().strip()
        if self.vehicle is None:
            session().add(v)
        if self.new_photo is not None:
            from .crop import write_jpg
            dst = FACES_DIR / f"veiculo_{plate}.jpg"
            write_jpg(self.new_photo, dst)
            v.photo_path = str(dst)
        session().commit()
        self.vehicle = v
        self.accept()


NO_GROUP = -1  # filtro "Não cadastrada / sem grupo"
HISTORY_LIMIT = 500
STRIP_SIZE = 6


def plate_group(plate: str) -> VehicleGroup | None:
    v = session().scalars(select(Vehicle).where(Vehicle.plate == plate)).first()
    return v.group if v is not None else None


def search_reads(start: datetime, end: datetime, channel_id: int | None = None,
                 plate_part: str = "", group_id: int | None = None,
                 limit: int = HISTORY_LIMIT) -> list[PlateRead]:
    """Leituras entre start e end (inclusive), mais novas primeiro.

    plate_part: pedaço da placa (com ou sem traço). group_id: None = todos, NO_GROUP = placas
    sem cadastro ou sem grupo, ou o id do grupo (pela placa cadastrada hoje).
    """
    q = (select(PlateRead).outerjoin(Vehicle, Vehicle.plate == PlateRead.plate)
         .where(PlateRead.created_at >= start, PlateRead.created_at <= end))
    if channel_id:
        q = q.where(PlateRead.channel_id == channel_id)
    part = re.sub(r"[^A-Z0-9]", "", (plate_part or "").upper())
    if part:
        q = q.where(PlateRead.plate.contains(part))
    if group_id == NO_GROUP:
        q = q.where(Vehicle.group_id.is_(None))
    elif group_id:
        q = q.where(Vehicle.group_id == group_id)
    q = q.order_by(PlateRead.created_at.desc(), PlateRead.id.desc()).limit(limit)
    return list(session().scalars(q))


def write_reads_csv(path: str, reads: list[PlateRead]) -> None:
    names = {c.id: c.name for c in session().scalars(select(Channel))}
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Data e hora", "Placa", "Câmera", "Grupo", "Proprietário", "Confiança"])
        for r in reads:
            v = session().scalars(select(Vehicle).where(Vehicle.plate == r.plate)).first()
            w.writerow([f"{r.created_at:%d/%m/%Y %H:%M:%S}", display(r.plate),
                        names.get(r.channel_id, ""), v.group.name if v and v.group else "Não cadastrada",
                        v.owner if v else "", f"{r.confidence:.0%}"])


def build_register_dialog(read_id: int, parent=None) -> VehicleDialog | None:
    """Cadastro (ou edição) do veículo de uma leitura, já com a placa e a foto da câmera."""
    read = session().get(PlateRead, read_id)
    if read is None:
        return None
    existing = session().scalars(select(Vehicle).where(Vehicle.plate == read.plate)).first()
    dlg = VehicleDialog(existing, display(read.plate), parent, photo_path=read.image_path or "")
    if existing is None:  # placa nova começa num grupo sem alarme; o usuário escolhe outro
        idx = dlg.group.findText("Visão geral")
        if idx >= 0:
            dlg.group.setCurrentIndex(idx)
    return dlg


def _icon_button(text: str, glyph: str) -> QPushButton:
    """Botão com ícone próprio (o tema só põe ícone pelas palavras que conhece)."""
    b = QPushButton(" " + text)
    b.setIcon(theme.glyph_icon(glyph, theme.TEXT_2))
    return b


class CorrectReadDialog(QDialog):
    """Corrigir leitura: o operador confere a placa na imagem e confirma a leitura ou digita a
    placa certa. A imagem e o texto certo vão para os dados de treino (treino_placas)."""

    def __init__(self, read_id: int, parent=None):
        super().__init__(parent)
        from ..analytics import plate_training
        self.read_id = read_id
        self.label = None
        read = session().get(PlateRead, read_id)
        self.setWindowTitle("Corrigir leitura")
        self.setMinimumWidth(460)
        title = QLabel("Confira a placa na imagem")
        title.setObjectName("SectionTitle")
        self.image = QLabel("Sem imagem desta leitura")
        self.image.setObjectName("Muted")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setFixedHeight(150)
        self.image.setStyleSheet(f"background: {theme.INSET}; border: 1px solid {theme.GLASS_BORDER};"
                                 " border-radius: 12px;")
        path = (read.crop_path if read and read.crop_path else "") or (read.image_path if read else "")
        pm = pixmap_from_file(path, 420, 140) if path else None
        if pm:
            self.image.setPixmap(pm)
        prev = plate_training.label_for(read_id)
        original = prev.original if prev else (read.plate if read else "")
        info = (f"Leitura do sistema: {display(original)}, confiança {read.confidence:.0%}"
                if read else "Leitura não encontrada.")
        if prev is not None:
            what = "confirmada" if prev.confirmed else f"corrigida para {display(prev.text)}"
            info += f".\nJá {what} em {prev.created_at:%d/%m/%Y %H:%M}" + (f" por {prev.user}" if prev.user else "")
        self.info = QLabel(info + ".")
        self.info.setObjectName("Muted")
        self.info.setWordWrap(True)
        self.plate = QLineEdit(display(read.plate) if read else "")
        self.plate.setPlaceholderText("ABC1D23 ou ABC-1234")
        self.plate.setMaxLength(8)
        self.plate.setAlignment(Qt.AlignmentFlag.AlignCenter)
        f = self.plate.font()
        f.setPointSize(20)
        f.setBold(True)
        f.setLetterSpacing(f.SpacingType.AbsoluteSpacing, 3)
        self.plate.setFont(f)
        self.plate.setMinimumHeight(52)
        self.plate.textEdited.connect(lambda t: self._upper(t))
        hint = QLabel("Placa certa: clique em Leitura correta. Errada: digite a placa e salve. "
                      "A imagem vai para o treino.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        cancel = QPushButton("Cancelar")
        cancel.setProperty("noIcon", True)
        cancel.clicked.connect(self.reject)
        self.confirm_btn = _icon_button("Leitura correta", theme.Icon.CHECK)
        self.confirm_btn.clicked.connect(lambda: self.confirm())
        self.save_btn = QPushButton("Salvar correção")
        self.save_btn.setObjectName("Primary")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(lambda: self.save())
        for b in (self.confirm_btn, self.save_btn):
            b.setEnabled(read is not None)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        lay.addWidget(title)
        lay.addWidget(self.image)
        lay.addWidget(self.info)
        lay.addWidget(self.plate)
        lay.addWidget(hint)
        lay.addLayout(row(None, cancel, self.confirm_btn, self.save_btn))

    def _upper(self, text: str) -> None:
        pos = self.plate.cursorPosition()
        self.plate.setText(text.upper())
        self.plate.setCursorPosition(pos)

    def confirm(self) -> bool:
        return self._apply(None)

    def save(self) -> bool:
        return self._apply(self.plate.text())

    def _apply(self, text: str | None) -> bool:
        from ..analytics import plate_training
        try:
            self.label = plate_training.label_read(self.read_id, text, auth.current_name())
        except ValueError as e:
            QMessageBox.warning(self, "Corrigir leitura", str(e))
            return False
        lb = self.label
        auth.audit("Leitura de placa conferida",
                   f"{display(lb.original)} " + ("confirmada" if lb.confirmed else f"corrigida para {display(lb.text)}"))
        self.accept()
        return True


def _label_text(read_id: int) -> str:
    from ..analytics import plate_training
    lb = plate_training.label_for(read_id)
    if lb is None:
        return ""
    return "Confirmada" if lb.confirmed else f"Corrigida (lida {display(lb.original)})"


def _read_menu(parent: QWidget, read_id, global_pos, on_register, on_correct) -> None:
    """Menu de contexto de uma leitura: cadastrar o veículo ou corrigir a leitura."""
    if not read_id:
        return
    menu = QMenu(parent)
    menu.addAction("Cadastrar veículo", lambda: on_register(read_id))
    menu.addAction("Corrigir leitura", lambda: on_correct(read_id))
    menu.exec(global_pos)


def _read_texts(read: PlateRead) -> tuple[str, str, str | None]:
    group = plate_group(read.plate)
    sub = f"{read.created_at:%H:%M:%S}\n{group.name if group else 'Não cadastrada'}"
    return display(read.plate), sub, group.color if group else None


class PlateHistoryDialog(QDialog):
    """Histórico de leituras: dia e horário, câmera, parte da placa e grupo, com fotos."""

    def __init__(self, parent=None, channel_id: int | None = None):
        super().__init__(parent)
        self.setWindowTitle("Histórico de leituras de placas")
        self.resize(1080, 700)
        self.reads: list[PlateRead] = []
        self.corrected = False  # alguma leitura conferida: a tela atualiza as listas ao fechar
        today = QDate.currentDate()
        self.d_from = QDateTimeEdit(QDateTime(today, QTime(0, 0)))
        self.d_to = QDateTimeEdit(QDateTime(today, QTime(23, 59, 59)))
        for d in (self.d_from, self.d_to):
            d.setCalendarPopup(True)
            d.setDisplayFormat("dd/MM/yyyy HH:mm")
        self.channel = QComboBox()
        self.channel.addItem("Todas as câmeras", None)
        for ch in session().scalars(select(Channel).order_by(Channel.device_id, Channel.number)):
            self.channel.addItem(ch.name, ch.id)
        if channel_id:
            self.channel.setCurrentIndex(max(0, self.channel.findData(channel_id)))
        self.plate = QLineEdit()
        self.plate.setPlaceholderText("Parte da placa, ex.: ABC ou 1D2")
        self.plate.returnPressed.connect(lambda: self.search())
        self.group = QComboBox()
        self.group.addItem("Todos os grupos", None)
        self.group.addItem("Não cadastrada", NO_GROUP)
        for g in session().scalars(select(VehicleGroup).order_by(VehicleGroup.name)):
            self.group.addItem(g.name, g.id)
            self.group.setItemData(self.group.count() - 1, QColor(g.color),
                                   Qt.ItemDataRole.DecorationRole)
        go = QPushButton("Pesquisar")
        go.setObjectName("Primary")
        go.setDefault(True)
        go.clicked.connect(lambda: self.search())

        filters = QFrame()
        filters.setObjectName("Card")
        grid = QGridLayout(filters)
        grid.setContentsMargins(14, 12, 14, 12)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        for col, (label, w) in enumerate((("De", self.d_from), ("Até", self.d_to),
                                          ("Câmera", self.channel), ("Placa", self.plate),
                                          ("Grupo", self.group))):
            lab = QLabel(label)
            lab.setObjectName("CardLabel")
            grid.addWidget(lab, 0, col)
            grid.addWidget(w, 1, col)
        grid.addWidget(go, 1, 5)
        grid.setColumnStretch(3, 1)

        self.list = QListWidget()
        self.list.setViewMode(QListWidget.ViewMode.IconMode)
        self.list.setIconSize(QSize(176, 99))
        self.list.setGridSize(QSize(196, 172))
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list.setMovement(QListWidget.Movement.Static)
        self.list.setWordWrap(True)
        self.list.setUniformItemSizes(True)
        self.list.setSpacing(4)
        self.list.itemClicked.connect(lambda it: self.open_register(it.data(Qt.ItemDataRole.UserRole)))
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(lambda pos: self._context_menu(pos))
        self.status = QLabel("Escolha os filtros e pesquise.")
        self.status.setObjectName("Muted")
        correct = _icon_button("Corrigir leitura", theme.Icon.EDIT)
        correct.setToolTip("Conferir a placa da leitura selecionada e corrigir se estiver errada")
        correct.clicked.connect(lambda: self.open_correction(self._current_read()))
        export = QPushButton("Exportar CSV")
        export.clicked.connect(lambda: self._export_csv())
        close = QPushButton("Fechar")
        close.setProperty("noIcon", True)
        close.clicked.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        bottom.addWidget(correct)
        bottom.addWidget(export)
        bottom.addWidget(close)
        hint = QLabel("Clique para cadastrar o veículo. Botão direito para corrigir a leitura.")
        hint.setObjectName("Muted")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addWidget(filters)
        lay.addWidget(hint)
        lay.addWidget(self.list, 1)
        lay.addLayout(bottom)

    def filters(self) -> dict:
        start = self.d_from.dateTime().toPython()
        end = self.d_to.dateTime().toPython().replace(second=59, microsecond=999999)
        return dict(start=min(start, end), end=max(start, end), channel_id=self.channel.currentData(),
                    plate_part=self.plate.text(), group_id=self.group.currentData())

    def search(self) -> list[PlateRead]:
        f = self.filters()
        self.reads = search_reads(**f)
        # LGPD: consulta de placas (dado ligado a uma pessoa) fica registrada
        detail = (f"{f['start']:%d/%m/%Y %H:%M} a {f['end']:%d/%m/%Y %H:%M}, "
                  f"{self.channel.currentText()}, {self.group.currentText()}"
                  + (f", placa contém '{f['plate_part'].strip().upper()}'" if f["plate_part"].strip() else ""))
        auth.audit("Consulta de placas", detail)
        self.list.clear()
        names = {c.id: c.name for c in session().scalars(select(Channel))}
        for r in self.reads:
            group = plate_group(r.plate)
            it = QListWidgetItem(f"{display(r.plate)}\n{r.created_at:%d/%m %H:%M:%S}\n"
                                 f"{names.get(r.channel_id, '')}")
            it.setData(Qt.ItemDataRole.UserRole, r.id)
            it.setToolTip(f"{display(r.plate)}, {group.name if group else 'Não cadastrada'}")
            pm = pixmap_from_file(r.image_path, 176, 99)
            it.setIcon(QIcon(pm) if pm else QIcon(_blank_thumb()))
            if group is not None:
                it.setForeground(QColor(group.color))
            self.list.addItem(it)
        n = len(self.reads)
        if not n:
            self.status.setText("Nenhuma leitura com esses filtros. Aumente o período ou limpe a placa.")
        elif n >= HISTORY_LIMIT:
            self.status.setText(f"Mostrando as {HISTORY_LIMIT} leituras mais recentes. Use os filtros "
                                "para achar as mais antigas.")
        else:
            self.status.setText(f"{n} leitura(s) encontrada(s).")
        return self.reads

    def register_dialog(self, read_id: int) -> VehicleDialog | None:
        return build_register_dialog(read_id, self)

    def open_register(self, read_id: int) -> None:
        dlg = self.register_dialog(read_id)
        if dlg is None:
            return
        dlg.exec()
        dlg.deleteLater()

    def _current_read(self) -> int | None:
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def _context_menu(self, pos) -> None:
        it = self.list.itemAt(pos)
        if it is not None:
            self.list.setCurrentItem(it)
            _read_menu(self, it.data(Qt.ItemDataRole.UserRole), self.list.viewport().mapToGlobal(pos),
                       self.open_register, self.open_correction)

    def correction_dialog(self, read_id: int) -> CorrectReadDialog:
        return CorrectReadDialog(read_id, self)

    def open_correction(self, read_id) -> bool:
        if not read_id:
            QMessageBox.information(self, "Corrigir leitura", "Selecione uma leitura na lista primeiro.")
            return False
        dlg = self.correction_dialog(read_id)
        ok = bool(dlg.exec())
        dlg.deleteLater()
        if ok:
            self.corrected = True
            it = self.list.currentItem()
            read = session().get(PlateRead, read_id)
            if it is not None and read is not None and it.data(Qt.ItemDataRole.UserRole) == read_id:
                lines = it.text().split("\n")
                it.setText("\n".join([display(read.plate)] + lines[1:]))
        return ok

    def _export_csv(self) -> None:
        if not self.reads:
            QMessageBox.information(self, "Exportar", "Pesquise primeiro; a exportação leva as "
                                                      "leituras da lista.")
            return
        if not auth.can(auth.CAN_EXPORT):
            QMessageBox.warning(self, "Exportar", "Seu usuário não tem permissão para exportar.")
            return
        from .authorize import require_supervisor
        if not require_supervisor(self, "Exportar leituras de placas"):
            return
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        name = f"leituras_placas_{datetime.now():%Y%m%d_%H%M}.csv"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar leituras", str(EXPORT_DIR / name),
                                              "Planilha CSV (*.csv)")
        if not path:
            return
        write_reads_csv(path, self.reads)
        auth.audit("Exportação de leituras de placas", f"{len(self.reads)} leitura(s) em {path}")
        QMessageBox.information(self, "Exportar", f"{len(self.reads)} leitura(s) salvas em {path}.")


def _blank_thumb() -> QPixmap:
    pm = QPixmap(176, 99)
    pm.fill(QColor(theme.VIDEO_BG))
    return pm


class PlatesPage(QWidget):
    """Mosaico de câmeras com o painel da leitura de placas da câmera selecionada e, com uma
    câmera só, a faixa das últimas placas. Leituras e o cadastro de veículos ficam nas outras
    visões da tela."""

    def __init__(self, state: AppState, manager, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.manager = manager
        self.panel_channel = 0
        self.strip_channel = 0
        self._opened_once = False
        from .capture_strip import CaptureStrip
        from .mosaic import CameraMosaic

        self.strip = CaptureStrip("Últimas placas", visible_count=STRIP_SIZE)
        self.strip.set_empty_text("Nenhuma placa lida ainda nesta câmera.")
        self.strip.item_clicked.connect(lambda key: self.open_register(key))
        self.strip.history_requested.connect(lambda: self.open_history(self.strip_channel))
        self.panel = self._side_panel()
        self.mosaic = CameraMosaic(state, self, side=self.panel, bottom=self.strip, default_layout=4)
        self.strip.hide()

        self.stack = QStackedWidget()
        self.stack.addWidget(self.mosaic)
        self.stack.addWidget(self._padded(self._reads_tab()))
        self.stack.addWidget(self._padded(self._vehicles_tab()))
        self.views = ViewSwitch(["Câmeras", "Leituras", "Veículos e grupos"])
        self.views.changed.connect(self.stack.setCurrentIndex)
        history = QPushButton("Pesquisar")
        history.setToolTip("Histórico por dia e horário, câmera, placa e grupo")
        history.clicked.connect(lambda: self.open_history())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(top_bar("Placas e veículos", self.views, history))
        lay.addWidget(self.stack, 1)

        self.mosaic.selected_channel.connect(lambda cid: self._on_selected(cid))
        self.mosaic.channels_changed.connect(lambda _ids: self._on_channels())
        manager.plate_read.connect(self._on_read)
        manager.status_changed.connect(self._on_status)
        state.devices_changed.connect(lambda: self._on_selected(self._selected()))

    @staticmethod
    def _padded(w: QWidget) -> QWidget:
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(18, 8, 18, 18)
        lay.addWidget(w, 1)
        return host

    # --- painel ao lado do mosaico ------------------------------------------
    def _side_panel(self) -> SidePanel:
        panel = SidePanel(theme.Icon.CAR, theme.ACCENT, "Leitura de placas",
                          "Clique numa câmera para configurar.")
        self.camera_card = CameraCard("Abra uma câmera pela lista à esquerda e clique nela.")
        panel.add(self.camera_card)
        self.enable = FeatureSwitch("plate_enabled", "Ligar leitura de placas",
                                    self.manager)
        self.enable.feature_changed.connect(lambda *_: self._refresh_panel())
        panel.add(self.enable)
        self.license_label = muted("")
        panel.add(self.license_label)
        self.parking_label = muted("")
        panel.add(self.parking_label)
        panel.add(section_label("Últimas leituras"))
        self.recent = QListWidget()
        self.recent.setIconSize(QSize(72, 40))
        self.recent.setMinimumHeight(220)
        self.recent.setObjectName("RecentReads")
        self.recent.setStyleSheet(f"#RecentReads {{ background: {theme.INSET}; border: 1px solid "
                                  f"{theme.GLASS_BORDER}; border-radius: 12px; padding: 4px; }}"
                                  "#RecentReads::item { padding: 4px; border-radius: 8px; }")
        self.recent.itemClicked.connect(lambda it: self.open_register(it.data(Qt.ItemDataRole.UserRole)))
        self.recent.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.recent.customContextMenuRequested.connect(lambda pos: self._recent_menu(pos))
        self.recent.setToolTip("Clique para cadastrar o veículo; botão direito para corrigir a leitura")
        panel.add(self.recent, 1)
        hist = QPushButton("Pesquisar nesta câmera")
        hist.clicked.connect(lambda: self.open_history(self.panel_channel))
        new = QPushButton("Cadastrar veículo")
        new.setObjectName("Primary")
        new.clicked.connect(lambda: self._new_vehicle())
        all_cams = QPushButton("Todas as câmeras")
        all_cams.setToolTip("Ligar ou desligar a leitura em várias câmeras de uma vez")
        all_cams.clicked.connect(lambda: self._all_cameras())
        panel.add(hist)
        panel.add(new)
        panel.add(all_cams)
        panel.add(muted("Dica: placa com 130 px de largura ou mais, de frente e com infravermelho à noite."))
        return panel

    def _selected(self) -> int:
        tile = self.mosaic.grid.selected
        return tile.channel_id or 0 if tile is not None else 0

    def _on_selected(self, channel_id: int) -> None:
        self.panel_channel = resolve_channel(channel_id, self.mosaic.channel_ids())
        self._refresh_panel()

    def _on_status(self, channel_id: int, text: str) -> None:
        if channel_id == self.panel_channel:
            self.camera_card.set_status(text)

    def _refresh_panel(self) -> None:
        cid = self.panel_channel
        self.camera_card.set_channel(cid, self.manager.status.get(cid, ""))
        self.enable.set_channel(cid)
        lim, used = license.limits(), license.usage()
        who = "Demonstração" if lim.demo else "Licença"
        if license.SEM_LICENCA:
            self.license_label.setText(f"Leitura de placa em {used.plate} câmera(s), sem limite.")
        else:
            self.license_label.setText(f"{who}: leitura de placa em {used.plate} de {lim.plate} "
                                       f"câmera(s) permitidas.")
        roles = []
        if cid:
            from .parking_page import channel_ids as lot_ids
            for lot in session().scalars(select(ParkingLot).order_by(ParkingLot.name)):
                if cid in lot_ids(lot.entry_channels):
                    roles.append(f"entrada de {lot.name}")
                elif cid in lot_ids(lot.exit_channels):
                    roles.append(f"saída de {lot.name}")
        self.parking_label.setText(("Estacionamento: " + ", ".join(roles) + ".") if roles else "")
        self.parking_label.setVisible(bool(roles))
        self.recent.clear()
        if not cid:
            return
        for r in session().scalars(select(PlateRead).where(PlateRead.channel_id == cid)
                                   .order_by(PlateRead.created_at.desc(), PlateRead.id.desc()).limit(8)):
            self._add_recent(r, at_end=True)
        if not self.recent.count():
            it = QListWidgetItem("Nenhuma leitura nesta câmera ainda.")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            self.recent.addItem(it)

    def _recent_menu(self, pos) -> None:
        it = self.recent.itemAt(pos)
        if it is not None:
            _read_menu(self, it.data(Qt.ItemDataRole.UserRole), self.recent.viewport().mapToGlobal(pos),
                       self.open_register, self.open_correction)

    def _add_recent(self, read: PlateRead, at_end: bool = False) -> None:
        if self.recent.count() == 1 and self.recent.item(0).data(Qt.ItemDataRole.UserRole) is None:
            self.recent.clear()
        title, sub, color = _read_texts(read)
        it = QListWidgetItem(f"{title}\n{sub.replace(chr(10), ', ')}")
        it.setData(Qt.ItemDataRole.UserRole, read.id)
        pm = pixmap_from_file(read.image_path, 72, 40)
        if pm:
            it.setIcon(QIcon(pm))
        if color:
            it.setForeground(QColor(color))
        if at_end:
            self.recent.addItem(it)
        else:
            self.recent.insertItem(0, it)
        while self.recent.count() > 8:
            self.recent.takeItem(self.recent.count() - 1)

    # --- faixa das últimas placas (uma câmera só) ---------------------------
    def _on_channels(self) -> None:
        self._update_strip()
        self._on_selected(self._selected())

    def _update_strip(self) -> None:
        ids = self.mosaic.channel_ids()
        single = len(ids) == 1
        self.mosaic.set_bottom_visible(single)
        if not single:
            self.strip_channel = 0
            return
        if ids[0] == self.strip_channel:
            return
        self.strip_channel = ids[0]
        ch = session().get(Channel, self.strip_channel)
        self.strip.set_subtitle(ch.name if ch else "")
        self.strip.clear()
        reads = list(session().scalars(
            select(PlateRead).where(PlateRead.channel_id == self.strip_channel)
            .order_by(PlateRead.created_at.desc(), PlateRead.id.desc()).limit(STRIP_SIZE)))
        saved, self.strip.animation_ms = self.strip.animation_ms, 0
        for r in reversed(reads):  # a mais nova fica à esquerda
            self._strip_add(r)
        self.strip.animation_ms = saved

    def _strip_add(self, read: PlateRead) -> None:
        title, sub, color = _read_texts(read)
        group = plate_group(read.plate)
        tip = f"{title}, {group.name if group else 'não cadastrada'}. Clique para cadastrar."
        self.strip.add(read.id, read.image_path or "", title, sub, color, tip)

    def strip_visible(self) -> bool:
        return not self.strip.isHidden()

    # --- leituras em tempo real ---------------------------------------------
    def _on_read(self, read_id: int) -> None:
        read = session().get(PlateRead, read_id)
        if read is None:
            return
        self._add_read(read)
        if self.strip_channel and read.channel_id == self.strip_channel:
            self._strip_add(read)
        if self.panel_channel and read.channel_id == self.panel_channel:
            self._add_recent(read)

    def register_dialog(self, read_id: int) -> VehicleDialog | None:
        return build_register_dialog(read_id, self)

    def open_register(self, read_id) -> None:
        if not read_id:
            return
        dlg = self.register_dialog(read_id)
        if dlg is None:
            return
        if dlg.exec():
            self._reload_groups()
            self._reload_vehicles()
            self._refresh_panel()
        dlg.deleteLater()

    def history_dialog(self, channel_id: int | None = None) -> PlateHistoryDialog:
        return PlateHistoryDialog(self, channel_id or None)

    def open_history(self, channel_id: int | None = None) -> None:
        dlg = self.history_dialog(channel_id)
        dlg.search()
        dlg.exec()
        corrected = dlg.corrected
        dlg.deleteLater()
        self._reload_groups()
        self._reload_vehicles()
        if corrected:
            self._after_label()

    # --- correção de leituras (dados de treino) -----------------------------
    def correction_dialog(self, read_id: int) -> CorrectReadDialog:
        return CorrectReadDialog(read_id, self)

    def open_correction(self, read_id) -> bool:
        if not read_id:
            QMessageBox.information(self, "Corrigir leitura", "Selecione uma leitura na lista primeiro.")
            return False
        dlg = self.correction_dialog(read_id)
        ok = bool(dlg.exec())
        dlg.deleteLater()
        if ok:
            self._after_label()
        return ok

    def _after_label(self) -> None:
        """Uma leitura foi conferida: a placa pode ter mudado em todas as listas."""
        self._reload_reads()
        self._refresh_panel()
        if self.strip_channel:
            self.strip_channel = 0
            self._update_strip()

    def _update_train_count(self) -> None:
        from ..analytics import plate_training
        n = plate_training.count()
        self.train_count.setText("Nenhuma placa conferida para treino ainda." if not n else
                                 f"{n} placa{'s' if n != 1 else ''} conferida{'s' if n != 1 else ''} "
                                 "para treino")

    def export_training(self) -> str | None:
        """Exportar dados de treino (zip com as imagens das placas e o CSV)."""
        from ..analytics import plate_training
        if not plate_training.count():
            QMessageBox.information(self, "Exportar dados de treino", "Ainda não há placas conferidas. "
                                    "Use Corrigir leitura para confirmar ou corrigir leituras.")
            return None
        if not auth.can(auth.CAN_EXPORT):
            QMessageBox.warning(self, "Exportar dados de treino", "Seu usuário não tem permissão para exportar.")
            return None
        from .authorize import require_supervisor
        if not require_supervisor(self, "Exportar dados de treino de placas"):
            return None
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        name = f"treino_placas_{datetime.now():%Y%m%d_%H%M}.zip"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar dados de treino", str(EXPORT_DIR / name),
                                              "Arquivo zip (*.zip)")
        if not path:
            return None
        n = plate_training.export_zip(path)
        auth.audit("Exportação de dados de treino de placas", f"{n} placa(s) em {path}")
        QMessageBox.information(self, "Exportar dados de treino", f"{n} placa(s) salvas em {path}.")
        return path

    def _all_cameras(self) -> None:
        dlg = ChannelListDialog("Leitura de placas", "plate_enabled",
                                "Leitura ligada", self.manager, self)
        dlg.exec()
        dlg.deleteLater()
        self._refresh_panel()

    def open_enabled_cameras(self) -> None:
        """Na primeira vez que a tela aparece, abre as câmeras que já leem placas."""
        if self.mosaic.channel_ids():
            return
        ids = [c.id for c in session().scalars(
            select(Channel).where(Channel.plate_enabled.is_(True))
            .order_by(Channel.device_id, Channel.number))]
        if len(ids) == 1:
            self.mosaic.grid.set_layout(1)
            self.mosaic.layout_selector.sync(1)
        if ids:
            self.mosaic.open_channels(ids[:self.mosaic.grid.count])

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._opened_once:
            self._opened_once = True
            self.open_enabled_cameras()

    def release_video(self) -> None:
        """Aba fechada: fecha os vídeos do mosaico; ao reabrir, volta com as câmeras da função."""
        self.mosaic.grid.close_all()
        self._opened_once = False

    def shutdown(self) -> None:
        self.mosaic.shutdown()

    # --- leituras ----------------------------------------------------------
    def _reads_tab(self) -> QWidget:
        self.reads = QTableWidget(0, 7)
        self.reads.setHorizontalHeaderLabels(["Imagem", "Hora", "Placa", "Canal", "Grupo", "Confiança",
                                              "Conferência"])
        self.reads.verticalHeader().hide()
        self.reads.verticalHeader().setDefaultSectionSize(64)
        self.reads.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.reads.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.reads.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.reads.horizontalHeader().setStretchLastSection(True)
        self.reads.doubleClicked.connect(lambda *_: self._register_selected())
        self.reads.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.reads.customContextMenuRequested.connect(lambda pos: self._reads_menu(pos))
        register = QPushButton("Cadastrar veículo")
        register.clicked.connect(lambda: self._register_selected())
        correct = _icon_button("Corrigir leitura", theme.Icon.EDIT)
        correct.setToolTip("Conferir a placa da leitura selecionada; a imagem vai para os dados de treino")
        correct.clicked.connect(lambda: self.open_correction(self._selected_read()))
        history = QPushButton("Histórico")
        history.clicked.connect(lambda: self.open_history())
        self._reload_reads()
        w = QFrame()
        w.setObjectName("Card")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(14, 12, 14, 12)
        title = QLabel("Leituras recentes")
        title.setObjectName("SectionTitle")
        lay.addWidget(title)
        lay.addWidget(self.reads, 1)
        lay.addLayout(row(register, correct, history, None))
        lay.addWidget(self._training_bar())
        return w

    def _training_bar(self) -> QFrame:
        """Faixa dos dados de treino: contador de placas conferidas e exportação."""
        bar = QFrame()
        bar.setObjectName("TrainBar")
        bar.setStyleSheet(f"#TrainBar {{ background: {theme.INSET}; border: 1px solid {theme.GLASS_BORDER};"
                          " border-radius: 12px; }")
        icon = QLabel()
        icon.setPixmap(theme.glyph_pixmap(theme.Icon.CAR, theme.ACCENT, 18))
        self.train_count = QLabel()
        self.train_count.setObjectName("TrainCount")
        self.train_count.setStyleSheet(f"#TrainCount {{ color: {theme.TEXT}; font-weight: 600; }}")
        sub = muted("Leituras conferidas pelo operador, para treinar o leitor de placas.")
        sub.setWordWrap(True)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        texts.addWidget(self.train_count)
        texts.addWidget(sub)
        export = QPushButton("Exportar dados de treino")
        export.clicked.connect(lambda: self.export_training())
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(12)
        lay.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(texts, 1)
        lay.addWidget(export, 0, Qt.AlignmentFlag.AlignVCenter)
        self._update_train_count()
        return bar

    def _reload_reads(self) -> None:
        self.reads.setRowCount(0)
        for r in session().scalars(select(PlateRead).order_by(PlateRead.created_at.desc(),
                                                              PlateRead.id.desc()).limit(100)):
            self._add_read(r, at_end=True)
        if hasattr(self, "train_count"):
            self._update_train_count()

    def _selected_read(self) -> int | None:
        r = self.reads.currentRow()
        item = self.reads.item(r, 0) if r >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _reads_menu(self, pos) -> None:
        idx = self.reads.indexAt(pos)
        if not idx.isValid():
            return
        self.reads.selectRow(idx.row())
        _read_menu(self, self._selected_read(), self.reads.viewport().mapToGlobal(pos),
                   self.open_register, self.open_correction)

    def _add_read(self, read: PlateRead, at_end: bool = False) -> None:
        row_ = self.reads.rowCount() if at_end else 0
        self.reads.insertRow(row_)
        thumb = QTableWidgetItem()
        pm = pixmap_from_file(read.image_path, 110, 60)
        if pm:
            thumb.setIcon(QIcon(pm))
        self.reads.setIconSize(pm.size() if pm else self.reads.iconSize())
        channel = session().get(Channel, read.channel_id) if read.channel_id else None
        group = plate_group(read.plate)
        values = [f"{read.created_at:%d/%m %H:%M:%S}", display(read.plate),
                  channel.name if channel else "—", group.name if group else "Não cadastrada",
                  f"{read.confidence:.0%}", _label_text(read.id)]
        thumb.setData(Qt.ItemDataRole.UserRole, read.id)
        self.reads.setItem(row_, 0, thumb)
        for c, v in enumerate(values, start=1):
            item = QTableWidgetItem(v)
            if c == 2:
                f = item.font()
                f.setBold(True)
                item.setFont(f)
            if c == 4:
                item.setForeground(QColor(group.color if group else theme.MUTED))
            self.reads.setItem(row_, c, item)
        while self.reads.rowCount() > 500:
            self.reads.removeRow(self.reads.rowCount() - 1)

    def _register_selected(self) -> None:
        r = self.reads.currentRow()
        item = self.reads.item(r, 0) if r >= 0 else None
        if item is not None:
            self.open_register(item.data(Qt.ItemDataRole.UserRole))

    # --- veículos e grupos -------------------------------------------------
    def _vehicles_tab(self) -> QWidget:
        self.groups = QListWidget()
        self.groups.currentRowChanged.connect(lambda *_: self._reload_vehicles())
        g_add = QPushButton("+ Grupo")
        g_add.clicked.connect(lambda: self._edit_group(None))
        g_edit = QPushButton("Editar")
        g_edit.clicked.connect(lambda: self._edit_group(self._group()))
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.addWidget(QLabel("Grupos"))
        ll.addWidget(self.groups, 1)
        row = QHBoxLayout()
        row.addWidget(g_add)
        row.addWidget(g_edit)
        ll.addLayout(row)

        self.vehicles = QTableWidget(0, 5)
        self.vehicles.setHorizontalHeaderLabels(["Placa", "Proprietário", "Marca / modelo", "Cor",
                                                 "Observações"])
        self.vehicles.verticalHeader().hide()
        self.vehicles.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.vehicles.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.vehicles.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.vehicles.horizontalHeader().setStretchLastSection(True)
        self.vehicles.doubleClicked.connect(lambda *_: self._edit_vehicle())
        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar placa ou proprietário…")
        self.search.textChanged.connect(lambda *_: self._reload_vehicles())
        add = QPushButton("+ Cadastrar veículo")
        add.setObjectName("Primary")
        add.clicked.connect(lambda: self._new_vehicle())
        edit = QPushButton("Editar")
        edit.clicked.connect(lambda: self._edit_vehicle())
        imp = QPushButton("Importar lista")
        imp.setToolTip("Arquivo .txt ou .csv, uma placa por linha")
        imp.clicked.connect(lambda: self._import_list())
        delete = QPushButton("Excluir")
        delete.setObjectName("Danger")
        delete.clicked.connect(lambda: self._delete_vehicle())
        bar = QHBoxLayout()
        for b in (add, edit, imp, delete):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(self.search)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.addLayout(bar)
        rl.addWidget(self.vehicles, 1)
        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([240, 800])
        self._reload_groups()
        return splitter

    def _group(self) -> VehicleGroup | None:
        item = self.groups.currentItem()
        return session().get(VehicleGroup, item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _reload_groups(self) -> None:
        current = self._group()
        self.groups.clear()
        for g in session().scalars(select(VehicleGroup).order_by(VehicleGroup.name)):
            item = QListWidgetItem(f"{g.name}  ({len(g.vehicles)})" + (", com alarme" if g.alarm else ""))
            item.setData(Qt.ItemDataRole.UserRole, g.id)
            color_item_foreground(item, g.color)
            self.groups.addItem(item)
            if current and g.id == current.id:
                self.groups.setCurrentItem(item)
        if self.groups.currentRow() < 0 and self.groups.count():
            self.groups.setCurrentRow(0)

    def _reload_vehicles(self) -> None:
        group = self._group()
        q = select(Vehicle).order_by(Vehicle.plate)
        if group:
            q = q.where(Vehicle.group_id == group.id)
        text = self.search.text().strip().upper().replace("-", "")
        rows = [v for v in session().scalars(q)
                if not text or text in v.plate or text in v.owner.upper()]
        self.vehicles.setRowCount(len(rows))
        for r, v in enumerate(rows):
            for c, val in enumerate([display(v.plate), v.owner, v.brand, v.color, v.notes]):
                item = QTableWidgetItem(val)
                item.setData(Qt.ItemDataRole.UserRole, v.id)
                if c == 0 and v.photo_path:
                    pm = pixmap_from_file(v.photo_path, 64, 36)
                    if pm:
                        item.setIcon(QIcon(pm))
                self.vehicles.setItem(r, c, item)

    def _edit_group(self, group) -> None:
        dlg = GroupDialog("Grupo de veículos", group, self)
        if dlg.exec():
            g = group or VehicleGroup(name="")
            if dlg.apply_to(g):
                if group is None:
                    session().add(g)
                session().commit()
                self._reload_groups()
        dlg.deleteLater()

    def _selected_vehicle(self) -> Vehicle | None:
        row = self.vehicles.currentRow()
        item = self.vehicles.item(row, 0) if row >= 0 else None
        return session().get(Vehicle, item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _new_vehicle(self) -> None:
        dlg = VehicleDialog(parent=self)
        if self._group():
            dlg.group.setCurrentIndex(max(0, dlg.group.findData(self._group().id)))
        if dlg.exec():
            self._reload_groups()
            self._reload_vehicles()
        dlg.deleteLater()

    def _edit_vehicle(self) -> None:
        v = self._selected_vehicle()
        if v is None:
            return
        dlg = VehicleDialog(v, parent=self)
        if dlg.exec():
            self._reload_groups()
            self._reload_vehicles()
        dlg.deleteLater()

    def _delete_vehicle(self) -> None:
        v = self._selected_vehicle()
        if v and QMessageBox.question(self, "Excluir", f"Excluir a placa {display(v.plate)}?") \
                == QMessageBox.StandardButton.Yes:
            session().delete(v)
            session().commit()
            self._reload_groups()
            self._reload_vehicles()

    def _import_list(self) -> None:
        """Uma placa por linha; opcionalmente 'placa;proprietário;marca;cor'."""
        group = self._group()
        if group is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Lista de placas", "", "Texto (*.txt *.csv)")
        if not path:
            return
        added = invalid = 0
        with open(path, encoding="utf-8-sig", errors="ignore") as f:
            for line in f:
                parts = [p.strip() for p in line.replace(",", ";").split(";")]
                plate = normalize(parts[0]) if parts else None
                if plate is None:
                    invalid += bool(line.strip())
                    continue
                if session().scalars(select(Vehicle).where(Vehicle.plate == plate)).first():
                    continue
                extra = parts[1:] + ["", "", ""]
                session().add(Vehicle(plate=plate, owner=extra[0], brand=extra[1], color=extra[2],
                                      group_id=group.id))
                added += 1
        session().commit()
        self._reload_groups()
        self._reload_vehicles()
        QMessageBox.information(self, "Importar", f"{added} placa(s) adicionada(s) ao grupo "
                                                  f"'{group.name}'. {invalid} linha(s) inválida(s).")
