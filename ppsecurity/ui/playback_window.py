"""Janela solta de reprodução (aberta a partir do ao vivo) e exportação de vídeo em MP4.

A janela é um QWidget de topo, fora das abas, com uma PlaybackPage completa dentro. A exportação
mostra um player de prévia que toca exatamente o período escolhido antes de gravar o arquivo.
"""
import os
import threading
from datetime import datetime, time, timedelta
from pathlib import Path

from PySide6.QtCore import QDate, QPoint, QRect, Qt, QThread, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDateEdit, QDialog, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QSlider,
    QSpinBox, QTimeEdit, QVBoxLayout, QWidget,
)

from ..config import EXPORT_DIR
from ..core import auth
from ..core.db import Channel, Device, session
from ..recording import storage
from ..recording.recorder import recordings_root
from ..video.export import (
    ExportCancelled, ExportPlan, default_precise, export_video, fmt_duration, needs_reencode,
    plan_export, probe_codec, suggested_name,
)
from ..video.playback import MasterClock, SyncedReader
from . import theme
from .playback_page import PlaybackPage
from .theme import Icon

WARNING = ""
TICK_MS = 100
DEFAULT_SECONDS = 60
MAX_MINUTES = 180

_windows: list["PlaybackWindow"] = []  # referências das janelas abertas (senão o Python as apaga)


