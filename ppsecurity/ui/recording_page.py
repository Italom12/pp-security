"""Tela de gravação: onde gravar, por quanto tempo (geral e por NVR), quais canais e em que modo."""
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QPushButton, QScrollArea, QSpinBox, QTableWidget,
    QTableWidgetItem,
    QVBoxLayout, QWidget,
)
from sqlalchemy import select

from ..config import DEFAULT_RECORDINGS_DIR
from ..core.db import (
    BUSINESS_HOURS, PROTO_INTELBRAS, RECORD_CONTINUOUS, RECORD_MODES, RECORD_OFF,
    RECORD_SCHEDULE, Channel, Device, all_devices, session, set_setting,
)
from ..devices.nvr_storage import fetch_disk_info
from ..recording import storage
from ..recording.recorder import (
    STATUS_RECORDING, RecorderManager, event_post_s, event_pre_s, min_free_gb, recordings_root,
    retention_days, retention_map,
)
from . import theme
from .widgets import AppState, page_header

COLS = ["Canal", "Dispositivo", "Gravação", "Agenda", "Fluxo", "Situação"]
DEV_COLS = ["Dispositivo", "Guardar por", "Gravação medida", "Cabem no disco", "HD do NVR"]
STREAMS = ["Principal (HD)", "Secundário (leve)"]
DAYS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]
GB = 1024 ** 3


def fmt_gb(gb: float) -> str:
    if gb >= 1000:
        return f"{gb / 1024:.2f} TB".replace(".", ",")
    if gb >= 100:
        return f"{gb:,.0f} GB".replace(",", ".")
    return f"{gb:.1f} GB".replace(".", ",")


def fmt_days(days: float) -> str:
    n = round(days)
    return f"{n} dia" if n == 1 else f"{n} dias"


def fmt_hours(hours: float) -> str:
    return f"{hours * 60:.0f} min" if hours < 1 else f"{hours:.0f} h"


@dataclass
class Measurement:
    """Medição do disco e do ritmo de gravação de cada dispositivo (feita fora da interface)."""
    free_gb: float = 0.0
    total_gb: float = 0.0
    used_gb: float = 0.0           # ocupado pelas gravações
    usable_bytes: float = 0.0      # o que as gravações podem ocupar (livre + já usado - mínimo livre)
    rates: dict[int, tuple[float, float]] = field(default_factory=dict)  # id -> (bytes/h, horas)
    error: str = ""

    def fits(self, days_by_device: dict[int, int]) -> dict[int, float | None]:
        rates = {d: r for d, (r, _) in self.rates.items()}
        return storage.estimate_all(rates, days_by_device, self.usable_bytes)


class StorageMeter(QObject):
    """Mede o disco e o ritmo de gravação numa thread; o resultado chega por `measured`."""

    measured = Signal(object)  # Measurement

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: threading.Thread | None = None
        self.last: Measurement | None = None

    def measure(self) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return False
        channels = {dev.id: [ch.id for ch in dev.channels] for dev in all_devices()}
        args = (recordings_root(), min_free_gb(), channels)
        self._thread = threading.Thread(target=self._work, args=args, daemon=True)
        self._thread.start()
        return True

    def _work(self, root, min_free: float, channels: dict[int, list[int]]) -> None:
        m = Measurement()
        try:
            m.free_gb, m.total_gb = storage.disk_info(root)
            m.used_gb = storage.folder_size(root) / GB
            m.usable_bytes = max(0.0, m.free_gb + m.used_gb - min_free) * GB
            m.rates = {dev_id: storage.usage_rate(root, ids) for dev_id, ids in channels.items()}
        except OSError as e:
            m.error = f"Pasta das gravações inacessível: {e.strerror or e}"
        self.last = m
        try:
            self.measured.emit(m)
        except RuntimeError:
            pass  # a tela já foi fechada


