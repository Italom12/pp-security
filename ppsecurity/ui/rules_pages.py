"""Perímetro e contagem de pessoas sobre o mosaico de câmeras.

As duas telas seguem o ao vivo: árvore de câmeras à esquerda, mosaico no meio e, à direita, a
configuração da câmera da janela selecionada. Linhas, áreas e zonas são desenhadas direto em
cima do vídeo (camada `TileOverlay`).

A contagem tem ainda "Quem não contar" (perfis por foto/cor, com modo teste ao vivo) e o
"Relatório por hora" (tabela, gráfico, comparação e exportação CSV/XLSX).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
from PySide6.QtCore import QDate, QPointF, QRectF, QSize, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDateEdit, QDialog, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSlider,
    QSpinBox, QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QTimeEdit, QVBoxLayout,
    QWidget,
)
from sqlalchemy import func, select

from ..ai import appearance, colors, counting, geometry
from ..analytics import counting_data
from ..config import EXPORT_DIR, FACES_DIR
from ..core.db import (
    PRIORITIES, Channel, CountRecord, ExclusionProfile, ExclusionSample, PeopleCounter,
    PerimeterRule, session,
)
from . import theme
from .ai_common import (  # noqa: F401  (RuleCanvas segue disponível para outras telas)
    RuleCanvas, TileOverlay, load_points, pixmap_from_file, tile_frame,
)
from .dialogs import Worker
from .widgets import AppState, StatCard

SIDE_WIDTH = 400
TEST_INTERVAL_MS = 900
COLOR_EXCLUDED = "#ff8f5a"   # etiqueta "não conta" no modo teste
COLOR_COUNTED = theme.OK


def _label(text: str, name: str = "", wrap: bool = False) -> QLabel:
    lab = QLabel(text)
    if name:
        lab.setObjectName(name)
    lab.setWordWrap(wrap)
    return lab


def _section(text: str) -> QLabel:
    return _label(text, "SectionTitle")


def _set_checked(box: QCheckBox, on: bool) -> None:
    box.blockSignals(True)
    box.setChecked(on)
    box.blockSignals(False)


# =============================================================================
# Base: mosaico + painel da câmera selecionada
# =============================================================================
class _MosaicRulesPage(QWidget):
    """Mosaico de câmeras com painel de configuração da câmera selecionada à direita."""

    feature_attr = ""
    feature_label = ""
    title = ""
    subtitle = ""

    def __init__(self, state: AppState, manager, parent=None):
        super().__init__(parent)
        self.setObjectName("Page")
        self.state = state
        self.manager = manager
        self.channel_id = 0
        self._overlays: dict = {}
        self._auto_opened = False
        self._draw_purpose = ""
        self._draw_tile = None

        from .mosaic import CameraMosaic
        self.side = QFrame()
        self.side.setObjectName("Card")
        self.side.setFixedWidth(SIDE_WIDTH)
        side_lay = QVBoxLayout(self.side)
        side_lay.setContentsMargins(14, 14, 14, 14)
        side_lay.setSpacing(10)
        self.cam_title = _label("", "SectionTitle")
        self.cam_status = _label("", "Muted")
        self.active = QCheckBox(self.feature_label)
        self.active.toggled.connect(lambda on: self._set_active(on))
        side_lay.addWidget(self.cam_title)
        side_lay.addWidget(self.cam_status)
        side_lay.addWidget(self.active)
        self.side_stack = QStackedWidget()
        self.empty = _label("Abra uma câmera pela lista à esquerda e clique nela no mosaico para "
                            "configurar.", "Muted", True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.side_stack.addWidget(self.empty)
        self.side_stack.addWidget(self._build_side())
        side_lay.addWidget(self.side_stack, 1)

        self.mosaic = CameraMosaic(state, self, side=self.side, default_layout=4)
        self.grid = self.mosaic.grid
        self.mosaic.selected_channel.connect(self._on_selected)
        self.mosaic.channels_changed.connect(lambda _ids: self._refresh_overlays())
        manager.status_changed.connect(self._on_status)
        state.devices_changed.connect(self._on_devices)

    # subclasses
    def _build_side(self) -> QWidget:
        return QWidget()

    def _shapes_for(self, channel_id: int) -> list[dict]:
        return []

    def _drawn(self, purpose: str, points: list) -> None:
        pass

    def _channel_changed(self) -> None:
        pass

    def _header(self, right: QWidget | None = None) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(20, 14, 20, 0)
        text = QVBoxLayout()
        text.setSpacing(0)
        text.addWidget(_label(self.title, "PageTitle"))
        text.addWidget(_label(self.subtitle, "PageSubtitle"))
        lay.addLayout(text, 1)
        if right is not None:
            lay.addWidget(right, 0, Qt.AlignmentFlag.AlignVCenter)
        return w

    # câmera selecionada
    def _ch(self) -> Channel | None:
        return session().get(Channel, self.channel_id) if self.channel_id else None

    def _on_selected(self, channel_id: int) -> None:
        if self.channel_id != channel_id:
            self._cancel_drawing()
        self.channel_id = channel_id
        ch = self._ch()
        self.side_stack.setCurrentIndex(1 if ch else 0)
        self.active.setVisible(ch is not None)
        self.cam_title.setText(ch.name if ch else "Nenhuma câmera selecionada")
        self.cam_status.setText(self._status_text(ch) if ch else "")
        if ch is not None:
            _set_checked(self.active, bool(getattr(ch, self.feature_attr)))
        self._channel_changed()
        self._refresh_overlays()

    def _status_text(self, ch: Channel) -> str:
        st = self.manager.status.get(ch.id, "")
        return f"Inteligência: {st.lower()}" if st else "Inteligência desligada"

    def _on_status(self, channel_id: int, _text: str) -> None:
        ch = self._ch()
        if ch is not None and channel_id == ch.id:
            self.cam_status.setText(self._status_text(ch))

    def _on_devices(self) -> None:
        if self.channel_id and self._ch() is None:
            self._on_selected(0)
        self._refresh_overlays()

    def _set_active(self, on: bool) -> None:
        ch = self._ch()
        if ch is None:
            return
        if on:
            from ..licensing import license
            ok, msg = license.can_enable(self.feature_attr, ch.id)
            if not ok:
                QMessageBox.warning(self, "Limite da licença", msg)
                _set_checked(self.active, False)
                return
        setattr(ch, self.feature_attr, on)
        session().commit()
        self.manager.sync()  # para (ou reinicia sem a função) a análise desta câmera
        if not on:
            from .function_panel import clear_disabled_alarms
            clear_disabled_alarms(self.feature_attr)

    # camadas sobre o vídeo
    def overlay(self, tile) -> TileOverlay:
        ov = self._overlays.get(tile)
        if ov is None:
            ov = TileOverlay(tile)
            ov.drawing_finished.connect(lambda pts, t=tile: self._on_drawn(t, pts))
            ov.drawing_canceled.connect(lambda: self._set_drawing_hint(""))
            self._overlays[tile] = ov
        return ov

    def _refresh_overlays(self) -> None:
        for tile in self.grid.tiles:
            ov = self.overlay(tile)
            ov.shapes = self._shapes_for(tile.channel_id) if tile.channel_id else []
            if not tile.channel_id:
                ov.labels = []
            ov.update()

    def selected_tile(self):
        tile = self.grid.selected
        return tile if tile is not None and tile.channel_id else None

    def _draw(self, kind: str, purpose: str) -> bool:
        tile = self.selected_tile()
        if tile is None:
            QMessageBox.information(self, "Desenhar", "Selecione a janela da câmera no mosaico.")
            return False
        self._cancel_drawing()
        self._draw_purpose, self._draw_tile = purpose, tile
        self.overlay(tile).start(kind)
        self._set_drawing_hint("Desenhe na janela da câmera")
        return True

    def _cancel_drawing(self) -> None:
        for ov in self._overlays.values():
            if ov.mode:
                ov._stop()
        self._set_drawing_hint("")

    def _set_drawing_hint(self, text: str) -> None:
        pass

    def _on_drawn(self, tile, points: list) -> None:
        self._set_drawing_hint("")
        if tile is not self._draw_tile or tile.channel_id != self.channel_id:
            return
        self._drawn(self._draw_purpose, points)
        self._refresh_overlays()

    # ciclo de vida
    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._auto_opened:
            self._auto_opened = True
            ids = [c.id for c in session().scalars(
                select(Channel).order_by(Channel.device_id, Channel.number))
                if getattr(c, self.feature_attr)][:4]
            if ids and not self.mosaic.channel_ids():
                self.mosaic.open_channels(ids)

    def shutdown(self) -> None:
        self._cancel_drawing()
        self.mosaic.shutdown()


# =============================================================================
# Perímetro
# =============================================================================
class PerimeterPage(_MosaicRulesPage):
    feature_attr = "perimeter_enabled"
    feature_label = "Ligar perímetro"
    title = "Perímetro"
    subtitle = "Desenhe linhas e áreas no vídeo. Quem cruzar ou entrar dispara o alarme."

    def __init__(self, state, manager, parent=None):
        self.current: PerimeterRule | None = None
        super().__init__(state, manager, parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._header())
        lay.addWidget(self.mosaic, 1)
        self._on_selected(0)

    def _build_side(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        b_line = QPushButton("+ Linha virtual")
        b_line.clicked.connect(lambda: self._draw("Linha", "new"))
        b_area = QPushButton("+ Área")
        b_area.clicked.connect(lambda: self._draw("Área", "new"))
        lay.addLayout(_hrow(b_line, b_area))
        self.hint = _label("", "Muted", True)
        self.hint.hide()
        lay.addWidget(self.hint)
        self.rules = QListWidget()
        self.rules.setMaximumHeight(150)
        self.rules.currentRowChanged.connect(lambda *_: self._select_rule())
        lay.addWidget(self.rules)
        form = QFormLayout()
        self.f_name = QLineEdit()
        self.f_direction = QComboBox()
        self.f_direction.addItems(["Ambos", "A→B", "B→A"])
        self.f_targets = QComboBox()
        self.f_targets.addItems(["Pessoas", "Veículos", "Pessoas e veículos"])
        self.f_dwell = QSpinBox()
        self.f_dwell.setRange(0, 3600)
        self.f_dwell.setSuffix(" s na área")
        self.f_priority = QComboBox()
        self.f_priority.addItems(PRIORITIES)
        self.f_enabled = QCheckBox("Regra ativa")
        form.addRow("Nome", self.f_name)
        form.addRow("Sentido", self.f_direction)
        form.addRow("Alvo", self.f_targets)
        form.addRow("Permanência", self.f_dwell)
        form.addRow("Prioridade", self.f_priority)
        form.addRow("", self.f_enabled)
        lay.addLayout(form)
        redraw = QPushButton("Redesenhar")
        redraw.clicked.connect(lambda: self.current and self._draw(self.current.kind, "redraw"))
        delete = QPushButton("Excluir")
        delete.setObjectName("Danger")
        delete.clicked.connect(lambda: self._delete())
        save = QPushButton("Salvar regra")
        save.setObjectName("Primary")
        save.clicked.connect(lambda: self._save())
        self.form_buttons = (redraw, delete, save)
        lay.addLayout(_hrow(redraw, None, delete, save))
        lay.addStretch(1)
        return w

    def _set_drawing_hint(self, text: str) -> None:
        self.hint.setText(text + ": siga a dica na parte de baixo do vídeo." if text else "")
        self.hint.setVisible(bool(text))

    def _items(self) -> list[PerimeterRule]:
        ch = self._ch()
        return list(ch.perimeter_rules) if ch else []

    def _shapes_for(self, channel_id: int) -> list[dict]:
        ch = session().get(Channel, channel_id)
        if ch is None:
            return []
        sel = self.current.id if self.current is not None and channel_id == self.channel_id else None
        return [{"kind": r.kind, "points": load_points(r.points), "label": r.name,
                 "selected": r.id == sel, "color": None if r.enabled else theme.FAINT}
                for r in ch.perimeter_rules]

    def _channel_changed(self) -> None:
        self._reload_rules()

    def _reload_rules(self, select_id=None) -> None:
        self.rules.blockSignals(True)
        self.rules.clear()
        for r in self._items():
            extra = f", {r.direction}" if r.kind == "Linha" else (f", {r.dwell_s} s" if r.dwell_s else "")
            li = QListWidgetItem(f"{'●' if r.enabled else '○'} {r.name} ({r.kind}{extra}, "
                                 f"{r.targets.lower()})")
            li.setData(Qt.ItemDataRole.UserRole, r.id)
            self.rules.addItem(li)
            if r.id == select_id:
                self.rules.setCurrentItem(li)
        if self.rules.currentItem() is None and self.rules.count():
            self.rules.setCurrentRow(0)
        self.rules.blockSignals(False)
        self._select_rule()

    def _select_rule(self) -> None:
        li = self.rules.currentItem()
        self.current = session().get(PerimeterRule, li.data(Qt.ItemDataRole.UserRole)) if li else None
        r = self.current
        for wdg in (self.f_name, self.f_direction, self.f_targets, self.f_dwell, self.f_priority,
                    self.f_enabled, *self.form_buttons):
            wdg.setEnabled(r is not None)
        if r is not None:
            self.f_name.setText(r.name)
            self.f_direction.setCurrentText(r.direction)
            self.f_direction.setEnabled(r.kind == "Linha")
            self.f_targets.setCurrentText(r.targets)
            self.f_dwell.setValue(r.dwell_s)
            self.f_dwell.setEnabled(r.kind == "Área")
            self.f_priority.setCurrentText(r.priority)
            self.f_enabled.setChecked(r.enabled)
        self._refresh_overlays()

    def _drawn(self, purpose: str, points: list) -> None:
        ch = self._ch()
        if ch is None:
            return
        if purpose == "redraw" and self.current is not None:
            self.current.points = json.dumps(points)
            rule = self.current
        else:
            kind = "Linha" if len(points) == 2 else "Área"
            n = len(ch.perimeter_rules) + 1
            rule = PerimeterRule(channel_id=ch.id, kind=kind, points=json.dumps(points),
                                 name=f"{kind} {n}")
            session().add(rule)
        session().commit()
        self.manager.sync()
        self._reload_rules(rule.id)
        if not ch.perimeter_enabled:
            self.state.message.emit("Regra criada. Ligue o perímetro nesta câmera para valer.")

    def _save(self) -> None:
        r = self.current
        if r is None:
            return
        r.name = self.f_name.text().strip() or r.name
        r.direction = self.f_direction.currentText()
        r.targets = self.f_targets.currentText()
        r.dwell_s = self.f_dwell.value()
        r.priority = self.f_priority.currentText()
        r.enabled = self.f_enabled.isChecked()
        session().commit()
        self.manager.sync()
        self._reload_rules(r.id)
        self.state.message.emit("Regra salva.")

    def _delete(self) -> None:
        if self.current is None:
            return
        session().delete(self.current)
        session().commit()
        self.current = None
        self.manager.sync()
        self._reload_rules()


def _hrow(*widgets) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(8)
    for w in widgets:
        if w is None:
            lay.addStretch(1)
        else:
            lay.addWidget(w)
    return lay


# =============================================================================
# Modo teste: quem seria excluído agora (roda fora da thread da interface)
# =============================================================================
def test_frame(frame: np.ndarray, profiles: list, cfg: dict | None = None) -> list[dict]:
    """Detecta as pessoas do quadro e diz, para cada uma, se seria contada e por quê.

    Devolve etiquetas {"box" (0–1), "text", "color", "excluded", "profile", "score"}.
    """
    from ..ai import objects
    h, w = frame.shape[:2]
    try:
        dets = objects.shared().detect(frame, {objects.PERSON})
    except FileNotFoundError as e:
        raise RuntimeError("Modelo de detecção de pessoas não encontrado. Rode o instalar.bat "
                           "para baixar os modelos.") from e
    return label_people(frame, [d.box for d in dets], profiles, cfg)


def label_people(frame: np.ndarray, boxes: list, profiles: list, cfg: dict | None = None) -> list[dict]:
    cfg = cfg or {}
    h, w = frame.shape[:2]
    zones = cfg.get("ignore_zones", []) or []
    min_h = float(cfg.get("min_height", 0) or 0)
    wanted = cfg.get("profile_ids", []) or []
    use = [p for p in profiles if not wanted or p.id in wanted]
    if cfg and not cfg.get("exclude_uniform", True):
        use = []
    out = []
    for box in boxes:
        x1, y1, x2, y2 = box
        norm = (x1 / w, y1 / h, x2 / w, y2 / h)
        feet = ((x1 + x2) / 2 / w, y2 / h)
        lab = {"box": norm, "excluded": False, "profile": None, "score": 0.0}
        if min_h and (y2 - y1) / h < min_h:
            lab.update(excluded=True, text="Não conta: pessoa pequena")
        elif any(len(z) >= 3 and geometry.point_in_polygon(feet, z) for z in zones):
            lab.update(excluded=True, text="Não conta: zona ignorada")
        else:
            desc = appearance.describe(frame, box)
            prof, score = counting.best_profile([desc], use)
            cords = {q.cord for q in use if q.cord}
            cord = ""
            if cords:
                cord = (" · com cordão" if any(appearance.has_cord(desc, c) for c in cords)
                        else " · sem cordão")
            if prof is not None:
                lab.update(excluded=True, profile=prof.name, score=score,
                           text=f"Não conta: {prof.name} {score:.0%}{cord}")
            else:
                near = f" (mais parecido {score:.0%})" if use and score > 0 else ""
                if cord and use and score > 0:  # mostra as duas pistas: roupa e cordão
                    near, cord = f" (roupa {score:.0%}{cord.replace(' · ', ', ')})", ""
                lab.update(score=score, text=f"Conta{near}{cord}")
        lab["color"] = COLOR_EXCLUDED if lab["excluded"] else COLOR_COUNTED
        out.append(lab)
    return out


# =============================================================================
# Contagem de pessoas
# =============================================================================
class CountingPage(_MosaicRulesPage):
    feature_attr = "counting_enabled"
    feature_label = "Ligar contagem"
    title = "Contagem de pessoas"
    subtitle = "Controle de quem entra e sai pela linha, no horário escolhido. Não gera alarme."

    VIEWS = ["Câmeras", "Quem não contar", "Relatório por hora"]

    def __init__(self, state, manager, parent=None):
        self.current: PeopleCounter | None = None
        self.test_worker: Worker | None = None
        super().__init__(state, manager, parent)
        self.test_timer = QTimer(self, interval=TEST_INTERVAL_MS)
        self.test_timer.timeout.connect(self._test_tick)

        seg = QFrame()
        seg.setObjectName("Segmented")
        seg_lay = QHBoxLayout(seg)
        seg_lay.setContentsMargins(3, 3, 3, 3)
        seg_lay.setSpacing(2)
        self.view_buttons = QButtonGroup(self)
        for i, name in enumerate(self.VIEWS):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setMinimumWidth(130)
            self.view_buttons.addButton(b, i)
            seg_lay.addWidget(b)
        self.view_buttons.button(0).setChecked(True)
        self.view_buttons.idClicked.connect(self.show_view)

        self.profiles_view = ProfilesView(self)
        self.report = HourlyView(manager)
        self.views = QStackedWidget()
        self.views.addWidget(self.mosaic)
        self.views.addWidget(_padded(self.profiles_view))
        self.views.addWidget(_padded(self.report))
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._header(seg))
        lay.addWidget(self.views, 1)

        manager.count_recorded.connect(self._on_count)
        state.devices_changed.connect(self.report.reload_counters)
        self._reload_profile_list()
        self._on_selected(0)

    def show_view(self, index: int) -> None:
        self.views.setCurrentIndex(index)
        b = self.view_buttons.button(index)
        if b is not None and not b.isChecked():
            b.setChecked(True)
        if index == 1:
            self.profiles_view.reload()
        elif index == 2:
            self.report.reload_counters()
            self.report.refresh()
        else:
            self._reload_profile_list()

    # --- painel lateral ---------------------------------------------------------
    def _build_side(self) -> QWidget:
        self.side_tabs = QTabWidget()
        self.side_tabs.addTab(self._line_tab(), "Linha")
        self.side_tabs.addTab(self._exclusion_tab(), "Quem não contar")
        self.side_tabs.addTab(self._today_tab(), "Hoje")
        return self.side_tabs

    def _line_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        b_new = QPushButton("+ Linha de contagem")
        b_new.clicked.connect(lambda: self._draw("Linha", "new"))
        lay.addLayout(_hrow(b_new, None))
        self.hint = _label("", "Muted", True)
        self.hint.hide()
        lay.addWidget(self.hint)
        self.counters = QListWidget()
        self.counters.setMaximumHeight(96)
        self.counters.currentRowChanged.connect(lambda *_: self._select_counter())
        lay.addWidget(self.counters)

        body = QWidget()
        form = QFormLayout(body)
        form.setContentsMargins(0, 0, 8, 0)
        form.setVerticalSpacing(6)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.f_name = QLineEdit()
        self.f_entry = QComboBox()
        self.f_entry.addItems(["A→B", "B→A"])
        self.f_mode = QComboBox()
        self.f_mode.addItems(counting.COUNT_MODES)
        form.addRow("Nome", self.f_name)
        form.addRow("Sentido de entrada", self.f_entry)
        form.addRow("Contar", self.f_mode)

        form.addRow(_section("Horário"))
        self.f_start = QTimeEdit()
        self.f_start.setDisplayFormat("HH:mm")
        self.f_end = QTimeEdit()
        self.f_end.setDisplayFormat("HH:mm")
        allday = QPushButton("Dia todo")
        allday.setProperty("noIcon", True)
        allday.clicked.connect(lambda: (self.f_start.setTime(QTime(0, 0)),
                                        self.f_end.setTime(QTime(23, 59))))
        form.addRow(_hrow(_label("Das"), self.f_start, _label("até"), self.f_end, allday, None))
        days = QFrame()
        days.setObjectName("Segmented")
        dl = QHBoxLayout(days)
        dl.setContentsMargins(3, 3, 3, 3)
        dl.setSpacing(1)
        self.f_days = []
        for name in counting.WEEKDAYS:
            b = QPushButton(name)
            b.setCheckable(True)
            b.setMinimumWidth(34)
            dl.addWidget(b)
            self.f_days.append(b)
        form.addRow(days)
        self.f_sched_text = _label("", "Muted", True)
        form.addRow(self.f_sched_text)
        for b in self.f_days:
            b.toggled.connect(lambda *_: self._update_sched_text())
        self.f_start.timeChanged.connect(lambda *_: self._update_sched_text())
        self.f_end.timeChanged.connect(lambda *_: self._update_sched_text())

        form.addRow(_section("Quem não contar"))
        self.f_profiles_on = QCheckBox("Perfis de roupa")
        self.f_profiles = QListWidget()
        self.f_profiles.setMaximumHeight(84)
        self.f_profiles.setToolTip("Nenhum marcado: vale para todos os perfis ativos.")
        form.addRow(self.f_profiles_on)
        form.addRow(self.f_profiles)
        self.f_zones = _label("", "Muted")
        b_zone = QPushButton("+ Zona ignorada")
        b_zone.setToolTip("Área onde ficam funcionários (ex.: atrás do balcão): quem surge ou "
                          "cruza a linha ali não conta.")
        b_zone.clicked.connect(lambda: self._draw("Zona", "zone"))
        b_clear = QPushButton("Limpar zonas")
        b_clear.setProperty("noIcon", True)
        b_clear.clicked.connect(lambda: self._clear_zones())
        form.addRow(self.f_zones)
        form.addRow(_hrow(b_zone, b_clear, None))
        self.f_dedupe = QSpinBox()
        self.f_dedupe.setRange(0, 240)
        self.f_dedupe.setSpecialValueText("Desligado")
        self.f_dedupe.setSuffix(" min")
        self.f_dedupe.setToolTip("Mesma roupa entrando de novo dentro deste tempo não é contada.")
        self.f_min_h = QSpinBox()
        self.f_min_h.setRange(0, 90)
        self.f_min_h.setSpecialValueText("Qualquer tamanho")
        self.f_min_h.setSuffix(" % da altura")
        self.f_min_s = QDoubleSpinBox()
        self.f_min_s.setRange(0, 60)
        self.f_min_s.setDecimals(1)
        self.f_min_s.setSingleStep(0.5)
        self.f_min_s.setSpecialValueText("Sem mínimo")
        self.f_min_s.setSuffix(" s")
        form.addRow(_section("Precisão"))
        form.addRow("Mesma pessoa de novo", self.f_dedupe)
        form.addRow("Tamanho mínimo", self.f_min_h)
        form.addRow("Tempo mínimo", self.f_min_s)
        self.f_enabled = QCheckBox("Linha ativa")
        form.addRow(self.f_enabled)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(body)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.no_counter = _label("Nenhuma linha de contagem nesta câmera. Clique em \"+ Linha de "
                                 "contagem\" e marque os pontos A e B em cima do vídeo, onde as "
                                 "pessoas passam (ex.: a porta).", "Muted", True)
        self.no_counter.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.form_stack = QStackedWidget()
        self.form_stack.addWidget(self.no_counter)
        self.form_stack.addWidget(scroll)
        lay.addWidget(self.form_stack, 1)
        redraw = QPushButton("Redesenhar")
        redraw.clicked.connect(lambda: self._draw("Linha", "redraw"))
        delete = QPushButton("Excluir")
        delete.setObjectName("Danger")
        delete.clicked.connect(lambda: self._delete())
        save = QPushButton("Salvar linha")
        save.setObjectName("Primary")
        save.clicked.connect(lambda: self._save())
        self.form_widgets = [redraw, delete, save]
        lay.addLayout(_hrow(redraw, None, delete, save))
        return w

    def _exclusion_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        self.test_mode = QCheckBox("Modo teste")
        self.test_mode.toggled.connect(self._set_test_mode)
        lay.addWidget(self.test_mode)
        lay.addWidget(_label("Mostra sobre cada pessoa se ela seria contada. Ajuste até os "
                             "funcionários aparecerem como \"Não conta\".", "Muted", True))
        self.test_info = _label("", "Muted", True)
        lay.addWidget(self.test_info)
        lay.addWidget(_section("Perfis"))
        self.profile_rows = QVBoxLayout()
        self.profile_rows.setSpacing(6)
        holder = QWidget()
        holder.setLayout(self.profile_rows)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(holder)
        lay.addWidget(scroll, 1)
        edit = QPushButton("Editar perfis e fotos")
        edit.clicked.connect(lambda: self.show_view(1))
        lay.addLayout(_hrow(edit, None))
        return w

    def _today_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 8, 0, 0)
        self.t_in = StatCard("Entradas hoje", "ValueOk", flat=True)
        self.t_out = StatCard("Saídas hoje", flat=True)
        self.t_skip = StatCard("Não contados hoje", flat=True)
        for c in (self.t_in, self.t_out, self.t_skip):
            lay.addWidget(c)
        self.t_reasons = _label("", "Muted", True)
        lay.addWidget(self.t_reasons)
        self.t_sched = _label("", "Muted", True)
        lay.addWidget(self.t_sched)
        report = QPushButton("Ver relatório por hora")
        report.clicked.connect(lambda: self._open_report_for_channel())
        lay.addLayout(_hrow(report, None))
        lay.addStretch(1)
        return w

    def _set_drawing_hint(self, text: str) -> None:
        self.hint.setText(text + ": siga a dica na parte de baixo do vídeo." if text else "")
        self.hint.setVisible(bool(text))

    # --- contadores da câmera -------------------------------------------------
    def _shapes_for(self, channel_id: int) -> list[dict]:
        ch = session().get(Channel, channel_id)
        if ch is None:
            return []
        sel = self.current.id if self.current is not None and channel_id == self.channel_id else None
        shapes = []
        for c in ch.counters:
            label = c.name if c.enabled else f"{c.name} (desligada)"
            shapes.append({"kind": "Linha", "points": load_points(c.points), "label": label,
                           "selected": c.id == sel, "color": None if c.enabled else theme.FAINT})
            if c.id == sel:
                for z in counting_data.load_json(c.ignore_zones, []):
                    shapes.append({"kind": "Zona", "points": z, "label": "Zona ignorada"})
        return shapes

    def _channel_changed(self) -> None:
        self._reload_counters()
        self._refresh_today()
        if self.test_mode.isChecked():
            for ov in self._overlays.values():
                ov.labels, ov.banner = [], ""
                ov.update()

    def _reload_counters(self, select_id=None) -> None:
        ch = self._ch()
        self.counters.blockSignals(True)
        self.counters.clear()
        for c in (ch.counters if ch else []):
            li = QListWidgetItem(f"{'●' if c.enabled else '○'} {c.name} (entrada {c.entry_direction}, "
                                 f"{c.mode.lower()})")
            li.setData(Qt.ItemDataRole.UserRole, c.id)
            self.counters.addItem(li)
            if c.id == select_id:
                self.counters.setCurrentItem(li)
        if self.counters.currentItem() is None and self.counters.count():
            self.counters.setCurrentRow(0)
        self.counters.blockSignals(False)
        self._select_counter()

    def _select_counter(self) -> None:
        li = self.counters.currentItem()
        self.current = session().get(PeopleCounter, li.data(Qt.ItemDataRole.UserRole)) if li else None
        c = self.current
        for wdg in self.form_widgets:
            wdg.setVisible(c is not None)
        self.form_stack.setCurrentIndex(1 if c is not None else 0)
        self.counters.setVisible(self.counters.count() > 0)
        if c is not None:
            self.f_name.setText(c.name)
            self.f_entry.setCurrentText(c.entry_direction)
            self.f_mode.setCurrentText(c.mode)
            self.f_start.setTime(QTime.fromString(c.schedule_start or "00:00", "HH:mm"))
            self.f_end.setTime(QTime.fromString(c.schedule_end or "23:59", "HH:mm"))
            days = (c.schedule_days or "1111111").ljust(7, "0")
            for b, d in zip(self.f_days, days):
                b.setChecked(d == "1")
            self.f_profiles_on.setChecked(c.exclude_uniform)
            self._fill_profile_checks(counting_data.parse_ids(c.profile_ids))
            self._update_zone_text()
            self.f_dedupe.setValue(int(c.dedupe_minutes or 0))
            self.f_min_h.setValue(int(round((c.min_height or 0) * 100)))
            self.f_min_s.setValue(float(c.min_seconds or 0))
            self.f_enabled.setChecked(c.enabled)
        self._update_sched_text()
        self._refresh_overlays()

    def _fill_profile_checks(self, checked: list[int]) -> None:
        self.f_profiles.clear()
        for p in session().scalars(select(ExclusionProfile).order_by(ExclusionProfile.name)):
            li = QListWidgetItem(p.name + ("" if p.enabled else " (desligado)"))
            li.setData(Qt.ItemDataRole.UserRole, p.id)
            li.setFlags(li.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            li.setCheckState(Qt.CheckState.Checked if p.id in checked else Qt.CheckState.Unchecked)
            self.f_profiles.addItem(li)
        if not self.f_profiles.count():
            li = QListWidgetItem("Nenhum perfil cadastrado")
            li.setFlags(Qt.ItemFlag.NoItemFlags)
            self.f_profiles.addItem(li)

    def _days_text(self) -> str:
        return "".join("1" if b.isChecked() else "0" for b in self.f_days)

    def _update_sched_text(self) -> None:
        if self.current is None:
            return
        start, end = self.f_start.time().toString("HH:mm"), self.f_end.time().toString("HH:mm")
        text = counting.schedule_text(start, end, self._days_text())
        if counting.minutes(start) > counting.minutes(end):
            text += " Passa da meia-noite: o turno conta no dia em que começa."
        self.f_sched_text.setText(text)

    def _update_zone_text(self) -> None:
        n = len(counting_data.load_json(self.current.ignore_zones, [])) if self.current else 0
        self.f_zones.setText("Nenhuma zona ignorada." if not n else
                             f"{n} zona(s) ignorada(s) (tracejado cinza no vídeo).")

    def _drawn(self, purpose: str, points: list) -> None:
        ch = self._ch()
        if ch is None:
            return
        if purpose == "zone":
            if self.current is None:
                return
            zones = counting_data.load_json(self.current.ignore_zones, [])
            zones.append(points)
            self.current.ignore_zones = json.dumps(zones)
            session().commit()
            self.manager.sync()
            self._update_zone_text()
            return
        if purpose == "redraw" and self.current is not None:
            self.current.points = json.dumps(points[:2])
            counter = self.current
        else:
            n = len(ch.counters) + 1
            counter = PeopleCounter(channel_id=ch.id, points=json.dumps(points[:2]),
                                    name=f"Contagem {n}", mode="Entradas e saídas")
            session().add(counter)
        session().commit()
        self.manager.sync()
        self._reload_counters(counter.id)
        if not ch.counting_enabled:
            self.state.message.emit("Linha criada. Ligue a contagem nesta câmera para contar.")

    def _clear_zones(self) -> None:
        if self.current is None:
            return
        self.current.ignore_zones = "[]"
        session().commit()
        self.manager.sync()
        self._update_zone_text()
        self._refresh_overlays()

    def _save(self) -> None:
        c = self.current
        if c is None:
            return
        c.name = self.f_name.text().strip() or c.name
        c.entry_direction = self.f_entry.currentText()
        c.mode = self.f_mode.currentText()
        c.schedule_start = self.f_start.time().toString("HH:mm")
        c.schedule_end = self.f_end.time().toString("HH:mm")
        c.schedule_days = self._days_text()
        c.exclude_uniform = self.f_profiles_on.isChecked()
        ids = [self.f_profiles.item(i).data(Qt.ItemDataRole.UserRole)
               for i in range(self.f_profiles.count())
               if self.f_profiles.item(i).checkState() == Qt.CheckState.Checked]
        c.profile_ids = ",".join(str(i) for i in ids if i)
        c.dedupe_minutes = self.f_dedupe.value()
        c.min_height = self.f_min_h.value() / 100
        c.min_seconds = self.f_min_s.value()
        c.enabled = self.f_enabled.isChecked()
        session().commit()
        self.manager.sync()
        self._reload_counters(c.id)
        self._refresh_today()
        self.state.message.emit("Linha de contagem salva.")

    def _delete(self) -> None:
        if self.current is None:
            return
        if QMessageBox.question(self, "Excluir linha", f"Excluir \"{self.current.name}\" e todo o "
                                "histórico de contagem dela?") != QMessageBox.StandardButton.Yes:
            return
        for rec in session().scalars(select(CountRecord).where(
                CountRecord.counter_id == self.current.id)):
            session().delete(rec)
        session().delete(self.current)
        session().commit()
        self.current = None
        self.manager.sync()
        self._reload_counters()

    # --- hoje -------------------------------------------------------------------
    def _on_count(self, _counter_id: int) -> None:
        self._refresh_today()
        if self.views.currentIndex() == 2:
            self.report.refresh()

    def _refresh_today(self) -> None:
        ch = self._ch()
        ids = [c.id for c in ch.counters] if ch else []
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        rows = session().execute(
            select(CountRecord.direction, CountRecord.counted, CountRecord.reason,
                   func.count(CountRecord.id))
            .where(CountRecord.counter_id.in_(ids), CountRecord.created_at >= today)
            .group_by(CountRecord.direction, CountRecord.counted, CountRecord.reason)).all() \
            if ids else []
        ins = sum(n for d, ok, _r, n in rows if ok and d == counting.COUNT_IN)
        outs = sum(n for d, ok, _r, n in rows if ok and d == counting.COUNT_OUT)
        reasons: dict[str, int] = {}
        for _d, ok, r, n in rows:
            if not ok:
                reasons[r or "Outro"] = reasons.get(r or "Outro", 0) + n
        self.t_in.set_value(ins)
        self.t_out.set_value(outs)
        self.t_skip.set_value(sum(reasons.values()))
        self.t_reasons.setText("Não contados por motivo: " + ", ".join(
            f"{r.lower()} ({n})" for r, n in sorted(reasons.items(), key=lambda x: -x[1]))
            + "." if reasons else "")
        now = datetime.now()
        lines = []
        for c in (ch.counters if ch else []):
            on = counting.in_schedule(now, c.schedule_start, c.schedule_end, c.schedule_days)
            lines.append(f"{c.name}: {'contando agora' if on else 'fora do horário agora'}. "
                         + counting.schedule_text(c.schedule_start, c.schedule_end, c.schedule_days))
        self.t_sched.setText("\n".join(lines))

    def _open_report_for_channel(self) -> None:
        self.show_view(2)
        if self.current is not None:
            self.report.select_counter(self.current.id)

    # --- perfis no painel + modo teste ------------------------------------------
    def _reload_profile_list(self) -> None:
        while self.profile_rows.count():
            w = self.profile_rows.takeAt(0).widget()
            if w is not None:  # tira já da tela (o deleteLater só roda no laço de eventos)
                w.hide()
                w.setParent(None)
                w.deleteLater()
        profiles = list(session().scalars(select(ExclusionProfile).order_by(ExclusionProfile.name)))
        for p in profiles:
            self.profile_rows.addWidget(_ProfileRow(p, self._profile_changed))
        if not profiles:
            self.profile_rows.addWidget(_label(
                "Nenhum perfil ainda. Crie um em \"Editar perfis e fotos\" (ex.: Fardamento loja, "
                "Segurança, colete laranja).", "Muted", True))
        self.profile_rows.addStretch(1)

    def _profile_changed(self) -> None:
        self.manager.reload_profiles()

    def _set_test_mode(self, on: bool) -> None:
        if on:
            self.test_info.setText("Procurando pessoas na janela selecionada…")
            self.test_timer.start()
            self._test_tick()
        else:
            self.test_timer.stop()
            self.test_info.setText("")
            for ov in self._overlays.values():
                ov.labels, ov.banner = [], ""
                ov.update()

    def _test_tick(self) -> None:
        if self.test_worker is not None and self.test_worker.isRunning():
            return
        tile = self.selected_tile()
        frame = tile_frame(tile) if tile is not None else None
        if frame is None:
            self.test_info.setText("Selecione no mosaico a janela de uma câmera com vídeo.")
            return
        profiles = counting_data.load_profiles()
        cfg = counting_data.counter_config(self.current) if self.current is not None else None
        self.test_worker = Worker(test_frame, frame, profiles, cfg, parent=self)
        self.test_worker.done.connect(lambda labels, t=tile: self._show_test(t, labels))
        self.test_worker.failed.connect(lambda m: (self.test_info.setText(m),
                                                   self.test_mode.setChecked(False)))
        self.test_worker.start()

    def _show_test(self, tile, labels: list[dict]) -> None:
        if not self.test_mode.isChecked():
            return
        ov = self.overlay(tile)
        ov.labels = labels
        ov.banner = "Modo teste: nada é registrado"
        ov.update()
        excluded = sum(1 for lab in labels if lab["excluded"])
        self.test_info.setText(
            "Nenhuma pessoa no quadro agora." if not labels else
            f"{len(labels)} pessoa(s) no quadro: {len(labels) - excluded} contaria(m), "
            f"{excluded} não.")

    def shutdown(self) -> None:
        self.test_timer.stop()
        if self.test_worker is not None:
            self.test_worker.wait(3000)
        super().shutdown()


def _padded(w: QWidget) -> QWidget:
    host = QWidget()
    lay = QVBoxLayout(host)
    lay.setContentsMargins(20, 12, 20, 16)
    lay.addWidget(w)
    return host


class _ProfileRow(QFrame):
    """Perfil no painel lateral: ligar/desligar e rigor (ajuste rápido no modo teste)."""

    def __init__(self, profile: ExclusionProfile, on_change, parent=None):
        super().__init__(parent)
        self.setObjectName("Metric")
        self.profile_id = profile.id
        self.on_change = on_change
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(2)
        self.enabled = QCheckBox(profile.name)
        self.enabled.setChecked(profile.enabled)
        self.enabled.toggled.connect(lambda on: self._save(enabled=on))
        n = len(profile.samples)
        what = f"{n} foto(s)" if n else "sem fotos"
        if profile.color:
            what += f", cor {profile.color}"
        info = _label(f"{what}; precisa bater: {profile.require.lower()}", "Muted")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(int(round(profile.strictness * 100)))
        self.value = _label("", "Muted")
        self.slider.valueChanged.connect(lambda v: self._show(v))
        self.slider.sliderReleased.connect(lambda: self._save(strictness=self.slider.value() / 100))
        self.slider.valueChanged.connect(
            lambda v: None if self.slider.isSliderDown() else self._save(strictness=v / 100))
        self._show(self.slider.value())
        lay.addWidget(self.enabled)
        lay.addWidget(info)
        lay.addLayout(_hrow(_label("Rigor"), self.slider, self.value))

    def _show(self, v: int) -> None:
        self.value.setText(f"{v}%")

    def _save(self, **fields) -> None:
        p = session().get(ExclusionProfile, self.profile_id)
        if p is None:
            return
        for k, v in fields.items():
            setattr(p, k, v)
        session().commit()
        self.on_change()


# =============================================================================
# "Quem não contar": perfis com fotos, regra de cor e teste
# =============================================================================
class SwatchBar(QWidget):
    """Faixa com as cores dominantes de uma região da roupa, na proporção de cada uma."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items: list[tuple[str, float]] = []
        self.setFixedHeight(16)
        self.setMinimumWidth(120)

    def set_items(self, items) -> None:
        self.items = list(items)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        total = sum(w for _c, w in self.items) or 1.0
        x = r.left()
        for c, w in self.items:
            seg = QRectF(x, r.top(), r.width() * w / total, r.height())
            p.fillRect(seg, QColor(c))
            x += seg.width()
        p.setPen(QPen(QColor(255, 255, 255, 50), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 4, 4)
        p.end()


class PersonPickerDialog(QDialog):
    """Mostra o quadro da câmera com as pessoas detectadas; clique para escolher."""

    def __init__(self, frame: np.ndarray, boxes: list, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Escolher pessoa na imagem")
        self.frame = frame
        self.boxes = boxes
        self.chosen: set[int] = set()
        from .crop import to_qimage
        self.image = to_qimage(frame)
        self.view = _PickView(self)
        self.view.setMinimumSize(760, 430)
        self.ok = QPushButton("Adicionar ao perfil")
        self.ok.setObjectName("Primary")
        self.ok.setEnabled(False)
        self.ok.clicked.connect(self.accept)
        cancel = QPushButton("Cancelar")
        cancel.clicked.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(_label("Clique nas pessoas que usam esta roupa (pode escolher mais de uma). "
                             "Prefira pessoas inteiras, de frente ou de costas.", "Muted", True))
        lay.addWidget(self.view, 1)
        lay.addLayout(_hrow(None, cancel, self.ok))

    def toggle(self, i: int) -> None:
        self.chosen ^= {i}
        self.ok.setEnabled(bool(self.chosen))
        self.view.update()

    def selected_boxes(self) -> list:
        return [self.boxes[i] for i in sorted(self.chosen)]


class _PickView(QWidget):
    def __init__(self, dlg: PersonPickerDialog):
        super().__init__(dlg)
        self.dlg = dlg
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _rect(self) -> QRectF:
        size = self.dlg.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        r = QRectF(0, 0, size.width(), size.height())
        r.moveCenter(QRectF(self.rect()).center())
        return r

    def _box(self, box) -> QRectF:
        r = self._rect()
        s = r.width() / self.dlg.image.width()
        return QRectF(r.left() + box[0] * s, r.top() + box[1] * s, (box[2] - box[0]) * s,
                      (box[3] - box[1]) * s)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.VIDEO_BG))
        p.drawImage(self._rect(), self.dlg.image)
        for i, box in enumerate(self.dlg.boxes):
            on = i in self.dlg.chosen
            p.setPen(QPen(QColor(theme.ACCENT if on else theme.INFO), 3 if on else 2))
            p.drawRoundedRect(self._box(box), 4, 4)
        p.end()

    def mousePressEvent(self, event) -> None:
        pos = event.position()
        hits = [i for i, b in enumerate(self.dlg.boxes) if self._box(b).contains(pos)]
        if hits:  # a menor caixa sob o clique (pessoa da frente)
            self.dlg.toggle(min(hits, key=lambda i: self._box(self.dlg.boxes[i]).width()))