# --- janela solta -------------------------------------------------------------------
class PlaybackWindow(QWidget):
    """Reprodução de um canal numa janela própria, fora da janela principal."""

    closing = Signal(object)

    def __init__(self, state, channel_id: int, when: datetime | None = None, parent=None):
        # Sem pai Qt: a janela é independente (própria entrada na barra de tarefas) e pode ficar
        # atrás ou na frente da principal. `parent` só diz em que tela abrir.
        super().__init__(None, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.channel_id = channel_id
        channel = session().get(Channel, channel_id)
        name = channel.name if channel is not None else f"Canal {channel_id}"
        self.setWindowTitle(f"Reprodução — {name}")
        self.setMinimumSize(1000, 640)

        self.backdrop = theme.Backdrop()
        self.page = PlaybackPage(state)
        inner = QVBoxLayout(self.backdrop)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.addWidget(self.page)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.backdrop)
        self._place(parent)
        self._closed = False

        self.page.open_at(channel_id, when or datetime.now() - timedelta(minutes=5))

    def _place(self, parent) -> None:
        screen = parent.screen() if parent is not None and hasattr(parent, "screen") else None
        screen = screen or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else QRect(0, 0, 1440, 900)
        w = min(1360, max(1000, avail.width() - 120))
        h = min(860, max(640, avail.height() - 120))
        self.resize(w, h)
        self.move(avail.center() - QPoint(w // 2, h // 2))

    def closeEvent(self, event) -> None:
        if not self._closed:
            self._closed = True
            self.page.shutdown()
            if self in _windows:
                _windows.remove(self)
            self.closing.emit(self)
        super().closeEvent(event)


def open_playback_window(state, channel_id: int, when: datetime | None = None,
                         parent=None) -> PlaybackWindow:
    """Abre (e mostra) uma janela solta de reprodução do canal, já no horário `when`
    (padrão: 5 minutos atrás). Pode haver várias ao mesmo tempo."""
    win = PlaybackWindow(state, channel_id, when, parent)
    _windows.append(win)
    win.show()
    win.raise_()
    win.activateWindow()
    return win


def playback_windows() -> list[PlaybackWindow]:
    return list(_windows)


def close_playback_windows() -> None:
    """Fecha todas as janelas soltas (chamado ao fechar a janela principal)."""
    for win in list(_windows):
        win.close()


# --- prévia do período ----------------------------------------------------------------
class PreviewView(QFrame):
    """Mostra os quadros de um SyncedReader, ou um aviso quando não há imagem."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Tile")
        self.setMinimumSize(320, 180)
        self.reader: SyncedReader | None = None
        self._image: QImage | None = None
        self._status = "Escolha a câmera e o horário para ver a prévia."

    def attach(self, reader: SyncedReader | None, status: str) -> None:
        self.reader = reader
        self._image = None
        self._status = status
        if reader is not None:
            reader.target_width = max(480, self.width())
            reader.frame_ready.connect(lambda r=reader: self._on_frame(r))
            reader.status_changed.connect(lambda text, r=reader: self._on_status(r, text))
            reader.start()
        self.update()

    def detach(self) -> SyncedReader | None:
        reader, self.reader = self.reader, None
        return reader

    def _on_frame(self, reader: SyncedReader) -> None:
        if reader is not self.reader:
            return
        item = reader.take_frame()
        if item is not None:
            self._image = item[0]
            self._status = ""
            self.update()

    def _on_status(self, reader: SyncedReader, text: str) -> None:
        if reader is not self.reader:
            return
        if text:
            self._image = None
            self._status = text
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        area = self.rect().adjusted(1, 1, -1, -1)
        if self._image is not None:
            scaled = self._image.size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRect(QPoint(0, 0), scaled)
            target.moveCenter(area.center())
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(target, self._image)
        else:
            p.setFont(theme.icon_font(26))
            p.setPen(QColor(theme.FAINT))
            p.drawText(area.adjusted(0, 0, 0, -30), Qt.AlignmentFlag.AlignCenter, Icon.RECORD)
            f = self.font()
            f.setPixelSize(12)
            p.setFont(f)
            p.setPen(QColor(theme.MUTED))
            box = area.adjusted(14, area.height() // 2 + 6, -14, 0)
            p.drawText(box, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
                       | Qt.TextFlag.TextWordWrap, self._status)
        p.end()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.reader is not None:
            self.reader.target_width = max(480, self.width())


class PreviewPlayer(QWidget):
    """Player limitado a um período: reproduzir/pausar, barra de posição e horário."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.clock = MasterClock()
        self.start: datetime | None = None
        self.end: datetime | None = None
        self._retiring: list[SyncedReader] = []
        self._was_playing = False

        self.view = PreviewView()
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.setToolTip("Arraste para ver outro ponto do período")
        self.slider.sliderPressed.connect(self._scrub_start)
        self.slider.sliderMoved.connect(self._scrub)
        self.slider.sliderReleased.connect(self._scrub_end)
        self.btn_play = QPushButton("Reproduzir")
        self.btn_play.setFixedWidth(130)
        self.btn_play.clicked.connect(lambda: self.toggle())
        self.pos_label = QLabel("00:00 / 00:00")
        self.pos_label.setObjectName("Muted")
        self.when_label = QLabel("")
        self.when_label.setObjectName("StatusLine")
        self.when_label.setStyleSheet("font-size: 14px;")
        bar = QHBoxLayout()
        bar.setSpacing(10)
        bar.addWidget(self.btn_play)
        bar.addWidget(self.pos_label)
        bar.addStretch(1)
        bar.addWidget(self.when_label)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.slider)
        lay.addLayout(bar)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(TICK_MS)

    @property
    def reader(self) -> SyncedReader | None:
        return self.view.reader

    @property
    def total(self) -> float:
        if self.start is None or self.end is None:
            return 0.0
        return max(0.0, (self.end - self.start).total_seconds())

    def set_interval(self, segments: list[storage.Segment], start: datetime, end: datetime) -> None:
        """Troca o período (e o leitor); começa pausado no início."""
        self._retire(self.view.detach())
        self.start, self.end = start, end
        self.clock.set_paused(True)
        self.clock.seek(start)
        self.slider.setRange(0, int(self.total * 10))
        self.btn_play.setText("Reproduzir")
        parts = [s for s in segments if s.end > start and s.start < end]
        if end <= start:
            self.view.attach(None, "A hora final precisa ser depois da inicial.")
        elif not parts:
            self.view.attach(None, "Sem gravação neste período.")
        else:
            self.view.attach(SyncedReader(segments, self.clock), "Carregando…")
        self._tick()

    def clear(self) -> None:
        self._retire(self.view.detach())
        self.start = self.end = None
        self.view._status = "Escolha a câmera e o horário para ver a prévia."
        self.view.update()
        self.slider.setRange(0, 0)
        self.pos_label.setText("00:00 / 00:00")
        self.when_label.setText("")

    def set_playing(self, playing: bool) -> None:
        if self.reader is None:
            playing = False
        now = self.clock.now()
        if playing and now is not None and self.end is not None and now >= self.end:
            self.clock.seek(self.start)  # chegou ao fim: recomeça
        self.clock.set_paused(not playing)
        self.btn_play.setText("Pausar" if playing else "Reproduzir")

    def toggle(self) -> None:
        self.set_playing(self.clock.paused)

    def pause(self) -> None:
        self.set_playing(False)

    def seek(self, when: datetime) -> None:
        if self.start is None:
            return
        self.clock.seek(max(self.start, min(self.end, when)))
        self._tick()

    def _scrub_start(self) -> None:
        self._was_playing = not self.clock.paused
        self.clock.set_paused(True)

    def _scrub(self, value: int) -> None:
        if self.start is not None:
            self.clock.seek(self.start + timedelta(seconds=value / 10))
            self._update_labels()

    def _scrub_end(self) -> None:
        self._scrub(self.slider.value())
        if self._was_playing:
            self.set_playing(True)

    def _tick(self) -> None:
        self._retiring = [r for r in self._retiring if not self._reap(r)]
        now = self.clock.now()
        if now is None or self.start is None:
            return
        if now >= self.end and not self.clock.paused:
            self.clock.seek(self.end)
            self.set_playing(False)
        self._update_labels()

    def _update_labels(self) -> None:
        now = self.clock.now()
        if now is None or self.start is None:
            return
        elapsed = max(0.0, min(self.total, (now - self.start).total_seconds()))
        if not self.slider.isSliderDown():
            self.slider.blockSignals(True)
            self.slider.setValue(int(elapsed * 10))
            self.slider.blockSignals(False)
        self.pos_label.setText(f"{_mmss(elapsed)} / {_mmss(self.total)}")
        self.when_label.setText(f"{now:%d/%m/%Y %H:%M:%S}")

    def _retire(self, reader: SyncedReader | None) -> None:
        if reader is not None:
            reader.request_stop()
            self._retiring.append(reader)

    @staticmethod
    def _reap(reader: SyncedReader) -> bool:
        if reader.isFinished():
            reader.deleteLater()
            return True
        return False

    def shutdown(self) -> None:
        self.timer.stop()
        readers = [r for r in [self.view.detach()] if r is not None] + self._retiring
        self._retiring = []
        for r in readers:
            r.request_stop()
        for r in readers:
            r.wait(5000)
            r.deleteLater()


def _mmss(seconds: float) -> str:
    seconds = int(seconds)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


# --- exportação em segundo plano ---------------------------------------------------------
class ExportWorker(QThread):
    progress = Signal(float)
    done = Signal(str)      # caminho do arquivo
    failed = Signal(str)    # motivo; "" quando foi cancelado

    def __init__(self, segments: list[storage.Segment], start: datetime, end: datetime,
                 out: Path, precise: bool | None):
        super().__init__()
        # (t0/t1: `start` é o método da QThread)
        self.segments, self.t0, self.t1, self.out, self.precise = segments, start, end, out, precise
        self.cancel = threading.Event()

    def run(self) -> None:
        try:
            path = export_video(self.segments, self.t0, self.t1, self.out, self.precise,
                                progress=self.progress.emit, cancel=self.cancel)
            self.done.emit(str(path))
        except ExportCancelled:
            self.failed.emit("")
        except Exception as e:  # noqa: BLE001 - o motivo vai para a tela
            self.failed.emit(str(e))


class ExportDialog(QDialog):
    """Escolhe câmera, dia, hora e duração (ou hora final), confere na prévia e exporta em MP4."""

    exported = Signal(str)  # caminho do arquivo pronto

    def __init__(self, state, channel_id: int | None = None, start: datetime | None = None,
                 parent=None):
        super().__init__(parent)
        self.state = state
        self.setObjectName("ExportDialog")
        self.setStyleSheet("#ExportDialog { background: transparent; }")
        self.setWindowTitle("Exportar vídeo")
        self.setModal(False)
        self.resize(1040, 660)
        self.setMinimumSize(900, 580)
        self.plan: ExportPlan | None = None
        self.segments: list[storage.Segment] = []
        self.worker: ExportWorker | None = None
        self.result_path: Path | None = None
        self._codecs: dict[Path, str] = {}
        self._dest_custom = False
        self._precise_custom = False
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(250)
        self._refresh_timer.timeout.connect(self.refresh)

        start = (start or datetime.now() - timedelta(minutes=5)).replace(microsecond=0)

        # --- esquerda: o que exportar ---
        self.camera = QComboBox()
        self.camera.setToolTip("Gravador e câmera")
        self.date = QDateEdit()
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("dd/MM/yyyy")
        self.date.setMaximumDate(QDate.currentDate())
        self.date.setDate(QDate(start.year, start.month, start.day))
        self.start_time = QTimeEdit()
        self.start_time.setDisplayFormat("HH:mm:ss")
        self.start_time.setTime(QTime(start.hour, start.minute, start.second))

        self.mode = QButtonGroup(self)
        segmented = QFrame()
        segmented.setObjectName("Segmented")
        seg_lay = QHBoxLayout(segmented)
        seg_lay.setContentsMargins(3, 3, 3, 3)
        seg_lay.setSpacing(2)
        for i, text in enumerate(("Duração", "Hora final")):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.mode.addButton(b, i)
            seg_lay.addWidget(b)
        self.mode.button(0).setChecked(True)
        self.mode.idClicked.connect(lambda _id: self._mode_changed())

        self.minutes = QSpinBox()
        self.minutes.setRange(0, MAX_MINUTES)
        self.minutes.setSuffix(" min")
        self.seconds = QSpinBox()
        self.seconds.setRange(0, 59)
        self.seconds.setSuffix(" s")
        self.minutes.setValue(DEFAULT_SECONDS // 60)
        self.seconds.setValue(DEFAULT_SECONDS % 60)
        self.duration_row = QWidget()
        dur = QHBoxLayout(self.duration_row)
        dur.setContentsMargins(0, 0, 0, 0)
        dur.setSpacing(8)
        dur.addWidget(self.minutes)
        dur.addWidget(self.seconds)
        dur.addStretch(1)
        self.end_time = QTimeEdit()
        self.end_time.setDisplayFormat("HH:mm:ss")
        self.end_time.setTime(QTime(start.hour, start.minute, start.second).addSecs(DEFAULT_SECONDS))
        self.end_time.hide()

        self.format = QComboBox()
        self.format.addItem("MP4 (H.264)", "mp4")
        self.format.setToolTip("Por enquanto o único formato; abre em qualquer computador")

        self.dest = QLineEdit()
        self.dest.setPlaceholderText("Arquivo de saída")
        self.dest.textEdited.connect(lambda *_: setattr(self, "_dest_custom", True))
        choose = QPushButton("Escolher…")
        choose.clicked.connect(lambda: self._choose_dest())
        dest_row = QWidget()
        dl = QHBoxLayout(dest_row)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(8)
        dl.addWidget(self.dest, 1)
        dl.addWidget(choose)

        self.precise = QCheckBox("Corte exato no horário (recodifica; mais lento)")
        self.precise.setToolTip("Desmarcado, o vídeo é copiado sem perda e começa no quadro-chave "
                                "anterior ao horário (em geral 1 a 4 s antes).")
        self.precise.clicked.connect(lambda: setattr(self, "_precise_custom", True))

        form = QFormLayout()
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(14)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.addRow("Câmera", self.camera)
        form.addRow("Data", self.date)
        form.addRow("Início", self.start_time)
        form.addRow("Fim", segmented)
        self.duration_label = QLabel("Duração")
        self.end_label = QLabel("Hora final")
        form.addRow(self.duration_label, self.duration_row)
        form.addRow(self.end_label, self.end_time)
        self.end_label.hide()
        form.addRow("Formato", self.format)
        form.addRow("Salvar em", dest_row)
        form.addRow("", self.precise)

        self.summary = QLabel("")
        self.summary.setObjectName("Muted")
        self.summary.setWordWrap(True)
        self.warning = QLabel("")
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet(f"color: {theme.ACCENT_HOVER}; background: rgba(245, 165, 36, 22);"
                                   " border: 1px solid rgba(245, 165, 36, 90); border-radius: 8px;"
                                   " padding: 8px 10px;")
        self.warning.hide()

        left = QVBoxLayout()
        left.setSpacing(12)
        title = QLabel("Exportar vídeo")
        title.setObjectName("PageTitle")
        subtitle = QLabel("Escolha o período, confira na prévia e salve o arquivo em MP4.")
        subtitle.setObjectName("PageSubtitle")
        subtitle.setWordWrap(True)
        left.addWidget(title)
        left.addWidget(subtitle)
        left.addSpacing(4)
        left.addLayout(form)
        left.addWidget(self.summary)
        left.addWidget(self.warning)
        left.addStretch(1)

        # --- direita: prévia ---
        self.preview = PreviewPlayer()
        preview_title = QLabel("Prévia do período")
        preview_title.setObjectName("SectionTitle")
        preview_tip = QLabel("Toca exatamente o trecho que será exportado.")
        preview_tip.setObjectName("Muted")
        right = QVBoxLayout()
        right.setSpacing(8)
        right.addWidget(preview_title)
        right.addWidget(preview_tip)
        right.addWidget(self.preview, 1)

        card = QFrame()
        card.setObjectName("Glass")
        card_lay = QHBoxLayout(card)
        card_lay.setContentsMargins(22, 20, 22, 20)
        card_lay.setSpacing(24)
        card_lay.addLayout(left, 5)
        card_lay.addLayout(right, 6)

        # --- rodapé: andamento e botões ---
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.hide()
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.btn_close = QPushButton("Fechar")
        self.btn_close.clicked.connect(self.close)
        self.btn_cancel = QPushButton("Cancelar exportação")
        self.btn_cancel.clicked.connect(lambda: self.cancel_export())
        self.btn_cancel.hide()
        self.btn_open = QPushButton("Abrir pasta")
        self.btn_open.clicked.connect(lambda: self._open_folder())
        self.btn_open.hide()
        self.btn_export = QPushButton("Exportar")
        self.btn_export.setObjectName("Primary")
        self.btn_export.setFixedWidth(150)
        self.btn_export.clicked.connect(lambda: self.export())
        foot = QHBoxLayout()
        foot.setSpacing(10)
        foot.addWidget(self.status, 1)
        foot.addWidget(self.btn_close)
        foot.addWidget(self.btn_open)
        foot.addWidget(self.btn_cancel)
        foot.addWidget(self.btn_export)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(card, 1)
        lay.addWidget(self.progress)
        lay.addLayout(foot)

        self._fill_cameras(channel_id)
        for sig in (self.date.dateChanged, self.start_time.timeChanged, self.end_time.timeChanged,
                    self.minutes.valueChanged, self.seconds.valueChanged):
            sig.connect(lambda *_: self._refresh_timer.start())
        self.camera.currentIndexChanged.connect(lambda *_: self._camera_changed())
        self._camera_changed()

    # --- campos ------------------------------------------------------------------------
    def _fill_cameras(self, channel_id: int | None) -> None:
        devices = session().query(Device).order_by(Device.name).all()
        for dev in devices:
            for ch in sorted(dev.channels, key=lambda c: c.number):
                self.camera.addItem(f"{dev.name} — {ch.name}", ch.id)
        if channel_id is not None:
            i = self.camera.findData(channel_id)
            if i >= 0:
                self.camera.setCurrentIndex(i)

    def channel_id(self) -> int | None:
        return self.camera.currentData()

    def camera_name(self) -> str:
        text = self.camera.currentText()
        return text.split(" — ", 1)[1] if " — " in text else text

    def _mode_changed(self) -> None:
        by_end = self.mode.checkedId() == 1
        if by_end:
            # Carrega a hora final com a duração atual, para a troca não mudar o período.
            start = datetime.combine(self.date.date().toPython(), self.start_time.time().toPython())
            end = start + timedelta(minutes=self.minutes.value(), seconds=self.seconds.value())
            self.end_time.blockSignals(True)
            self.end_time.setTime(QTime(end.hour, end.minute, end.second))
            self.end_time.blockSignals(False)
        for w in (self.duration_label, self.duration_row):
            w.setVisible(not by_end)
        for w in (self.end_label, self.end_time):
            w.setVisible(by_end)
        self._refresh_timer.start()

    def interval(self) -> tuple[datetime, datetime]:
        day = self.date.date().toPython()
        start = datetime.combine(day, self.start_time.time().toPython())
        if self.mode.checkedId() == 1:
            end = datetime.combine(day, self.end_time.time().toPython())
        else:
            end = start + timedelta(minutes=self.minutes.value(), seconds=self.seconds.value())
        return start, end

    def set_interval(self, start: datetime, end: datetime) -> None:
        """Preenche data, início e duração (modo duração) e atualiza a prévia."""
        self.date.setDate(QDate(start.year, start.month, start.day))
        self.start_time.setTime(QTime(start.hour, start.minute, start.second))
        total = max(0, int((end - start).total_seconds()))
        self.mode.button(0).setChecked(True)
        self._mode_changed()
        self.minutes.setValue(min(MAX_MINUTES, total // 60))
        self.seconds.setValue(total % 60)
        self.refresh()

    def _camera_changed(self) -> None:
        ch = self.channel_id()
        self.segments = storage.list_segments(recordings_root(), ch) if ch is not None else []
        self.refresh()

    def _choose_dest(self) -> None:
        current = self.dest.text().strip() or str(EXPORT_DIR)
        path, _ = QFileDialog.getSaveFileName(self, "Salvar vídeo como", current, "Vídeo MP4 (*.mp4)")
        if path:
            self.dest.setText(path)
            self._dest_custom = True

    # --- plano e prévia --------------------------------------------------------------
    def refresh(self) -> None:
        """Recalcula o que há gravado no período, os avisos e a prévia."""
        self._refresh_timer.stop()
        start, end = self.interval()
        if not self._dest_custom:
            self.dest.setText(str(EXPORT_DIR / suggested_name(self.camera_name(), start)))
        if self.channel_id() is None:
            self.plan = None
            self.preview.clear()
            self._set_warning("Nenhuma câmera cadastrada. Cadastre um dispositivo antes de exportar.")
            self.summary.setText("")
            self.btn_export.setEnabled(False)
            return
        plan = plan_export(self.segments, start, end)
        self.plan = plan
        self.preview.set_interval(self.segments, start, end)
        if end <= start:
            self._set_warning("A hora final precisa ser depois da hora de início.")
            self.summary.setText("")
            self.btn_export.setEnabled(False)
            return
        if not plan.has_recording:
            self._set_warning("Não há gravação desta câmera no período escolhido. "
                              "Veja na tela de Reprodução os horários gravados.")
            self.summary.setText(f"Período pedido: {fmt_duration(plan.total_seconds)}.")
            self.btn_export.setEnabled(False)
            return
        codec = self._codec(plan.parts[0].segment.path)
        if plan.gaps:
            missing = sum((b - a).total_seconds() for a, b in plan.gaps)
            self._set_warning(f"O período tem {len(plan.gaps)} trecho(s) sem gravação "
                              f"({fmt_duration(missing)} no total). O vídeo vai pular esses trechos.")
        else:
            self._set_warning("")
        files = len(plan.parts)
        self.summary.setText(
            f"{fmt_duration(plan.recorded_seconds)} gravados de {fmt_duration(plan.total_seconds)}, "
            f"em {files} arquivo{'s' if files != 1 else ''}."
            + ("" if codec in ("", "h264", "hevc") else
               f" A gravação está em {codec}: será recodificada para H.264."))
        if needs_reencode(codec):
            self.precise.setChecked(True)
            self.precise.setEnabled(False)
        else:
            self.precise.setEnabled(True)
            if not self._precise_custom:
                self.precise.setChecked(default_precise(plan, codec))
        self.btn_export.setEnabled(self.worker is None)

    def _codec(self, path: Path) -> str:
        if path not in self._codecs:
            self._codecs[path] = probe_codec(path)
        return self._codecs[path]

    def _set_warning(self, text: str) -> None:
        self.warning.setText(f"{WARNING}  {text}" if text else "")
        self.warning.setVisible(bool(text))

    def _set_status(self, text: str, color: str = theme.TEXT_2) -> None:
        self.status.setText(text)
        self.status.setToolTip("")
        self.status.setStyleSheet(f"color: {color};")

    # --- exportar ----------------------------------------------------------------------
    def export(self) -> bool:
        """Pede a autorização da supervisão e começa a exportar em segundo plano."""
        if self.worker is not None:
            return False
        self.refresh()
        plan = self.plan
        if plan is None or not plan.has_recording or plan.end <= plan.start:
            return False
        raw = self.dest.text().strip()
        if not raw:
            self._set_status("Escolha onde salvar o arquivo.", theme.DANGER)
            return False
        out = Path(raw)
        if out.suffix.lower() != ".mp4":
            out = out.with_suffix(".mp4")
        if out.exists():
            answer = QMessageBox.question(self, "Exportar vídeo",
                                          f"O arquivo {out.name} já existe. Substituir?")
            if answer != QMessageBox.StandardButton.Yes:
                return False
        from .authorize import require_supervisor
        if not require_supervisor(self, "Exportar vídeo"):
            self._set_status("Vídeo não exportado: falta a autorização da supervisão.", theme.DANGER)
            self.state.message.emit("Vídeo não exportado: falta a autorização da supervisão.")
            return False

        self.preview.pause()
        self.result_path = None
        self.worker = ExportWorker(list(self.segments), plan.start, plan.end, out,
                                   self.precise.isChecked())
        self.worker.progress.connect(self._on_progress)
        self.worker.done.connect(self._on_done)
        self.worker.failed.connect(self._on_failed)
        self._set_busy(True)
        self._set_status("Exportando… o arquivo fica pronto em instantes.")
        self.worker.start()
        return True

    def cancel_export(self) -> None:
        if self.worker is not None:
            self.worker.cancel.set()
            self._set_status("Cancelando…")

    def _set_busy(self, busy: bool) -> None:
        self.progress.setValue(0)
        self.progress.setVisible(busy)
        self.btn_cancel.setVisible(busy)
        self.btn_export.setEnabled(not busy and self.plan is not None and self.plan.has_recording)
        self.btn_close.setEnabled(not busy)
        for w in (self.camera, self.date, self.start_time, self.minutes, self.seconds,
                  self.end_time, self.dest, self.precise):
            w.setEnabled(not busy)
        if busy:
            self.btn_open.hide()

    def _on_progress(self, value: float) -> None:
        self.progress.setValue(int(value * 1000))

    def _finish_worker(self) -> None:
        if self.worker is not None:
            self.worker.wait(5000)
            self.worker.deleteLater()
            self.worker = None
        self._set_busy(False)
        self.refresh()

    def _on_done(self, path: str) -> None:
        self.result_path = Path(path)
        plan = self.plan
        self._finish_worker()
        self.progress.setValue(1000)
        self.btn_open.show()
        self._set_status(f"Vídeo salvo: {self.result_path.name} (na pasta {self.result_path.parent.name})",
                         theme.OK)
        self.status.setToolTip(str(self.result_path))
        detail = f"{self.camera_name()} {plan.start:%d/%m/%Y %H:%M:%S} a {plan.end:%H:%M:%S}" \
            if plan is not None else self.camera_name()
        auth.audit("Vídeo exportado", f"{detail}: {self.result_path.name}")
        self.state.message.emit(f"Vídeo exportado: {self.result_path.name}")
        self.exported.emit(path)

    def _on_failed(self, reason: str) -> None:
        self._finish_worker()
        if reason:
            self._set_status(reason, theme.DANGER)
        else:
            self._set_status("Exportação cancelada. Nada foi salvo.")

    def _open_folder(self) -> None:
        folder = self.result_path.parent if self.result_path is not None else EXPORT_DIR
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))  # noqa: S606 - abre o Explorer na pasta
        except OSError:
            self._set_status(f"Não foi possível abrir a pasta {folder}.", theme.DANGER)

    # --- janela --------------------------------------------------------------------------
    def shutdown(self) -> None:
        if self.worker is not None:
            self.worker.cancel.set()
            self.worker.wait(10000)
            self.worker.deleteLater()
            self.worker = None
        self.preview.shutdown()

    def reject(self) -> None:
        self.close()  # Esc também passa pelo closeEvent (libera os leitores)

    def closeEvent(self, event) -> None:
        self.shutdown()
        super().closeEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        theme.paint_backdrop(p, self.rect(), glow=1.1)
        p.end()
