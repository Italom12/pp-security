"""Configuração: as telas que só a supervisão mexe, numa aba só, com seções à esquerda.

Abrir a Configuração sempre pede usuário e senha da supervisão (mesmo com um supervisor
logado); a liberação vale para a aba até ela fechar ou o usuário trocar (`SettingsGate`).
"""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QMessageBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from ..core import auth
from ..core.db import PROTO_INTELBRAS, all_devices, get_setting, set_setting
from ..devices import nvr_encode
from ..devices.timesync import NO_ONVIF_MSG, TimeSyncManager, target_for
from ..recording.recorder import min_free_gb, retention_days, retention_map
from . import theme
from . import authorize
from .recording_page import StorageMeter, fmt_days, fmt_gb, fmt_hours
from .theme import Icon, glyph_icon
from .widgets import AppState, StatCard, page_header

CLOCK = "\ue823"  # relógio (Segoe MDL2)
NAV_WIDTH = 236


# --- liberação da aba ------------------------------------------------------------------
class SettingsGate:
    """Libera a Configuração para o usuário logado até a aba fechar ou o usuário trocar."""

    def __init__(self):
        self._user: str | None = None

    def is_open(self) -> bool:
        return self._user is not None and self._user == auth.current_name()

    def open(self, parent, ask=None) -> bool:
        """Pede a senha da supervisão (sempre, mesmo logado como supervisão) e libera a aba.
        `ask(parent) -> usuário | None` troca a janela nos testes."""
        if not auth.can_open("settings"):
            return False
        if self.is_open():
            return True
        ask = ask or (lambda p: authorize.ask_supervisor(
            p, "Abrir a configuração", title="Configuração",
            reason="Para abrir a configuração é preciso o usuário e a senha da supervisão, "
                   "mesmo já estando logado como supervisão.",
            button="Entrar na configuração"))
        supervisor = ask(parent)
        if supervisor is None:
            return False
        self._user = auth.current_name()
        auth.audit("Configuração aberta", f"autorizado por {supervisor}")
        return True

    def lock(self) -> None:
        self._user = None


GATE = SettingsGate()


def open_settings(parent) -> bool:
    """Chamado pela janela principal ao abrir a aba "Configuração"."""
    return GATE.open(parent)


def lock_settings() -> None:
    """Chamado ao fechar a aba ou trocar de usuário: a próxima abertura pede a senha de novo."""
    GATE.lock()


