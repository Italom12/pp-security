"""Investigação: placas, pessoas por nome ou foto, busca por cor (características) e ocorrências."""
import csv
from datetime import datetime, timedelta

import numpy as np
from PySide6.QtCore import QDateTime, QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox, QDateTimeEdit, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFrame,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListView, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QStackedWidget,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from sqlalchemy import select

from ..ai.colors import PALETTE, SWATCH
from ..ai.plates import display
from ..config import EXPORT_DIR
from ..core import auth
from ..core.db import Case, Channel, Event, FaceCapture, Person, PlateRead, Sighting, Vehicle, session
from . import cases, theme
from .ai_common import ChannelFeatureTable, pixmap_from_file
from .widgets import AppState, page_header

ROLE_REF = Qt.ItemDataRole.UserRole + 1   # id da linha de origem (leitura, rosto, aparição…)
ANY = "Qualquer cor"


def _period_widgets():
    start = QDateTimeEdit(QDateTime(datetime.now() - timedelta(days=1)))
    end = QDateTimeEdit(QDateTime(datetime.now() + timedelta(minutes=1)))
    for w in (start, end):
        w.setDisplayFormat("dd/MM/yyyy HH:mm")
        w.setCalendarPopup(True)
    return start, end


def _channel_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem("Todas as câmeras", None)
    for ch in session().scalars(select(Channel).order_by(Channel.device_id, Channel.number)):
        combo.addItem(ch.name, ch.id)
    return combo


def color_combo() -> QComboBox:
    combo = QComboBox()
    combo.addItem(ANY, None)
    for name in PALETTE:
        combo.addItem(QIcon(theme.dot_pixmap(SWATCH[name], 14)), name.capitalize(), name)
    return combo


def _segmented(*labels) -> tuple[QFrame, list[QPushButton]]:
    frame = QFrame()
    frame.setObjectName("Segmented")
    lay = QHBoxLayout(frame)
    lay.setContentsMargins(3, 3, 3, 3)
    lay.setSpacing(2)
    buttons = []
    for i, text in enumerate(labels):
        b = QPushButton(text)
        b.setCheckable(True)
        b.setAutoExclusive(True)
        b.setChecked(i == 0)
        b.setMinimumWidth(96)
        lay.addWidget(b)
        buttons.append(b)
    return frame, buttons


def _section(title: str) -> QLabel:
    lab = QLabel(title)
    lab.setObjectName("SectionTitle")
    return lab


