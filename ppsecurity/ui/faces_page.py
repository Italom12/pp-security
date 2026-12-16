"""Reconhecimento facial sobre o mosaico de câmeras.

- Visão "Câmeras": árvore de câmeras + mosaico; o painel ao lado configura a câmera selecionada.
  Com uma câmera só aberta, a faixa de baixo mostra os rostos de quem passa (todos, inclusive
  desconhecidos), com gênero e faixa etária.
- Visão "Banco de faces": pessoas cadastradas, grupos de alarme e privacidade (LGPD).
- Histórico: busca por dia, horário, câmera, gênero e idade; clicar num rosto cadastra a pessoa.
"""
import time
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QDate, QPointF, QRectF, QSize, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QProgressBar,
    QPushButton, QSpinBox, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QTimeEdit,
    QVBoxLayout, QWidget,
)
from sqlalchemy import func, select

from ..config import FACES_DIR
from ..core import auth
from ..core.db import (
    Channel, FaceCapture, FaceGroup, Person, PersonFace, get_setting, session, set_setting,
)
from . import theme
from .ai_common import TileOverlay, _pill, pixmap_from_file
from .crop import pick_and_crop, read_image, to_qimage, write_jpg
from .function_panel import (
    CameraCard, ChannelListDialog, FeatureSwitch, SidePanel, ViewSwitch, muted, resolve_channel,
    section_label, top_bar,
)
from .groups import GroupDialog, color_item_foreground
from .widgets import AppState, StatCard

_enroll_engine = None
FACE_CROP_HINT = ("Confira a foto. Se houver mais gente ou muito fundo, arraste para deixar só o "
                  "rosto (com um pouco de margem) e clique em Concluir.")
STRIP_SIZE = 6
UNKNOWN = "Desconhecido"
REGISTERED = "Cadastrados"            # pessoas sem grupo de alarme
REGISTERED_COLOR = theme.INFO
MIN_FACE_PHOTO = 60                   # foto enviada pelo usuário
MIN_FACE_CAPTURE = 36                 # rosto vindo de uma câmera (já é um recorte pequeno)
FACE_BOX_COLOR = "#a855f7"            # caixa roxa do rosto reconhecido sobre o vídeo
FACE_BOX_TTL = 1.0                    # s sem notícia do analisador: a caixa some


def enroll_engine():
    """Motor usado para cadastrar fotos (na thread da interface)."""
    global _enroll_engine
    from ..ai.face import FaceEngine, active_model
    if _enroll_engine is None or _enroll_engine.model != active_model():  # trocaram o modelo
        _enroll_engine = FaceEngine(active_model())
    return _enroll_engine


class FacePhoto:
    """Foto do cadastro já analisada: assinatura, caixa e pontos do rosto (na foto original)."""

    def __init__(self, img: np.ndarray, vec: np.ndarray | None, box, landmarks, path: str = "",
                 face_id: int | None = None):
        self.img, self.vec, self.box, self.landmarks = img, vec, box, landmarks
        self.path, self.face_id = path, face_id


def analyze_photo(img: np.ndarray, min_width: int = MIN_FACE_PHOTO, embed: bool = True) -> FacePhoto:
    """Acha o rosto da foto e gera a assinatura. ValueError com a explicação se não der."""
    if img is None or not img.size:
        raise ValueError("Não foi possível abrir a imagem.")
    engine = enroll_engine()
    used, face, pad = engine.find_main_face(img)
    if face is None:
        raise ValueError("Nenhum rosto encontrado nesta foto. Use uma foto de frente, bem "
                         "iluminada e mais de perto.")
    if face.width < min_width:
        raise ValueError("O rosto está muito pequeno na foto. Use uma foto de mais perto.")
    vec = engine.embed(used, face) if embed else None
    h, w = img.shape[:2]
    x1, y1, x2, y2 = face.box
    box = (max(0, x1 - pad), max(0, y1 - pad), min(w, x2 - pad), min(h, y2 - pad))
    return FacePhoto(img, vec, box, face.landmarks - pad)


def face_signature(img: np.ndarray) -> np.ndarray:
    return analyze_photo(img).vec


def photo_with_box(photo: FacePhoto, size: int) -> QPixmap:
    """Miniatura da foto com a caixa do rosto e os 5 pontos desenhados por cima."""
    pm = QPixmap.fromImage(to_qimage(photo.img))
    scale = min(size / max(1, pm.width()), size / max(1, pm.height()))
    pm = pm.scaled(int(pm.width() * scale), int(pm.height() * scale),
                   Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    if photo.box is None:
        return pm
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    x1, y1, x2, y2 = (v * scale for v in photo.box)
    p.setPen(QPen(QColor(theme.ACCENT), max(2.0, size / 110)))
    p.drawRoundedRect(int(x1), int(y1), int(x2 - x1), int(y2 - y1), 4, 4)
    if photo.landmarks is not None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 170))
        r = max(1.5, size / 150)
        for x, y in np.asarray(photo.landmarks).reshape(-1, 2):
            p.drawEllipse(int(x * scale - r), int(y * scale - r), int(2 * r), int(2 * r))
    p.end()
    return pm


class FaceBoxOverlay(TileOverlay):
    """Caixas dos rostos sobre a janela de vídeo: roxa com o nome para quem foi reconhecido,
    contorno claro e fino para desconhecido."""

    def __init__(self, tile):
        super().__init__(tile)
        self.faces: list[tuple[tuple, str | None]] = []   # ((x1, y1, x2, y2) de 0 a 1, nome)

    def set_faces(self, faces: list) -> None:
        if faces != self.faces:
            self.faces = faces
            self.update()

    def paintEvent(self, event) -> None:
        if not self.faces:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.frame_rect()
        for (x1, y1, x2, y2), name in self.faces:
            box = QRectF(r.left() + x1 * r.width(), r.top() + y1 * r.height(),
                         (x2 - x1) * r.width(), (y2 - y1) * r.height())
            if name:
                p.setPen(QPen(QColor(FACE_BOX_COLOR), 2.5))
                p.drawRoundedRect(box, 6, 6)
                _pill(p, QPointF(box.left(), max(r.top(), box.top() - 22)), name,
                      QColor(FACE_BOX_COLOR))
            else:
                p.setPen(QPen(QColor(255, 255, 255, 110), 1.2))
                p.drawRoundedRect(box, 6, 6)
        p.end()