# --- seções próprias ----------------------------------------------------------------
class TimeSyncSection(QWidget):
    """Acerto de data e hora dos dispositivos pelo relógio deste PC."""

    def __init__(self, state: AppState, manager: TimeSyncManager, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.manager = manager
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)
        lay.addWidget(page_header("Sincronizar data e hora",
                                  "Acerta o relógio das câmeras e dos NVRs pelo relógio deste "
                                  "computador, por ONVIF."))
        card = QFrame()
        card.setObjectName("Card")
        c = QVBoxLayout(card)
        c.setContentsMargins(16, 14, 16, 14)
        c.setSpacing(10)
        note = QLabel("Os NVRs normalmente acertam sozinhos as câmeras ligadas a eles, então "
                      "basta o NVR estar certo. Câmeras ligadas direto na rede são acertadas uma "
                      "a uma. Se você informar um servidor NTP, os aparelhos passam a acertar "
                      "sozinhos por ele.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        self.ntp = QLineEdit(manager.ntp_server())
        self.ntp.setPlaceholderText("Servidor NTP (opcional), ex.: a.ntp.br")
        self.ntp.editingFinished.connect(lambda: manager.set_ntp_server(self.ntp.text()))
        self.auto = QCheckBox("Acertar sozinho a cada 24 h e quando um dispositivo é cadastrado")
        self.auto.setChecked(manager.auto_enabled())
        self.auto.toggled.connect(manager.set_auto_enabled)
        self.sync_now = QPushButton("Sincronizar agora")
        self.sync_now.setObjectName("Primary")
        self.sync_now.setProperty("noIcon", True)
        self.sync_now.clicked.connect(lambda: self._sync_now())
        self.status = QLabel()
        self.status.setObjectName("Muted")
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Servidor NTP"))
        bar.addWidget(self.ntp, 1)
        bar.addWidget(self.sync_now)
        c.addWidget(note)
        c.addLayout(bar)
        c.addWidget(self.auto)
        c.addWidget(self.status)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Dispositivo", "Endereço", "Última sincronização",
                                              "Resultado"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(card)
        lay.addWidget(self.table, 1)
        manager.started.connect(self._on_started)
        manager.device_synced.connect(lambda *_: self.reload())
        manager.finished.connect(self._on_finished)
        state.devices_changed.connect(self.reload)
        self.reload()

    def _sync_now(self) -> None:
        self.manager.set_ntp_server(self.ntp.text())
        if self.manager.sync_all() == 0 and not self.manager.running():
            self.status.setText("Nenhum dispositivo com ONVIF para acertar.")

    def _on_started(self, n: int) -> None:
        self.sync_now.setEnabled(False)
        self.status.setText(f"Acertando {n} dispositivo(s)…")

    def _on_finished(self, ok: int, fail: int, skipped: int) -> None:
        self.sync_now.setEnabled(True)
        parts = [f"{ok} acertado(s)"]
        if fail:
            parts.append(f"{fail} com falha")
        if skipped:
            parts.append(f"{skipped} sem ONVIF")
        self.status.setText(f"{datetime.now():%d/%m/%Y %H:%M}: " + ", ".join(parts) + ".")
        self.reload()

    def reload(self) -> None:
        devices = all_devices()
        self.table.setRowCount(len(devices))
        for r, dev in enumerate(devices):
            t = target_for(dev)
            res = self.manager.last_result(dev.id)
            if t is None:
                when, text, color = "—", NO_ONVIF_MSG, theme.MUTED
            elif res is None:
                when, text, color = "Nunca", "Ainda não sincronizado", theme.MUTED
            else:
                when = f"{res.when:%d/%m/%Y %H:%M}"
                text, color = res.message, (theme.OK if res.ok else theme.DANGER)
            address = f"{t.host}:{t.port}" if t else dev.host
            for c, v in enumerate([dev.name, address, when, text]):
                item = QTableWidgetItem(v)
                if c == 3:
                    item.setForeground(QColor(color))
                self.table.setItem(r, c, item)


class StorageSummary(QWidget):
    """Resumo do disco e dos dias guardados por NVR; o ajuste fica na seção Gravação."""

    open_recording = Signal()

    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.meter = StorageMeter(self)
        self.meter.measured.connect(lambda _m: self.reload())
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)
        lay.addWidget(page_header("Armazenamento", "Quanto o disco guarda e por quantos dias "
                                                   "cada NVR fica gravado."))
        self.free = StatCard("livres no disco das gravações", glyph=Icon.HD, color=theme.INFO)
        self.used = StatCard("ocupados pelas gravações", glyph=Icon.RECORD, color=theme.ACCENT)
        self.keep = StatCard("dias guardados (padrão)", glyph=CLOCK, color=theme.OK)
        cards = QHBoxLayout()
        cards.setSpacing(12)
        for c in (self.free, self.used, self.keep):
            cards.addWidget(c, 1)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Dispositivo", "Guardar por", "Gravação medida",
                                              "Cabem no disco"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.note = QLabel()
        self.note.setObjectName("Muted")
        self.note.setWordWrap(True)
        go = QPushButton("Ajustar os dias na seção Gravação")
        go.setProperty("noIcon", True)
        go.clicked.connect(self.open_recording.emit)
        bar = QHBoxLayout()
        bar.addWidget(self.note, 1)
        bar.addWidget(go)
        lay.addLayout(cards)
        lay.addWidget(self.table, 1)
        lay.addLayout(bar)
        state.devices_changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        self.note.setText("Medindo…")
        self.meter.measure()
        self.reload()

    def reload(self) -> None:
        m = self.meter.last
        by_device, _ = retention_map()
        self.keep.set_value(f"{retention_days()}")
        if m is not None and not m.error:
            self.free.set_value(fmt_gb(m.free_gb))
            self.used.set_value(fmt_gb(m.used_gb))
            self.note.setText(f"Disco de {fmt_gb(m.total_gb)}; o programa mantém pelo menos "
                              f"{fmt_gb(min_free_gb())} livres e sobrescreve o mais antigo "
                              "quando o disco enche.")
        elif m is not None:
            self.note.setText(m.error)
        fits = m.fits(by_device) if m is not None else {}
        devices = all_devices()
        self.table.setRowCount(len(devices))
        for r, dev in enumerate(devices):
            rate, hours = (m.rates.get(dev.id, (0.0, 0.0)) if m is not None else (0.0, 0.0))
            wanted = by_device.get(dev.id, retention_days())
            keep = f"{wanted} dias" + ("" if dev.retention_days else " (padrão)")
            measured = (f"{fmt_gb(rate * 24 / (1024 ** 3))} por dia (medido em {fmt_hours(hours)})"
                        if rate > 0 else "Sem gravações recentes")
            fit = fits.get(dev.id)
            if fit is None:
                fit_text, color = "—", theme.MUTED
            elif fit + 0.5 < wanted:
                fit_text, color = f"~{fmt_days(fit)} (pedidos {wanted})", theme.DANGER
            else:
                fit_text, color = f"~{fmt_days(fit)}", theme.OK
            for c, v in enumerate([dev.name, keep, measured, fit_text]):
                item = QTableWidgetItem(v)
                if c == 3:
                    item.setForeground(QColor(color))
                self.table.setItem(r, c, item)


