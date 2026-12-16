"""Estacionamento: ocupação calculada pelas placas lidas nas câmeras de entrada e de saída."""
from datetime import datetime, timedelta

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QComboBox, QSpinBox, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)
from sqlalchemy import select

from ..ai.plates import display
from ..core import auth
from ..core.db import Channel, Event, ParkingLot, PlateRead, Vehicle, session
from . import theme
from .function_panel import (
    CameraCard, FeatureSwitch, SidePanel, ViewSwitch, muted, resolve_channel, section_label, top_bar,
)
from .widgets import AppState, StatCard

EV_PARKING_FULL = "Estacionamento lotado"
ROLE_NONE, ROLE_ENTRY, ROLE_EXIT = "Não faz parte", "Entrada", "Saída"
INSIDE_WINDOW = timedelta(hours=24)  # leitura de entrada mais antiga que isso não conta


def channel_ids(text: str) -> list[int]:
    return [int(x) for x in (text or "").split(",") if x.strip().isdigit()]


def _reads(lot: ParkingLot, since: datetime, until: datetime | None = None) -> list[PlateRead]:
    ids = set(channel_ids(lot.entry_channels)) | set(channel_ids(lot.exit_channels))
    if not ids:
        return []
    q = select(PlateRead).where(PlateRead.channel_id.in_(ids), PlateRead.created_at >= since)
    if until is not None:
        q = q.where(PlateRead.created_at < until)
    return list(session().scalars(q.order_by(PlateRead.created_at, PlateRead.id)))


def direction(lot: ParkingLot, channel_id: int) -> str:
    return "Entrada" if channel_id in channel_ids(lot.entry_channels) else "Saída"


def inside(lot: ParkingLot, now: datetime | None = None) -> dict[str, tuple[datetime, PlateRead]]:
    """Placas cuja última leitura (nas últimas 24 h) foi numa câmera de entrada.

    Devolve placa -> (desde quando está dentro, leitura de entrada).
    """
    now = now or datetime.now()
    result: dict[str, tuple[datetime, PlateRead]] = {}
    for r in _reads(lot, now - INSIDE_WINDOW):
        if direction(lot, r.channel_id) == "Entrada":
            result.setdefault(r.plate, (r.created_at, r))  # leituras repetidas mantêm a 1ª entrada
        else:
            result.pop(r.plate, None)
    return result


def moves_today(lot: ParkingLot, now: datetime | None = None) -> list[tuple[PlateRead, str]]:
    now = now or datetime.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return [(r, direction(lot, r.channel_id)) for r in _reads(lot, start)]