def group_color(person: Person | None) -> str | None:
    if person is None:
        return None
    return person.group.color if person.group else REGISTERED_COLOR


def capture_texts(cap: FaceCapture) -> tuple[str, str]:
    """(título, subtítulo) de um rosto capturado, para cartões e listas."""
    from ..ai.age_gender import describe
    person = session().get(Person, cap.person_id) if cap.person_id else None
    title = person.name if person else UNKNOWN
    attrs = describe(cap.gender, cap.age_group)
    sub = f"{cap.created_at:%H:%M:%S}" + (f"\n{attrs}" if attrs else "")
    return title, sub


def capture_tooltip(cap: FaceCapture) -> str:
    title, _ = capture_texts(cap)
    ch = session().get(Channel, cap.channel_id) if cap.channel_id else None
    lines = [title]
    if cap.person_id:
        person = session().get(Person, cap.person_id)
        lines.append(person.group.name if person and person.group else REGISTERED)
        lines.append(f"Similaridade {cap.similarity:.0%}")
    if cap.gender or cap.age_group:
        lines.append(" ".join(x for x in (cap.gender, cap.age_group.lower()) if x) + " (estimado)")
    lines.append(f"{cap.created_at:%d/%m/%Y %H:%M:%S}" + (f", {ch.name}" if ch else ""))
    if not cap.person_id:
        lines.append("Clique para cadastrar esta pessoa")
    return "\n".join(lines)


# --- cadastro de pessoa ------------------------------------------------------------------
class PersonDialog(QDialog):
    def __init__(self, person: Person | None = None, parent=None, *,
                 photos: list[np.ndarray] | None = None, capture_id: int | None = None):
        super().__init__(parent)
        self.person = person
        self.capture_id = capture_id   # rosto do histórico que está sendo cadastrado
        self.setWindowTitle("Editar pessoa" if person else "Cadastrar pessoa")
        self.setMinimumWidth(760)
        self.code = QLineEdit(person.code if person else "")
        self.name = QLineEdit(person.name if person else "")
        self.name.setPlaceholderText("Nome completo")
        self.group = QComboBox()
        self.group.addItem(f"{REGISTERED} (sem alarme)", None)
        for g in session().scalars(select(FaceGroup).order_by(FaceGroup.name)):
            self.group.addItem(g.name + ("  (gera alarme)" if g.alarm else ""), g.id)
        if person and person.group_id:
            self.group.setCurrentIndex(max(0, self.group.findData(person.group_id)))
        self.notes = QLineEdit(person.notes if person else "")
        self.photos: list[FacePhoto] = []
        self.removed: list[int] = []   # PersonFace a apagar ao salvar

        form = QFormLayout()
        form.addRow("Código / matrícula", self.code)
        form.addRow("Nome*", self.name)
        form.addRow("Grupo", self.group)
        form.addRow("Observações", self.notes)
        hint = muted("Fotos de frente, bem iluminadas, sem óculos escuros ou boné. Duas ou "
                     "três fotos ajudam. O quadro âmbar é o rosto cadastrado.")
        left = QVBoxLayout()
        left.addLayout(form)
        left.addWidget(hint)
        left.addStretch(1)

        self.preview = QLabel()
        self.preview.setFixedSize(260, 260)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setStyleSheet(f"background: {theme.VIDEO_BG}; border-radius: 12px;"
                                   f" color: {theme.MUTED};")
        self.thumbs = QListWidget()
        self.thumbs.setViewMode(QListWidget.ViewMode.IconMode)
        self.thumbs.setIconSize(QSize(64, 64))
        self.thumbs.setFixedHeight(92)
        self.thumbs.setFlow(QListWidget.Flow.LeftToRight)
        self.thumbs.setWrapping(False)
        self.thumbs.setMovement(QListWidget.Movement.Static)
        self.thumbs.currentRowChanged.connect(lambda *_: self._show_preview())
        self.photo_label = muted("")
        add_photo = QPushButton("Adicionar fotos…")
        add_photo.clicked.connect(lambda: self._add_photos())
        self.remove_photo = QPushButton("Remover foto")
        self.remove_photo.clicked.connect(lambda: self._remove_photo())
        pbar = QHBoxLayout()
        pbar.addWidget(add_photo)
        pbar.addWidget(self.remove_photo)
        pbar.addStretch(1)
        right = QVBoxLayout()
        right.addWidget(section_label("Fotos do rosto"))
        right.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignHCenter)
        right.addWidget(self.thumbs)
        right.addWidget(self.photo_label)
        right.addLayout(pbar)

        body = QHBoxLayout()
        body.setSpacing(20)
        body.addLayout(left, 1)
        body.addLayout(right)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Salvar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(lambda: self._save())
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(14)
        lay.addLayout(body, 1)
        lay.addWidget(buttons)

        if person is not None:
            for pf in person.faces:
                img = read_image(pf.image_path) if pf.image_path and Path(pf.image_path).is_file() else None
                if img is None:
                    continue
                try:
                    shown = analyze_photo(img, min_width=1, embed=False)
                    box, lm = shown.box, shown.landmarks
                except ValueError:
                    box = lm = None
                self._append(FacePhoto(img, None, box, lm, pf.image_path, pf.id))
        for img in photos or []:
            self.add_photo(img, MIN_FACE_CAPTURE if capture_id else MIN_FACE_PHOTO)
        self._update_label()

    def _append(self, photo: FacePhoto) -> None:
        self.photos.append(photo)
        item = QListWidgetItem(QIcon(photo_with_box(photo, 128)), "")
        item.setToolTip("Foto já cadastrada" if photo.face_id else "Foto nova")
        self.thumbs.addItem(item)
        self.thumbs.setCurrentRow(self.thumbs.count() - 1)

    def add_photo(self, img: np.ndarray, min_width: int = MIN_FACE_PHOTO) -> bool:
        """Analisa a foto; sem rosto (ou rosto pequeno), avisa e não guarda."""
        try:
            photo = analyze_photo(img, min_width)
        except (ValueError, FileNotFoundError) as e:
            QMessageBox.warning(self, "Foto não aproveitada", str(e))
            return False
        self._append(photo)
        self._update_label()
        return True

    def _add_photos(self) -> None:
        for img in pick_and_crop(self, "Foto do rosto", FACE_CROP_HINT, multiple=True):
            self.add_photo(img)

    def _remove_photo(self) -> None:
        row = self.thumbs.currentRow()
        if row < 0:
            return
        photo = self.photos.pop(row)
        if photo.face_id:
            self.removed.append(photo.face_id)
        self.thumbs.takeItem(row)
        self._update_label()
        self._show_preview()

    def new_photos(self) -> list[FacePhoto]:
        return [p for p in self.photos if p.face_id is None]

    def _update_label(self) -> None:
        old = len(self.photos) - len(self.new_photos())
        new = len(self.new_photos())
        parts = []
        if old:
            parts.append(f"{old} foto(s) cadastrada(s)")
        if new:
            parts.append(f"{new} foto(s) nova(s) para cadastrar")
        self.photo_label.setText(", ".join(parts) if parts else
                                 "Nenhuma foto ainda. Adicione ao menos uma foto do rosto.")
        self.remove_photo.setEnabled(bool(self.photos))
        if not self.photos:
            self.preview.setPixmap(QPixmap())
            self.preview.setText("Sem foto")

    def _show_preview(self) -> None:
        row = self.thumbs.currentRow()
        if 0 <= row < len(self.photos):
            self.preview.setPixmap(photo_with_box(self.photos[row], 256))

    def _save(self) -> None:
        name = self.name.text().strip()
        if not name:
            QMessageBox.warning(self, "Cadastro", "Informe o nome.")
            return
        if not self.photos:
            QMessageBox.warning(self, "Cadastro", "Adicione ao menos uma foto do rosto.")
            return
        try:
            from ..ai.face import to_bytes
            model = enroll_engine().kind  # o mesmo motor que gerou as assinaturas das fotos
        except FileNotFoundError as e:
            QMessageBox.warning(self, "Foto", str(e))
            return
        person = self.person or Person(name=name)
        person.name, person.code, person.notes = name, self.code.text().strip(), self.notes.text().strip()
        person.group_id = self.group.currentData()
        if self.person is None:
            session().add(person)
        session().flush()  # garante o id para nomear as fotos
        for pf in list(person.faces):
            if pf.id in self.removed:
                Path(pf.image_path).unlink(missing_ok=True)
                person.faces.remove(pf)
                session().delete(pf)
        FACES_DIR.mkdir(parents=True, exist_ok=True)
        n = len(person.faces) + 1
        for photo in self.new_photos():
            dst = FACES_DIR / f"pessoa_{person.id}_{n}.jpg"
            while dst.exists():
                n += 1
                dst = FACES_DIR / f"pessoa_{person.id}_{n}.jpg"
            write_jpg(photo.img, dst)
            person.faces.append(PersonFace(model=model, embedding=to_bytes(photo.vec), image_path=str(dst)))
            n += 1
        if self.capture_id:
            cap = session().get(FaceCapture, self.capture_id)
            if cap is not None and cap.person_id is None:
                cap.person_id = person.id
        session().commit()
        auth.audit("Pessoa cadastrada" if self.person is None else "Cadastro de pessoa alterado",
                   f"{person.name} ({len(person.faces)} foto(s))")
        self.person = person
        self.accept()

    def reject(self) -> None:
        session().rollback()
        super().reject()