# --- a tela -----------------------------------------------------------------------------
class AISection(QWidget):
    """Qual detector de pessoas e veículos a contagem, o perímetro e o mapa de calor usam."""
    changed = Signal()  # a análise das câmeras precisa recomeçar com o novo modelo

    def __init__(self, parent=None):
        super().__init__(parent)
        from ..ai import models, objects
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)
        lay.addWidget(page_header("Inteligência artificial",
                                  "Detector de pessoas e veículos (contagem, perímetro, mapa de calor)."))
        card = QFrame()
        card.setObjectName("Card")
        c = QVBoxLayout(card)
        c.setContentsMargins(16, 14, 16, 14)
        c.setSpacing(8)
        self.combo = QComboBox()
        self.combo.addItem(objects.AUTO_LABEL, objects.AUTO)
        for key, v in objects.VARIANTS.items():
            self.combo.addItem(v.label, key)
            if not models.available(v.model):
                item = self.combo.model().item(self.combo.count() - 1)
                item.setEnabled(False)
                item.setToolTip("Arquivo do modelo ausente neste computador.")
        self.combo.setCurrentIndex(max(0, self.combo.findData(objects.active_model())))
        self.combo.activated.connect(lambda *_: self._choose())
        note = QLabel("Automático: mede este computador e usa o RF-DETR Large (o mais preciso) "
                      "se ele aguentar; senão o Small. Na contagem, a IA olha só a faixa em volta "
                      "da linha e descansa quando nada se mexe ali.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        c.addWidget(QLabel("Modelo"))
        c.addWidget(self.combo)
        c.addWidget(note)
        lay.addWidget(card)
        lay.addStretch(1)

    def _choose(self) -> None:
        from ..ai import objects
        new, old = self.combo.currentData(), objects.active_model()
        if new == old:
            return
        set_setting(objects.SETTING, new)
        objects.set_active_model(new)
        label = lambda k: objects.AUTO_LABEL if k == objects.AUTO else objects.VARIANTS[k].label  # noqa: E731
        auth.audit("Detector de pessoas e veículos alterado", f"{label(old)} para {label(new)}")
        self.changed.emit()


class _EncodeJobs(QObject):
    """Lê e muda a imagem secundária nos NVRs em segundo plano (rede lenta não trava a tela)."""
    read = Signal(int, object)        # id do dispositivo, {canal: SubStream} ou texto do erro
    applied = Signal(int, int, str)   # id do dispositivo, canal, "" ou motivo da falha

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="nvrencode")

    def fetch(self, dev_id, host, port, user, pw) -> None:
        def one():
            try:
                result = nvr_encode.fetch_substreams(host, port, user, pw)
            except ConnectionError as e:
                result = str(e)
            self._emit(self.read, dev_id, result)
        self._pool.submit(one)

    def apply(self, dev_id, host, port, user, pw, channel, sub) -> None:
        def one():
            self._emit(self.applied, dev_id, channel,
                       nvr_encode.apply_substream(host, port, user, pw, channel, sub))
        self._pool.submit(one)

    @staticmethod
    def _emit(signal, *args) -> None:
        try:
            signal.emit(*args)
        except RuntimeError:  # a tela fechou
            pass

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