class ProfilesView(QWidget):
    """Cadastro dos perfis "Quem não contar"."""

    changed = Signal()

    def __init__(self, page: CountingPage, parent=None):
        super().__init__(parent)
        self.page = page
        self.current: ExclusionProfile | None = None

        self.list = QListWidget()
        self.list.setMinimumWidth(240)
        self.list.currentRowChanged.connect(lambda *_: self._select())
        new = QPushButton("+ Novo perfil")
        new.setObjectName("Primary")
        new.clicked.connect(lambda: self._new())
        left = QFrame()
        left.setObjectName("Card")
        ll = QVBoxLayout(left)
        ll.addWidget(_section("Perfis"))
        ll.addWidget(_label("Pessoas que combinam com um perfil ativo não são contadas.",
                            "Muted", True))
        ll.addWidget(self.list, 1)
        ll.addWidget(new)

        # detalhes
        self.f_name = QLineEdit()
        self.f_enabled = QCheckBox("Perfil ativo")
        self.f_require = QComboBox()
        self.f_require.addItems(list(counting.REQUIRE))
        self.f_strict = QSlider(Qt.Orientation.Horizontal)
        self.f_strict.setRange(0, 100)
        self.f_strict_text = _label("", "Muted")
        self.f_strict.valueChanged.connect(lambda v: self._strict_text(v))
        self.f_color = QComboBox()
        self.f_color.addItem("Nenhuma", "")
        for name in colors.PALETTE:
            pm = QPixmap(14, 14)
            pm.fill(QColor(colors.SWATCH[name]))
            self.f_color.addItem(QIcon(pm), name.capitalize(), name)
        self.f_color_region = QComboBox()
        self.f_color_region.addItems(list(counting.COLOR_REGIONS))
        self.f_cord = QComboBox()
        self.f_cord.addItem("Não usar", "")
        for name in appearance.CORD_COLORS:
            pm = QPixmap(14, 14)
            pm.fill(QColor(colors.SWATCH[name]))
            self.f_cord.addItem(QIcon(pm), name.capitalize(), name)
        form = QFormLayout()
        form.addRow("Nome", self.f_name)
        form.addRow("", self.f_enabled)
        form.addRow("O que precisa bater", self.f_require)
        form.addRow("Rigor", _hrow(self.f_strict, self.f_strict_text))
        form.addRow(_label("Rigor baixo pega roupas só parecidas (risco de não contar clientes); "
                           "rigor alto exige a mesma roupa (risco de contar funcionários).",
                           "Muted", True))
        form.addRow(_section("Peça de cor (sem foto)"))
        form.addRow("Cor", _hrow(self.f_color, self.f_color_region))
        form.addRow(_label("Ex.: colete laranja = cor laranja na roupa de cima. Vale junto com as "
                           "fotos: basta uma das duas combinar.", "Muted", True))
        form.addRow(_section("Cordão do crachá"))
        form.addRow("Cor do cordão", self.f_cord)
        form.addRow(_label("Com fotos ou cor: só deixa de contar quem tem a roupa E o cordão (cliente "
                           "de roupa parecida continua contando). Sem fotos: basta o cordão. A "
                           "câmera passa a ser analisada pela imagem principal (o cordão é fino).",
                           "Muted", True))

        self.photos = QListWidget()
        self.photos.setViewMode(QListWidget.ViewMode.IconMode)
        self.photos.setIconSize(QSize(96, 128))
        self.photos.setSpacing(8)
        self.photos.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.photos.setMovement(QListWidget.Movement.Static)
        self.photos.setMinimumHeight(170)
        self.photos.currentRowChanged.connect(lambda *_: self._photo_details())
        add = QPushButton("+ Enviar fotos")
        add.clicked.connect(lambda: self._add_files())
        pick = QPushButton("Escolher pessoa na câmera")
        pick.setToolTip("Usa a imagem atual da janela selecionada no mosaico (aba Câmeras).")
        pick.clicked.connect(lambda: self._pick_from_camera())
        remove = QPushButton("Remover foto")
        remove.clicked.connect(lambda: self._remove_photo())
        self.sw_up = SwatchBar()
        self.sw_low = SwatchBar()
        self.desc_up = _label("", "Muted")
        self.desc_low = _label("", "Muted")
        desc = QGridLayout()
        desc.addWidget(_label("Roupa de cima"), 0, 0)
        desc.addWidget(self.sw_up, 0, 1)
        desc.addWidget(self.desc_up, 0, 2)
        desc.addWidget(_label("Roupa de baixo"), 1, 0)
        desc.addWidget(self.sw_low, 1, 1)
        desc.addWidget(self.desc_low, 1, 2)
        desc.setColumnStretch(1, 1)

        self.test_result = _label("", "Muted", True)
        test = QPushButton("Testar com as fotos do perfil")
        test.clicked.connect(lambda: self.run_self_test())
        delete = QPushButton("Excluir perfil")
        delete.setObjectName("Danger")
        delete.clicked.connect(lambda: self._delete())
        save = QPushButton("Salvar perfil")
        save.setObjectName("Primary")
        save.clicked.connect(lambda: self._save())

        right = QFrame()
        right.setObjectName("Card")
        rl = QVBoxLayout(right)
        rl.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(24)
        fbox = QVBoxLayout()
        fbox.addWidget(_section("Perfil"))
        fbox.addLayout(form)
        fbox.addStretch(1)
        pbox = QVBoxLayout()
        pbox.addWidget(_section("Fotos de exemplo"))
        pbox.addWidget(_label("Várias fotos ajudam: de frente, de costas, com luz diferente. "
                              "A roupa de cima e a de baixo são analisadas separadas.", "Muted", True))
        pbox.addWidget(self.photos, 1)
        pbox.addLayout(_hrow(add, pick, None, remove))
        pbox.addLayout(desc)
        top.addLayout(fbox, 5)
        top.addLayout(pbox, 6)
        rl.addLayout(top, 1)
        rl.addWidget(self.test_result)
        rl.addLayout(_hrow(test, None, delete, save))
        self.detail = right
        self.detail_widgets = [self.f_name, self.f_enabled, self.f_require, self.f_strict,
                               self.f_color, self.f_color_region, self.f_cord, add, pick, remove,
                               test, delete, save]

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        lay.addWidget(left, 1)
        lay.addWidget(right, 3)
        self.reload()

    def _strict_text(self, v: int) -> None:
        self.f_strict_text.setText(f"{v}% (nota mínima {counting.threshold(v / 100):.0%})")

    def reload(self, select_id=None) -> None:
        if select_id is None and self.current is not None:
            select_id = self.current.id
        self.list.blockSignals(True)
        self.list.clear()
        for p in session().scalars(select(ExclusionProfile).order_by(ExclusionProfile.name)):
            n = len(p.samples)
            li = QListWidgetItem(f"{'●' if p.enabled else '○'} {p.name}\n"
                                 f"   {n} foto(s)" + (f", cor {p.color}" if p.color else "")
                                 + (f", cordão {p.cord_color}" if p.cord_color else ""))
            li.setData(Qt.ItemDataRole.UserRole, p.id)
            self.list.addItem(li)
            if p.id == select_id:
                self.list.setCurrentItem(li)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        self._select()

    def _select(self) -> None:
        li = self.list.currentItem()
        self.current = session().get(ExclusionProfile, li.data(Qt.ItemDataRole.UserRole)) if li else None
        p = self.current
        for w in self.detail_widgets:
            w.setEnabled(p is not None)
        self.test_result.setText("" if p else "Crie um perfil para quem não deve ser contado, por "
                                 "exemplo \"Fardamento loja\" ou \"Segurança\".")
        if p is None:
            self.photos.clear()
            self.f_name.clear()
            return
        self.f_name.setText(p.name)
        self.f_enabled.setChecked(p.enabled)
        self.f_require.setCurrentText(p.require)
        self.f_strict.setValue(int(round(p.strictness * 100)))
        self._strict_text(self.f_strict.value())
        i = self.f_color.findData(p.color or "")
        self.f_color.setCurrentIndex(max(0, i))
        self.f_color_region.setCurrentText(p.color_region or "Roupa de cima")
        self.f_cord.setCurrentIndex(max(0, self.f_cord.findData(p.cord_color or "")))
        self._reload_photos()

    def _reload_photos(self) -> None:
        self.photos.clear()
        p = self.current
        for s in (p.samples if p else []):
            desc = appearance.from_bytes(s.descriptor) or {}
            item = QListWidgetItem({"upper": "Só cima", "lower": "Só baixo"}.get(s.part, "Pessoa"))
            pm = pixmap_from_file(s.image_path, 96, 128)
            if pm:
                item.setIcon(QIcon(pm))
            item.setToolTip(appearance.summary(desc) or "Sem roupa reconhecida")
            item.setData(Qt.ItemDataRole.UserRole, s.id)
            self.photos.addItem(item)
        if self.photos.count():
            self.photos.setCurrentRow(0)
        self._photo_details()

    def _photo_details(self) -> None:
        item = self.photos.currentItem()
        s = session().get(ExclusionSample, item.data(Qt.ItemDataRole.UserRole)) if item else None
        desc = appearance.from_bytes(s.descriptor) if s else None
        for key, bar, lab in (("upper", self.sw_up, self.desc_up), ("lower", self.sw_low, self.desc_low)):
            reg = (desc or {}).get(key)
            bar.set_items(appearance.swatches(reg))
            if reg:
                name = colors.PALETTE[int(np.argmax(reg["pal"]))]
                lab.setText(f"{name}, {appearance.pattern(reg.get('tex'))}")
            else:
                lab.setText("—")

    def _new(self) -> None:
        n = session().scalar(select(func.count(ExclusionProfile.id))) + 1
        p = ExclusionProfile(name="Fardamento loja" if n == 1 else f"Perfil {n}")
        session().add(p)
        session().commit()
        self.reload(p.id)
        self._changed()
        self.f_name.setFocus()
        self.f_name.selectAll()

    def _save(self) -> None:
        p = self.current
        if p is None:
            return
        p.name = self.f_name.text().strip() or p.name
        p.enabled = self.f_enabled.isChecked()
        p.require = self.f_require.currentText()
        p.strictness = self.f_strict.value() / 100
        p.color = self.f_color.currentData() or ""
        p.color_region = self.f_color_region.currentText()
        p.cord_color = self.f_cord.currentData() or ""
        session().commit()
        self.reload(p.id)
        self._changed()
        self.page.state.message.emit("Perfil salvo.")

    def _delete(self) -> None:
        p = self.current
        if p is None:
            return
        if QMessageBox.question(self, "Excluir perfil", f"Excluir o perfil \"{p.name}\" e as fotos "
                                "dele?") != QMessageBox.StandardButton.Yes:
            return
        session().delete(p)
        session().commit()
        self.current = None
        self.reload()
        self._changed()

    def _changed(self) -> None:
        self.page.manager.reload_profiles()
        self.page._reload_profile_list()
        self.changed.emit()

    # fotos
    def _region_for_piece(self) -> str:
        return "lower" if self.f_require.currentText() == "Só a roupa de baixo" else "upper"

    def add_image(self, img: np.ndarray, box=None, part: str | None = None) -> ExclusionSample | None:
        """Guarda uma foto de exemplo. box = pessoa na imagem; part = só uma peça de roupa."""
        from .crop import write_jpg
        p = self.current
        if p is None or img is None:
            return None
        if box is not None:
            # descreve na imagem inteira: o chão em volta da pessoa é descontado
            desc = appearance.describe(img, box, part)
            x1, y1, x2, y2 = (int(v) for v in box)
            img = img[max(0, y1):y2, max(0, x1):x2]
        else:
            desc = appearance.describe(img, None, part)
        folder = FACES_DIR / "perfis"
        folder.mkdir(parents=True, exist_ok=True)
        dst = folder / f"perfil_{p.id}_{datetime.now():%Y%m%d_%H%M%S_%f}.jpg"
        write_jpg(img, dst)
        s = ExclusionSample(image_path=str(dst), part=part or "",
                            descriptor=appearance.to_bytes(desc))
        p.samples.append(s)
        session().commit()
        return s

    def _detect_people(self, img: np.ndarray) -> list | None:
        """Caixas das pessoas (maiores primeiro), ou None se o modelo não estiver instalado."""
        try:
            from ..ai import objects
            dets = objects.shared().detect(img, {objects.PERSON})
        except FileNotFoundError:
            return None
        return [d.box for d in sorted(dets, key=lambda d: -(d.box[2] - d.box[0]) * (d.box[3] - d.box[1]))]

    def _add_files(self) -> None:
        from .crop import pick_and_crop
        if self.current is None:
            return
        files = pick_and_crop(self, "Foto de exemplo",
                              "Deixe no recorte a pessoa inteira com a roupa (ou só a peça de "
                              "roupa) e clique em Concluir.", multiple=True)
        added = 0
        for img in files:
            people = self._detect_people(img) or []
            h, w = img.shape[:2]
            if people:
                self.add_image(img, people[0])
            elif h > 1.4 * w:  # recorte em pé: a própria imagem é a pessoa
                self.add_image(img)
            else:  # só a peça de roupa
                self.add_image(img, None, self._region_for_piece())
            added += 1
        if added:
            self._after_photos(f"{added} foto(s) adicionada(s) ao perfil.")

    def _pick_from_camera(self) -> None:
        if self.current is None:
            return
        tile = self.page.selected_tile()
        frame = tile_frame(tile) if tile is not None else None
        if frame is None:
            QMessageBox.information(self, "Escolher pessoa", "Abra a câmera na aba Câmeras e clique "
                                    "na janela dela. A imagem atual dela é usada aqui.")
            return
        self.setCursor(Qt.CursorShape.WaitCursor)
        try:
            people = self._detect_people(frame)
        finally:
            self.unsetCursor()
        if people is None:  # sem o modelo: recorte manual
            from .crop import crop_image
            img = crop_image(frame, "Recortar pessoa", "Deixe no recorte só a pessoa com a roupa.", self)
            if img is not None:
                self.add_image(img)
                self._after_photos("Foto adicionada ao perfil.")
            return
        if not people:
            QMessageBox.information(self, "Escolher pessoa", "Nenhuma pessoa encontrada na imagem "
                                    "atual. Tente quando alguém estiver passando.")
            return
        dlg = PersonPickerDialog(frame, people, self)
        if dlg.exec():
            boxes = dlg.selected_boxes()
            for box in boxes:
                self.add_image(frame, box)
            self._after_photos(f"{len(boxes)} pessoa(s) adicionada(s) ao perfil.")

    def _remove_photo(self) -> None:
        item = self.photos.currentItem()
        if item is None:
            return
        s = session().get(ExclusionSample, item.data(Qt.ItemDataRole.UserRole))
        if s is not None:
            session().delete(s)
            session().commit()
        self._after_photos("")

    def _after_photos(self, msg: str) -> None:
        self.reload(self.current.id if self.current else None)
        self._changed()
        if msg:
            self.page.state.message.emit(msg)
        self.run_self_test()

    def run_self_test(self) -> tuple[int, int]:
        """Cada foto contra as outras do perfil, com o rigor que está na tela."""
        p = self.current
        if p is None:
            return 0, 0
        model = counting_data.profile_model(p)
        model.strictness = self.f_strict.value() / 100
        model.require = counting.REQUIRE.get(self.f_require.currentText(), "both")
        model.color = self.f_color.currentData() or ""
        model.color_region = counting.COLOR_REGIONS.get(self.f_color_region.currentText(), "upper")
        hits, total, scores = counting.self_test(model)
        if total == 0:
            self.test_result.setText("Adicione pelo menos 2 fotos (ou uma cor) para testar: cada "
                                     "foto é comparada com as outras.")
        else:
            pct = hits / total
            verdict = ("bom" if pct >= 0.8 else "razoável, adicione mais fotos ou baixe o rigor"
                       if pct >= 0.5 else "fraco: as fotos são muito diferentes entre si ou o "
                       "rigor está alto")
            notes = ", ".join(f"{s:.0%}" for s in scores)
            self.test_result.setText(
                f"Teste com as próprias fotos: {hits} de {total} reconhecida(s) ({pct:.0%}), "
                f"{verdict}. Notas: {notes}. Nota mínima com este rigor: "
                f"{counting.threshold(model.strictness):.0%}.")
        return hits, total


