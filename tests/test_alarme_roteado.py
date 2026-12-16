"""Alarme no lugar certo: cada tipo pisca só no mosaico da sua função, a aba da função pulsa,
o aviso diz qual alarme é, contagem não gera alarme e desligar a função para a análise."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox
from sqlalchemy import func, select

from ppsecurity.core import db
from ppsecurity.ui import theme
from ppsecurity.ui.alarm_bus import (
    K_FACE, K_OFFLINE, K_PERIMETER, K_PLATE, alarm_bus, kind_of_event,
)
from ppsecurity.ui.live import LivePage, tile_ticker
from ppsecurity.ui.mosaic import CameraMosaic
from ppsecurity.ui.widgets import AppState
from ppsecurity.ui.workspace import pulse_clock


def _make_video(path: Path) -> None:
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (320, 180))
    for i in range(10):
        out.write(np.full((180, 320, 3), 40 + i, np.uint8))
    out.release()


class FakeAnalyzer:
    """Fica no lugar da thread de análise: guarda o job e deixa o teste emitir resultados."""

    instances: list["FakeAnalyzer"] = []

    def __init__(self, job, ctx, emit):
        self.job, self.ctx, self.emit = job, ctx, emit
        self.stopped = False
        FakeAnalyzer.instances.append(self)

    def start(self):
        pass

    def stop(self):
        self.stopped = True

    def join(self, timeout=None):
        pass


def _count(model) -> int:
    return db.session().scalar(select(func.count()).select_from(model)) or 0


class AlarmeRoteadoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "roteado.db")
        video = cls.tmp / "v.avi"
        _make_video(video)
        dev = db.Device(name="NVR", host=str(video), protocol=db.PROTO_FILE, online=True)
        dev.set_channel_count(3)
        db.session().add(dev)
        db.session().commit()
        cls.dev_id = dev.id
        cls.ch1, cls.ch2, cls.ch3 = [c.id for c in dev.channels]
        cls.img = cv2.imencode(".jpg", np.full((40, 40, 3), 90, np.uint8))[1].tobytes()

    def setUp(self):
        alarm_bus().reset()
        self.sound = mock.patch("ppsecurity.analytics.alarm.winsound")
        self.sound.start()
        self.addCleanup(self.sound.stop)
        self.addCleanup(alarm_bus().reset)

    def _process(self, ms: int = 50) -> None:
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def _event(self, kind, channel=None, priority="Alta", title="Teste", detail="") -> db.Event:
        ev = db.Event(kind=kind, priority=priority, channel_id=channel, title=title, detail=detail,
                      created_at=datetime(2026, 11, 13, 14, 3, 22))
        db.session().add(ev)
        db.session().commit()
        return ev

    def _window(self):
        from ppsecurity.ui.main_window import MainWindow
        win = MainWindow()
        win.resize(1400, 860)
        win.show()
        self.addCleanup(lambda: (win.alarms.dismiss_all(), win.close()))
        self._process(50)
        return win

    # --- 1. cada alarme no seu lugar ---------------------------------------------------
    def test_facial_pisca_so_no_mosaico_do_facial(self):
        from ppsecurity.ui.main_window import MainWindow
        state = AppState()
        facial = CameraMosaic(state, alarm_kinds={K_FACE})
        perimeter = CameraMosaic(state, alarm_kinds={K_PERIMETER})
        counting = CameraMosaic(state)       # contagem: nunca pisca
        live = LivePage(state)
        for w in (facial, perimeter, counting, live):
            self.addCleanup(w.shutdown)
            w.grid.open_channels([self.ch1])
        tile = {name: w.grid.tiles[0] for name, w in
                (("facial", facial), ("perimetro", perimeter), ("contagem", counting), ("live", live))}
        fake_win = mock.MagicMock()

        MainWindow._on_new_event(fake_win, self._event(db.EV_FACE, self.ch1).id)
        self.assertTrue(tile["facial"].alarming)
        self.assertTrue(tile["facial"].alarm_border_visible)  # acende na hora
        tile_ticker().tick_blink()
        tile_ticker().tick_blink()
        for name in ("perimetro", "contagem", "live"):
            self.assertFalse(tile[name].alarming, f"{name} não pisca com alarme facial")
            self.assertFalse(tile[name].alarm_border_visible)
        self.assertTrue(alarm_bus().sound_on(), "o som toca em qualquer tela")
        fake_win._pulse.assert_called_once_with(K_FACE)
        fake_win.alarms.show.assert_called_once()

        # Perímetro na mesma câmera: só o mosaico do perímetro.
        MainWindow._on_new_event(fake_win, self._event(db.EV_ZONE, self.ch1).id)
        self.assertTrue(tile["perimetro"].alarming)
        self.assertFalse(tile["contagem"].alarming)
        self.assertFalse(tile["live"].alarming)
        # Clicar na câmera do facial reconhece só o alarme facial.
        QTest.mouseClick(tile["facial"], Qt.MouseButton.LeftButton)
        self.assertFalse(tile["facial"].alarming)
        self.assertTrue(tile["perimetro"].alarming)
        self.assertEqual(alarm_bus().kinds_of(self.ch1), {K_PERIMETER})
        # "Desligar alarme sonoro" continua parando o som.
        alarm_bus().silence()
        self.assertFalse(alarm_bus().sound_on())

        # Dispositivo offline: só som (e aviso), nenhuma câmera pisca.
        alarm_bus().reset()
        MainWindow._on_new_event(fake_win, self._event(db.EV_OFFLINE, None, "Média").id)
        self.assertEqual(alarm_bus().active_channels(), set())
        self.assertTrue(alarm_bus().sound_on())

    def test_tipo_do_alarme_pelo_evento(self):
        self.assertEqual(kind_of_event(db.EV_FACE), K_FACE)
        self.assertEqual(kind_of_event(db.EV_PLATE), K_PLATE)
        self.assertEqual(kind_of_event(db.EV_LINE), K_PERIMETER)
        self.assertEqual(kind_of_event(db.EV_ZONE), K_PERIMETER)
        self.assertEqual(kind_of_event(db.EV_OFFLINE), K_OFFLINE)

    # --- 2. aba que pulsa --------------------------------------------------------------
    def test_aba_da_funcao_pulsa_e_para(self):
        win = self._window()
        win.open_page("faces")
        win.open_page("plates")
        win.focus_page(win.home)
        ws = win.workspace
        self.assertFalse(ws.is_alerting(win.faces))

        win._on_new_event(self._event(db.EV_FACE, self.ch1).id)
        self.assertTrue(ws.is_alerting(win.faces))
        self.assertFalse(ws.is_alerting(win.plates))
        self.assertTrue(pulse_clock().running)
        # Abrir a aba para o pulso.
        win.focus_page(win.faces)
        self.assertFalse(ws.is_alerting(win.faces))
        self.assertFalse(pulse_clock().running)

        # Clicar na câmera que pisca (reconhecer) também para.
        win.focus_page(win.home)
        win._on_new_event(self._event(db.EV_PLATE, self.ch2).id)
        self.assertTrue(ws.is_alerting(win.plates))
        mosaic = win.plates.mosaic
        mosaic.open_channels([self.ch2])
        tile = next(t for t in mosaic.grid.tiles if t.channel_id == self.ch2)
        self.assertTrue(tile.alarming)
        QTest.mouseClick(tile, Qt.MouseButton.LeftButton)
        self.assertFalse(ws.is_alerting(win.plates))

        # Aba numa janela solta: a aba de lá pulsa.
        from PySide6.QtCore import QPoint
        win.detach_page(win.faces, QPoint(300, 300))
        win.floating[0].workspace.add_page(win.events, select=True)
        win.focus_page(win.home)
        win._on_new_event(self._event(db.EV_FACE, self.ch1).id)
        self.assertTrue(win.floating[0].workspace.is_alerting(win.faces))

    def test_funcao_fechada_pulsa_o_inicio_e_o_atalho(self):
        win = self._window()
        self.assertIsNone(win.workspace_of(win.perimeter))
        win._on_new_event(self._event(db.EV_LINE, self.ch3, title="Cerca: Pessoa").id)
        self.assertTrue(win.workspace.is_alerting(win.home))
        self.assertTrue(win._home_glows["perimeter"].active)
        # Clique no aviso: abre o perímetro com a câmera selecionada; o pulso para.
        toast = win.alarms.toasts[-1]
        self.assertEqual(toast.kind_label.text(), "Perímetro")
        toast.open_target()
        self._process(30)
        self.assertIs(win.workspace.current(), win.perimeter)
        self.assertEqual(win.perimeter.grid.selected.channel_id, self.ch3)
        self.assertFalse(win.workspace.is_alerting(win.home))
        self.assertFalse(win._home_glows["perimeter"].active)

    # --- 3. aviso na tela ---------------------------------------------------------------
    def test_aviso_diz_qual_alarme_e_abre_a_funcao(self):
        win = self._window()
        cases = [
            (db.EV_FACE, "Reconhecimento facial", "faces", "Ana — Lista de bloqueio"),
            (db.EV_PLATE, "Placa", "plates", "ABC1D23 — Lista negra"),
            (db.EV_ZONE, "Perímetro", "perimeter", "Fundos: Pessoa"),
        ]
        for kind, title, key, text in cases:
            ev = self._event(kind, self.ch1, priority="Média", title=text, detail="detalhe")
            win._on_new_event(ev.id)
            toast = win.alarms.toasts[-1]
            self.assertEqual(toast.event_id, ev.id)
            self.assertEqual(toast.kind_label.text(), title)
            self.assertEqual(toast.title.text(), text)
            self.assertIn("às 14:03:22", toast.meta.text())
            self.assertIn(db.session().get(db.Channel, self.ch1).name, toast.meta.text())
            self.assertTrue(toast.timer.isActive(), "prioridade média some sozinho")
            self.assertEqual(toast.timer.interval(), 10_000)
            QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
            self._process(30)
            page = win.singletons[key]
            self.assertIs(win.workspace.current(), page)
            self.assertIn(self.ch1, page.mosaic.channel_ids())
        # Alta prioridade fica até dispensar; vários se empilham no canto superior direito.
        a = win.alarms.show(self._event(db.EV_FACE, self.ch1, "Alta"), win)
        b = win.alarms.show(self._event(db.EV_PLATE, self.ch2, "Média"), win)
        self.assertTrue(a.sticky)
        self.assertFalse(a.timer.isActive())
        self.assertGreaterEqual(a.y(), b.y() + b.height())
        self.assertLess(b.y(), win.geometry().top() + 120)

        # Dispositivo offline: aviso com o título certo.
        dev = db.session().get(db.Device, self.dev_id)
        dev.online, dev.offline_reason = True, ""
        db.session().commit()
        blinking = alarm_bus().active_channels()
        win._on_health(self.dev_id, False, "sem resposta")
        toast = win.alarms.toasts[-1]
        self.assertEqual(toast.kind_label.text(), "Dispositivo offline")
        self.assertEqual(alarm_bus().active_channels(), blinking, "offline não pisca câmera")

    # --- 4. contagem não é alarme -----------------------------------------------------
    def test_contagem_nao_gera_evento_nem_som(self):
        from ppsecurity.analytics.manager import AnalyticsManager
        from ppsecurity.ui.rules_pages import CountingPage
        counter = db.PeopleCounter(channel_id=self.ch1, name="Porta", points="[[0,0.5],[1,0.5]]")
        db.session().add(counter)
        db.session().commit()
        mgr = AnalyticsManager()
        self.addCleanup(mgr.stop_all)
        events = []
        mgr.event_created.connect(events.append)
        before = _count(db.Event)
        for direction in ("Entrada", "Saída", "Entrada"):
            mgr._handle({"type": "count", "counter_id": counter.id, "channel_id": self.ch1,
                         "direction": direction, "counted": True, "reason": "", "time": datetime.now()})
        self.assertEqual(_count(db.Event), before)
        self.assertEqual(events, [])
        self.assertFalse(alarm_bus().sound_on())
        self.assertEqual(alarm_bus().active_channels(), set())
        # A tela de contagem não tem prioridade nem alarme.
        page = CountingPage(AppState(), mgr)
        self.addCleanup(page.shutdown)
        from ppsecurity.core.db import PRIORITIES
        for combo in page.findChildren(QComboBox):
            items = [combo.itemText(i) for i in range(combo.count())]
            self.assertNotEqual(sorted(items), sorted(PRIORITIES))
        self.assertEqual(page.active.text(), "Ligar contagem")
        self.assertFalse(page.mosaic.alarm_kinds)

    # --- 5. textos curtos --------------------------------------------------------------
    def test_textos_curtos_do_liga_desliga(self):
        from ppsecurity.ui.function_panel import FeatureSwitch
        self.assertEqual(FeatureSwitch("face_enabled", "Reconhecimento facial ligado nesta câmera",
                                       None).text(), "Ligar reconhecimento")
        self.assertEqual(FeatureSwitch("heatmap_enabled", "x", None).text(), "Ligar mapa de calor")
        self.assertEqual(FeatureSwitch("plate_enabled", "x", None).text(), "Ligar leitura de placas")

    # --- 6. desligar para a análise ----------------------------------------------------
    def test_desligar_a_funcao_para_a_analise(self):
        from ppsecurity.analytics import manager as mgr_mod
        from ppsecurity.ui.function_panel import FeatureSwitch
        from ppsecurity.ui.rules_pages import CountingPage, PerimeterPage
        FakeAnalyzer.instances.clear()
        s = db.session()
        rule = db.PerimeterRule(channel_id=self.ch2, kind="Área", name="Fundos", priority="Alta",
                                points="[[0,0],[1,0],[1,1]]")
        counter = db.PeopleCounter(channel_id=self.ch2, name="Porta", points="[[0,0.5],[1,0.5]]")
        s.add_all([rule, counter])
        s.commit()
        with mock.patch.object(mgr_mod, "ChannelAnalyzer", FakeAnalyzer):
            mgr = mgr_mod.AnalyticsManager()
            self.addCleanup(mgr.stop_all)
            state = AppState()
            perimeter = PerimeterPage(state, mgr)
            counting = CountingPage(state, mgr)
            self.addCleanup(perimeter.shutdown)
            self.addCleanup(counting.shutdown)

            def result(kind):
                base = {"channel_id": self.ch2, "time": datetime.now()}
                return {
                    "face": {**base, "type": "face", "person_id": None, "similarity": 0.0,
                             "model": "x", "embedding": None, "image": self.img,
                             "track": f"t{time.monotonic_ns()}"},
                    "plate": {**base, "type": "plate", "plate": "ABC1D23", "confidence": 0.9,
                              "image": self.img},
                    "sighting": {**base, "type": "sighting", "kind": "pessoa", "color_top": "Azul",
                                 "color_bottom": "Preto", "image": self.img},
                    "count": {**base, "type": "count", "counter_id": counter.id,
                              "direction": "Entrada", "counted": True, "reason": ""},
                    "perimeter": {**base, "type": "perimeter", "rule_id": rule.id,
                                  "rule_name": "Fundos", "kind": "Área", "priority": "Alta",
                                  "direction": "", "target": "Pessoa", "image": self.img},
                }[kind]

            model_of = {"face": db.FaceCapture, "plate": db.PlateRead, "sighting": db.Sighting,
                        "count": db.CountRecord, "perimeter": db.Event}

            def switch_for(attr):
                if attr in ("counting_enabled", "perimeter_enabled"):
                    page = counting if attr == "counting_enabled" else perimeter
                    page.mosaic.open_channels([self.ch2])
                    page._on_selected(self.ch2)
                    return page.active
                sw = FeatureSwitch(attr, "", mgr)
                sw.set_channel(self.ch2)
                return sw

            cases = [("face_enabled", "face", "face"), ("plate_enabled", "plate", "plate"),
                     ("attributes_enabled", "attributes", "sighting"),
                     ("counting_enabled", "counters", "count"),
                     ("perimeter_enabled", "rules", "perimeter"),
                     ("heatmap_enabled", "heatmap", None)]
            for attr, job_field, rkind in cases:
                with self.subTest(attr):
                    box = switch_for(attr)
                    box.setChecked(True)
                    self.assertTrue(getattr(s.get(db.Channel, self.ch2), attr))
                    old = mgr._running[self.ch2][1]
                    self.assertTrue(getattr(old.job, job_field), "o job liga a função")
                    if rkind:
                        n = _count(model_of[rkind])
                        old.emit(result(rkind))
                        self.assertEqual(_count(model_of[rkind]), n + 1, "ligada: o resultado entra")
                    box.setChecked(False)
                    self.assertFalse(getattr(s.get(db.Channel, self.ch2), attr))
                    self.assertTrue(old.stopped, "a análise da câmera parou")
                    self.assertNotIn(self.ch2, mgr._running)
                    self.assertEqual(mgr.status[self.ch2], "Desligada")
                    if rkind:
                        n = _count(model_of[rkind])
                        old.emit(result(rkind))   # quadro que ainda estava em processamento
                        self.assertEqual(_count(model_of[rkind]), n, "desligada: nada novo")

            # Duas funções na câmera: desligar uma reinicia a análise sem ela.
            face_sw, heat_sw = switch_for("face_enabled"), switch_for("heatmap_enabled")
            face_sw.setChecked(True)
            heat_sw.setChecked(True)
            old = mgr._running[self.ch2][1]
            alarm_bus().raise_alarm(self.ch2, "Alta", K_FACE)
            face_sw.setChecked(False)
            new = mgr._running[self.ch2][1]
            self.assertTrue(old.stopped)
            self.assertIsNot(new, old)
            self.assertFalse(new.job.face)
            self.assertTrue(new.job.heatmap)
            n = _count(db.FaceCapture)
            old.emit(result("face"))
            self.assertEqual(_count(db.FaceCapture), n)
            # O alarme facial daquela câmera para de piscar e o som desliga.
            self.assertFalse(alarm_bus().is_active(self.ch2, {K_FACE}))
            self.assertFalse(alarm_bus().sound_on())
            heat_sw.setChecked(False)
            self.assertNotIn(self.ch2, mgr._running)


if __name__ == "__main__":
    unittest.main()
