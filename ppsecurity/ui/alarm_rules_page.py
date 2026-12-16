"""Regras de alarme: o que o sistema faz sozinho quando um evento acontece (ações vinculadas)."""
from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)
from sqlalchemy import select

from ..analytics import rules
from ..core import auth
from ..core.db import EVENT_KINDS, PRIORITIES, Channel, Device, EventRule, session
from ..devices import ptz
from . import theme
from .theme import Icon
from .widgets import AppState, icon_chip, page_header

ROLE_ID = Qt.ItemDataRole.UserRole
ROLE_CH = Qt.ItemDataRole.UserRole + 1

HOW_IT_WORKS = (
    "Cada regra diz quando agir e o que fazer. Quando um evento acontece (face reconhecida, "
    "placa em alerta, linha atravessada, área invadida ou aparelho offline), o sistema confere "
    "as regras ativas. Se o tipo, a câmera e a prioridade combinarem, ele faz as ações marcadas "
    "na hora: grava câmeras, abre o vídeo no ao vivo, mostra um alerta na tela e vira uma "
    "câmera PTZ para uma posição salva. Se várias regras combinarem, todas valem, mas o alerta "
    "aparece uma vez só."
)


class _PresetSignals(QObject):
    loaded = Signal(int, list)   # canal, [(token, nome)]
    failed = Signal(int, str)    # canal, mensagem