class EventPickerDialog(QDialog):
    """Escolher eventos recentes para colocar na ocorrência."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Adicionar eventos à ocorrência")
        self.resize(640, 480)
        self.list = QListWidget()
        self.list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        for ev in session().scalars(select(Event).order_by(Event.created_at.desc()).limit(300)):
            it = QListWidgetItem(f"{ev.created_at:%d/%m/%Y %H:%M:%S}   {ev.kind}: {ev.title}")
            it.setData(ROLE_REF, ev.id)
            self.list.addItem(it)
        hint = QLabel("Selecione um ou mais eventos (Ctrl ou Shift para vários)."
                      if self.list.count() else "Ainda não há eventos registrados.")
        hint.setObjectName("Muted")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Adicionar selecionados")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(hint)
        lay.addWidget(self.list, 1)
        lay.addWidget(buttons)

    def selected_ids(self) -> list[int]:
        return [it.data(ROLE_REF) for it in self.list.selectedItems()]


class InvestigationPage(QWidget):
    open_playback = Signal(int, object)

    def __init__(self, state: AppState, manager=None, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.manager = manager
        self.case: Case | None = None
        self.tabs = QTabWidget()
        self.tabs.addTab(self._plates_tab(), "Placas")
        self.tabs.addTab(self._faces_tab(), "Pessoas")
        self.tabs.addTab(self._attributes_tab(), "Por características")
        self.tabs.addTab(self._cases_tab(), "Ocorrências")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.addWidget(page_header("Investigação", "Encontre quando e onde uma placa, pessoa ou "
                                                  "veículo apareceu e reúna tudo numa ocorrência."))
        lay.addWidget(self.tabs, 1)

    # --- placas ------------------------------------------------------------
    def _plates_tab(self) -> QWidget:
        self.p_text = QLineEdit()
        self.p_text.setPlaceholderText("Placa ou parte dela (ex.: ABC, 1D2). Várias: separe por vírgula")
        self.p_start, self.p_end = _period_widgets()
        self.p_channel = _channel_combo()
        search = QPushButton("Buscar")
        search.setObjectName("Primary")
        search.clicked.connect(lambda: self._search_plates())
        self.p_text.returnPressed.connect(lambda: self._search_plates())
        export = QPushButton("Exportar CSV")
        export.clicked.connect(lambda: self._export(self.p_table, "placas"))
        to_case = QPushButton("Adicionar à ocorrência")
        to_case.clicked.connect(lambda: self._table_to_case(self.p_table, cases.KIND_PLATE))
        bar = QHBoxLayout()
        for w in (self.p_text, QLabel("de"), self.p_start, QLabel("até"), self.p_end,
                  self.p_channel, search, export):
            bar.addWidget(w)
        self.p_table = self._table(["Imagem", "Hora", "Placa", "Câmera", "Cadastro", "Confiança"])
        self.p_table.doubleClicked.connect(lambda idx: self._goto(self.p_table, idx.row()))
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addLayout(bar)
        lay.addWidget(self.p_table, 1)
        foot = QHBoxLayout()
        foot.addWidget(self._hint(), 1)
        foot.addWidget(to_case)
        lay.addLayout(foot)
        return w

    def _search_plates(self) -> None:
        start = self.p_start.dateTime().toPython()
        end = self.p_end.dateTime().toPython()
        q = select(PlateRead).where(PlateRead.created_at >= start, PlateRead.created_at <= end)
        if self.p_channel.currentData() is not None:
            q = q.where(PlateRead.channel_id == self.p_channel.currentData())
        terms = [t.strip().upper().replace("-", "") for t in self.p_text.text().split(",") if t.strip()]
        rows = [r for r in session().scalars(q.order_by(PlateRead.created_at.desc()).limit(5000))
                if not terms or any(t in r.plate for t in terms)]
        self.p_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            vehicle = session().get(Vehicle, r.vehicle_id) if r.vehicle_id else None
            ch = session().get(Channel, r.channel_id) if r.channel_id else None
            reg = (f"{vehicle.group.name if vehicle.group else ''} {vehicle.owner}".strip()
                   if vehicle else "Não cadastrada")
            self._fill_row(self.p_table, i, r.image_path, r.channel_id, r.created_at,
                           [f"{r.created_at:%d/%m/%Y %H:%M:%S}", display(r.plate),
                            ch.name if ch else "—", reg, f"{r.confidence:.0%}"], r.id)

    # --- pessoas -----------------------------------------------------------
    def _faces_tab(self) -> QWidget:
        self.f_name = QLineEdit()
        self.f_name.setPlaceholderText("Nome ou código da pessoa cadastrada")
        self.f_start, self.f_end = _period_widgets()
        self.f_channel = _channel_combo()
        by_name = QPushButton("Buscar por nome")
        by_name.setObjectName("Primary")
        by_name.clicked.connect(lambda: self._search_faces_by_name())
        by_photo = QPushButton("Buscar por foto…")
        by_photo.clicked.connect(lambda: self._search_faces_by_photo())
        self.f_sim = QDoubleSpinBox()
        self.f_sim.setRange(0.2, 0.95)
        self.f_sim.setSingleStep(0.05)
        self.f_sim.setValue(0.40)
        self.f_sim.setPrefix("Similaridade mín. ")
        export = QPushButton("Exportar CSV")
        export.clicked.connect(lambda: self._export(self.f_table, "pessoas"))
        to_case = QPushButton("Adicionar à ocorrência")
        to_case.clicked.connect(lambda: self._table_to_case(self.f_table, cases.KIND_FACE))
        bar = QHBoxLayout()
        for w in (self.f_name, QLabel("de"), self.f_start, QLabel("até"), self.f_end, self.f_channel,
                  by_name, by_photo, self.f_sim, export):
            bar.addWidget(w)
        self.f_table = self._table(["Imagem", "Hora", "Pessoa", "Câmera", "Similaridade"])
        self.f_table.doubleClicked.connect(lambda idx: self._goto(self.f_table, idx.row()))
        note = QLabel("A busca por foto encontra rostos reconhecidos e, se a opção estiver ligada em "
                      "Reconhecimento facial > Câmeras, também os não reconhecidos.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addLayout(bar)
        lay.addWidget(self.f_table, 1)
        lay.addWidget(note)
        foot = QHBoxLayout()
        foot.addWidget(self._hint(), 1)
        foot.addWidget(to_case)
        lay.addLayout(foot)
        return w

    def _face_query(self):
        q = select(FaceCapture).where(FaceCapture.created_at >= self.f_start.dateTime().toPython(),
                                      FaceCapture.created_at <= self.f_end.dateTime().toPython())
        if self.f_channel.currentData() is not None:
            q = q.where(FaceCapture.channel_id == self.f_channel.currentData())
        return q.order_by(FaceCapture.created_at.desc())

    def _search_faces_by_name(self) -> None:
        text = self.f_name.text().strip().lower()
        auth.audit("Consulta facial por nome", text or "(todas as pessoas)")  # LGPD
        ids = {p.id for p in session().scalars(select(Person))
               if not text or text in p.name.lower() or text in p.code.lower()}
        rows = [(c, c.similarity) for c in session().scalars(self._face_query().limit(5000))
                if c.person_id in ids]
        self._show_faces(rows)

    def _search_faces_by_photo(self) -> None:
        from .crop import pick_and_crop
        photos = pick_and_crop(self, "Foto da pessoa", "Deixe no recorte só o rosto procurado "
                                                       "e clique em Concluir.")
        if not photos:
            return
        auth.audit("Consulta facial por foto", "")  # LGPD
        try:
            from ..ai.face import from_bytes, model_name
            from .faces_page import face_signature
            vec = face_signature(photos[0])
            model = model_name()
        except (ValueError, FileNotFoundError) as e:
            QMessageBox.warning(self, "Foto", str(e))
            return
        limit = self.f_sim.value()
        rows = []
        for c in session().scalars(self._face_query().where(FaceCapture.model == model).limit(50000)):
            if c.embedding:
                sim = float(np.dot(from_bytes(c.embedding), vec))
                if sim >= limit:
                    rows.append((c, sim))
        rows.sort(key=lambda x: -x[1])
        self._show_faces(rows[:1000])

    def _show_faces(self, rows) -> None:
        self.f_table.setRowCount(len(rows))
        for i, (c, sim) in enumerate(rows):
            person = session().get(Person, c.person_id) if c.person_id else None
            ch = session().get(Channel, c.channel_id) if c.channel_id else None
            self._fill_row(self.f_table, i, c.image_path, c.channel_id, c.created_at,
                           [f"{c.created_at:%d/%m/%Y %H:%M:%S}",
                            person.name if person else "Desconhecido",
                            ch.name if ch else "—", f"{sim:.0%}"], c.id)

    # --- por características (cor) -------------------------------------------
    def _attributes_tab(self) -> QWidget:
        switch, (b_search, b_cams) = _segmented("Busca", "Câmeras")
        self.a_stack = QStackedWidget()
        b_search.toggled.connect(lambda on: on and self.a_stack.setCurrentIndex(0))
        b_cams.toggled.connect(lambda on: on and self.a_stack.setCurrentIndex(1))

        kind_switch, (self.a_person, self.a_vehicle) = _segmented("Pessoas", "Veículos")
        self.a_person.toggled.connect(lambda *_: self._attr_kind_changed())
        self.a_top_label = QLabel("Parte de cima")
        self.a_top = color_combo()
        self.a_bottom_label = QLabel("Parte de baixo")
        self.a_bottom = color_combo()
        self.a_channel = _channel_combo()
        self.a_start, self.a_end = _period_widgets()
        search = QPushButton("Buscar")
        search.setObjectName("Primary")
        search.clicked.connect(lambda: self.search_sightings())
        filters = QHBoxLayout()
        filters.setSpacing(8)
        for w in (kind_switch, self.a_top_label, self.a_top, self.a_bottom_label, self.a_bottom,
                  self.a_channel, QLabel("de"), self.a_start, QLabel("até"), self.a_end, search):
            filters.addWidget(w)
        filters.addStretch(1)

        self.a_grid = QListWidget()
        self.a_grid.setViewMode(QListView.ViewMode.IconMode)
        self.a_grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.a_grid.setMovement(QListView.Movement.Static)
        self.a_grid.setIconSize(QSize(176, 132))
        self.a_grid.setGridSize(QSize(204, 228))
        self.a_grid.setSpacing(6)
        self.a_grid.setWordWrap(True)
        self.a_grid.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.a_grid.itemDoubleClicked.connect(lambda it: self._goto_item(it))
        self.a_empty = QLabel("Escolha as cores e o período e clique em Buscar. As aparições só são "
                              "registradas nas câmeras com a busca por cor ligada (veja Câmeras).")
        self.a_empty.setObjectName("Muted")
        self.a_empty.setWordWrap(True)
        self.a_count = QLabel("")
        self.a_count.setObjectName("Muted")
        watch = QPushButton("Ver gravação")
        watch.clicked.connect(lambda: self._goto_item(self.a_grid.currentItem()))
        to_case = QPushButton("Adicionar à ocorrência")
        to_case.clicked.connect(lambda: self._grid_to_case())
        foot = QHBoxLayout()
        foot.addWidget(self.a_count, 1)
        foot.addWidget(watch)
        foot.addWidget(to_case)
        results = QFrame()
        results.setObjectName("Card")
        rl = QVBoxLayout(results)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.addWidget(self.a_empty)
        rl.addWidget(self.a_grid, 1)
        rl.addLayout(foot)
        search_page = QWidget()
        sl = QVBoxLayout(search_page)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addLayout(filters)
        sl.addWidget(results, 1)
        self.a_stack.addWidget(search_page)

        cams = QWidget()
        cl = QVBoxLayout(cams)
        cl.setContentsMargins(0, 0, 0, 0)
        info = QLabel("Ligue a busca por cor nas câmeras onde quer procurar pessoas pela roupa e "
                      "veículos pela cor. Cada pessoa ou veículo vira uma aparição com foto.")
        info.setObjectName("Muted")
        info.setWordWrap(True)
        cl.addWidget(info)
        if self.manager is not None:
            self.attr_channels = ChannelFeatureTable("attributes_enabled", "Busca por cor ativa",
                                                     self.manager)
            cl.addWidget(self.attr_channels, 1)
        else:
            cl.addStretch(1)
        self.a_stack.addWidget(cams)

        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(_section("Busca por cor de roupa ou de veículo"), 1)
        top.addWidget(switch)
        lay.addLayout(top)
        lay.addWidget(self.a_stack, 1)
        self.a_grid.hide()
        return w

    def _attr_kind_changed(self) -> None:
        person = self.a_person.isChecked()
        self.a_top_label.setText("Parte de cima" if person else "Cor do veículo")
        self.a_bottom_label.setVisible(person)
        self.a_bottom.setVisible(person)

    def search_sightings(self) -> None:
        person = self.a_person.isChecked()
        q = select(Sighting).where(Sighting.created_at >= self.a_start.dateTime().toPython(),
                                   Sighting.created_at <= self.a_end.dateTime().toPython(),
                                   Sighting.kind == ("pessoa" if person else "veículo"))
        if self.a_top.currentData():
            q = q.where(Sighting.color_top == self.a_top.currentData())
        if person and self.a_bottom.currentData():
            q = q.where(Sighting.color_bottom == self.a_bottom.currentData())
        if self.a_channel.currentData() is not None:
            q = q.where(Sighting.channel_id == self.a_channel.currentData())
        rows = list(session().scalars(q.order_by(Sighting.created_at.desc()).limit(600)))
        names = {c.id: c.name for c in session().scalars(select(Channel))}
        self.a_grid.clear()
        for s in rows:
            cores = (f"{s.color_top} e {s.color_bottom}" if s.kind == "pessoa" and s.color_bottom
                     else s.color_top).capitalize()
            it = QListWidgetItem(f"{cores}\n{names.get(s.channel_id, '—')}\n"
                                 f"{s.created_at:%d/%m %H:%M:%S}")
            pm = pixmap_from_file(s.image_path, 176, 132)
            it.setIcon(QIcon(pm) if pm else theme.glyph_icon(theme.Icon.CAMERA, theme.FAINT, size=48))
            it.setData(Qt.ItemDataRole.UserRole, (s.channel_id, s.created_at))
            it.setData(ROLE_REF, s.id)
            it.setToolTip(cases.sighting_text(s))
            self.a_grid.addItem(it)
        self.a_grid.setVisible(bool(rows))
        self.a_empty.setVisible(not rows)
        if not rows:
            self.a_empty.setText("Nenhuma aparição com essas cores no período. Tente outra cor "
                                 "parecida (sombras puxam para preto ou cinza) ou aumente o período.")
        self.a_count.setText(f"{len(rows)} aparições" if rows else "")

    def _grid_to_case(self) -> None:
        ids = [it.data(ROLE_REF) for it in self.a_grid.selectedItems()]
        if cases.add_refs_interactive(self, cases.KIND_SIGHTING, ids):
            self._reload_cases()

    def _goto_item(self, item) -> None:
        if item is None:
            return
        channel_id, when = item.data(Qt.ItemDataRole.UserRole)
        if channel_id:
            self.open_playback.emit(channel_id, when - timedelta(seconds=10))

    # --- ocorrências -----------------------------------------------------------
    def _cases_tab(self) -> QWidget:
        self.c_filter = QComboBox()
        self.c_filter.addItems(["Abertas", "Encerradas", "Todas"])
        self.c_filter.currentIndexChanged.connect(lambda *_: self._reload_cases())
        self.c_list = QListWidget()
        self.c_list.currentItemChanged.connect(lambda *_: self._select_case())
        new = QPushButton("Nova ocorrência")
        new.setObjectName("Primary")
        new.clicked.connect(lambda: self._new_case())
        left = QFrame()
        left.setObjectName("Card")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(14, 14, 14, 14)
        head = QHBoxLayout()
        head.addWidget(_section("Ocorrências"), 1)
        head.addWidget(self.c_filter)
        ll.addLayout(head)
        ll.addWidget(self.c_list, 1)
        ll.addWidget(new)

        self.c_title = QLineEdit()
        self.c_title.setPlaceholderText("Título da ocorrência (ex.: Furto no estoque, 12/11)")
        self.c_status = QLabel()
        self.c_meta = QLabel()
        self.c_meta.setObjectName("Muted")
        self.c_desc = QPlainTextEdit()
        self.c_desc.setPlaceholderText("Descrição: o que aconteceu, quem registrou, providências.")
        self.c_desc.setFixedHeight(84)
        save = QPushButton("Salvar ocorrência")
        save.clicked.connect(lambda: self._save_case())
        self.c_close = QPushButton("Encerrar ocorrência")
        self.c_close.clicked.connect(lambda: self._toggle_case_status())
        self.c_items = self._table(["Imagem", "Tipo", "Quando", "Câmera", "Descrição"])
        self.c_items.doubleClicked.connect(lambda idx: self._goto(self.c_items, idx.row()))
        note = QPushButton("Adicionar anotação")
        note.clicked.connect(lambda: self._add_note())
        events = QPushButton("Adicionar eventos…")
        events.clicked.connect(lambda: self._add_events())
        watch = QPushButton("Ver gravação")
        watch.clicked.connect(lambda: self._goto(self.c_items, self.c_items.currentRow()))
        remove = QPushButton("Remover item")
        remove.setObjectName("Danger")
        remove.clicked.connect(lambda: self._remove_item())
        self.c_export = QPushButton("Exportar ocorrência")
        self.c_export.setObjectName("Primary")
        self.c_export.clicked.connect(lambda: self._export_case())

        right = QFrame()
        right.setObjectName("Card")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(18, 16, 18, 16)
        title_row = QHBoxLayout()
        title_row.addWidget(self.c_title, 1)
        title_row.addWidget(self.c_status)
        rl.addLayout(title_row)
        rl.addWidget(self.c_meta)
        rl.addWidget(self.c_desc)
        actions = QHBoxLayout()
        actions.addWidget(save)
        actions.addWidget(self.c_close)
        actions.addStretch(1)
        actions.addWidget(self.c_export)
        rl.addLayout(actions)
        rl.addSpacing(6)
        items_head = QHBoxLayout()
        items_head.addWidget(_section("Itens"), 1)
        for b in (note, events, watch, remove):
            items_head.addWidget(b)
        rl.addLayout(items_head)
        rl.addWidget(self.c_items, 1)
        tip = QLabel("Para incluir leituras de placa, rostos e aparições, use \"Adicionar à "
                     "ocorrência\" nas outras abas da Investigação.")
        tip.setObjectName("Muted")
        tip.setWordWrap(True)
        rl.addWidget(tip)
        self.c_detail = right

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([300, 900])
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(split, 1)
        self._reload_cases()
        return w

    def _reload_cases(self, select_id: int | None = None) -> None:
        if select_id is None and self.case is not None:
            select_id = self.case.id
        q = select(Case).order_by(Case.created_at.desc())
        status = {"Abertas": cases.CASE_OPEN, "Encerradas": cases.CASE_CLOSED}.get(
            self.c_filter.currentText())
        if status:
            q = q.where(Case.status == status)
        self.c_list.blockSignals(True)
        self.c_list.clear()
        current = None
        for c in session().scalars(q):
            it = QListWidgetItem(f"#{c.id}  {c.title}\n{len(c.items)} itens, {c.created_at:%d/%m/%Y}")
            it.setData(ROLE_REF, c.id)
            color = theme.ACCENT if c.status == cases.CASE_OPEN else theme.FAINT
            it.setIcon(QIcon(theme.dot_pixmap(color, 10)))
            self.c_list.addItem(it)
            if c.id == select_id:
                current = it
        self.c_list.blockSignals(False)
        if current is None and self.c_list.count():
            current = self.c_list.item(0)
        if current is not None:
            self.c_list.setCurrentItem(current)
        self._select_case()

    def _select_case(self) -> None:
        it = self.c_list.currentItem()
        self.case = session().get(Case, it.data(ROLE_REF)) if it else None
        self.c_detail.setEnabled(self.case is not None)
        c = self.case
        self.c_title.setText(c.title if c else "")
        self.c_desc.setPlainText(c.description if c else "")
        if c is None:
            self.c_meta.setText("Nenhuma ocorrência selecionada. Clique em Nova ocorrência para "
                                "começar a reunir provas de um caso.")
            self.c_status.setText("")
            self.c_items.setRowCount(0)
            return
        self.c_meta.setText(f"Ocorrência #{c.id}, aberta em {c.created_at:%d/%m/%Y %H:%M} "
                            f"por {c.created_by or '—'}")
        is_open = c.status == cases.CASE_OPEN
        color = theme.ACCENT if is_open else theme.MUTED
        self.c_status.setText(c.status)
        self.c_status.setStyleSheet(f"color: {color}; font-weight: 600; padding: 4px 12px;"
                                    f"border: 1px solid {color}; border-radius: 11px;")
        self.c_close.setText("Encerrar ocorrência" if is_open else "Reabrir ocorrência")
        self._fill_items()

    def _fill_items(self) -> None:
        items = sorted(self.case.items, key=lambda i: (i.when or i.created_at), reverse=True)
        names = {c.id: c.name for c in session().scalars(select(Channel))}
        self.c_items.setRowCount(len(items))
        for i, it in enumerate(items):
            self._fill_row(self.c_items, i, it.path, it.channel_id, it.when,
                           [cases.KIND_LABEL.get(it.kind, it.kind),
                            f"{it.when:%d/%m/%Y %H:%M:%S}" if it.when else "",
                            names.get(it.channel_id, "—") if it.channel_id else "—", it.note], it.id)

    def _new_case(self) -> None:
        title, ok = QInputDialog.getText(self, "Nova ocorrência", "Título da ocorrência:")
        if not ok or not title.strip():
            return
        case = cases.new_case(title)
        if self.c_filter.currentText() == "Encerradas":
            self.c_filter.setCurrentIndex(0)
        self._reload_cases(case.id)

    def _save_case(self) -> None:
        if self.case is None:
            return
        if not self.c_title.text().strip():
            QMessageBox.warning(self, "Ocorrência", "Informe um título para a ocorrência.")
            return
        self.case.title = self.c_title.text().strip()
        self.case.description = self.c_desc.toPlainText().strip()
        session().commit()
        self._reload_cases(self.case.id)
        self.state.message.emit("Ocorrência salva.")

    def _toggle_case_status(self) -> None:
        if self.case is None:
            return
        self.case.title = self.c_title.text().strip() or self.case.title
        self.case.description = self.c_desc.toPlainText().strip()
        closing = self.case.status == cases.CASE_OPEN
        self.case.status = cases.CASE_CLOSED if closing else cases.CASE_OPEN
        session().commit()
        if closing and self.c_filter.currentText() == "Abertas":
            self.c_filter.setCurrentIndex(2)  # continua visível depois de encerrar
        self._reload_cases(self.case.id)

    def _add_note(self) -> None:
        if self.case is None:
            return
        text, ok = QInputDialog.getMultiLineText(self, "Adicionar anotação", "Anotação:")
        if ok and text.strip():
            cases.add_note(self.case, text)
            self._reload_cases(self.case.id)

    def _add_events(self) -> None:
        if self.case is None:
            return
        dlg = EventPickerDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            for eid in dlg.selected_ids():
                cases.add_ref(self.case, cases.KIND_EVENT, eid)
            self._reload_cases(self.case.id)

    def _remove_item(self) -> None:
        row = self.c_items.currentRow()
        if self.case is None or row < 0:
            return
        item_id = self.c_items.item(row, 0).data(ROLE_REF)
        for it in list(self.case.items):
            if it.id == item_id:
                self.case.items.remove(it)
        session().commit()
        self._reload_cases(self.case.id)

    def _export_case(self) -> None:
        if self.case is None:
            return
        if not auth.can(auth.CAN_EXPORT):
            QMessageBox.warning(self, "Exportar", "Seu usuário não tem permissão para exportar.")
            return
        from .authorize import require_supervisor
        if not require_supervisor(self, "Exportar a ocorrência"):
            return
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        dest = QFileDialog.getExistingDirectory(self, "Pasta onde salvar a ocorrência",
                                                str(EXPORT_DIR))
        if not dest:
            return
        try:
            folder = cases.export_case(self.case, dest)
        except OSError as e:
            QMessageBox.warning(self, "Exportar", f"Não foi possível salvar a ocorrência: {e}. "
                                                  "Escolha outra pasta.")
            return
        self.state.message.emit(f"Ocorrência exportada em {folder}")
        QMessageBox.information(self, "Exportar", f"Relatório e imagens salvos em:\n{folder}")

    # --- comum -------------------------------------------------------------
    def _table_to_case(self, table: QTableWidget, kind: str) -> None:
        rows = sorted({i.row() for i in table.selectedIndexes()})
        ids = [table.item(r, 0).data(ROLE_REF) for r in rows if table.item(r, 0)]
        if cases.add_refs_interactive(self, kind, ids):
            self._reload_cases()

    @staticmethod
    def _table(headers) -> QTableWidget:
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.verticalHeader().hide()
        t.verticalHeader().setDefaultSectionSize(64)
        t.setIconSize(QSize(100, 60))
        t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        t.setAlternatingRowColors(True)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        t.horizontalHeader().setStretchLastSection(True)
        return t

    @staticmethod
    def _hint() -> QLabel:
        h = QLabel("Duplo clique num resultado abre a gravação desse momento.")
        h.setObjectName("Muted")
        return h

    @staticmethod
    def _fill_row(table, row, image_path, channel_id, when, values, ref_id=None) -> None:
        thumb = QTableWidgetItem()
        pm = pixmap_from_file(image_path, 100, 60)
        if pm:
            thumb.setIcon(QIcon(pm))
        thumb.setData(Qt.ItemDataRole.UserRole, (channel_id, when))
        thumb.setData(ROLE_REF, ref_id)
        table.setItem(row, 0, thumb)
        for c, v in enumerate(values, start=1):
            table.setItem(row, c, QTableWidgetItem(v))

    def _goto(self, table, row: int) -> None:
        item = table.item(row, 0)
        if item is None:
            return
        channel_id, when = item.data(Qt.ItemDataRole.UserRole)
        if channel_id and when:
            self.open_playback.emit(channel_id, when - timedelta(seconds=10))

    def _export(self, table: QTableWidget, name: str) -> None:
        if table.rowCount() == 0:
            return
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        default = str(EXPORT_DIR / f"{name}_{datetime.now():%Y%m%d_%H%M%S}.csv")
        path, _ = QFileDialog.getSaveFileName(self, "Exportar", default, "CSV (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow([table.horizontalHeaderItem(c).text() for c in range(1, table.columnCount())])
            for r in range(table.rowCount()):
                w.writerow([table.item(r, c).text() if table.item(r, c) else ""
                            for c in range(1, table.columnCount())])