# =============================================================================
# Relatório por hora
# =============================================================================
class HourlyChart(QWidget):
    """Barras de entradas e saídas por hora, com a comparação como traço sobre cada barra."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows: list[dict] = []
        self.setMinimumHeight(230)

    def set_rows(self, rows: list[dict]) -> None:
        self.rows = list(rows)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        left, bottom, top_pad = 34, 24, 26
        plot_h = h - bottom - top_pad
        f = self.font()
        f.setPixelSize(11)
        p.setFont(f)
        if not self.rows:
            p.setPen(QColor(theme.MUTED))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Sem horas no horário escolhido.")
            p.end()
            return
        top = max([max(r["entries"], r["exits"], r["prev_entries"]) for r in self.rows] + [1])
        step = max(1, int(np.ceil(top / 4)))
        top = step * 4
        # grade
        for i in range(5):
            y = top_pad + plot_h - plot_h * i / 4
            p.setPen(QPen(QColor(255, 255, 255, 18), 1))
            p.drawLine(left, int(y), w - 8, int(y))
            p.setPen(QColor(theme.FAINT))
            p.drawText(QRectF(0, y - 8, left - 6, 16),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(step * i))
        slot = (w - left - 8) / len(self.rows)
        bw = max(3.0, min(18.0, slot * 0.32))
        every = max(1, int(np.ceil(28 / slot)))
        for i, r in enumerate(self.rows):
            x0 = left + i * slot + slot / 2
            for k, (key, color) in enumerate((("entries", theme.ACCENT), ("exits", theme.INFO))):
                v = r[key]
                bh = plot_h * v / top
                rect = QRectF(x0 - bw - 1 + k * (bw + 2), top_pad + plot_h - bh, bw, bh)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(color))
                p.drawRoundedRect(rect, 2, 2)
            pv = r["prev_entries"]
            if pv:
                y = top_pad + plot_h - plot_h * pv / top
                p.setPen(QPen(QColor(theme.TEXT_2), 2))
                p.drawLine(QPointF(x0 - bw - 3, y), QPointF(x0 + 1, y))
            if i % every == 0:
                p.setPen(QColor(theme.MUTED))
                p.drawText(QRectF(x0 - slot, h - bottom + 4, slot * 2, 16),
                           Qt.AlignmentFlag.AlignHCenter, f"{r['hour']:02d}h")
        # legenda
        x = left
        for text, color, line in (("Entradas", theme.ACCENT, False), ("Saídas", theme.INFO, False),
                                  ("Entradas na comparação", theme.TEXT_2, True)):
            if line:
                p.setPen(QPen(QColor(color), 2))
                p.drawLine(x, 11, x + 12, 11)
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(color))
                p.drawRoundedRect(QRectF(x, 5, 12, 12), 3, 3)
            p.setPen(QColor(theme.TEXT_2))
            p.drawText(x + 18, 15, text)
            x += 26 + p.fontMetrics().horizontalAdvance(text) + 14
        p.end()


# Antigo nome do gráfico (24 barras de entradas): continua disponível.
class HourChart(HourlyChart):
    def set_values(self, values) -> None:
        self.set_rows([{"hour": h, "entries": v, "exits": 0, "prev_entries": 0}
                       for h, v in enumerate(values)])


PERIODS = ["Hoje", "Ontem", "Escolher dia", "Últimos 7 dias", "Escolher período"]
# Cabeçalho curto da tabela na tela (a exportação usa o nome completo).
TABLE_HEAD = ["Hora", "Entradas", "Saídas", "Não\ncontados", "Entradas\nantes",
              "Saídas\nantes", "Variação"]


class HourlyView(QWidget):
    """Contagem por hora: tabela, gráfico, comparação e exportação."""

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.rep: counting_data.HourlyReport | None = None
        self.counter = QComboBox()
        self.counter.setMinimumWidth(220)
        self.counter.currentIndexChanged.connect(lambda *_: self.refresh())
        self.period = QComboBox()
        self.period.addItems(PERIODS)
        self.period.currentIndexChanged.connect(lambda *_: self._period_changed())
        self.d_start = QDateEdit(QDate.currentDate())
        self.d_end = QDateEdit(QDate.currentDate())
        for d in (self.d_start, self.d_end):
            d.setCalendarPopup(True)
            d.setDisplayFormat("dd/MM/yyyy")
            d.dateChanged.connect(lambda *_: self.refresh())
        self.lbl_until = _label("até")
        self.compare = QComboBox()
        self.compare.addItems(counting_data.COMPARES)
        self.compare.currentIndexChanged.connect(lambda *_: self.refresh())
        csv_b = QPushButton("Exportar CSV")
        csv_b.clicked.connect(lambda: self.export("csv"))
        xlsx_b = QPushButton("Exportar Excel")
        xlsx_b.clicked.connect(lambda: self.export("xlsx"))

        bar = QHBoxLayout()
        bar.setSpacing(8)
        for wdg in (_label("Contador"), self.counter, _label("Período"), self.period, self.d_start,
                    self.lbl_until, self.d_end, _label("Comparar com"), self.compare):
            bar.addWidget(wdg)
        bar.addStretch(1)
        bar.addWidget(csv_b)
        bar.addWidget(xlsx_b)

        self.c_in = StatCard("Entradas", "ValueOk", theme.Icon.PEOPLE, theme.OK)
        self.c_out = StatCard("Saídas", "CardValue", theme.Icon.PEOPLE, theme.INFO)
        self.c_inside = StatCard("Estimativa no local", "CardValue", theme.Icon.HOME, theme.TEXT_2)
        self.c_skip = StatCard("Não contados", "CardValue", theme.Icon.FILTER, COLOR_EXCLUDED)
        cards = QHBoxLayout()
        cards.setSpacing(12)
        for c in (self.c_in, self.c_out, self.c_inside, self.c_skip):
            cards.addWidget(c, 1)
        self.compare_text = _label("", "Muted", True)
        self.reasons_text = _label("", "Muted", True)

        self.chart = HourlyChart()
        chart_card = QFrame()
        chart_card.setObjectName("Card")
        cl = QVBoxLayout(chart_card)
        self.chart_title = _section("Entradas e saídas por hora")
        cl.addWidget(self.chart_title)
        cl.addWidget(self.chart, 1)

        self.table = QTableWidget(0, 7)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumWidth(520)
        table_card = QFrame()
        table_card.setObjectName("Card")
        tl = QVBoxLayout(table_card)
        tl.addWidget(_section("Tabela por hora"))
        tl.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        bottom.addWidget(chart_card, 5)
        bottom.addWidget(table_card, 6)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        lay.addLayout(bar)
        lay.addLayout(cards)
        lay.addWidget(self.compare_text)
        lay.addWidget(self.reasons_text)
        lay.addLayout(bottom, 1)
        self.reload_counters()
        self._period_changed()

    def reload_counters(self) -> None:
        current = self.counter.currentData()
        self.counter.blockSignals(True)
        self.counter.clear()
        self.counter.addItem("Todos os contadores", None)
        for c in session().scalars(select(PeopleCounter).order_by(PeopleCounter.name)):
            ch = c.channel
            self.counter.addItem(f"{c.name} ({ch.name})" if ch else c.name, c.id)
        idx = self.counter.findData(current)
        self.counter.setCurrentIndex(idx if idx >= 0 else 0)
        self.counter.blockSignals(False)

    def select_counter(self, counter_id: int) -> None:
        self.reload_counters()
        idx = self.counter.findData(counter_id)
        if idx >= 0:
            self.counter.setCurrentIndex(idx)

    def _period_changed(self) -> None:
        name = self.period.currentText()
        self.d_start.setVisible(name in ("Escolher dia", "Escolher período"))
        both = name == "Escolher período"
        self.d_end.setVisible(both)
        self.lbl_until.setVisible(both)
        self.refresh()

    def dates(self) -> tuple[date, date]:
        today = date.today()
        name = self.period.currentText()
        if name == "Hoje":
            return today, today
        if name == "Ontem":
            return today - timedelta(days=1), today - timedelta(days=1)
        if name == "Últimos 7 dias":
            return today - timedelta(days=6), today
        start = self.d_start.date().toPython()
        if name == "Escolher dia":
            return start, start
        return start, self.d_end.date().toPython()

    def refresh(self) -> None:
        start, end = self.dates()
        cid = self.counter.currentData()
        rep = counting_data.hourly_report([cid] if cid else None, start, end,
                                          self.compare.currentText())
        self.rep = rep
        t, pv = rep.totals, rep.prev_totals
        self.c_in.set_value(t["entries"])
        self.c_out.set_value(t["exits"])
        self.c_inside.set_value(max(0, t["entries"] - t["exits"]) if t["exits"] else "—")
        self.c_skip.set_value(t["excluded"])
        diff = t["entries"] - pv["entries"]
        if pv["entries"]:
            trend = f"{diff:+d} entradas ({diff / pv['entries']:+.0%})"
        else:
            trend = "sem entradas para comparar" if not t["entries"] else f"{diff:+d} entradas"
        self.compare_text.setText(
            f"{rep.period}, horas dentro do horário de contagem. Comparação com {rep.prev_period}: "
            f"{pv['entries']} entradas e {pv['exits']} saídas, {trend}.")
        self.reasons_text.setText(("Não contados: " + ", ".join(
            f"{r.lower()} ({n})" for r, n in sorted(rep.reasons.items(), key=lambda x: -x[1])) + ".")
            if rep.reasons else "")
        self.chart.set_rows(rep.rows)
        head, rows = counting_data.table_rows(rep)
        self.table.setColumnCount(len(head))
        self.table.setHorizontalHeaderLabels(TABLE_HEAD)
        for j, full in enumerate(head):
            self.table.horizontalHeaderItem(j).setToolTip(full)
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, v in enumerate(row):
                item = QTableWidgetItem(str(v))
                if j:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if row[0] == "Total":
                    f = item.font()
                    f.setBold(True)
                    item.setFont(f)
                self.table.setItem(i, j, item)

    def export(self, kind: str, path: str | None = None) -> Path | None:
        """Exporta a tabela por hora. Só números (sem imagens): não pede a supervisão."""
        if self.rep is None:
            self.refresh()
        rep = self.rep
        if path is None:
            EXPORT_DIR.mkdir(parents=True, exist_ok=True)
            default = EXPORT_DIR / f"contagem_por_hora_{rep.start:%Y%m%d}" \
                f"{'' if rep.start == rep.end else f'_{rep.end:%Y%m%d}'}.{kind}"
            flt = "Planilha CSV (*.csv)" if kind == "csv" else "Planilha do Excel (*.xlsx)"
            path, _ = QFileDialog.getSaveFileName(self, "Exportar contagem por hora", str(default), flt)
            if not path:
                return None
        out = (counting_data.export_csv if kind == "csv" else counting_data.export_xlsx)(rep, path)
        from ..core import auth
        auth.audit("Exportou contagem por hora", f"{rep.counters}, {rep.period}: {out}")
        return out