def _card(title: str, glyph: str, color: str) -> tuple[QFrame, QVBoxLayout]:
    card = QFrame()
    card.setObjectName("Card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(18, 16, 18, 18)
    lay.setSpacing(12)
    head = QHBoxLayout()
    head.setSpacing(10)
    head.addWidget(icon_chip(glyph, color, 30))
    t = QLabel(title)
    t.setObjectName("SectionTitle")
    head.addWidget(t, 1)
    lay.addLayout(head)
    return card, lay


def _muted(text: str) -> QLabel:
    lb = QLabel(text)
    lb.setObjectName("Muted")
    lb.setWordWrap(True)
    return lb


def describe(rule: EventRule, channel_names: dict[int, str]) -> tuple[str, str]:
    """(quando, o que faz) em frases curtas para a lista."""
    kind = rule.kind or "Qualquer evento"
    where = channel_names.get(rule.channel_id, "câmera removida") if rule.channel_id else "qualquer câmera"
    prio = "só alta" if rule.min_priority == "Alta" else f"{rule.min_priority.lower()} ou maior"
    when = f"{kind} em {where}, {prio}"
    acts = []
    n = len(rules.parse_ids(rule.record_channels))
    if n:
        acts.append(f"grava {n} câmera{'s' if n > 1 else ''} por {rule.record_seconds} s")
    if rule.open_live:
        acts.append("abre no ao vivo")
    if rule.popup:
        acts.append("alerta na tela")
    if rule.ptz_channel_id is not None and rule.ptz_preset:
        acts.append("move PTZ")
    what = ", ".join(acts) if acts else "nenhuma ação marcada"
    what = what[0].upper() + what[1:]
    return when, what


class _RuleList(QListWidget):
    resized = Signal()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resized.emit()


class _RuleRow(QWidget):
    """Linha da lista: estado (ativa/desativada), nome e resumo."""

    def __init__(self, rule: EventRule, channel_names: dict[int, str]):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        on = rule.enabled
        color = theme.OK if on else theme.MUTED
        when, what = describe(rule, channel_names)
        name = QLabel(rule.name)
        name.setStyleSheet(f"font-weight: 600; font-size: 14px; color: {theme.TEXT if on else theme.MUTED};")
        pill = QLabel("Ativa" if on else "Desativada")
        pill.setStyleSheet(
            f"color: {color}; font-size: 11px; font-weight: 600; padding: 1px 8px;"
            f"border: 1px solid {color}; border-radius: 8px;")
        l1 = QLabel(when)
        l1.setStyleSheet(f"color: {theme.TEXT_2 if on else theme.MUTED}; font-size: 12px;")
        l2 = QLabel(what)
        l2.setStyleSheet(f"color: {theme.MUTED}; font-size: 12px;")
        for lb in (l1, l2):
            lb.setWordWrap(True)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(name, 1)
        top.addWidget(pill)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(3)
        lay.addLayout(top)
        lay.addWidget(l1)
        lay.addWidget(l2)


class AlarmRulesPage(QWidget):
    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.current: EventRule | None = None
        self.editable = auth.can(auth.CAN_EDIT_REGISTRY)
        self._presets_for: int | None = None
        self._sig = _PresetSignals(self)
        self._sig.loaded.connect(self._on_presets)
        self._sig.failed.connect(self._on_presets_failed)

        # --- esquerda: lista de regras ---------------------------------------------------
        self.list = _RuleList()
        self.list.setSpacing(2)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.resized.connect(self._fit_rows)
        self.list.currentRowChanged.connect(lambda *_: self._select())
        self.btn_new = QPushButton("Nova regra")
        self.btn_new.setObjectName("Primary")
        self.btn_new.clicked.connect(lambda: self.new_rule())
        self.count_label = QLabel()
        self.count_label.setObjectName("CardLabel")
        list_card, ll = _card("Regras", Icon.EVENTS, theme.DANGER)
        ll.addWidget(self.count_label)
        ll.addWidget(self.list, 1)
        ll.addWidget(self.btn_new)
        how, hl = _card("Como funciona", Icon.SETTINGS, theme.INFO)
        hl.addWidget(_muted(HOW_IT_WORKS))
        left = QVBoxLayout()
        left.setSpacing(14)
        left.addWidget(list_card, 1)
        left.addWidget(how)
        left_w = QWidget()
        left_w.setLayout(left)
        left.setContentsMargins(0, 0, 0, 0)
        left_w.setFixedWidth(380)

        # --- direita: quando ------------------------------------------------------------
        self.f_name = QLineEdit()
        self.f_name.setPlaceholderText("Ex.: Placa suspeita no portão")
        self.f_enabled = QCheckBox("Regra ativa")
        self.f_kind = QComboBox()
        self.f_kind.addItem("Qualquer tipo", "")
        for k in EVENT_KINDS:
            self.f_kind.addItem(k, k)
        self.f_channel = QComboBox()
        self.f_priority = QComboBox()
        for p in reversed(PRIORITIES):  # Baixa, Média, Alta
            self.f_priority.addItem(f"{p} ou maior" if p != "Alta" else "Somente alta", p)
        when_card, wl = _card("Quando", Icon.FILTER, theme.ACCENT)
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.addRow("Nome", self.f_name)
        form.addRow("", self.f_enabled)
        form.addRow("Tipo de evento", self.f_kind)
        form.addRow("Câmera", self.f_channel)
        form.addRow("Prioridade mínima", self.f_priority)
        wl.addLayout(form)

        # --- direita: o que fazer -------------------------------------------------------
        self.f_record = QCheckBox("Gravar estas câmeras")
        self.f_seconds = QSpinBox()
        self.f_seconds.setRange(5, 3600)
        self.f_seconds.setSingleStep(15)
        self.f_seconds.setSuffix(" s depois do evento")
        self.f_record_list = QListWidget()
        self.f_record_list.setMinimumHeight(130)
        self.f_record_list.setMaximumHeight(180)
        check = (theme.ASSETS / "check.svg").as_posix()
        self.f_record_list.setStyleSheet(
            "QListWidget::indicator { width: 16px; height: 16px; border-radius: 5px;"
            f" border: 1px solid rgba(255, 255, 255, 45); background: {theme.INSET}; }}"
            "QListWidget::indicator:checked {"
            f" background: {theme.ACCENT}; border-color: {theme.ACCENT}; image: url({check}); }}"
            "QListWidget::indicator:disabled { border-color: rgba(255, 255, 255, 18); }"
            "QListWidget::indicator:checked:disabled { background: rgba(245, 165, 36, 70); }")
        self.f_record.toggled.connect(lambda on: self._sync_enabled())
        self.f_open_live = QCheckBox("Abrir a câmera do evento no ao vivo")
        self.f_popup = QCheckBox("Mostrar alerta na tela")
        self.f_ptz = QCheckBox("Mover câmera PTZ para uma posição salva")
        self.f_ptz.toggled.connect(lambda on: self._sync_enabled())
        self.f_ptz_channel = QComboBox()
        self.f_ptz_channel.currentIndexChanged.connect(lambda *_: self._ptz_channel_changed())
        self.f_preset = QComboBox()
        self.f_preset.setEditable(True)
        self.f_preset.lineEdit().setPlaceholderText("Escolha ou digite o número da posição")
        self.btn_presets = QPushButton("Buscar posições")
        self.btn_presets.setProperty("noIcon", True)
        self.btn_presets.setIcon(theme.glyph_icon(Icon.REFRESH, theme.TEXT_2))
        self.btn_presets.clicked.connect(lambda: self.load_presets())
        self.ptz_status = _muted("")

        do_card, dl = _card("O que fazer", Icon.CHECK, theme.OK)
        rec_row = QHBoxLayout()
        rec_row.addWidget(self.f_record)
        rec_row.addStretch(1)
        rec_row.addWidget(QLabel("Por"))
        rec_row.addWidget(self.f_seconds)
        dl.addLayout(rec_row)
        dl.addWidget(self.f_record_list)
        dl.addWidget(_hline())
        dl.addWidget(self.f_open_live)
        dl.addWidget(self.f_popup)
        dl.addWidget(_hline())
        dl.addWidget(self.f_ptz)
        ptz_form = QFormLayout()
        ptz_form.setHorizontalSpacing(16)
        ptz_form.setVerticalSpacing(10)
        ptz_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        ptz_form.addRow("Câmera PTZ", self.f_ptz_channel)
        preset_row = QHBoxLayout()
        preset_row.addWidget(self.f_preset, 1)
        preset_row.addWidget(self.btn_presets)
        ptz_form.addRow("Posição", preset_row)
        dl.addLayout(ptz_form)
        dl.addWidget(self.ptz_status)

        # --- botões ---------------------------------------------------------------------
        self.btn_delete = QPushButton("Excluir regra")
        self.btn_delete.setObjectName("Danger")
        self.btn_delete.clicked.connect(lambda: self.delete_rule())
        self.btn_save = QPushButton("Salvar regra")
        self.btn_save.setObjectName("Primary")
        self.btn_save.clicked.connect(lambda: self.save_rule())
        self.readonly_note = _muted("Seu usuário pode ver as regras, mas não alterar. "
                                    "Peça a um operador ou administrador.")
        bar = QHBoxLayout()
        bar.addWidget(self.readonly_note, 1)
        bar.addWidget(self.btn_delete)
        bar.addWidget(self.btn_save)

        editor = QWidget()
        el = QVBoxLayout(editor)
        el.setContentsMargins(0, 0, 6, 0)
        el.setSpacing(14)
        el.addWidget(when_card)
        el.addWidget(do_card)
        el.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(editor)
        right = QVBoxLayout()
        right.setSpacing(12)
        right.addWidget(scroll, 1)
        right.addLayout(bar)

        body = QHBoxLayout()
        body.setSpacing(18)
        body.addWidget(left_w)
        body.addLayout(right, 1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(18)
        lay.addWidget(page_header(
            "Regras de alarme",
            "Diga o que o sistema faz sozinho quando um evento acontece: gravar, abrir o "
            "vídeo, avisar na tela e virar a câmera PTZ."))
        lay.addLayout(body, 1)

        self.readonly_note.setVisible(not self.editable)
        state.devices_changed.connect(self.reload_channels)
        self.reload_channels()

    # --- canais ------------------------------------------------------------------------
    def _channels(self) -> list[Channel]:
        return list(session().scalars(
            select(Channel).join(Device).order_by(Device.name, Channel.number)))

    def reload_channels(self) -> None:
        chans = self._channels()
        self._names = {c.id: c.name for c in chans}
        self.f_channel.blockSignals(True)
        self.f_channel.clear()
        self.f_channel.addItem("Qualquer canal", None)
        for c in chans:
            self.f_channel.addItem(c.name, c.id)
        self.f_channel.blockSignals(False)
        self.f_record_list.clear()
        for c in chans:
            it = QListWidgetItem(c.name)
            it.setData(ROLE_CH, c.id)
            it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Unchecked)
            self.f_record_list.addItem(it)
        self.f_ptz_channel.blockSignals(True)
        self.f_ptz_channel.clear()
        for c in chans:
            if ptz.target_for_channel(c) is not None:
                self.f_ptz_channel.addItem(c.name, c.id)
        self.f_ptz_channel.blockSignals(False)
        selected = self.current.id if self.current is not None else None
        self.reload(selected)

    # --- lista -------------------------------------------------------------------------
    def reload(self, select_id: int | None = None) -> None:
        items = list(session().scalars(select(EventRule).order_by(EventRule.name)))
        self.list.blockSignals(True)
        self.list.clear()
        for r in items:
            li = QListWidgetItem()
            li.setData(ROLE_ID, r.id)
            self.list.addItem(li)
            self.list.setItemWidget(li, _RuleRow(r, self._names))
            if r.id == select_id:
                self.list.setCurrentItem(li)
        self.list.blockSignals(False)
        self._fit_rows()
        active =sum(1 for r in items if r.enabled)
        self.count_label.setText(f"{len(items)} regra{'s' if len(items) != 1 else ''}, "
                                 f"{active} ativa{'s' if active != 1 else ''}" if items else
                                 "Nenhuma regra ainda. Clique em Nova regra para criar a primeira.")
        if self.list.currentItem() is None and items and select_id is None:
            self.list.setCurrentRow(0)
        self._select()

    def _fit_rows(self) -> None:
        """Altura de cada linha conforme a largura da lista (o resumo quebra em linhas)."""
        # descontando margem e respiro do item no estilo (4 + 6 px de cada lado)
        w = max(200, self.list.viewport().width() - 2 * self.list.spacing() - 24)
        for i in range(self.list.count()):
            li = self.list.item(i)
            row = self.list.itemWidget(li)
            if row is not None:
                li.setSizeHint(QSize(w, row.layout().totalHeightForWidth(w) + 16))

    def _select(self) -> None:
        li = self.list.currentItem()
        self.current = session().get(EventRule, li.data(ROLE_ID)) if li else None
        self._fill(self.current)

    def new_rule(self) -> None:
        self.list.blockSignals(True)
        self.list.setCurrentRow(-1)
        self.list.clearSelection()
        self.list.blockSignals(False)
        self.current = None
        self._fill(None)
        self.f_name.setFocus()

    # --- editor ------------------------------------------------------------------------
    def _fill(self, r: EventRule | None) -> None:
        r = r or EventRule(name="", enabled=True, kind="", channel_id=None, min_priority="Média",
                           record_channels="", record_seconds=60, open_live=False, popup=True,
                           ptz_channel_id=None, ptz_preset="", ptz_preset_name="")
        self.f_name.setText(r.name)
        self.f_enabled.setChecked(bool(r.enabled))
        self.f_kind.setCurrentIndex(max(0, self.f_kind.findData(r.kind or "")))
        idx = self.f_channel.findData(r.channel_id) if r.channel_id is not None else 0
        self.f_channel.setCurrentIndex(max(0, idx))
        self.f_priority.setCurrentIndex(max(0, self.f_priority.findData(r.min_priority)))
        ids = set(rules.parse_ids(r.record_channels))
        for box in (self.f_record, self.f_ptz):
            box.blockSignals(True)
        self.f_record.setChecked(bool(ids))
        self.f_seconds.setValue(r.record_seconds or 60)
        for i in range(self.f_record_list.count()):
            it = self.f_record_list.item(i)
            it.setCheckState(Qt.CheckState.Checked if it.data(ROLE_CH) in ids
                             else Qt.CheckState.Unchecked)
        self.f_open_live.setChecked(bool(r.open_live))
        self.f_popup.setChecked(bool(r.popup))
        has_ptz = r.ptz_channel_id is not None and bool(r.ptz_preset)
        self.f_ptz.setChecked(has_ptz)
        for box in (self.f_record, self.f_ptz):
            box.blockSignals(False)
        self.f_ptz_channel.blockSignals(True)
        if r.ptz_channel_id is not None:
            self.f_ptz_channel.setCurrentIndex(max(0, self.f_ptz_channel.findData(r.ptz_channel_id)))
        self.f_ptz_channel.blockSignals(False)
        self._presets_for = None
        self.f_preset.clear()
        if r.ptz_preset:
            self.f_preset.addItem(r.ptz_preset_name or f"Posição {r.ptz_preset}", r.ptz_preset)
            self.f_preset.setCurrentIndex(0)
        self.ptz_status.setText("" if self.f_ptz_channel.count() else
                                "Nenhuma câmera com PTZ cadastrada. O PTZ funciona em câmeras "
                                "ONVIF ou Intelbras.")
        self._sync_enabled()

    def _sync_enabled(self) -> None:
        ed = self.editable
        for w in (self.f_name, self.f_enabled, self.f_kind, self.f_channel, self.f_priority,
                  self.f_record, self.f_open_live, self.f_popup, self.f_ptz, self.btn_save,
                  self.btn_new):
            w.setEnabled(ed)
        self.btn_delete.setEnabled(ed and self.current is not None)
        rec = ed and self.f_record.isChecked()
        self.f_seconds.setEnabled(rec)
        self.f_record_list.setEnabled(rec)
        on = ed and self.f_ptz.isChecked() and self.f_ptz_channel.count() > 0
        for w in (self.f_ptz_channel, self.f_preset, self.btn_presets):
            w.setEnabled(on)
        if on and self._presets_for != self.f_ptz_channel.currentData():
            self.load_presets()

    def _ptz_channel_changed(self) -> None:
        self.f_preset.clear()
        self._presets_for = None
        if self.f_ptz.isChecked():
            self.load_presets()

    # --- posições PTZ (fora da thread da interface) ------------------------------------------
    def load_presets(self) -> None:
        cid = self.f_ptz_channel.currentData()
        if cid is None:
            return
        self._presets_for = cid
        sig = self._sig

        def emit(signal, *args):
            try:
                signal.emit(*args)
            except RuntimeError:  # a tela foi fechada enquanto a câmera respondia
                pass

        self.ptz_status.setStyleSheet("")
        self.ptz_status.setText("Buscando as posições salvas na câmera…")
        started = rules.load_presets_async(
            cid, lambda items: emit(sig.loaded, cid, items),
            lambda msg: emit(sig.failed, cid, msg))
        if not started:
            self.ptz_status.setText("Esta câmera não tem controle PTZ por ONVIF.")

    def _on_presets(self, cid: int, items: list) -> None:
        if cid != self.f_ptz_channel.currentData():
            return
        keep_token = self.f_preset.currentData()
        keep_text = self.f_preset.currentText()
        self.f_preset.clear()
        for token, name in items:
            self.f_preset.addItem(name, token)
        idx = self.f_preset.findData(keep_token) if keep_token else -1
        if idx < 0 and keep_token:  # posição da regra que a câmera não listou: mantém
            self.f_preset.insertItem(0, keep_text or f"Posição {keep_token}", keep_token)
            idx = 0
        if idx >= 0:
            self.f_preset.setCurrentIndex(idx)
        elif keep_text:
            self.f_preset.setEditText(keep_text)
        else:
            self.f_preset.setCurrentIndex(0 if items else -1)
        n = len(items)
        self.ptz_status.setText(
            f"{n} posição encontrada na câmera." if n == 1 else
            f"{n} posições encontradas na câmera." if n else
            "A câmera não tem posições salvas. Salve uma na tela Ao vivo (PTZ) ou digite o número.")

    def _on_presets_failed(self, cid: int, msg: str) -> None:
        if cid != self.f_ptz_channel.currentData():
            return
        self.ptz_status.setStyleSheet(f"color: {theme.ACCENT_HOVER};")
        self.ptz_status.setText(
            f"A câmera não respondeu ({msg}). Digite o número da posição (token) como está "
            "configurado na câmera e salve a regra.")

    def _preset_choice(self) -> tuple[str, str]:
        """(token, nome) escolhidos: item da lista ou o que foi digitado."""
        text = self.f_preset.currentText().strip()
        idx = self.f_preset.findText(text)
        if idx >= 0 and self.f_preset.itemData(idx):
            return str(self.f_preset.itemData(idx)), self.f_preset.itemText(idx)
        return text, (f"Posição {text}" if text else "")

    # --- salvar / excluir ----------------------------------------------------------------
    def save_rule(self) -> EventRule | None:
        if not self.editable:
            return None
        name = self.f_name.text().strip()
        if not name:
            QMessageBox.information(self, "Salvar regra", "Dê um nome para a regra.")
            self.f_name.setFocus()
            return None
        record = [self.f_record_list.item(i).data(ROLE_CH) for i in range(self.f_record_list.count())
                  if self.f_record_list.item(i).checkState() == Qt.CheckState.Checked]
        if self.f_record.isChecked() and not record:
            QMessageBox.information(self, "Salvar regra",
                                    "Marque pelo menos uma câmera para gravar, ou desmarque "
                                    "a opção Gravar estas câmeras.")
            return None
        token, preset_name = self._preset_choice() if self.f_ptz.isChecked() else ("", "")
        if self.f_ptz.isChecked() and (self.f_ptz_channel.currentData() is None or not token):
            QMessageBox.information(self, "Salvar regra",
                                    "Escolha a câmera PTZ e a posição, ou desmarque a opção "
                                    "de mover a câmera.")
            return None
        r = self.current
        if r is None:
            r = EventRule(name=name)
            session().add(r)
        r.name = name
        r.enabled = self.f_enabled.isChecked()
        r.kind = self.f_kind.currentData() or ""
        r.channel_id = self.f_channel.currentData()
        r.min_priority = self.f_priority.currentData()
        r.record_channels = ",".join(map(str, record)) if self.f_record.isChecked() else ""
        r.record_seconds = self.f_seconds.value()
        r.open_live = self.f_open_live.isChecked()
        r.popup = self.f_popup.isChecked()
        r.ptz_channel_id = self.f_ptz_channel.currentData() if token else None
        r.ptz_preset = token
        r.ptz_preset_name = preset_name
        session().commit()
        auth.audit("Regra de alarme salva", r.name)
        self.current = r
        self.reload(r.id)
        self.state.message.emit(f"Regra “{r.name}” salva.")
        return r

    def delete_rule(self, ask: bool = True) -> bool:
        r = self.current
        if r is None or not self.editable:
            return False
        if ask and QMessageBox.question(
                self, "Excluir regra",
                f"Excluir a regra “{r.name}”? As ações dela deixam de acontecer.") \
                != QMessageBox.StandardButton.Yes:
            return False
        name = r.name
        session().delete(r)
        session().commit()
        auth.audit("Regra de alarme excluída", name)
        self.current = None
        self.reload()
        self.state.message.emit(f"Regra “{name}” excluída.")
        return True

    def shutdown(self) -> None:
        pass


def _hline() -> QFrame:
    line = QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet("background: rgba(255, 255, 255, 16); border: none;")
    return line