def register_from_capture(parent, capture_id: int, manager=None) -> Person | None:
    """Abre o cadastro com a foto do rosto capturado. Devolve a pessoa salva."""
    cap = session().get(FaceCapture, capture_id)
    if cap is None:
        return None
    try:
        enroll_engine()
    except FileNotFoundError as e:
        QMessageBox.warning(parent, "IA", f"{e}\nRode o instalar.bat para baixar os modelos.")
        return None
    img = read_image(cap.image_path) if cap.image_path and Path(cap.image_path).is_file() else None
    if img is None:
        QMessageBox.warning(parent, "Cadastro", "A foto deste rosto não está mais disponível.")
        return None
    dlg = PersonDialog(None, parent, photos=[img], capture_id=capture_id)
    person = dlg.person if dlg.exec() else None
    dlg.deleteLater()
    if person is not None and manager is not None:
        manager.reload_gallery()
    return person


def edit_person(parent, person: Person, manager=None) -> bool:
    try:
        enroll_engine()
    except FileNotFoundError as e:
        QMessageBox.warning(parent, "IA", f"{e}\nRode o instalar.bat para baixar os modelos.")
        return False
    dlg = PersonDialog(person, parent)
    ok = bool(dlg.exec())
    dlg.deleteLater()
    if ok and manager is not None:
        manager.reload_gallery()
    return ok


