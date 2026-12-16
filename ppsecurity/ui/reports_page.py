"""Relatórios: eventos, placas, faces, contagem, disponibilidade e registro de operações."""
from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import QDate, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QComboBox, QDateEdit, QFileDialog, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import reports
from ..config import EXPORT_DIR
from ..core import auth
from ..core.db import all_devices
from . import theme
from .theme import Icon
from .widgets import AppState, icon_chip, page_header

GLYPHS = {
    reports.R_EVENTS: (Icon.EVENTS, theme.DANGER),
    reports.R_PLATES: (Icon.CAR, theme.ACCENT),
    reports.R_FACES: (Icon.FACE, "#2dd4bf"),
    reports.R_COUNTING: (Icon.PEOPLE, theme.OK),
    reports.R_DEVICES: (Icon.DEVICES, "#93c5fd"),
    reports.R_AUDIT: (Icon.USERS, "#cbd5e1"),
}
PERIOD_SHORT = {"Últimos 7 dias": "7 dias", "Últimos 30 dias": "30 dias"}


class BarChart(QWidget):
    """Barras por hora ou por dia, no tema escuro."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data: list[tuple[str, float]] = []
        self.setMinimumHeight(190)

    def set_data(self, data) -> None:
        self.data = list(data)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        reports.paint_bars(p, QRectF(self.rect()).adjusted(4, 4, -8, -2), self.data, reports.DARK)
        p.end()


class ReportsPage(QWidget):
    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.report: reports.Report | None = None

        # --- cabeçalho com exportação ---
        self.b_csv = QPushButton("Exportar CSV")
        self.b_csv.clicked.connect(lambda: self.export_csv())
        self.b_pdf = QPushButton("Exportar PDF")
        self.b_pdf.setObjectName("Primary")
        self.b_pdf.clicked.connect(lambda: self.export_pdf())
        can_export = auth.can(auth.CAN_EXPORT)
        for b in (self.b_csv, self.b_pdf):
            b.setVisible(can_export)
        head = QHBoxLayout()
        head.addWidget(page_header("Relatórios", "Resumo do período, gráfico e tabela para "
                                                 "exportar em planilha ou PDF."), 1)
        head.addWidget(self.b_csv, 0, Qt.AlignmentFlag.AlignBottom)
        head.addWidget(self.b_pdf, 0, Qt.AlignmentFlag.AlignBottom)

        # --- lista de relatórios ---
        self.kinds = QButtonGroup(self)
        self.kinds.setExclusive(True)
        side = QFrame()
        side.setObjectName("Glass")
        side.setFixedWidth(286)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(10, 14, 10, 10)
        sl.setSpacing(4)
        cap = QLabel("Escolha o relatório")
        cap.setObjectName("SectionTitle")
        cap.setContentsMargins(8, 0, 0, 6)
        sl.addWidget(cap)
        self._keys: list[str] = []
        for i, kind in enumerate(reports.available_reports()):
            b = self._report_button(kind)
            self.kinds.addButton(b, i)
            self._keys.append(kind.key)
            sl.addWidget(b)
        sl.addStretch(1)
        self.kinds.idToggled.connect(lambda _id, on: on and self._on_report_changed())

        # --- período e filtros ---
        seg = QFrame()
        seg.setObjectName("Segmented")
        segl = QHBoxLayout(seg)
        segl.setContentsMargins(3, 3, 3, 3)
        segl.setSpacing(2)
        self.periods = QButtonGroup(self)
        for i, name in enumerate(reports.PERIODS):
            b = QPushButton(PERIOD_SHORT.get(name, name))
            b.setToolTip(name)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.periods.addButton(b, i)
            segl.addWidget(b)
        self.periods.button(2).setChecked(True)
        self.periods.idClicked.connect(lambda *_: self._on_period_changed())
        self.d_from = QDateEdit()
        self.d_to = QDateEdit()
        for d, value in ((self.d_from, QDate.currentDate().addDays(-6)),
                         (self.d_to, QDate.currentDate())):
            d.setCalendarPopup(True)
            d.setDisplayFormat("dd/MM/yyyy")
            d.setDate(value)
            d.setMaximumDate(QDate.currentDate())
            d.dateChanged.connect(lambda *_: self.reload())
        self.l_to = QLabel("até")
        self.l_to.setObjectName("Muted")
        self.f_device = QComboBox()
        self.f_device.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.f_device.setMinimumContentsLength(14)
        self.f_channel = QComboBox()
        self.f_channel.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.f_channel.setMinimumContentsLength(14)
        self.f_device.currentIndexChanged.connect(lambda *_: self._on_device_changed())
        self.f_channel.currentIndexChanged.connect(lambda *_: self.reload())
        self.b_refresh = QPushButton("Atualizar")
        self.b_refresh.clicked.connect(lambda: self.reload())
        filters = QHBoxLayout()
        filters.setSpacing(8)
        filters.addWidget(seg)
        filters.addStretch(1)
        for w in (self.f_device, self.f_channel, self.b_refresh):
            filters.addWidget(w)
        # datas do período personalizado: numa linha própria, só quando escolhido
        self.custom_row = QWidget()
        cr = QHBoxLayout(self.custom_row)
        cr.setContentsMargins(0, 0, 0, 0)
        cr.setSpacing(8)
        l_from = QLabel("De")
        l_from.setObjectName("Muted")
        for w in (l_from, self.d_from, self.l_to, self.d_to):
            cr.addWidget(w)
        cr.addStretch(1)

        # --- resumo ---
        summary = QFrame()
        summary.setObjectName("Card")
        sml = QVBoxLayout(summary)
        sml.setContentsMargins(20, 16, 20, 16)
        sml.setSpacing(10)
        title_row = QHBoxLayout()
        self.chip_holder = QHBoxLayout()
        title_row.addLayout(self.chip_holder)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.r_title = QLabel()
        self.r_title.setObjectName("SectionTitle")
        self.r_period = QLabel()
        self.r_period.setObjectName("Muted")
        titles.addWidget(self.r_title)
        titles.addWidget(self.r_period)
        title_row.addLayout(titles, 1)
        self.metrics_row = QHBoxLayout()
        self.metrics_row.setSpacing(0)
        title_row.addLayout(self.metrics_row)
        self.r_summary = QLabel()
        self.r_summary.setWordWrap(True)
        self.r_summary.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px;")
        sml.addLayout(title_row)
        sml.addWidget(self.r_summary)

        # --- gráfico ---
        chart_card = QFrame()
        chart_card.setObjectName("Card")
        cl = QVBoxLayout(chart_card)
        cl.setContentsMargins(18, 14, 18, 12)
        self.chart_title = QLabel()
        self.chart_title.setObjectName("SectionTitle")
        self.chart = BarChart()
        cl.addWidget(self.chart_title)
        cl.addWidget(self.chart, 1)

        # --- tabela ---
        table_card = QFrame()
        table_card.setObjectName("Card")
        tl = QVBoxLayout(table_card)
        tl.setContentsMargins(12, 12, 12, 12)
        self.table = QTableWidget(0, 0)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.empty = QLabel()
        self.empty.setObjectName("Muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tl.addWidget(self.table, 1)
        tl.addWidget(self.empty, 1)

        right = QVBoxLayout()
        right.setSpacing(14)
        right.addLayout(filters)
        right.addWidget(self.custom_row)
        right.addWidget(summary)
        right.addWidget(chart_card, 2)
        right.addWidget(table_card, 3)
        body = QHBoxLayout()
        body.setSpacing(18)
        body.addWidget(side)
        body.addLayout(right, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(16)
        lay.addLayout(head)
        lay.addLayout(body, 1)

        state.devices_changed.connect(self._fill_devices)
        self._loading = True
        self._fill_devices()
        self._on_period_changed(build=False)
        self._loading = False
        self.kinds.button(0).setChecked(True)

    # --- montagem ---
    def _report_button(self, kind: reports.ReportKind) -> QPushButton:
        """Botão-cartão: ícone, título e uma linha explicando o relatório."""
        w = QPushButton()
        w.setCheckable(True)
        w.setProperty("noIcon", True)
        w.setCursor(Qt.CursorShape.PointingHandCursor)
        w.setMinimumHeight(66)
        w.setStyleSheet("QPushButton { background: transparent; border: 1px solid transparent;"
                        " min-height: 66px; padding: 0; }"
                        "QPushButton:hover { background: rgba(255, 255, 255, 14); }"
                        "QPushButton:checked { background: rgba(245, 165, 36, 34);"
                        f" border-color: rgba(245, 165, 36, 120); }}")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(12)
        glyph, color = GLYPHS[kind.key]
        lay.addWidget(icon_chip(glyph, color, 34), 0, Qt.AlignmentFlag.AlignTop)
        text = QVBoxLayout()
        text.setSpacing(1)
        t = QLabel(kind.title)
        t.setStyleSheet("font-weight: 600; background: transparent;")
        d = QLabel(kind.text)
        d.setWordWrap(True)
        d.setStyleSheet(f"color: {theme.MUTED}; font-size: 12px; background: transparent;")
        text.addStretch(1)
        text.addWidget(t)
        text.addWidget(d)
        text.addStretch(1)
        lay.addLayout(text, 1)
        return w

    def _fill_devices(self) -> None:
        current = self.f_device.currentData()
        self.f_device.blockSignals(True)
        self.f_device.clear()
        self.f_device.addItem("Todos os dispositivos", None)
        self._devices = {d.id: [(c.id, c.name) for c in d.channels] for d in all_devices()}
        for d in all_devices():
            self.f_device.addItem(d.name, d.id)
        i = self.f_device.findData(current)
        self.f_device.setCurrentIndex(max(0, i))
        self.f_device.blockSignals(False)
        self._fill_channels()

    def _fill_channels(self) -> None:
        current = self.f_channel.currentData()
        dev = self.f_device.currentData()
        self.f_channel.blockSignals(True)
        self.f_channel.clear()
        self.f_channel.addItem("Todos os canais", None)
        for dev_id, chans in self._devices.items():
            if dev is None or dev_id == dev:
                for cid, name in chans:
                    self.f_channel.addItem(name, cid)
        i = self.f_channel.findData(current)
        self.f_channel.setCurrentIndex(max(0, i))
        self.f_channel.blockSignals(False)

    def _on_device_changed(self) -> None:
        self._fill_channels()
        self.reload()

    def _on_period_changed(self, build: bool = True) -> None:
        custom = self.periods.checkedId() == len(reports.PERIODS) - 1
        self.custom_row.setVisible(custom)
        if build:
            self.reload()

    def _on_report_changed(self) -> None:
        kind = reports.BY_KEY.get(self.current_key())
        if kind is None:
            return
        self.f_device.setVisible(kind.device_filter)
        self.f_channel.setVisible(kind.channel_filter)
        self.reload()

    # --- estado atual ---
    def current_key(self) -> str:
        i = self.kinds.checkedId()
        return self._keys[i] if i >= 0 else self._keys[0]

    def select_report(self, key: str) -> bool:
        if key not in self._keys:
            return False
        self.kinds.button(self._keys.index(key)).setChecked(True)
        return True

    def select_period(self, name: str, first: date | None = None, last: date | None = None) -> None:
        if first:
            self.d_from.blockSignals(True)
            self.d_from.setDate(QDate(first.year, first.month, first.day))
            self.d_from.blockSignals(False)
        if last:
            self.d_to.blockSignals(True)
            self.d_to.setDate(QDate(last.year, last.month, last.day))
            self.d_to.blockSignals(False)
        self.periods.button(reports.PERIODS.index(name)).setChecked(True)
        self._on_period_changed()

    def _range(self):
        name = reports.PERIODS[max(0, self.periods.checkedId())]
        return reports.period_range(name, self.d_from.date().toPython(), self.d_to.date().toPython())

    def _scope(self, kind) -> tuple[int | None, int | None, str]:
        device = self.f_device.currentData() if kind.device_filter else None
        channel = self.f_channel.currentData() if kind.channel_filter else None
        if channel:
            return channel, device, self.f_channel.currentText()
        if device:
            return None, device, self.f_device.currentText()
        return None, None, ""

    # --- gerar ---
    def reload(self) -> None:
        if self._loading:
            return
        key = self.current_key()
        kind = reports.BY_KEY[key]
        start, end = self._range()
        channel, device, text = self._scope(kind)
        try:
            self.report = reports.build(key, start, end, channel, device, text)
        except PermissionError as e:
            self.report = None
            self.r_summary.setText(str(e))
            return
        self._show(self.report)

    def _show(self, r: reports.Report) -> None:
        while self.chip_holder.count():
            old = self.chip_holder.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        glyph, color = GLYPHS[r.key]
        self.chip_holder.addWidget(icon_chip(glyph, color, 40))
        self.r_title.setText(r.title)
        self.r_period.setText(f"{r.period}" + (f"  |  {r.filters}" if r.filters else ""))
        while self.metrics_row.count():
            w = self.metrics_row.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        for i, (label, value) in enumerate(r.metrics):
            if i:
                sep = QFrame()
                sep.setObjectName("MetricSep")
                sep.setFixedSize(1, 38)
                self.metrics_row.addWidget(sep, 0, Qt.AlignmentFlag.AlignVCenter)
            m = QWidget()
            ml = QVBoxLayout(m)
            ml.setContentsMargins(18, 0, 18, 0)
            ml.setSpacing(0)
            v = QLabel(value)
            v.setObjectName("CardValue")
            v.setStyleSheet("font-size: 22px;")
            cap = QLabel(label)
            cap.setObjectName("CardLabel")
            ml.addWidget(v)
            ml.addWidget(cap)
            self.metrics_row.addWidget(m)
        self.r_summary.setText(r.summary)
        self.chart_title.setText(r.chart_title)
        self.chart.set_data(r.chart)

        self.table.setSortingEnabled(False)
        self.table.clear()
        self.table.setColumnCount(len(r.columns))
        self.table.setHorizontalHeaderLabels(r.columns)
        self.table.setRowCount(len(r.rows))
        for row, values in enumerate(r.rows):
            for col, value in enumerate(values):
                item = QTableWidgetItem()
                if isinstance(value, (int, float)):
                    item.setData(Qt.ItemDataRole.DisplayRole, value)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                else:
                    item.setText(str(value))
                if value in ("Offline", "Pendente"):
                    item.setForeground(QColor(theme.DANGER))
                self.table.setItem(row, col, item)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        self.table.setSortingEnabled(r.key != reports.R_EVENTS)  # eventos já vêm agrupados
        has_rows = bool(r.rows)
        self.table.setVisible(has_rows)
        self.empty.setVisible(not has_rows)
        self.empty.setText("Nada para listar neste período. Escolha um período maior ou "
                           "outro filtro.")
        for b in (self.b_csv, self.b_pdf):
            b.setEnabled(has_rows or bool(r.metrics))

    # --- exportar ---
    def _target(self, ext: str, kind: str, path) -> Path | None:
        if not auth.can(auth.CAN_EXPORT):
            QMessageBox.information(self, "Exportar", "Seu usuário não tem permissão para exportar.")
            return None
        if self.report is None:
            return None
        if path:
            return Path(path)
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        name = f"Relatório {self.report.title} {datetime.now():%Y-%m-%d %H%M}.{ext}"
        chosen, _ = QFileDialog.getSaveFileName(self, f"Exportar {ext.upper()}",
                                                str(EXPORT_DIR / name), kind)
        return Path(chosen) if chosen else None

    def _export(self, ext: str, kind: str, path, writer) -> Path | None:
        target = self._target(ext, kind, path)
        if target is None:
            return None
        try:
            writer(self.report, target)
        except OSError as e:
            QMessageBox.warning(self, "Exportar", f"Não foi possível salvar {target.name}: "
                                f"{e.strerror or e}. Feche o arquivo se ele estiver aberto e "
                                "tente de novo.")
            return None
        auth.audit("Relatório exportado", f"{self.report.title}, {self.report.period}"
                   + (f", {self.report.filters}" if self.report.filters else "")
                   + f", {ext.upper()}: {target.name}")
        self.state.message.emit(f"Relatório salvo em {target}")
        return target

    def export_csv(self, path=None) -> Path | None:
        return self._export("csv", "Planilha CSV (*.csv)", path, reports.export_csv)

    def export_pdf(self, path=None) -> Path | None:
        return self._export("pdf", "Documento PDF (*.pdf)", path, reports.export_pdf)