class CapacityBar(QWidget):
    """Barra de ocupação: verde até 80%, âmbar até lotar, vermelho lotado."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.ratio = 0.0
        self.setFixedHeight(14)

    def set_ratio(self, ratio: float) -> None:
        self.ratio = max(0.0, ratio)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 18))
        p.drawRoundedRect(r, 7, 7)
        if self.ratio > 0:
            color = theme.OK if self.ratio < 0.8 else theme.ACCENT if self.ratio < 1 else theme.DANGER
            fill = QRectF(r)
            fill.setWidth(max(14.0, r.width() * min(1.0, self.ratio)))
            p.setBrush(QColor(color))
            p.drawRoundedRect(fill, 7, 7)
        p.end()


class LotDialog(QDialog):
    def __init__(self, lot: ParkingLot | None = None, parent=None):
        super().__init__(parent)
        self.lot = lot
        self.setWindowTitle("Editar estacionamento" if lot else "Novo estacionamento")
        self.resize(520, 600)
        self.name = QLineEdit(lot.name if lot else "")
        self.name.setPlaceholderText("Ex.: Estacionamento clientes")
        self.capacity = QSpinBox()
        self.capacity.setRange(1, 100000)
        self.capacity.setValue(lot.capacity if lot else 50)
        self.capacity.setSuffix(" vagas")
        channels = list(session().scalars(select(Channel).order_by(Channel.device_id, Channel.number)))
        self.entry = self._channel_list(channels, channel_ids(lot.entry_channels) if lot else [])
        self.exit = self._channel_list(channels, channel_ids(lot.exit_channels) if lot else [])
        self.alarm = QCheckBox("Gerar alarme quando lotar")
        self.alarm.setChecked(lot.alarm_full if lot else True)
        hint = QLabel("Ligue a leitura de placas nessas câmeras. Uma câmera não pode ser de "
                      "entrada e de saída ao mesmo tempo.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        form = QFormLayout(self)
        form.addRow("Nome*", self.name)
        form.addRow("Capacidade", self.capacity)
        form.addRow("Câmeras de entrada", self.entry)
        form.addRow("Câmeras de saída", self.exit)
        form.addRow("", self.alarm)
        form.addRow(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Salvar estacionamento")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(lambda: self._save())
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    @staticmethod
    def _channel_list(channels, checked) -> QListWidget:
        lst = QListWidget()
        lst.setMinimumHeight(130)
        for ch in channels:
            it = QListWidgetItem(ch.name)
            it.setData(Qt.ItemDataRole.UserRole, ch.id)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if ch.id in checked else Qt.CheckState.Unchecked)
            lst.addItem(it)
        return lst

    @staticmethod
    def _checked(lst: QListWidget) -> str:
        return ",".join(str(lst.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(lst.count())
                        if lst.item(i).checkState() == Qt.CheckState.Checked)

    def _save(self) -> None:
        if not self.name.text().strip():
            QMessageBox.warning(self, "Estacionamento", "Informe o nome do estacionamento.")
            return
        entry, exit_ = self._checked(self.entry), self._checked(self.exit)
        if not entry:
            QMessageBox.warning(self, "Estacionamento", "Marque pelo menos uma câmera de entrada.")
            return
        lot = self.lot or ParkingLot(name="")
        lot.name, lot.capacity = self.name.text().strip(), self.capacity.value()
        lot.entry_channels, lot.exit_channels = entry, exit_
        lot.alarm_full = self.alarm.isChecked()
        if self.lot is None:
            session().add(lot)
        session().commit()
        self.lot = lot
        self.accept()


class ParkingPage(QWidget):
    def __init__(self, state: AppState, manager, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.manager = manager
        self._full: dict[int, bool] = {}

        self.lots = QListWidget()
        self.lots.currentItemChanged.connect(lambda *_: self.refresh_detail())
        new = QPushButton("Novo estacionamento")
        new.setObjectName("Primary")
        new.clicked.connect(lambda: self._edit(None))
        edit = QPushButton("Editar")
        edit.clicked.connect(lambda: self._edit(self.current_lot()))
        delete = QPushButton("Excluir")
        delete.setObjectName("Danger")
        delete.clicked.connect(lambda: self._delete())
        left = QFrame()
        left.setObjectName("Card")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(14, 14, 14, 14)
        title = QLabel("Estacionamentos")
        title.setObjectName("SectionTitle")
        ll.addWidget(title)
        ll.addWidget(self.lots, 1)
        ll.addWidget(new)
        row = QHBoxLayout()
        row.addWidget(edit)
        row.addWidget(delete)
        ll.addLayout(row)

        # Ocupação em destaque
        self.big = QLabel("0")
        self.big.setStyleSheet(f"font-family: '{theme.DISPLAY_FONT}'; font-size: 60px; "
                               f"font-weight: 600; color: {theme.TEXT};")
        self.of = QLabel("de 0 vagas ocupadas")
        self.of.setObjectName("Muted")
        self.pct = QLabel("")
        self.pct.setStyleSheet("font-size: 15px; font-weight: 600;")
        self.bar = CapacityBar()
        self.lot_title = QLabel("")
        self.lot_title.setObjectName("SectionTitle")
        hero = QFrame()
        hero.setObjectName("Card")
        hl = QVBoxLayout(hero)
        hl.setContentsMargins(22, 18, 22, 18)
        hl.addWidget(self.lot_title)
        nums = QHBoxLayout()
        nums.addWidget(self.big, 0, Qt.AlignmentFlag.AlignBottom)
        nums.addWidget(self.of, 0, Qt.AlignmentFlag.AlignBottom)
        nums.addStretch(1)
        nums.addWidget(self.pct, 0, Qt.AlignmentFlag.AlignBottom)
        hl.addLayout(nums)
        hl.addWidget(self.bar)
        self.c_free = StatCard("Vagas livres", "ValueOk", theme.Icon.CHECK, theme.OK)
        self.c_in = StatCard("Entradas hoje", "CardValue", theme.Icon.IMPORT, theme.INFO)
        self.c_out = StatCard("Saídas hoje", "CardValue", theme.Icon.DOWNLOAD, theme.ACCENT)
        top = QGridLayout()
        top.setSpacing(12)
        top.addWidget(hero, 0, 0, 1, 3)
        top.addWidget(self.c_free, 1, 0)
        top.addWidget(self.c_in, 1, 1)
        top.addWidget(self.c_out, 1, 2)

        self.t_inside = self._table(["Placa", "Desde", "Grupo", "Proprietário"])
        self.t_moves = self._table(["Hora", "Placa", "Movimento", "Câmera"])
        tables = QHBoxLayout()
        tables.setSpacing(12)
        for label, table in (("Veículos no local", self.t_inside), ("Movimento de hoje", self.t_moves)):
            card = QFrame()
            card.setObjectName("Card")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(14, 12, 14, 12)
            t = QLabel(label)
            t.setObjectName("SectionTitle")
            cl.addWidget(t)
            cl.addWidget(table, 1)
            tables.addWidget(card, 1)

        self.empty = QLabel("Cadastre um estacionamento com Novo estacionamento: informe as vagas e "
                            "quais câmeras de placa ficam na entrada e na saída.")
        self.empty.setObjectName("Muted")
        self.empty.setWordWrap(True)
        self.detail = QWidget()
        dl = QVBoxLayout(self.detail)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(12)
        dl.addLayout(top)
        dl.addLayout(tables, 1)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.empty)
        rl.addWidget(self.detail, 1)

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([280, 1000])
        occupancy = QWidget()
        ol = QVBoxLayout(occupancy)
        ol.setContentsMargins(18, 8, 18, 18)
        ol.addWidget(split, 1)

        # Visão "Câmeras": mosaico + painel da câmera selecionada (de qual estacionamento ela é)
        from .mosaic import CameraMosaic
        self.panel_channel = 0
        self._opened_once = False
        self.panel = self._side_panel()
        self.mosaic = CameraMosaic(state, self, side=self.panel, default_layout=4)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.mosaic)
        self.stack.addWidget(occupancy)
        self.views = ViewSwitch(["Câmeras", "Ocupação"])
        self.views.changed.connect(self.stack.setCurrentIndex)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(top_bar("Estacionamento", self.views))
        lay.addWidget(self.stack, 1)
        self.mosaic.selected_channel.connect(lambda cid: self._on_selected(cid))
        self.mosaic.channels_changed.connect(lambda _ids: self._on_selected(self._selected()))
        manager.status_changed.connect(self._on_status)
        manager.plate_read.connect(self.on_plate_read)
        state.devices_changed.connect(lambda: self.reload())
        self.reload()

    # --- painel ao lado do mosaico --------------------------------------------
    def _side_panel(self) -> SidePanel:
        panel = SidePanel(theme.Icon.CAR, theme.INFO, "Estacionamento",
                          "Clique numa câmera do mosaico para marcar a entrada ou a saída.")
        self.camera_card = CameraCard("Abra uma câmera pela lista à esquerda e clique nela.")
        panel.add(self.camera_card)
        self.plate_switch = FeatureSwitch("plate_enabled", "Ligar leitura de placas",
                                          self.manager)
        self.plate_switch.feature_changed.connect(lambda *_: self.refresh_side())
        panel.add(self.plate_switch)
        self.plate_hint = muted("Ligue a leitura de placas para a ocupação mudar.")
        self.plate_hint.setStyleSheet(f"color: {theme.ACCENT};")
        panel.add(self.plate_hint)
        panel.add(section_label("Esta câmera no estacionamento"))
        self.roles_box = QWidget()
        self.roles_lay = QVBoxLayout(self.roles_box)
        self.roles_lay.setContentsMargins(0, 0, 0, 0)
        self.roles_lay.setSpacing(10)
        panel.add(self.roles_box)
        self.role_combos: dict[int, QComboBox] = {}
        new = QPushButton("Novo estacionamento")
        new.clicked.connect(lambda: self._edit(None))
        see = QPushButton("Ver ocupação")
        see.setObjectName("Primary")
        see.setProperty("noIcon", True)
        see.clicked.connect(lambda: self.views.set_current(1))
        panel.add(see)
        panel.add(new)
        panel.body.addStretch(1)
        return panel

    def _selected(self) -> int:
        tile = self.mosaic.grid.selected
        return tile.channel_id or 0 if tile is not None else 0

    def _on_selected(self, channel_id: int) -> None:
        cid = resolve_channel(channel_id, self.mosaic.channel_ids())
        self.panel_channel = cid
        self.camera_card.set_channel(cid, self.manager.status.get(cid, ""))
        self.plate_switch.set_channel(cid)
        self.refresh_side()

    def _on_status(self, channel_id: int, text: str) -> None:
        if channel_id == self.panel_channel:
            self.camera_card.set_status(text)

    @staticmethod
    def camera_role(lot: ParkingLot, channel_id: int) -> str:
        if channel_id in channel_ids(lot.entry_channels):
            return ROLE_ENTRY
        if channel_id in channel_ids(lot.exit_channels):
            return ROLE_EXIT
        return ROLE_NONE

    def set_camera_role(self, lot_id: int, channel_id: int, role: str) -> bool:
        """Marca a câmera como entrada, saída ou fora do estacionamento."""
        lot = session().get(ParkingLot, lot_id)
        if lot is None or not channel_id:
            return False
        if not auth.can(auth.CAN_EDIT_REGISTRY):
            QMessageBox.warning(self, "Estacionamento", "Seu usuário não pode alterar cadastros.")
            self.refresh_side()
            return False
        entry = [c for c in channel_ids(lot.entry_channels) if c != channel_id]
        exit_ = [c for c in channel_ids(lot.exit_channels) if c != channel_id]
        if role == ROLE_ENTRY:
            entry.append(channel_id)
        elif role == ROLE_EXIT:
            exit_.append(channel_id)
        lot.entry_channels = ",".join(map(str, entry))
        lot.exit_channels = ",".join(map(str, exit_))
        session().commit()
        self._full.pop(lot.id, None)
        self.reload(lot.id)
        return True

    def refresh_side(self) -> None:
        cid = self.panel_channel
        ch = session().get(Channel, cid) if cid else None
        self.plate_hint.setVisible(ch is not None and not ch.plate_enabled)
        while self.roles_lay.count():
            w = self.roles_lay.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self.role_combos = {}
        lots = list(session().scalars(select(ParkingLot).order_by(ParkingLot.name)))
        if not lots:
            self.roles_lay.addWidget(muted("Nenhum estacionamento cadastrado. Clique em Novo "
                                           "estacionamento e informe as vagas."))
            return
        if ch is None:
            self.roles_lay.addWidget(muted("Selecione uma câmera no mosaico para escolher se ela "
                                           "é entrada ou saída."))
        for lot in lots:
            self.roles_lay.addWidget(self._lot_row(lot, cid if ch is not None else 0))

    def _lot_row(self, lot: ParkingLot, channel_id: int) -> QWidget:
        box = QFrame()
        box.setObjectName("LotRow")
        box.setStyleSheet(f"#LotRow {{ background: {theme.INSET}; border: 1px solid "
                          f"{theme.GLASS_BORDER}; border-radius: 12px; }}"
                          "#LotRow QLabel { background: transparent; }")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)
        n = len(inside(lot))
        ratio = n / max(1, lot.capacity)
        name = QLabel(lot.name)
        name.setStyleSheet("font-weight: 600;")
        count = QLabel("Lotado" if ratio >= 1 else f"{n} de {lot.capacity} vagas")
        color = theme.OK if ratio < 0.8 else theme.ACCENT if ratio < 1 else theme.DANGER
        count.setStyleSheet(f"color: {color}; font-weight: 600;")
        head = QHBoxLayout()
        head.addWidget(name, 1)
        head.addWidget(count)
        lay.addLayout(head)
        bar = CapacityBar()
        bar.setFixedHeight(8)
        bar.set_ratio(ratio)
        lay.addWidget(bar)
        if channel_id:
            combo = QComboBox()
            combo.addItems([ROLE_NONE, ROLE_ENTRY, ROLE_EXIT])
            combo.setCurrentText(self.camera_role(lot, channel_id))
            combo.currentTextChanged.connect(
                lambda role, lid=lot.id, cid=channel_id: self.set_camera_role(lid, cid, role))
            self.role_combos[lot.id] = combo
            lay.addWidget(combo)
        return box

    def open_lot_cameras(self) -> None:
        """Na primeira vez que a tela aparece, abre as câmeras de entrada e saída."""
        if self.mosaic.channel_ids():
            return
        ids: list[int] = []
        for lot in session().scalars(select(ParkingLot).order_by(ParkingLot.name)):
            for c in channel_ids(lot.entry_channels) + channel_ids(lot.exit_channels):
                if c not in ids:
                    ids.append(c)
        if ids:
            self.mosaic.open_channels(ids[:self.mosaic.grid.count])

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._opened_once:
            self._opened_once = True
            self.open_lot_cameras()

    def release_video(self) -> None:
        """Aba fechada: fecha os vídeos do mosaico; ao reabrir, volta com as câmeras da função."""
        self.mosaic.grid.close_all()
        self._opened_once = False

    def shutdown(self) -> None:
        self.mosaic.shutdown()

    @staticmethod
    def _table(headers) -> QTableWidget:
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.verticalHeader().hide()
        t.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        t.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        t.setAlternatingRowColors(True)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        t.horizontalHeader().setStretchLastSection(True)
        return t

    def current_lot(self) -> ParkingLot | None:
        it = self.lots.currentItem()
        return session().get(ParkingLot, it.data(Qt.ItemDataRole.UserRole)) if it else None

    def reload(self, select_id: int | None = None) -> None:
        if select_id is None:
            lot = self.current_lot()
            select_id = lot.id if lot else None
        self.lots.blockSignals(True)
        self.lots.clear()
        current = None
        for lot in session().scalars(select(ParkingLot).order_by(ParkingLot.name)):
            n = len(inside(lot))
            self._full.setdefault(lot.id, n >= lot.capacity)  # já lotado ao abrir: sem alarme
            it = QListWidgetItem(f"{lot.name}\n{n} de {lot.capacity} vagas")
            it.setData(Qt.ItemDataRole.UserRole, lot.id)
            ratio = n / max(1, lot.capacity)
            color = theme.OK if ratio < 0.8 else theme.ACCENT if ratio < 1 else theme.DANGER
            it.setIcon(QIcon(theme.dot_pixmap(color, 10)))
            self.lots.addItem(it)
            if lot.id == select_id:
                current = it
        self.lots.blockSignals(False)
        if current is None and self.lots.count():
            current = self.lots.item(0)
        if current is not None:
            self.lots.setCurrentItem(current)
        self.refresh_detail()
        if hasattr(self, "roles_lay"):
            self.refresh_side()

    def refresh_detail(self) -> None:
        lot = self.current_lot()
        self.detail.setVisible(lot is not None)
        self.empty.setVisible(lot is None)
        if lot is None:
            return
        now = datetime.now()
        cars = inside(lot, now)
        n = len(cars)
        ratio = n / max(1, lot.capacity)
        self.lot_title.setText(lot.name)
        self.big.setText(str(n))
        self.of.setText(f"de {lot.capacity} vagas ocupadas")
        color = theme.OK if ratio < 0.8 else theme.ACCENT if ratio < 1 else theme.DANGER
        self.pct.setText("Lotado" if ratio >= 1 else f"{ratio:.0%}")
        self.pct.setStyleSheet(f"font-size: 15px; font-weight: 600; color: {color};")
        self.bar.set_ratio(ratio)
        self.c_free.set_value(max(0, lot.capacity - n))
        self.c_free.value.setObjectName("ValueOk" if n < lot.capacity else "ValueDanger")
        self.c_free.value.style().polish(self.c_free.value)
        moves = moves_today(lot, now)
        self.c_in.set_value(sum(1 for _r, d in moves if d == "Entrada"))
        self.c_out.set_value(sum(1 for _r, d in moves if d == "Saída"))

        rows = sorted(cars.items(), key=lambda kv: kv[1][0], reverse=True)
        self.t_inside.setRowCount(len(rows))
        for i, (plate, (since, read)) in enumerate(rows):
            v = session().get(Vehicle, read.vehicle_id) if read.vehicle_id else None
            if v is None:
                v = session().scalars(select(Vehicle).where(Vehicle.plate == plate)).first()
            group = QTableWidgetItem(v.group.name if v and v.group else "Não cadastrado")
            if v and v.group:
                group.setForeground(QColor(v.group.color))
            day = "" if since.date() == now.date() else f"{since:%d/%m} "
            for c, item in enumerate((QTableWidgetItem(display(plate)),
                                      QTableWidgetItem(f"{day}{since:%H:%M}"), group,
                                      QTableWidgetItem(v.owner if v else ""))):
                self.t_inside.setItem(i, c, item)
        names = {c.id: c.name for c in session().scalars(select(Channel))}
        moves.reverse()
        self.t_moves.setRowCount(len(moves))
        for i, (r, d) in enumerate(moves):
            mv = QTableWidgetItem(d)
            mv.setForeground(QColor(theme.INFO if d == "Entrada" else theme.ACCENT))
            for c, item in enumerate((QTableWidgetItem(f"{r.created_at:%H:%M:%S}"),
                                      QTableWidgetItem(display(r.plate)), mv,
                                      QTableWidgetItem(names.get(r.channel_id, "—")))):
                self.t_moves.setItem(i, c, item)

    # --- tempo real ------------------------------------------------------------
    def on_plate_read(self, read_id: int) -> None:
        read = session().get(PlateRead, read_id)
        if read is None:
            return
        touched = False
        for lot in session().scalars(select(ParkingLot)):
            if read.channel_id not in channel_ids(lot.entry_channels) + channel_ids(lot.exit_channels):
                continue
            touched = True
            n = len(inside(lot))
            full = n >= lot.capacity
            if full and not self._full.get(lot.id, False) and lot.alarm_full:
                self._alarm_full(lot, n, read.channel_id)
            self._full[lot.id] = full
        if touched:
            self.reload()

    def _alarm_full(self, lot: ParkingLot, n: int, channel_id: int | None) -> None:
        fields = dict(kind=EV_PARKING_FULL, priority="Média", channel_id=channel_id,
                      created_at=datetime.now(), title=f"{lot.name} lotado",
                      detail=f"{n} de {lot.capacity} vagas ocupadas")
        create = getattr(self.manager, "create_event", None)
        if create is not None:
            create(**fields)  # mesmo caminho dos alarmes da IA: som, regras e aviso na tela
        else:
            session().add(Event(**fields))
            session().commit()

    # --- cadastro --------------------------------------------------------------
    def _edit(self, lot: ParkingLot | None) -> None:
        if not auth.can(auth.CAN_EDIT_REGISTRY):
            QMessageBox.warning(self, "Estacionamento", "Seu usuário não pode alterar cadastros.")
            return
        dlg = LotDialog(lot, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._full.pop(dlg.lot.id, None)
            self.reload(dlg.lot.id)

    def _delete(self) -> None:
        lot = self.current_lot()
        if lot is None or not auth.can(auth.CAN_EDIT_REGISTRY):
            return
        if QMessageBox.question(self, "Excluir", f"Excluir o estacionamento \"{lot.name}\"? "
                                                 "As leituras de placa não são apagadas.") \
                != QMessageBox.StandardButton.Yes:
            return
        session().delete(lot)
        session().commit()
        self.reload()