# --- histórico ---------------------------------------------------------------------------
class FaceHistoryDialog(QDialog):
    """Rostos capturados num dia e horário; clicar num desconhecido abre o cadastro."""

    registered = Signal(int)  # id da pessoa cadastrada a partir de um rosto

    def __init__(self, manager=None, parent=None, channel_id: int | None = None):
        super().__init__(parent)
        self.manager = manager
        self.setWindowTitle("Histórico de rostos")
        self.resize(1060, 700)
        self.date = QDateEdit(QDate.currentDate())
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("dd/MM/yyyy")
        self.t_from = QTimeEdit(QTime(0, 0))
        self.t_to = QTimeEdit(QTime(23, 59))
        for t in (self.t_from, self.t_to):
            t.setDisplayFormat("HH:mm")
        self.camera = QComboBox()
        self.camera.addItem("Todas as câmeras", None)
        for ch in session().scalars(select(Channel).order_by(Channel.device_id, Channel.number)):
            self.camera.addItem(ch.name, ch.id)
        if channel_id:
            self.camera.setCurrentIndex(max(0, self.camera.findData(channel_id)))
        self.who = QComboBox()
        for text, key in (("Todos os rostos", ""), ("Só desconhecidos", "unknown"),
                          ("Só cadastrados", "known")):
            self.who.addItem(text, key)
        from ..ai.age_gender import AGE_GROUPS, GENDERS
        self.gender = QComboBox()
        self.gender.addItem("Homens e mulheres", "")
        for g in GENDERS:
            self.gender.addItem(g, g)
        self.age = QComboBox()
        self.age.addItem("Todas as idades", "")
        for a in AGE_GROUPS:
            self.age.addItem(a, a)
        search = QPushButton("Buscar")
        search.setObjectName("Primary")
        search.clicked.connect(lambda: self.search())

        filters = QFrame()
        filters.setObjectName("Glass")
        grid = QGridLayout(filters)
        grid.setContentsMargins(16, 12, 16, 12)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        cols = [("Dia", self.date), ("Das", self.t_from), ("Até", self.t_to), ("Câmera", self.camera),
                ("Quem", self.who), ("Gênero", self.gender), ("Faixa etária", self.age)]
        for c, (label, w) in enumerate(cols):
            grid.addWidget(section_label(label), 0, c)
            grid.addWidget(w, 1, c)
        grid.addWidget(search, 1, len(cols))
        grid.setColumnStretch(3, 1)

        self.summary = muted("")
        self.grid = QListWidget()
        self.grid.setViewMode(QListWidget.ViewMode.IconMode)
        self.grid.setIconSize(QSize(112, 112))
        self.grid.setGridSize(QSize(136, 186))
        self.grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.grid.setMovement(QListWidget.Movement.Static)
        self.grid.setWordWrap(True)
        self.grid.setSpacing(6)
        self.grid.itemClicked.connect(lambda item: self.open_capture(item.data(Qt.ItemDataRole.UserRole)))
        close = QPushButton("Fechar")
        close.clicked.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.addWidget(muted("Clique num desconhecido para cadastrar. Gênero e idade são "
                               "estimativas."), 1)
        bottom.addWidget(close)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)
        lay.addWidget(filters)
        lay.addWidget(self.summary)
        lay.addWidget(self.grid, 1)
        lay.addLayout(bottom)

    def _range(self) -> tuple[datetime, datetime]:
        day = self.date.date().toPython()
        t1, t2 = self.t_from.time().toPython(), self.t_to.time().toPython()
        start = datetime.combine(day, t1)
        end = datetime.combine(day, t2) + timedelta(seconds=59.999)
        return (start, end) if start <= end else (end, start)

    def query(self):
        start, end = self._range()
        q = select(FaceCapture).where(FaceCapture.created_at >= start, FaceCapture.created_at <= end)
        if self.camera.currentData():
            q = q.where(FaceCapture.channel_id == self.camera.currentData())
        if self.who.currentData() == "unknown":
            q = q.where(FaceCapture.person_id.is_(None))
        elif self.who.currentData() == "known":
            q = q.where(FaceCapture.person_id.is_not(None))
        if self.gender.currentData():
            q = q.where(FaceCapture.gender == self.gender.currentData())
        if self.age.currentData():
            q = q.where(FaceCapture.age_group == self.age.currentData())
        return q.order_by(FaceCapture.created_at.desc())

    def search(self) -> int:
        caps = list(session().scalars(self.query().limit(600)))
        start, end = self._range()
        filters = ", ".join(w.currentText() for w in (self.camera, self.who, self.gender, self.age))
        auth.audit("Consulta ao histórico de rostos",
                   f"{start:%d/%m/%Y %H:%M} a {end:%H:%M}; {filters}; {len(caps)} resultado(s)")
        self.grid.clear()
        for cap in caps:
            title, sub = capture_texts(cap)
            item = QListWidgetItem(f"{title}\n{sub}")
            item.setData(Qt.ItemDataRole.UserRole, cap.id)
            item.setToolTip(capture_tooltip(cap))
            pm = pixmap_from_file(cap.image_path, 112, 112)
            if pm:
                item.setIcon(QIcon(pm))
            color = group_color(session().get(Person, cap.person_id)) if cap.person_id else None
            if color:
                item.setForeground(QColor(color))  # a foto fica no ícone; a cor vai no texto
            self.grid.addItem(item)
        more = " (só os 600 mais recentes; estreite o horário)" if len(caps) == 600 else ""
        self.summary.setText(f"{len(caps)} rosto(s) encontrado(s){more}." if caps else
                             "Nenhum rosto neste período. Mude o dia ou os filtros.")
        return len(caps)

    def open_capture(self, capture_id: int) -> None:
        cap = session().get(FaceCapture, capture_id)
        if cap is None:
            return
        if cap.person_id:
            person = session().get(Person, cap.person_id)
            if person is not None and edit_person(self, person, self.manager):
                self.search()
            return
        person = register_from_capture(self, capture_id, self.manager)
        if person is not None:
            self.registered.emit(person.id)
            self.search()


