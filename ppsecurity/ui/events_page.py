"""Central de eventos: alarmes em tempo real, atendimento e histórico."""
from datetime import datetime, timedelta

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from sqlalchemy import func, or_, select

from ..core import auth
from ..core.db import (
    EVENT_CLAIMED, EVENT_DONE, EVENT_KINDS, EVENT_PENDING, EVENT_STATUSES, PRIORITIES, Event,
    session,
)
from . import theme
from .ai_common import pixmap_from_file
from .widgets import AppState, page_header

PRIORITY_COLOR = {"Alta": theme.DANGER, "Média": theme.ACCENT, "Baixa": theme.MUTED}
COLS = ["Hora", "Prioridade", "Tipo", "Canal", "Descrição", "Situação", "Atendido por"]
PERIODS = {"Hoje": 0, "Últimas 24 h": 1, "7 dias": 7, "30 dias": 30, "Tudo": None}


def operator_name() -> str:
    """Quem está atendendo: o usuário logado."""
    return auth.current_name()


class EventsPage(QWidget):
    open_live = Signal(int)                # id do canal
    open_playback = Signal(int, object)    # id do canal, horário

    def __init__(self, state: AppState, manager, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.current: Event | None = None

        # --- filtros ---
        self.f_status = QComboBox()
        self.f_status.addItems(["Não tratados", "Todos", *EVENT_STATUSES])
        self.f_kind = QComboBox()
        self.f_kind.addItems(["Todos os tipos", *EVENT_KINDS])
        self.f_priority = QComboBox()
        self.f_priority.addItems(["Todas as prioridades", *PRIORITIES])
        self.f_period = QComboBox()
        self.f_period.addItems(list(PERIODS))
        self.f_text = QLineEdit()
        self.f_text.setPlaceholderText("Buscar…")
        self.f_text.setClearButtonEnabled(True)
        for w in (self.f_status, self.f_kind, self.f_priority, self.f_period):
            w.currentIndexChanged.connect(lambda *_: self.reload())
        self.f_text.returnPressed.connect(lambda: self.reload())
        self.counter = QLabel()
        self.counter.setObjectName("Muted")
        filters = QHBoxLayout()
        for w in (self.f_status, self.f_kind, self.f_priority, self.f_period, self.f_text):
            filters.addWidget(w)
        filters.addStretch(1)
        filters.addWidget(self.counter)

        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.currentCellChanged.connect(lambda *_: self._show_selected())

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(24, 20, 8, 20)
        ll.addWidget(page_header("Eventos e alarmes", "Faces, placas em alerta, perímetro e "
                                                     "dispositivos offline."))
        ll.addLayout(filters)
        ll.addWidget(self.table, 1)

        # --- detalhe ---
        detail = QFrame()
        detail.setObjectName("Card")
        dl = QVBoxLayout(detail)
        dl.setContentsMargins(16, 14, 16, 14)
        self.d_title = QLabel("Nenhum evento selecionado")
        self.d_title.setObjectName("SectionTitle")
        self.d_title.setWordWrap(True)
        self.d_info = QLabel()
        self.d_info.setObjectName("Muted")
        self.d_info.setWordWrap(True)
        self.d_image = QLabel()
        self.d_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.d_image.setMinimumHeight(220)
        self.d_comment = QPlainTextEdit()
        self.d_comment.setPlaceholderText("Comentário do atendimento (o que foi feito)…")
        self.d_comment.setMaximumHeight(90)
        self.b_claim = QPushButton("Assumir")
        self.b_claim.clicked.connect(lambda: self._claim())
        self.b_done = QPushButton("Marcar como tratado")
        self.b_done.setObjectName("Primary")
        self.b_done.clicked.connect(lambda: self._done())
        self.b_live = QPushButton("Ver ao vivo")
        self.b_live.clicked.connect(lambda: self.current and self.current.channel_id
                                    and self.open_live.emit(self.current.channel_id))
        self.b_rec = QPushButton("Ver gravação")
        self.b_rec.clicked.connect(lambda: self.current and self.current.channel_id
                                   and self.open_playback.emit(
                                       self.current.channel_id,
                                       self.current.created_at - timedelta(seconds=10)))
        self.b_all = QPushButton("Tratar todos os listados")
        self.b_all.clicked.connect(lambda: self._done_all())
        row1 = QHBoxLayout()
        row1.addWidget(self.b_claim)
        row1.addWidget(self.b_done)
        row2 = QHBoxLayout()
        row2.addWidget(self.b_live)
        row2.addWidget(self.b_rec)
        dl.addWidget(self.d_title)
        dl.addWidget(self.d_info)
        dl.addWidget(self.d_image, 1)
        dl.addWidget(self.d_comment)
        dl.addLayout(row1)
        dl.addLayout(row2)
        dl.addWidget(self.b_all)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 20, 24, 20)
        rl.addWidget(detail)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([900, 420])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(splitter)

        manager.event_created.connect(lambda _id: self.reload())
        state.devices_changed.connect(self.reload)
        self.reload()
        self._show_selected()

    def _query(self):
        q = select(Event).order_by(Event.created_at.desc())
        st = self.f_status.currentText()
        if st == "Não tratados":
            q = q.where(Event.status != EVENT_DONE)
        elif st != "Todos":
            q = q.where(Event.status == st)
        if self.f_kind.currentIndex() > 0:
            q = q.where(Event.kind == self.f_kind.currentText())
        if self.f_priority.currentIndex() > 0:
            q = q.where(Event.priority == self.f_priority.currentText())
        days = PERIODS[self.f_period.currentText()]
        if days is not None:
            start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) if days == 0 \
                else datetime.now() - timedelta(days=days)
            q = q.where(Event.created_at >= start)
        text = self.f_text.text().strip()
        if text:
            like = f"%{text}%"
            q = q.where(or_(Event.title.like(like), Event.detail.like(like)))
        return q

    def reload(self) -> None:
        selected_id = self.current.id if self.current else None
        events = list(session().scalars(self._query().limit(1000)))
        self.table.blockSignals(True)
        self.table.setRowCount(len(events))
        select_row = -1
        for r, ev in enumerate(events):
            values = [f"{ev.created_at:%d/%m %H:%M:%S}", ev.priority, ev.kind,
                      ev.channel.name if ev.channel else "—", ev.title, ev.status, ev.handled_by]
            for c, v in enumerate(values):
                item = QTableWidgetItem(v)
                item.setData(Qt.ItemDataRole.UserRole, ev.id)
                if c == 1:
                    item.setForeground(QColor(PRIORITY_COLOR.get(ev.priority, theme.TEXT)))
                if c == 5 and ev.status == EVENT_PENDING:
                    item.setForeground(QColor(theme.DANGER))
                self.table.setItem(r, c, item)
            if ev.id == selected_id:
                select_row = r
        self.table.blockSignals(False)
        if select_row >= 0:
            self.table.selectRow(select_row)
        pending = session().scalar(select(func.count(Event.id)).where(Event.status == EVENT_PENDING))
        self.counter.setText(f"{pending} pendente(s)")

    def _show_selected(self) -> None:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        self.current = session().get(Event, item.data(Qt.ItemDataRole.UserRole)) if item else None
        ev = self.current
        for b in (self.b_claim, self.b_done, self.b_live, self.b_rec):
            b.setEnabled(ev is not None)
        if ev is None:
            self.d_title.setText("Nenhum evento selecionado")
            self.d_info.setText("Clique num evento da lista para ver a foto, assumir o atendimento e registrar o que foi feito.")
            self.d_image.clear()
            self.d_comment.setPlainText("")
            return
        self.d_title.setText(ev.title)
        info = [f"{ev.kind} · prioridade {ev.priority}",
                f"{ev.created_at:%d/%m/%Y %H:%M:%S} · {ev.channel.name if ev.channel else '—'}",
                ev.detail, f"Situação: {ev.status}" + (f" · {ev.handled_by}" if ev.handled_by else "")]
        self.d_info.setText("\n".join(x for x in info if x))
        pm = pixmap_from_file(ev.image_path, 380, 300)
        if pm:
            self.d_image.setPixmap(pm)
        else:
            self.d_image.setText("Sem imagem")
        self.d_comment.setPlainText(ev.comment)
        self.b_claim.setEnabled(ev.status == EVENT_PENDING)
        self.b_done.setEnabled(ev.status != EVENT_DONE)

    def _claim(self) -> None:
        if self.current is None:
            return
        self.current.status = EVENT_CLAIMED
        self.current.handled_by = operator_name()
        session().commit()
        auth.audit("Evento assumido", f"#{self.current.id} {self.current.title}")
        self.reload()
        self._show_selected()

    def _done(self) -> None:
        ev = self.current
        if ev is None:
            return
        comment = self.d_comment.toPlainText().strip()
        if not comment:
            QMessageBox.information(self, "Atendimento", "Escreva um comentário sobre o que foi feito.")
            return
        ev.status = EVENT_DONE
        ev.comment = comment
        ev.handled_by = ev.handled_by or operator_name()
        ev.handled_at = datetime.now()
        session().commit()
        auth.audit("Evento tratado", f"#{ev.id} {ev.title}")
        self.reload()
        self._show_selected()

    def _done_all(self) -> None:
        events = [e for e in session().scalars(self._query()) if e.status != EVENT_DONE]
        if not events:
            return
        answer = QMessageBox.question(self, "Tratar todos",
                                      f"Marcar {len(events)} evento(s) listado(s) como tratados?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        now, who = datetime.now(), operator_name()
        for e in events:
            e.status, e.handled_by, e.handled_at = EVENT_DONE, e.handled_by or who, now
            e.comment = e.comment or "Tratado em lote."
        session().commit()
        auth.audit("Eventos tratados em lote", f"{len(events)} evento(s)")
        self.reload()
        self._show_selected()

    def pending_count(self) -> int:
        return session().scalar(select(func.count(Event.id)).where(Event.status == EVENT_PENDING)) or 0