ORIGINAL_KEY = "substream_original"  # {"dispositivo:canal": [largura, altura, quadros/s, kbps]}


class CameraQualitySection(QWidget):
    """Imagem secundária das câmeras: menor deixa leve o mosaico de muitas câmeras."""

    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.state = state
        self.jobs = _EncodeJobs(self)
        self.jobs.read.connect(self._on_read)
        self.jobs.applied.connect(self._on_applied)
        self.current: dict[tuple[int, int], nvr_encode.SubStream] = {}
        self.rows: dict[tuple[int, int], int] = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)
        lay.addWidget(page_header(
            "Imagem das câmeras",
            "Resolução da imagem secundária, a que o mosaico usa com várias janelas."))
        card = QFrame()
        card.setObjectName("Card")
        c = QVBoxLayout(card)
        c.setContentsMargins(16, 14, 16, 14)
        c.setSpacing(8)
        note = QLabel("Com muitas câmeras abertas, quase todo o processador vai em decodificar o "
                      "vídeo. Imagem secundária menor deixa o PC leve e continua ao vivo. "
                      "Clicar duas vezes numa câmera abre a imagem principal.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        c.addWidget(note)
        row = QHBoxLayout()
        self.preset = QComboBox()
        for label in nvr_encode.PRESETS:
            self.preset.addItem(label)
        self.scope = QComboBox()
        row.addWidget(QLabel("Imagem"))
        row.addWidget(self.preset, 1)
        row.addWidget(QLabel("Onde"))
        row.addWidget(self.scope, 1)
        c.addLayout(row)
        self.skip_ai = QCheckBox("Não mudar câmeras com inteligência ligada (a IA precisa de "
                                 "imagem melhor)")
        self.skip_ai.setChecked(True)
        c.addWidget(self.skip_ai)
        buttons = QHBoxLayout()
        self.read_btn = QPushButton("Ler dos NVRs")
        self.read_btn.clicked.connect(self.read_all)
        self.apply_btn = QPushButton("Aplicar")
        self.apply_btn.setObjectName("Primary")
        self.apply_btn.clicked.connect(self.apply_preset)
        self.restore_btn = QPushButton("Voltar ao original")
        self.restore_btn.clicked.connect(self.restore)
        self.status = QLabel("")
        self.status.setObjectName("Muted")
        for b in (self.read_btn, self.apply_btn, self.restore_btn):
            buttons.addWidget(b)
        buttons.addWidget(self.status, 1)
        c.addLayout(buttons)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["NVR", "Câmera", "Imagem secundária", "Situação"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(card)
        lay.addWidget(self.table, 1)
        state.devices_changed.connect(self.reload)
        self.reload()

    # --- dados ------------------------------------------------------------------------------
    def devices(self):
        return [d for d in all_devices() if d.protocol == PROTO_INTELBRAS and not d.is_test_source]

    def reload(self) -> None:
        keep = self.scope.currentData()
        self.scope.clear()
        self.scope.addItem("Todos os NVRs", 0)
        for d in self.devices():
            self.scope.addItem(d.name, d.id)
        self.scope.setCurrentIndex(max(0, self.scope.findData(keep)))
        self.rows.clear()
        self.table.setRowCount(0)
        for d in self.devices():
            for ch in sorted(d.channels, key=lambda c: c.number):
                r = self.table.rowCount()
                self.table.insertRow(r)
                self.rows[(d.id, ch.number)] = r
                cur = self.current.get((d.id, ch.number))
                for col, text in enumerate((d.name, ch.name, cur.label if cur else "—", "")):
                    self.table.setItem(r, col, QTableWidgetItem(text))

    def targets(self) -> list:
        """(dispositivo, canal) escolhidos em "Onde", sem os que têm IA ligada se pedido."""
        scope = self.scope.currentData()
        out = []
        for d in self.devices():
            if scope and d.id != scope:
                continue
            for ch in sorted(d.channels, key=lambda c: c.number):
                ai = (ch.face_enabled or ch.plate_enabled or ch.perimeter_enabled
                      or ch.counting_enabled or ch.attributes_enabled or ch.heatmap_enabled)
                if self.skip_ai.isChecked() and ai:
                    self._cell(d.id, ch.number, 3, "Mantida: inteligência ligada")
                    continue
                out.append((d, ch.number))
        return out

    def _cell(self, dev_id: int, number: int, col: int, text: str) -> None:
        r = self.rows.get((dev_id, number))
        if r is not None:
            self.table.setItem(r, col, QTableWidgetItem(text))

    def _originals(self) -> dict:
        try:
            return json.loads(get_setting(ORIGINAL_KEY, "{}") or "{}")
        except ValueError:
            return {}

    # --- ações ------------------------------------------------------------------------------
    def read_all(self) -> None:
        devs = self.devices()
        if not devs:
            self.status.setText("Nenhum NVR Intelbras cadastrado.")
            return
        self.status.setText("Lendo…")
        for d in devs:
            self.jobs.fetch(d.id, d.host, d.onvif_port or 80, d.username, d.password)

    def _on_read(self, dev_id: int, result) -> None:
        self.status.setText("")
        if isinstance(result, str):
            for d, n in list(self.rows):
                if d == dev_id:
                    self._cell(d, n, 3, f"Não leu: {result}")
            return
        for number, sub in result.items():
            self.current[(dev_id, number)] = sub
            self._cell(dev_id, number, 2, sub.label)

    def apply_preset(self) -> None:
        sub = nvr_encode.PRESETS[self.preset.currentText()]
        targets = self.targets()
        if not targets:
            self.status.setText("Nenhuma câmera para mudar.")
            return
        if not self.current:
            self.status.setText("Clique antes em \"Ler dos NVRs\" (guarda a imagem atual para "
                                "poder voltar).")
            return
        answer = QMessageBox.question(
            self, "Imagem das câmeras",
            f"Mudar a imagem secundária de {len(targets)} câmera(s) para {sub.label}?\n\n"
            "A mudança é feita no NVR e vale também para outros programas que usam essa imagem. "
            "Dá para desfazer com \"Voltar ao original\".")
        if answer != QMessageBox.StandardButton.Yes:
            return
        saved = self._originals()
        for d, number in targets:
            cur = self.current.get((d.id, number))
            key = f"{d.id}:{number}"
            if key not in saved and cur is not None:  # guarda só a primeira (a de antes)
                saved[key] = [cur.width, cur.height, cur.fps, cur.bitrate]
        set_setting(ORIGINAL_KEY, json.dumps(saved))
        for d, number in targets:
            self._cell(d.id, number, 3, "Mudando…")
            self.jobs.apply(d.id, d.host, d.onvif_port or 80, d.username, d.password, number, sub)
        auth.audit("Imagem secundária das câmeras alterada",
                   f"{len(targets)} câmera(s) para {sub.label}")

    def restore(self) -> None:
        saved = self._originals()
        scope = self.scope.currentData()
        todo = []
        for d in self.devices():
            if scope and d.id != scope:
                continue
            for ch in d.channels:
                v = saved.get(f"{d.id}:{ch.number}")
                if v:
                    todo.append((d, ch.number, nvr_encode.SubStream(*v)))
        if not todo:
            self.status.setText("Nada para voltar: nenhuma câmera foi mudada por aqui.")
            return
        for d, number, sub in todo:
            self._cell(d.id, number, 3, "Voltando…")
            self.jobs.apply(d.id, d.host, d.onvif_port or 80, d.username, d.password, number, sub)
            saved.pop(f"{d.id}:{number}", None)
        set_setting(ORIGINAL_KEY, json.dumps(saved))
        auth.audit("Imagem secundária das câmeras restaurada", f"{len(todo)} câmera(s)")

    def _on_applied(self, dev_id: int, number: int, error: str) -> None:
        self._cell(dev_id, number, 3, f"Não mudou: {error}" if error else "Mudada")
        if not error:  # confere o que o NVR ficou usando
            d = next((x for x in self.devices() if x.id == dev_id), None)
            if d is not None:
                self.jobs.fetch(d.id, d.host, d.onvif_port or 80, d.username, d.password)

    def shutdown(self) -> None:
        self.jobs.shutdown()


class SettingsPage(QWidget):
    """`pages`: chave -> (título, ícone, tela). As telas são movidas para dentro desta."""

    def __init__(self, state: AppState, pages: dict[str, tuple[str, str, QWidget]], parent=None,
                 *, auto_timesync: bool = True):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.timesync = TimeSyncManager(state, self, auto_start=auto_timesync)
        self.keys: list[str] = []

        self.nav = QListWidget()
        self.nav.setObjectName("SettingsNav")
        self.nav.setFixedWidth(NAV_WIDTH)
        self.nav.setIconSize(QSize(18, 18))
        self.nav.setSpacing(2)
        self.nav.setStyleSheet("QListWidget::item { padding: 9px 10px; }")
        self.stack = QStackedWidget()
        self.stack.setObjectName("Glass")

        for key, (title, glyph, widget) in pages.items():
            self._add(key, title, glyph, widget)
        self.timesync_section = TimeSyncSection(state, self.timesync)
        self._add("timesync", "Sincronizar data e hora", CLOCK, self.timesync_section)
        self.storage_section = StorageSummary(state)
        self.storage_section.open_recording.connect(lambda: self.select("recording"))
        self._add("storage", "Armazenamento", Icon.HD, self.storage_section)
        self.ai_section = AISection()
        self._add("ai", "Inteligência artificial", Icon.SETTINGS, self.ai_section)
        self.quality_section = CameraQualitySection(state)
        self._add("quality", "Imagem das câmeras", Icon.CAMERA, self.quality_section)

        side = QFrame()
        side.setObjectName("Card")
        side_lay = QVBoxLayout(side)
        side_lay.setContentsMargins(10, 10, 10, 10)
        side_lay.setSpacing(8)
        who = QLabel("Só a supervisão")
        who.setObjectName("Muted")
        who.setAlignment(Qt.AlignmentFlag.AlignCenter)
        side_lay.addWidget(self.nav, 1)
        side_lay.addWidget(who)

        body = QHBoxLayout()
        body.setSpacing(14)
        body.addWidget(side)
        body.addWidget(self.stack, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)
        lay.addWidget(page_header("Configuração", "Dispositivos, gravação, usuários e o que "
                                                  "mais só a supervisão ajusta."))
        lay.addLayout(body, 1)
        self.nav.currentRowChanged.connect(self._on_nav)
        if self.keys:
            self.nav.setCurrentRow(0)

    def _add(self, key: str, title: str, glyph: str, widget: QWidget) -> None:
        item = QListWidgetItem(glyph_icon(glyph, theme.TEXT_2, size=18), title)
        item.setData(Qt.ItemDataRole.UserRole, key)
        self.nav.addItem(item)
        self.stack.addWidget(widget)  # muda o pai da tela para cá
        self.keys.append(key)

    def _on_nav(self, row: int) -> None:
        if 0 <= row < self.stack.count():
            self.stack.setCurrentIndex(row)
            if row == self.keys.index("storage"):
                self.storage_section.refresh()

    def select(self, key: str) -> bool:
        """Mostra a seção pedida (ex.: "devices"). Devolve False se ela não existe."""
        if key not in self.keys:
            return False
        self.nav.setCurrentRow(self.keys.index(key))
        return True

    def current_key(self) -> str:
        row = self.nav.currentRow()
        return self.keys[row] if 0 <= row < len(self.keys) else ""

    def page(self, key: str) -> QWidget | None:
        return self.stack.widget(self.keys.index(key)) if key in self.keys else None

    def shutdown(self) -> None:
        self.timesync.shutdown()
        self.quality_section.shutdown()
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            if hasattr(w, "shutdown") and w is not self:
                w.shutdown()
