"""Mapa de calor: por onde as pessoas mais passam em cada câmera, num período."""
from datetime import date, timedelta

import cv2
import numpy as np
from PySide6.QtCore import QDate, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter
from PySide6.QtWidgets import (
    QComboBox, QDateEdit, QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QStackedWidget, QVBoxLayout, QWidget,
)
from sqlalchemy import select

from ..ai import heatmap
from ..config import EXPORT_DIR
from ..core import auth
from ..core.db import Channel, session
from . import theme
from .ai_common import grab_source, source_for
from .dialogs import Worker
from .function_panel import (
    CameraCard, ChannelListDialog, FeatureSwitch, SidePanel, ViewSwitch, muted, resolve_channel,
    section_label, top_bar,
)
from .widgets import AppState, StatCard

PERIODS = ["Hoje", "Últimos 7 dias", "Personalizado"]


def qimage_to_bgr(img: QImage) -> np.ndarray:
    img = img.convertToFormat(QImage.Format.Format_RGB888)
    w, h, stride = img.width(), img.height(), img.bytesPerLine()
    arr = np.frombuffer(img.constBits(), np.uint8, count=stride * h).reshape(h, stride)
    return cv2.cvtColor(arr[:, :w * 3].reshape(h, w, 3), cv2.COLOR_RGB2BGR)


def bgr_to_qimage(bgr: np.ndarray) -> QImage:
    rgb = np.ascontiguousarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