# --- tela ----------------------------------------------------------------------------------
class FacesPage(QWidget):
    def __init__(self, state: AppState, manager, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.manager = manager
        self.strip_channel = 0
        self.panel_channel = 0
        from .capture_strip import CaptureStrip
        from .mosaic import CameraMosaic

        self.strip = CaptureStrip("Pessoas na câmera", visible_count=STRIP_SIZE)
        self.strip.set_empty_text("Nenhum rosto ainda. Ligue o reconhecimento no painel ao lado.")
        self.strip.item_clicked.connect(lambda key: self.open_capture(key))
        self.strip.history_requested.connect(lambda: self.open_history(self.strip_channel))
        self.panel = self._side_panel()
        self.mosaic = CameraMosaic(state, self, side=self.panel, bottom=self.strip, default_layout=4)
        self.strip.hide()

        self.stack = QStackedWidget()
        self.stack.addWidget(self.mosaic)
        self.stack.addWidget(self._database_view())
        self.views = ViewSwitch(["Câmeras", "Banco de faces"])
        self.views.changed.connect(self.stack.setCurrentIndex)
        history = QPushButton("Histórico de rostos")
        history.setToolTip("Buscar rostos por dia e horário, câmera, gênero e idade")
        history.clicked.connect(lambda: self.open_history())
        all_cams = QPushButton("Todas as câmeras")
        all_cams.setToolTip("Ligar ou desligar o reconhecimento em várias câmeras de uma vez")
        all_cams.clicked.connect(lambda: self._all_cameras())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(top_bar("Reconhecimento facial", self.views, history, all_cams))
        lay.addWidget(self.stack, 1)

        self.mosaic.selected_channel.connect(lambda cid: self._on_selected(cid))
        self.mosaic.channels_changed.connect(lambda ids: self._on_channels(ids))
        manager.face_seen.connect(self._on_face_seen)
        manager.face_boxes.connect(self._on_face_boxes)
        manager.status_changed.connect(self._on_status)
        self._boxes: dict[int, tuple[float, list]] = {}   # canal -> (quando chegou, caixas)
        self._names: dict[int, str] = {}
        self._overlays: dict = {}
        self._box_timer = QTimer(self, interval=250)
        self._box_timer.timeout.connect(self._expire_boxes)
        self._box_timer.start()
        state.devices_changed.connect(lambda: self._on_selected(self._selected()))

    # --- painel ao lado do mosaico ------------------------------------------
    def _side_panel(self) -> SidePanel:
        panel = SidePanel(theme.Icon.FACE, theme.ACCENT, "Reconhecimento facial",
                          "Clique numa câmera do mosaico para configurar.")
        self.camera_card = CameraCard("Abra uma câmera pela lista e clique nela no mosaico.")
        panel.add(self.camera_card)
        self.enable = FeatureSwitch("face_enabled", "Ligar reconhecimento", self.manager)
        self.enable.feature_changed.connect(lambda *_: self._refresh_side())
        panel.add(self.enable)
        panel.add(section_label("Similaridade mínima"))
        self.threshold = QSpinBox()
        self.threshold.setRange(0, 90)
        self.threshold.setSuffix(" %")
        self.threshold.setSpecialValueText("Padrão do modelo")
        self.threshold.setToolTip("Maior: menos enganos, mas reconhece menos.")
        self.threshold.valueChanged.connect(lambda v: self._set_threshold(v))
        panel.add(self.threshold)
        self.threshold_hint = muted("")
        panel.add(self.threshold_hint)
        self.ready_hint = muted("")
        panel.add(self.ready_hint)
        self.s_faces = StatCard("Rostos hoje", "CardValue", theme.Icon.FACE,
                                theme.ACCENT, flat=True)
        self.s_known = StatCard("Reconhecidos hoje", "ValueOk", theme.Icon.PEOPLE,
                                theme.OK, flat=True)
        panel.add(self.s_faces)
        panel.add(self.s_known)
        panel.add(section_label("Reconhecidos recentes"))
        self.recent = QListWidget()
        self.recent.setViewMode(QListWidget.ViewMode.IconMode)
        self.recent.setIconSize(QSize(72, 72))
        self.recent.setGridSize(QSize(92, 128))
        self.recent.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.recent.setMovement(QListWidget.Movement.Static)
        self.recent.setWordWrap(True)
        self.recent.setMinimumHeight(260)
        self.recent.itemClicked.connect(lambda item: self.open_capture(item.data(Qt.ItemDataRole.UserRole)))
        panel.add(self.recent, 1)
        self._fill_recent()
        self._refresh_side()
        return panel

    def _fill_recent(self) -> None:
        self.recent.clear()
        for cap in session().scalars(select(FaceCapture).where(FaceCapture.person_id.is_not(None))
                                     .order_by(FaceCapture.created_at.desc()).limit(60)):
            self._add_recent(cap, at_end=True)

    def _selected(self) -> int:
        tile = self.mosaic.grid.selected if hasattr(self, "mosaic") else None
        return resolve_channel(tile.channel_id or 0 if tile else 0,
                               self.mosaic.channel_ids() if hasattr(self, "mosaic") else [])

    def _on_selected(self, channel_id: int) -> None:
        self.panel_channel = resolve_channel(channel_id, self.mosaic.channel_ids())
        self._refresh_side()

    def _refresh_side(self) -> None:
        cid = self.panel_channel
        ch = session().get(Channel, cid) if cid else None
        if ch is None:
            self.panel_channel = cid = 0
        self.camera_card.set_channel(cid, self.manager.status.get(cid, "") if cid else "")
        self.enable.set_channel(cid)
        self.threshold.blockSignals(True)
        self.threshold.setValue(int(round((ch.face_threshold or 0) * 100)) if ch else 0)
        self.threshold.blockSignals(False)
        self.threshold.setEnabled(ch is not None)
        self._threshold_hint()
        start = datetime.combine(datetime.now().date(), datetime.min.time())
        q = select(func.count(FaceCapture.id)).where(FaceCapture.created_at >= start)
        if cid:
            q = q.where(FaceCapture.channel_id == cid)
        total = session().scalar(q) or 0
        known = session().scalar(q.where(FaceCapture.person_id.is_not(None))) or 0
        self.s_faces.value.setText(str(total))
        self.s_known.value.setText(str(known))
        self.s_faces.setVisible(bool(cid))
        self.s_known.setVisible(bool(cid))

    def _threshold_hint(self) -> None:
        try:
            from ..ai.face import DEFAULT_THRESHOLD, model_name
            default = DEFAULT_THRESHOLD.get(model_name(), 0.4)
        except FileNotFoundError:
            default = 0.4
        self.threshold.setSpecialValueText(f"Padrão do modelo ({default:.0%})")
        self.threshold_hint.setText("Enganos: aumente. Não reconhece: diminua (mínimo 20%).")
        gallery = self.manager.ctx.gallery
        people = len(set(gallery.person_ids))
        if self.manager.face_reenroll.running():
            self.ready_hint.setText("Preparando o cadastro para o modelo atual…")
        elif people:
            self.ready_hint.setText(f"Cadastro pronto: {people} pessoa(s) para reconhecer.")
        else:
            self.ready_hint.setText("Nenhuma pessoa do cadastro pronta para reconhecer: todos "
                                    "aparecem como desconhecidos. Cadastre em Banco de faces.")

    def _set_threshold(self, value: int) -> None:
        ch = session().get(Channel, self.panel_channel) if self.panel_channel else None
        if ch is None:
            return
        if 0 < value < 20:  # abaixo de 20% qualquer rosto "seria" alguém do cadastro
            self.threshold.setValue(20)
            return
        ch.face_threshold = value / 100.0
        session().commit()
        self.manager.sync()

    def _on_status(self, channel_id: int, text: str) -> None:
        if channel_id == self.panel_channel:
            self.camera_card.set_status(text)

    def _all_cameras(self) -> None:
        dlg = ChannelListDialog("Facial nas câmeras", "face_enabled", "Facial ligado",
                                self.manager, self)
        dlg.exec()
        dlg.deleteLater()
        self._refresh_side()

    # --- faixa de rostos -------------------------------------------------------
    def _on_channels(self, ids: list[int]) -> None:
        """Faixa só com exatamente uma câmera aberta no mosaico."""
        opened = [c for c in ids if c]
        single = opened[0] if len(opened) == 1 else 0
        if single != self.strip_channel:
            self.strip_channel = single
            self.strip.clear()
            if single:
                ch = session().get(Channel, single)
                self.strip.set_subtitle(ch.name if ch else "")
                recent = list(session().scalars(
                    select(FaceCapture).where(FaceCapture.channel_id == single)
                    .order_by(FaceCapture.created_at.desc()).limit(STRIP_SIZE)))
                for cap in reversed(recent):
                    self._strip_add(cap, animate=False)
        self.mosaic.set_bottom_visible(bool(single))
        self._on_selected(self._selected())

    def _strip_add(self, cap: FaceCapture, animate: bool = True) -> None:
        title, sub = capture_texts(cap)
        person = session().get(Person, cap.person_id) if cap.person_id else None
        ms = self.strip.animation_ms
        if not animate:
            self.strip.animation_ms = 0
        self.strip.add(cap.id, cap.image_path, title, sub, group_color(person), capture_tooltip(cap))
        self.strip.animation_ms = ms

    def _add_recent(self, cap: FaceCapture, at_end: bool = False) -> None:
        for i in range(self.recent.count()):  # mesma captura atualizada (gênero/idade)
            if self.recent.item(i).data(Qt.ItemDataRole.UserRole) == cap.id:
                self.recent.takeItem(i)
                break
        title, sub = capture_texts(cap)
        item = QListWidgetItem(f"{title}\n{sub.splitlines()[0]}")
        item.setData(Qt.ItemDataRole.UserRole, cap.id)
        item.setToolTip(capture_tooltip(cap))
        pm = pixmap_from_file(cap.image_path, 72, 72)
        if pm:
            item.setIcon(QIcon(pm))
        item.setForeground(QColor(group_color(session().get(Person, cap.person_id))))
        if at_end:
            self.recent.addItem(item)
        else:
            self.recent.insertItem(0, item)
            while self.recent.count() > 60:
                self.recent.takeItem(self.recent.count() - 1)

    def _on_face_seen(self, capture_id: int) -> None:
        cap = session().get(FaceCapture, capture_id)
        if cap is None:
            return
        if cap.person_id:
            self._add_recent(cap)
        if self.strip_channel and cap.channel_id == self.strip_channel:
            self._strip_add(cap)
        if cap.channel_id == self.panel_channel or not self.panel_channel:
            self._refresh_side()

    def open_capture(self, capture_id: int) -> None:
        """Clique num rosto: desconhecido abre o cadastro; conhecido abre a pessoa."""
        cap = session().get(FaceCapture, capture_id)
        if cap is None:
            return
        if cap.person_id:
            person = session().get(Person, cap.person_id)
            if person is not None and edit_person(self, person, self.manager):
                self._after_people_change()
            return
        if register_from_capture(self, capture_id, self.manager) is not None:
            self._after_people_change()
            if self.strip_channel == cap.channel_id:
                self._strip_add(session().get(FaceCapture, capture_id))

    def open_history(self, channel_id: int | None = None) -> FaceHistoryDialog:
        dlg = FaceHistoryDialog(self.manager, self, channel_id or None)
        dlg.registered.connect(lambda *_: self._after_people_change())
        dlg.search()
        dlg.exec()
        dlg.deleteLater()
        return dlg

    def _after_people_change(self) -> None:
        """Cadastro mudou (incluir, editar, excluir): nomes na faixa, nos recentes e nas caixas
        sobre o vídeo são refeitos; quem foi excluído vira desconhecido na hora."""
        self._names.clear()
        self._reload_groups()
        self._reload_people()
        self._fill_recent()
        if self.strip_channel:
            ids, self.strip_channel = self.mosaic.channel_ids(), 0
            self._on_channels(ids)
        self._paint_boxes()

    # --- caixas dos rostos sobre o vídeo ------------------------------------------
    def _person_name(self, person_id: int) -> str | None:
        if person_id not in self._names:
            p = session().get(Person, person_id)
            self._names[person_id] = p.name if p else None
        return self._names[person_id]

    def _on_face_boxes(self, channel_id: int, boxes: list) -> None:
        self._boxes[channel_id] = (time.monotonic(), boxes)
        self._paint_boxes()

    def _expire_boxes(self) -> None:
        now = time.monotonic()
        old = [c for c, (t, _b) in self._boxes.items() if now - t > FACE_BOX_TTL]
        for c in old:
            del self._boxes[c]
        if old:
            self._paint_boxes()

    def _paint_boxes(self) -> None:
        for tile in self.mosaic.grid.tiles:
            entry = self._boxes.get(tile.channel_id) if tile.channel_id else None
            ov = self._overlays.get(tile)
            if ov is None:
                if not entry:
                    continue
                ov = self._overlays[tile] = FaceBoxOverlay(tile)
            faces = []
            for x1, y1, x2, y2, pid in (entry[1] if entry else []):
                name = self._person_name(pid) if pid else None
                faces.append(((x1, y1, x2, y2), name))
            ov.set_faces(faces)

    # --- banco de faces ---------------------------------------------------------
    def _database_view(self) -> QWidget:
        host = QWidget()
        lay = QHBoxLayout(host)
        lay.setContentsMargins(18, 8, 18, 18)
        lay.setSpacing(14)
        lay.addWidget(self._people_box(), 1)
        side = QVBoxLayout()
        side.setSpacing(14)
        side.addWidget(self._model_box())
        side.addWidget(self._privacy_box(), 1)
        lay.addLayout(side)
        return host

    def _model_box(self) -> QWidget:
        from ..ai import face
        box = QFrame()
        box.setObjectName("Glass")
        box.setFixedWidth(300)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        t = QLabel("Modelo de reconhecimento")
        t.setObjectName("SectionTitle")
        lay.addWidget(t)
        self.face_model = QComboBox()
        for key, label in face.FACE_MODELS.items():
            self.face_model.addItem(label, key)
        if not face.buffalo_available():
            item = self.face_model.model().item(self.face_model.findData(face.BUFFALO))
            item.setEnabled(False)
            item.setToolTip("Arquivos do modelo ausentes. Rode o instalar.bat com internet.")
        self.face_model.setCurrentIndex(max(0, self.face_model.findData(face.active_model())))
        self.face_model.activated.connect(lambda *_: self._choose_face_model())
        lay.addWidget(self.face_model)
        lay.addWidget(muted(
            "Padrão: buffalo_l, mais preciso. Licença InsightFace só para pesquisa não comercial "
            "(uso por decisão do cliente). Antes de vender: comprar a licença ou voltar ao "
            "AuraFace (livre para uso comercial)."))
        self.reenroll_label = muted("")
        self.reenroll_bar = QProgressBar()
        self.reenroll_bar.setTextVisible(False)
        self.reenroll_bar.setFixedHeight(6)
        lay.addWidget(self.reenroll_label)
        lay.addWidget(self.reenroll_bar)
        self.reenroll_label.hide()
        self.reenroll_bar.hide()
        job = self.manager.face_reenroll
        job.started.connect(self._reenroll_started)
        job.progress.connect(self._reenroll_progress)
        job.finished.connect(self._reenroll_finished)
        return box

    def _choose_face_model(self) -> None:
        from ..ai.face import FACE_MODELS, active_model
        new = self.face_model.currentData()
        old = active_model()
        if new == old:
            return
        from .authorize import require_supervisor
        if not require_supervisor(self, "Trocar o modelo de reconhecimento facial"):
            self.face_model.setCurrentIndex(self.face_model.findData(old))
            return
        n = session().scalar(select(func.count(PersonFace.id))) or 0
        if n and QMessageBox.question(
                self, "Modelo de reconhecimento",
                f"O cadastro ({n} foto(s)) será refeito com o novo modelo. Até terminar, "
                "algumas pessoas podem não ser reconhecidas. Trocar?") != QMessageBox.StandardButton.Yes:
            self.face_model.setCurrentIndex(self.face_model.findData(old))
            return
        self.set_face_model(new)
        auth.audit("Modelo de reconhecimento facial alterado", f"{FACE_MODELS[old]} para {FACE_MODELS[new]}")

    def set_face_model(self, model: str) -> None:
        from ..analytics.face_reenroll import switch_face_model
        global _enroll_engine
        _enroll_engine = None
        model = switch_face_model(self.manager, model)
        self.face_model.setCurrentIndex(self.face_model.findData(model))
        self._threshold_hint()

    def _reenroll_started(self, total: int) -> None:
        self.reenroll_bar.setRange(0, total)
        self.reenroll_bar.setValue(0)
        self.reenroll_label.setText(f"Refazendo o cadastro: 0 de {total} foto(s).")
        self.reenroll_label.show()
        self.reenroll_bar.show()

    def _reenroll_progress(self, done: int, total: int) -> None:
        self.reenroll_bar.setValue(done)
        self.reenroll_label.setText(f"Refazendo o cadastro: {done} de {total} foto(s).")

    def _reenroll_finished(self, done: int, failed: int) -> None:
        self.reenroll_bar.hide()
        text = f"Cadastro refeito: {done} foto(s)."
        if failed:
            text += f" {failed} sem rosto ou sem arquivo: cadastre fotos novas."
        self.reenroll_label.setText(text)
        self.reenroll_label.show()

    def _people_box(self) -> QWidget:
        self.groups = QListWidget()
        self.groups.currentRowChanged.connect(lambda *_: self._reload_people())
        g_add = QPushButton("+ Grupo de alarme")
        g_add.clicked.connect(lambda: self._edit_group(None))
        self.g_edit = QPushButton("Editar")
        self.g_edit.clicked.connect(lambda: self._edit_group(self._group()))
        self.g_del = QPushButton("Excluir")
        self.g_del.setObjectName("Danger")
        self.g_del.clicked.connect(lambda: self._delete_group())
        left = QFrame()
        left.setObjectName("Glass")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(14, 12, 14, 12)
        t = QLabel("Grupos")
        t.setObjectName("SectionTitle")
        ll.addWidget(t)
        ll.addWidget(muted("Cadastrados: sem alarme. Grupos de alarme: tocam quando a pessoa "
                           "aparece."))
        ll.addWidget(self.groups, 1)
        ll.addWidget(g_add)
        row = QHBoxLayout()
        row.addWidget(self.g_edit)
        row.addWidget(self.g_del)
        ll.addLayout(row)

        self.people = QTableWidget(0, 5)
        self.people.setHorizontalHeaderLabels(["Nome", "Código", "Grupo", "Fotos", "Observações"])
        self.people.verticalHeader().hide()
        self.people.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.people.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.people.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.people.horizontalHeader().setStretchLastSection(True)
        self.people.doubleClicked.connect(lambda *_: self._edit_person())
        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar por nome ou código…")
        self.search.textChanged.connect(lambda *_: self._reload_people())
        p_add = QPushButton("+ Cadastrar pessoa")
        p_add.setObjectName("Primary")
        p_add.clicked.connect(lambda: self._add_person())
        p_edit = QPushButton("Editar / adicionar fotos")
        p_edit.clicked.connect(lambda: self._edit_person())
        p_del = QPushButton("Excluir")
        p_del.setObjectName("Danger")
        p_del.clicked.connect(lambda: self._delete_person())
        bar = QHBoxLayout()
        for b in (p_add, p_edit, p_del):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(self.search)
        right = QFrame()
        right.setObjectName("Glass")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.addLayout(bar)
        rl.addWidget(self.people, 1)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([260, 800])
        self._reload_groups()
        return splitter

    def _privacy_box(self) -> QWidget:
        from ..analytics.manager import UNKNOWN_FACES_DAYS, unknown_faces_days
        box = QFrame()
        box.setObjectName("Glass")
        box.setFixedWidth(300)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        t = QLabel("Privacidade (LGPD)")
        t.setObjectName("SectionTitle")
        lay.addWidget(t)
        lay.addWidget(section_label("Guardar rostos das câmeras por"))
        self.retention = QSpinBox()
        self.retention.setRange(1, 90)
        self.retention.setSuffix(" dia(s)")
        self.retention.setValue(unknown_faces_days())
        self.retention.valueChanged.connect(lambda v: self._set_retention(v))
        lay.addWidget(self.retention)
        lay.addWidget(muted(
            "Rostos de quem passa (foto e assinatura) são apagados após o prazo. "
            f"Padrão: {UNKNOWN_FACES_DAYS} dias. Fotos do cadastro e rostos em ocorrências "
            "ficam guardados."))
        lay.addWidget(muted("Toda busca no histórico vai para a auditoria."))
        lay.addStretch(1)
        return box

    def _set_retention(self, days: int) -> None:
        set_setting("unknown_faces_days", int(days))
        auth.audit("Prazo dos rostos que passaram nas câmeras alterado", f"{days} dia(s)")
        self.manager.purge_unknown_faces()

    def _group(self) -> FaceGroup | None:
        item = self.groups.currentItem()
        gid = item.data(Qt.ItemDataRole.UserRole) if item else None
        return session().get(FaceGroup, gid) if gid else None

    def _reload_groups(self) -> None:
        current = self._group()
        self.groups.clear()
        total = session().scalar(select(func.count(Person.id))) or 0
        item = QListWidgetItem(f"{REGISTERED}  ({total})")
        item.setData(Qt.ItemDataRole.UserRole, 0)
        item.setToolTip("Todas as pessoas cadastradas")
        color_item_foreground(item, REGISTERED_COLOR)
        self.groups.addItem(item)
        for g in session().scalars(select(FaceGroup).order_by(FaceGroup.name)):
            item = QListWidgetItem(f"{g.name}  ({len(g.persons)})" + ("  alarme" if g.alarm else ""))
            item.setData(Qt.ItemDataRole.UserRole, g.id)
            color_item_foreground(item, g.color)
            self.groups.addItem(item)
            if current and g.id == current.id:
                self.groups.setCurrentItem(item)
        if self.groups.currentRow() < 0:
            self.groups.setCurrentRow(0)

    def _reload_people(self) -> None:
        group = self._group()
        self.g_edit.setEnabled(group is not None)
        self.g_del.setEnabled(group is not None)
        q = select(Person).order_by(Person.name)
        if group:
            q = q.where(Person.group_id == group.id)
        text = self.search.text().strip().lower()
        people = [p for p in session().scalars(q)
                  if not text or text in p.name.lower() or text in p.code.lower()]
        self.people.setRowCount(len(people))
        for r, p in enumerate(people):
            values = [p.name, p.code, p.group.name if p.group else REGISTERED, str(len(p.faces)), p.notes]
            for c, v in enumerate(values):
                item = QTableWidgetItem(v)
                item.setData(Qt.ItemDataRole.UserRole, p.id)
                if c == 2:
                    item.setForeground(QColor(group_color(p)))
                self.people.setItem(r, c, item)

    def _edit_group(self, group: FaceGroup | None) -> None:
        dlg = GroupDialog("Grupo de alarme", group, self)
        if dlg.exec():
            g = group or FaceGroup(name="")
            if dlg.apply_to(g):
                if group is None:
                    session().add(g)
                session().commit()
                self._reload_groups()
        dlg.deleteLater()

    def _delete_group(self) -> None:
        g = self._group()
        if g is None:
            return
        if g.persons:
            QMessageBox.information(self, "Grupos", "Mova ou exclua as pessoas do grupo antes.")
            return
        session().delete(g)
        session().commit()
        self._reload_groups()

    def _selected_person(self) -> Person | None:
        row = self.people.currentRow()
        item = self.people.item(row, 0) if row >= 0 else None
        return session().get(Person, item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _add_person(self) -> None:
        self._open_person_dialog(None)

    def _edit_person(self) -> None:
        p = self._selected_person()
        if p:
            self._open_person_dialog(p)

    def _open_person_dialog(self, person) -> None:
        try:
            enroll_engine()
        except FileNotFoundError as e:
            QMessageBox.warning(self, "IA", f"{e}\nRode o instalar.bat para baixar os modelos.")
            return
        dlg = PersonDialog(person, self)
        if person is None and self._group():
            dlg.group.setCurrentIndex(max(0, dlg.group.findData(self._group().id)))
        if dlg.exec():
            self.manager.reload_gallery()
            self._after_people_change()
        dlg.deleteLater()

    def _delete_person(self) -> None:
        p = self._selected_person()
        if p is None:
            return
        if QMessageBox.question(self, "Excluir", f"Excluir '{p.name}' e as fotos cadastradas?") \
                != QMessageBox.StandardButton.Yes:
            return
        for f in p.faces:
            Path(f.image_path).unlink(missing_ok=True)
        for cap in session().scalars(select(FaceCapture).where(FaceCapture.person_id == p.id)):
            cap.person_id = None  # as capturas antigas viram "desconhecido" (e vencem no prazo)
        auth.audit("Pessoa excluída", p.name)
        session().delete(p)
        session().commit()
        self.manager.reload_gallery()
        self._after_people_change()

    # --- ciclo de vida ------------------------------------------------------------
    def refresh_status(self) -> None:
        self.mosaic.refresh_status()

    def shutdown(self) -> None:
        self._box_timer.stop()
        self.mosaic.shutdown()