class NvrDiskProbe(QObject):
    """Lê a capacidade do HD dos NVRs Intelbras/Dahua pela API HTTP, em segundo plano."""

    result = Signal(int, object)  # id do dispositivo, (GB livres, GB totais) ou None

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="nvrdisk")
        self._busy: set[int] = set()

    def probe(self, devices) -> None:
        for dev in devices:
            if dev.protocol != PROTO_INTELBRAS or dev.is_test_source or dev.id in self._busy:
                continue
            self._busy.add(dev.id)
            self._pool.submit(self._one, dev.id, dev.host, dev.onvif_port or 80, dev.username,
                              dev.password)

    def _one(self, dev_id: int, host: str, port: int, user: str, pw: str) -> None:
        info = fetch_disk_info(host, port, user, pw, timeout=4.0)
        self._busy.discard(dev_id)
        try:
            self.result.emit(dev_id, info)
        except RuntimeError:
            pass


class ScheduleGrid(QWidget):
    """Grade da semana (7 dias x 24 horas). Clicar e arrastar marca ou desmarca as horas."""

    changed = Signal()
    LEFT, TOP = 44, 22

    def __init__(self, schedule: str, parent=None):
        super().__init__(parent)
        self.cells = [c == "1" for c in (schedule if len(schedule) == 168 else BUSINESS_HOURS)]
        self._paint_value: bool | None = None
        self.setMinimumSize(self.LEFT + 24 * 26, self.TOP + 7 * 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def value(self) -> str:
        return "".join("1" if c else "0" for c in self.cells)

    def set_value(self, schedule: str) -> None:
        self.cells = [c == "1" for c in schedule]
        self.update()
        self.changed.emit()

    def _cell_at(self, pos) -> int | None:
        cw = (self.width() - self.LEFT) / 24
        ch = (self.height() - self.TOP) / 7
        col = int((pos.x() - self.LEFT) // cw)
        row = int((pos.y() - self.TOP) // ch)
        return row * 24 + col if 0 <= col < 24 and 0 <= row < 7 else None

    def mousePressEvent(self, e) -> None:
        i = self._cell_at(e.position())
        if i is not None:
            self._paint_value = not self.cells[i]
            self.cells[i] = self._paint_value
            self.update()

    def mouseMoveEvent(self, e) -> None:
        i = self._cell_at(e.position())
        if self._paint_value is not None and i is not None and self.cells[i] != self._paint_value:
            self.cells[i] = self._paint_value
            self.update()

    def mouseReleaseEvent(self, e) -> None:
        self._paint_value = None
        self.changed.emit()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cw = (self.width() - self.LEFT) / 24
        ch = (self.height() - self.TOP) / 7
        p.setPen(QColor(theme.MUTED))
        for h in range(0, 24, 3):
            p.drawText(QRectF(self.LEFT + h * cw, 0, cw * 3, self.TOP - 4),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, f"{h}h")
        for d in range(7):
            p.setPen(QColor(theme.TEXT_2))
            p.drawText(QRectF(0, self.TOP + d * ch, self.LEFT - 8, ch),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, DAYS[d])
            for h in range(24):
                r = QRectF(self.LEFT + h * cw + 1.5, self.TOP + d * ch + 1.5, cw - 3, ch - 3)
                on = self.cells[d * 24 + h]
                p.setPen(Qt.PenStyle.NoPen if on else QPen(QColor(255, 255, 255, 30), 1))
                p.setBrush(QColor(theme.ACCENT) if on else QColor(255, 255, 255, 10))
                p.drawRoundedRect(r, 4, 4)


class ScheduleDialog(QDialog):
    def __init__(self, channel_name: str, schedule: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Agenda de gravação: {channel_name}")
        self.grid = ScheduleGrid(schedule)
        self.summary = QLabel()
        self.summary.setObjectName("Muted")
        hint = QLabel("Clique e arraste sobre as horas para marcar quando gravar. "
                      "Horas em âmbar são gravadas.")
        hint.setObjectName("Muted")
        presets = QHBoxLayout()
        for label, value in (("Horário comercial", BUSINESS_HOURS),
                             ("Noites e fim de semana", "".join(
                                 "0" if d < 5 and 7 <= h < 19 else "1"
                                 for d in range(7) for h in range(24))),
                             ("Sempre", "1" * 168), ("Limpar", "0" * 168)):
            b = QPushButton(label)
            b.setProperty("noIcon", True)
            b.clicked.connect(lambda _=False, v=value: self.grid.set_value(v))
            presets.addWidget(b)
        presets.addStretch(1)
        cancel = QPushButton("Cancelar")
        cancel.clicked.connect(self.reject)
        save = QPushButton("Salvar agenda")
        save.setObjectName("Primary")
        save.clicked.connect(self.accept)
        bottom = QHBoxLayout()
        bottom.addWidget(self.summary, 1)
        bottom.addWidget(cancel)
        bottom.addWidget(save)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)
        lay.addWidget(hint)
        lay.addLayout(presets)
        lay.addWidget(self.grid, 1)
        lay.addLayout(bottom)
        self.grid.changed.connect(self._summarize)
        self._summarize()

    def _summarize(self) -> None:
        hours = sum(self.grid.cells)
        self.summary.setText(f"{hours} de 168 horas por semana marcadas para gravar.")

    def value(self) -> str:
        return self.grid.value()


class RecordingPage(QWidget):
    def __init__(self, state: AppState, recorder: RecorderManager, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.recorder = recorder
        self._loading = False

        # --- armazenamento ---
        card = QFrame()
        card.setObjectName("Card")
        form = QFormLayout(card)
        form.setContentsMargins(16, 14, 16, 14)
        self.folder = QLineEdit(str(recordings_root()))
        browse = QPushButton("Procurar…")
        browse.clicked.connect(lambda: self._browse())
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder, 1)
        folder_row.addWidget(browse)
        self.retention = QSpinBox()
        self.retention.setRange(1, 3650)
        self.retention.setSuffix(" dias")
        self.retention.setValue(retention_days())
        self.min_free = QDoubleSpinBox()
        self.min_free.setRange(1, 10000)
        self.min_free.setSuffix(" GB")
        self.min_free.setValue(min_free_gb())
        self.disk = QLabel()
        self.disk.setObjectName("Muted")
        save = QPushButton("Salvar armazenamento")
        save.setObjectName("Primary")
        save.clicked.connect(lambda: self._save_storage())
        self.pre = QSpinBox()
        self.pre.setRange(0, 120)
        self.pre.setSuffix(" s antes")
        self.pre.setValue(event_pre_s())
        self.post = QSpinBox()
        self.post.setRange(5, 1800)
        self.post.setSuffix(" s depois")
        self.post.setValue(event_post_s())
        around = QHBoxLayout()
        around.addWidget(self.pre)
        around.addWidget(self.post)
        around.addStretch(1)
        form.addRow("Pasta das gravações", folder_row)
        form.addRow("Guardar por", self.retention)
        form.addRow("Manter livre no disco", self.min_free)
        form.addRow("Gravação por evento", around)
        form.addRow("", self.disk)
        form.addRow("", save)

        # --- dias por NVR ---
        self.meter = StorageMeter(self)
        self.meter.measured.connect(self._on_measured)
        self.probe = NvrDiskProbe(self)
        self.probe.result.connect(self._on_nvr_disk)
        self._nvr_disk: dict[int, tuple[float, float] | None] = {}
        dev_card = QFrame()
        dev_card.setObjectName("Card")
        dev_lay = QVBoxLayout(dev_card)
        dev_lay.setContentsMargins(16, 14, 16, 14)
        dev_lay.setSpacing(8)
        dev_title = QLabel("Dias de gravação por NVR")
        dev_title.setObjectName("SectionTitle")
        dev_hint = QLabel("Cada aparelho pode guardar por um prazo diferente do padrão. O programa "
                          "mede quanto cada um grava por dia e calcula quantos dias cabem no disco. "
                          "Quando o disco enche, as gravações mais antigas são sobrescritas primeiro.")
        dev_hint.setObjectName("Muted")
        dev_hint.setWordWrap(True)
        self.dev_table = QTableWidget(0, len(DEV_COLS))
        self.dev_table.setHorizontalHeaderLabels(DEV_COLS)
        self.dev_table.verticalHeader().hide()
        self.dev_table.verticalHeader().setDefaultSectionSize(44)
        self.dev_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.dev_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.dev_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.dev_table.horizontalHeader().setStretchLastSection(True)
        self.dev_table.setColumnHidden(4, True)  # só aparece quando algum NVR responde
        self.fit_warning = QLabel()
        self.fit_warning.setStyleSheet(f"color: {theme.DANGER};")
        self.fit_warning.setWordWrap(True)
        self.fit_warning.hide()
        self.measure_note = QLabel("Medindo…")
        self.measure_note.setObjectName("Muted")
        remeasure = QPushButton("Medir de novo")
        remeasure.setProperty("noIcon", True)
        remeasure.clicked.connect(lambda: self.measure())
        dev_bar = QHBoxLayout()
        dev_bar.addWidget(self.measure_note, 1)
        dev_bar.addWidget(remeasure)
        dev_lay.addWidget(dev_title)
        dev_lay.addWidget(dev_hint)
        dev_lay.addWidget(self.dev_table)
        dev_lay.addWidget(self.fit_warning)
        dev_lay.addLayout(dev_bar)

        # --- canais ---
        all_on = QPushButton("Gravar todos")
        all_on.clicked.connect(lambda: self._set_all(RECORD_CONTINUOUS))
        all_off = QPushButton("Desligar todos")
        all_off.clicked.connect(lambda: self._set_all(RECORD_OFF))
        bar = QHBoxLayout()
        bar.addWidget(all_on)
        bar.addWidget(all_off)
        bar.addStretch(1)

        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.verticalHeader().hide()
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)

        # O conteúdo passa da altura de telas menores: rola em vez de se sobrepor.
        self.table.setMinimumHeight(320)
        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 6, 0)
        body.setSpacing(14)
        body.addWidget(card)
        body.addWidget(dev_card)
        body.addLayout(bar)
        body.addWidget(self.table, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)
        lay.addWidget(page_header("Gravação", "Contínua, só nos horários da agenda ou só "
                                              "em volta de cada alarme."))
        lay.addWidget(scroll, 1)

        state.devices_changed.connect(self.reload)
        recorder.status_changed.connect(self._on_status)
        self.reload()

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Pasta das gravações", self.folder.text())
        if path:
            self.folder.setText(path)

    def _save_storage(self) -> None:
        folder = self.folder.text().strip() or str(DEFAULT_RECORDINGS_DIR)
        self.folder.setText(folder)
        set_setting("recordings_dir", folder)
        set_setting("retention_days", self.retention.value())
        set_setting("min_free_gb", self.min_free.value())
        set_setting("event_pre_s", self.pre.value())
        set_setting("event_post_s", self.post.value())
        self.recorder.restart_all()  # passa a gravar na pasta nova
        self._update_disk()
        self._reload_devices()
        self.state.message.emit("Armazenamento salvo.")

    def _update_disk(self) -> None:
        try:
            free, total = storage.disk_info(recordings_root())
            text = f"Disco: {free:,.0f} GB livres de {total:,.0f} GB".replace(",", ".")
            if free < min_free_gb():
                text += (". Está abaixo do mínimo livre, então as gravações mais antigas "
                         "estão sendo apagadas.")
            self.disk.setText(text)
        except OSError:
            self.disk.setText("Pasta inacessível.")

    # --- dias por NVR ---------------------------------------------------------
    def measure(self) -> None:
        """Mede o disco e o ritmo de gravação em segundo plano e consulta o HD dos NVRs."""
        if self.meter.measure():
            self.measure_note.setText("Medindo…")
        self.probe.probe(all_devices())

    def _reload_devices(self) -> None:
        self._loading = True
        devices = all_devices()
        self.dev_table.setRowCount(len(devices))
        default = retention_days()
        for r, dev in enumerate(devices):
            name = QTableWidgetItem(dev.name)
            name.setData(Qt.ItemDataRole.UserRole, dev.id)
            name.setToolTip(dev.host)
            self.dev_table.setItem(r, 0, name)
            spin = QSpinBox()
            spin.setRange(0, 3650)
            spin.setSuffix(" dias")
            spin.setSpecialValueText(f"Padrão ({default} dias)")
            spin.setValue(int(dev.retention_days or 0))
            spin.setToolTip("0 = usa o prazo padrão do armazenamento.")
            spin.valueChanged.connect(lambda v, did=dev.id: self._set_retention(did, v))
            self.dev_table.setCellWidget(r, 1, spin)
            for c in (2, 3, 4):
                self.dev_table.setItem(r, c, QTableWidgetItem("—"))
        self._loading = False
        rows = self.dev_table.rowCount()
        header_h = max(30, self.dev_table.horizontalHeader().height())
        self.dev_table.setFixedHeight(header_h + min(5, max(1, rows)) * 44 + 8)
        self._apply_measurement()
        self._apply_nvr_disks()
        self.measure()

    def _set_retention(self, device_id: int, days: int) -> None:
        if self._loading:
            return
        dev = session().get(Device, device_id)
        if dev is None:
            return
        dev.retention_days = days
        session().commit()
        self._apply_measurement()  # a estimativa depende do prazo dos outros aparelhos

    def _on_measured(self, m: Measurement) -> None:
        if m.error:
            self.measure_note.setText(m.error)
        else:
            self.measure_note.setText(
                f"Disco das gravações: {fmt_gb(m.free_gb)} livres de {fmt_gb(m.total_gb)}; "
                f"as gravações ocupam {fmt_gb(m.used_gb)}. Medido pelos trechos das últimas 24 h.")
        self._apply_measurement()

    def _apply_measurement(self) -> None:
        m = self.meter.last
        if m is None:
            return
        by_device, _ = retention_map()
        fits = m.fits(by_device)
        not_fitting: list[str] = []
        for r in range(self.dev_table.rowCount()):
            item = self.dev_table.item(r, 0)
            if item is None:
                continue
            dev_id = item.data(Qt.ItemDataRole.UserRole)
            rate, hours = m.rates.get(dev_id, (0.0, 0.0))
            if rate > 0:
                text = f"{fmt_gb(rate * 24 / GB)} por dia (medido em {fmt_hours(hours)})"
            else:
                text = "Sem gravações recentes para medir"
            self.dev_table.item(r, 2).setText(text)
            fit = fits.get(dev_id)
            wanted = by_device.get(dev_id, retention_days())
            cell = self.dev_table.item(r, 3)
            if fit is None:
                cell.setText("—")
                cell.setForeground(QColor(theme.MUTED))
                cell.setToolTip("")
            elif fit + 0.5 < wanted:
                cell.setText(f"~{fmt_days(fit)} (pedidos {wanted})")
                cell.setForeground(QColor(theme.DANGER))
                cell.setToolTip("Os dias pedidos não cabem: as gravações mais antigas são "
                                "sobrescritas primeiro.")
                not_fitting.append(f"{item.text()} (~{fit:.0f} de {wanted} dias)")
            else:
                cell.setText(f"~{fmt_days(fit)}")
                cell.setForeground(QColor(theme.OK))
                cell.setToolTip(f"Com o disco atual cabem ~{fmt_days(fit)} para este NVR.")
        if not_fitting:
            self.fit_warning.setText(
                "Com o disco atual não cabem os dias pedidos em: " + "; ".join(not_fitting)
                + ". Quando o disco enche, as gravações mais antigas são sobrescritas primeiro, "
                  "então só ficam guardados os dias que cabem. Para guardar mais, reduza o "
                  "prazo de outros aparelhos, use o fluxo secundário ou troque por um disco maior.")
            self.fit_warning.show()
        else:
            self.fit_warning.hide()

    def _on_nvr_disk(self, device_id: int, info) -> None:
        self._nvr_disk[device_id] = info
        self._apply_nvr_disks()

    def _apply_nvr_disks(self) -> None:
        any_info = False
        for r in range(self.dev_table.rowCount()):
            item = self.dev_table.item(r, 0)
            info = self._nvr_disk.get(item.data(Qt.ItemDataRole.UserRole)) if item else None
            cell = self.dev_table.item(r, 4)
            if info:
                free, total = info
                cell.setText(f"HD do NVR: {fmt_gb(total)}, {fmt_gb(free)} livres")
                any_info = True
            else:
                cell.setText("")
        self.dev_table.setColumnHidden(4, not any_info)

    # --- canais ------------------------------------------------------------------
    def reload(self) -> None:
        self._reload_devices()
        self._loading = True
        channels = list(session().scalars(select(Channel).order_by(Channel.device_id, Channel.number)))
        self.table.setRowCount(len(channels))
        for r, ch in enumerate(channels):
            name = QTableWidgetItem(ch.name)
            name.setData(Qt.ItemDataRole.UserRole, ch.id)
            self.table.setItem(r, 0, name)
            self.table.setItem(r, 1, QTableWidgetItem(ch.device.name))
            mode = QComboBox()
            mode.addItems(RECORD_MODES)
            mode.setCurrentText(ch.record_mode)
            mode.currentTextChanged.connect(lambda text, cid=ch.id: self._set_mode(cid, text))
            self.table.setCellWidget(r, 2, mode)
            agenda = QPushButton("Editar agenda")
            agenda.setEnabled(ch.record_mode == RECORD_SCHEDULE)
            agenda.clicked.connect(lambda _=False, cid=ch.id: self._edit_schedule(cid))
            self.table.setCellWidget(r, 3, agenda)
            stream = QComboBox()
            stream.addItems(STREAMS)
            stream.setCurrentIndex(1 if ch.record_sub else 0)
            stream.currentIndexChanged.connect(lambda i, cid=ch.id: self._set_stream(cid, i == 1))
            self.table.setCellWidget(r, 4, stream)
            self.table.setItem(r, 5, QTableWidgetItem(""))
            self._show_status(r, self.recorder.status.get(ch.id, ""))
        self._loading = False
        self._update_disk()

    def _set_mode(self, channel_id: int, mode: str) -> None:
        if self._loading:
            return
        ch = session().get(Channel, channel_id)
        ch.record_mode = mode
        session().commit()
        self.recorder.sync()
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == channel_id:
                self.table.cellWidget(r, 3).setEnabled(mode == RECORD_SCHEDULE)
        if mode == RECORD_SCHEDULE and len(ch.record_schedule or "") != 168:
            self._edit_schedule(channel_id)

    def _edit_schedule(self, channel_id: int) -> None:
        ch = session().get(Channel, channel_id)
        dlg = ScheduleDialog(ch.name, ch.record_schedule or BUSINESS_HOURS, self)
        if dlg.exec():
            ch.record_schedule = dlg.value()
            session().commit()
            self.recorder.sync()
        dlg.deleteLater()

    def _set_stream(self, channel_id: int, sub: bool) -> None:
        if self._loading:
            return
        ch = session().get(Channel, channel_id)
        ch.record_sub = sub
        session().commit()
        self.recorder.sync()

    def _set_all(self, mode: str) -> None:
        for ch in session().scalars(select(Channel)):
            ch.record_mode = mode
        session().commit()
        self.recorder.sync()
        self.reload()

    def _on_status(self, channel_id: int, text: str) -> None:
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == channel_id:
                self._show_status(r, text)
                return

    def _show_status(self, row: int, text: str) -> None:
        item = self.table.item(row, 5)
        item.setText(text)
        color = theme.OK if text == STATUS_RECORDING else (
            theme.DANGER if text.startswith(("Erro", "Falha", "Sem dados")) else theme.MUTED)
        item.setForeground(QColor(color))