class HeatView(QWidget):
    """Mostra a imagem do mapa ajustada ao espaço, com cantos arredondados."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(480, 270)
        self.image: QImage | None = None
        self.message = ""

    def set_image(self, image: QImage | None, message: str = "") -> None:
        self.image, self.message = image, message
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self.image is not None:
            size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            r = QRectF(0, 0, size.width(), size.height())
            r.moveCenter(QRectF(self.rect()).center())
            p.drawImage(r, self.image)
        if self.message:  # aviso numa pílula escura, legível sobre qualquer imagem
            flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
            box = QRectF(p.fontMetrics().boundingRect(self.rect().adjusted(40, 0, -40, 0), flags,
                                                       self.message)).adjusted(-18, -10, 18, 10)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(10, 14, 22, 200))
            p.drawRoundedRect(box, 12, 12)
            p.setPen(QColor(theme.TEXT))
            p.drawText(box, flags, self.message)
        p.end()


class Legend(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(40)
        colors = heatmap.legend_colors(9)[0]
        self.stops = [QColor(int(c[2]), int(c[1]), int(c[0])) for c in colors]

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bar = QRectF(0, 4, self.width(), 12)
        g = QLinearGradient(bar.topLeft(), bar.topRight())
        for i, c in enumerate(self.stops):
            g.setColorAt(i / (len(self.stops) - 1), c)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        p.drawRoundedRect(bar, 6, 6)
        p.setPen(QColor(theme.MUTED))
        text = QRectF(0, 20, self.width(), 18)
        p.drawText(text, Qt.AlignmentFlag.AlignLeft, "Pouco movimento")
        p.drawText(text, Qt.AlignmentFlag.AlignRight, "Muito movimento")
        p.end()


SIDE_PERIODS = {"Hoje": 0, "Últimos 7 dias": 6, "Últimos 30 dias": 29}


class HeatmapPage(QWidget):
    """Mosaico de câmeras com o painel do mapa da câmera selecionada; a visão "Mapa de calor"
    mostra o mapa ampliado, com período personalizado e exportação."""

    def __init__(self, state: AppState, manager, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.manager = manager
        self.worker: Worker | None = None
        self.snapshots: dict[int, np.ndarray] = {}  # canal -> última foto (BGR)
        self.rendered: np.ndarray | None = None
        self.panel_channel = 0
        self._opened_once = False
        from .mosaic import CameraMosaic

        self.panel = self._side_panel()
        self.mosaic = CameraMosaic(state, self, side=self.panel, default_layout=4)
        map_view = QWidget()
        ml = QVBoxLayout(map_view)
        ml.setContentsMargins(18, 8, 18, 18)
        ml.addWidget(self._map_tab(), 1)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.mosaic)
        self.stack.addWidget(map_view)
        self.views = ViewSwitch(["Câmeras", "Mapa de calor"])
        self.views.changed.connect(self.stack.setCurrentIndex)
        all_cams = QPushButton("Todas as câmeras")
        all_cams.setToolTip("Ligar ou desligar o mapa de calor em várias câmeras de uma vez")
        all_cams.clicked.connect(lambda: self._all_cameras())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(top_bar("Mapa de calor", self.views, all_cams))
        lay.addWidget(self.stack, 1)

        self.mosaic.selected_channel.connect(lambda cid: self._on_selected(cid))
        self.mosaic.channels_changed.connect(lambda _ids: self._on_selected(self._selected()))
        manager.status_changed.connect(self._on_status)
        state.devices_changed.connect(lambda: self._reload_channels())
        self.side_timer = QTimer(self, interval=60_000)  # os dados são gravados a cada minuto
        self.side_timer.timeout.connect(lambda: self.refresh_side())

    # --- painel ao lado do mosaico ------------------------------------------
    def _side_panel(self) -> SidePanel:
        panel = SidePanel(theme.Icon.RADAR, "#f472b6", "Mapa de calor",
                          "Clique numa câmera do mosaico para ver o mapa dela.")
        self.camera_card = CameraCard("Abra uma câmera pela lista à esquerda e clique nela.")
        panel.add(self.camera_card)
        self.enable = FeatureSwitch("heatmap_enabled", "Ligar mapa de calor",
                                    self.manager)
        self.enable.feature_changed.connect(lambda *_: (self._reload_channels(), self.refresh_side()))
        panel.add(self.enable)
        panel.add(section_label("Período"))
        self.side_period = QComboBox()
        self.side_period.addItems(list(SIDE_PERIODS))
        self.side_period.currentIndexChanged.connect(lambda *_: self.refresh_side())
        panel.add(self.side_period)
        self.mini = HeatView()
        self.mini.setMinimumSize(200, 168)
        self.mini.setFixedHeight(168)
        panel.add(self.mini)
        panel.add(Legend())
        self.s_total = StatCard("Presenças no período", "CardValue", theme.Icon.PEOPLE,
                                theme.ACCENT, flat=True)
        self.s_zone = StatCard("Região mais movimentada", "CardValue", theme.Icon.RADAR, "#f472b6",
                               flat=True)
        self.s_zone.value.setStyleSheet("font-size: 16px;")
        panel.add(self.s_total)
        panel.add(self.s_zone)
        self.open_big = QPushButton("Abrir mapa ampliado")
        self.open_big.setObjectName("Primary")
        self.open_big.setProperty("noIcon", True)
        self.open_big.clicked.connect(lambda: self.show_map(self.panel_channel))
        panel.add(self.open_big)
        panel.add(muted("Cada pessoa conta no máximo uma vez por segundo, no ponto onde pisa. "
                        "Exporte a imagem pelo mapa ampliado."))
        panel.body.addStretch(1)
        return panel

    def _selected(self) -> int:
        tile = self.mosaic.grid.selected
        return tile.channel_id or 0 if tile is not None else 0

    def _on_selected(self, channel_id: int) -> None:
        cid = resolve_channel(channel_id, self.mosaic.channel_ids())
        self.panel_channel = cid
        self.camera_card.set_channel(cid, self.manager.status.get(cid, ""))
        self.enable.set_channel(cid)
        self.open_big.setEnabled(bool(cid))
        if cid:  # o mapa ampliado acompanha a câmera escolhida
            idx = self.channel.findData(cid)
            if idx >= 0 and idx != self.channel.currentIndex():
                self.channel.setCurrentIndex(idx)
        self.refresh_side()

    def _on_status(self, channel_id: int, text: str) -> None:
        if channel_id == self.panel_channel:
            self.camera_card.set_status(text)

    def _tile_frame(self, channel_id: int) -> np.ndarray | None:
        for t in self.mosaic.grid.tiles[:self.mosaic.grid.count]:
            if t.channel_id == channel_id and t.reader is not None and t.reader.last_frame is not None:
                return t.reader.last_frame.copy()
        return None

    def refresh_side(self) -> None:
        cid = self.panel_channel
        if not cid:
            self.mini.set_image(None, "Selecione uma câmera no mosaico.")
            self.s_total.set_value("—")
            self.s_zone.set_value("—")
            return
        frame = self._tile_frame(cid)
        if frame is not None:
            self.snapshots[cid] = frame
        end = date.today()
        start = end - timedelta(days=SIDE_PERIODS.get(self.side_period.currentText(), 0))
        grid, _days = heatmap.load(cid, start, end)
        total = int(grid.sum())
        self.s_total.set_value(f"{total:,}".replace(",", "."))
        self.s_zone.set_value(_zone_name(grid) if total else "—")
        img = heatmap.render(grid, self.snapshots.get(cid), (480, 270))
        ch = session().get(Channel, cid)
        msg = "" if total else ("Sem movimento neste período." if ch and ch.heatmap_enabled
                                else "Ligue o mapa de calor nesta câmera.")
        self.mini.set_image(bgr_to_qimage(img), msg)

    def show_map(self, channel_id: int = 0) -> None:
        """Vai para o mapa ampliado (com exportação) da câmera."""
        if channel_id:
            idx = self.channel.findData(channel_id)
            if idx >= 0:
                self.channel.setCurrentIndex(idx)
        self.views.set_current(1)

    def _all_cameras(self) -> None:
        dlg = ChannelListDialog("Mapa de calor nas câmeras", "heatmap_enabled", "Mapa de calor ativo",
                                self.manager, self)
        dlg.exec()
        dlg.deleteLater()
        self._reload_channels()
        self._on_selected(self._selected())

    def open_enabled_cameras(self) -> None:
        """Na primeira vez que a tela aparece, abre as câmeras que já têm o mapa ligado."""
        if self.mosaic.channel_ids():
            return
        ids = [c.id for c in session().scalars(
            select(Channel).where(Channel.heatmap_enabled.is_(True))
            .order_by(Channel.device_id, Channel.number))]
        if ids:
            self.mosaic.open_channels(ids[:self.mosaic.grid.count])

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.side_timer.stop()

    def release_video(self) -> None:
        """Aba fechada: fecha os vídeos do mosaico; ao reabrir, volta com as câmeras da função."""
        self.mosaic.grid.close_all()
        self._opened_once = False

    def shutdown(self) -> None:
        self.side_timer.stop()
        self.mosaic.shutdown()

    def _map_tab(self) -> QWidget:
        self.channel = QComboBox()
        self.channel.setMinimumWidth(240)
        self.channel.currentIndexChanged.connect(lambda *_: self._channel_changed())
        self.period = QComboBox()
        self.period.addItems(PERIODS)
        self.period.currentIndexChanged.connect(lambda *_: self._period_changed())
        self.d_start = QDateEdit(QDate.currentDate().addDays(-6))
        self.d_end = QDateEdit(QDate.currentDate())
        for d in (self.d_start, self.d_end):
            d.setCalendarPopup(True)
            d.setDisplayFormat("dd/MM/yyyy")
            d.dateChanged.connect(lambda *_: self.refresh())
        self.d_label = QLabel("até")
        refresh = QPushButton("Atualizar imagem")
        refresh.clicked.connect(lambda: self._grab(force=True))
        export = QPushButton("Exportar imagem")
        export.clicked.connect(lambda: self._export())
        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(QLabel("Câmera"))
        bar.addWidget(self.channel)
        bar.addWidget(QLabel("Período"))
        bar.addWidget(self.period)
        bar.addWidget(self.d_start)
        bar.addWidget(self.d_label)
        bar.addWidget(self.d_end)
        bar.addStretch(1)
        bar.addWidget(refresh)
        bar.addWidget(export)

        self.view = HeatView()
        view_card = QFrame()
        view_card.setObjectName("Card")
        vl = QVBoxLayout(view_card)
        vl.setContentsMargins(14, 14, 14, 10)
        vl.addWidget(self.view, 1)
        vl.addWidget(Legend())

        self.c_total = StatCard("Presenças registradas", "CardValue", theme.Icon.PEOPLE, theme.ACCENT)
        self.c_days = StatCard("Dias com dados", "CardValue", theme.Icon.RECORD, theme.INFO)
        self.c_zone = StatCard("Região mais movimentada", "CardValue", theme.Icon.RADAR, "#f472b6")
        self.c_zone.value.setStyleSheet("font-size: 18px;")
        side = QVBoxLayout()
        side.setSpacing(12)
        for c in (self.c_total, self.c_days, self.c_zone):
            side.addWidget(c)
        note = QLabel("Cada pessoa conta no máximo uma vez por segundo, no ponto onde pisa. "
                      "Quanto mais quente a cor, mais tempo as pessoas passaram ali.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        side.addWidget(note)
        side.addStretch(1)
        side_w = QWidget()
        side_w.setLayout(side)
        side_w.setFixedWidth(270)
        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(view_card, 1)
        body.addWidget(side_w)
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addLayout(bar)
        lay.addLayout(body, 1)
        self._period_changed()
        self._reload_channels()
        return w

    def _reload_channels(self) -> None:
        current = self.channel.currentData()
        self.channel.blockSignals(True)
        self.channel.clear()
        chans = list(session().scalars(select(Channel).order_by(Channel.device_id, Channel.number)))
        # Câmeras com o mapa ligado primeiro
        for ch in sorted(chans, key=lambda c: not c.heatmap_enabled):
            self.channel.addItem(ch.name + ("" if ch.heatmap_enabled else " (desligado)"), ch.id)
        idx = self.channel.findData(current)
        self.channel.setCurrentIndex(idx if idx >= 0 else 0)
        self.channel.blockSignals(False)
        self._channel_changed()

    def _period_changed(self) -> None:
        custom = self.period.currentText() == "Personalizado"
        for w in (self.d_start, self.d_label, self.d_end):
            w.setVisible(custom)
        self.refresh()

    def _range(self) -> tuple[date, date]:
        today = date.today()
        text = self.period.currentText()
        if text == "Hoje":
            return today, today
        if text == "Últimos 7 dias":
            return today - timedelta(days=6), today
        start, end = self.d_start.date().toPython(), self.d_end.date().toPython()
        return min(start, end), max(start, end)

    def _channel_changed(self) -> None:
        self.refresh()
        if self.isVisible():  # só abre a câmera com a tela à vista
            self._grab()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._opened_once:
            self._opened_once = True
            self.open_enabled_cameras()
        self.side_timer.start()
        self.refresh()  # dados novos gravados enquanto a tela estava fechada
        self.refresh_side()
        self._grab()

    def _grab(self, force: bool = False) -> None:
        cid = self.channel.currentData()
        if cid is None or (cid in self.snapshots and not force):
            return
        frame = self._tile_frame(cid)
        if frame is not None:  # a câmera já está aberta no mosaico: usa o vídeo dela
            self.set_snapshot(cid, frame)
            return
        if self.worker is not None and self.worker.isRunning():
            return
        try:
            source = source_for(cid)
        except (ValueError, AttributeError):
            return
        self.worker = Worker(grab_source, source, parent=self)
        self.worker.done.connect(lambda img, c=cid: self._got_snapshot(c, img))
        self.worker.failed.connect(lambda _msg: None)  # sem imagem: fica o fundo escuro
        self.worker.start()

    def _got_snapshot(self, channel_id: int, img: QImage) -> None:
        self.snapshots[channel_id] = qimage_to_bgr(img)
        if channel_id == self.channel.currentData():
            self.refresh()

    def set_snapshot(self, channel_id: int, bgr: np.ndarray) -> None:
        """Usa uma foto já disponível (ex.: testes) em vez de abrir a câmera."""
        self.snapshots[channel_id] = bgr
        self.refresh()

    def refresh(self) -> None:
        if not hasattr(self, "view"):
            return
        cid = self.channel.currentData()
        if cid is None:
            self.rendered = None
            self.view.set_image(None, "Nenhuma câmera cadastrada. Cadastre câmeras na "
                                      "Configuração e ligue o mapa de calor na visão Câmeras.")
            return
        start, end = self._range()
        grid, days = heatmap.load(cid, start, end)
        total = int(grid.sum())
        self.c_total.set_value(f"{total:,}".replace(",", "."))
        self.c_days.set_value(days)
        self.c_zone.set_value(_zone_name(grid) if total else "—")
        self.rendered = heatmap.render(grid, self.snapshots.get(cid))
        msg = ""
        if not total:
            ch = session().get(Channel, cid)
            msg = ("Sem movimento registrado neste período." if ch and ch.heatmap_enabled else
                   "O mapa de calor está desligado nesta câmera. Ligue-o no painel da visão "
                   "Câmeras.")
        self.view.set_image(bgr_to_qimage(self.rendered), msg)

    def _export(self) -> None:
        if self.rendered is None:
            return
        if not auth.can(auth.CAN_EXPORT):
            QMessageBox.warning(self, "Exportar", "Seu usuário não tem permissão para exportar.")
            return
        from .authorize import require_supervisor
        if not require_supervisor(self, "Exportar imagem"):
            return
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        start, end = self._range()
        name = f"mapa_calor_c{self.channel.currentData()}_{start:%Y%m%d}_{end:%Y%m%d}.png"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar imagem", str(EXPORT_DIR / name),
                                              "Imagem PNG (*.png)")
        if not path:
            return
        ok, buf = cv2.imencode(".png", self.rendered)
        if not ok:
            return
        with open(path, "wb") as f:
            f.write(buf.tobytes())
        auth.audit("Exportação de mapa de calor", f"{self.channel.currentText()} {start}–{end}")
        self.state.message.emit(f"Mapa de calor salvo em {path}")


def _zone_name(grid: np.ndarray) -> str:
    """Terço da imagem com mais movimento, em palavras (ex.: "Centro, embaixo")."""
    rows = np.array_split(grid, 3, axis=0)
    sums = np.array([[c.sum() for c in np.array_split(r, 3, axis=1)] for r in rows])
    r, c = np.unravel_index(int(sums.argmax()), sums.shape)
    v = ["em cima", "no meio", "embaixo"][r]
    h = ["Esquerda", "Centro", "Direita"][c]
    return f"{h}, {v}"
