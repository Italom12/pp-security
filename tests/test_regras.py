"""Regras de alarme: combinação com o evento, ações e a tela de cadastro."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget
from sqlalchemy import delete

from ppsecurity.analytics import rules
from ppsecurity.core import auth, db
from ppsecurity.ui import theme


class FakeHooks:
    def __init__(self):
        self.calls = []

    def record(self, channel_id, when, seconds):
        self.calls.append(("record", channel_id, seconds))

    def open_live(self, channel_id):
        self.calls.append(("live", channel_id))

    def popup(self, ev):
        self.calls.append(("popup", ev.id))

    def ptz_goto(self, channel_id, token):
        self.calls.append(("ptz", channel_id, token))


class RegrasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "regras.db")
        dev = db.Device(name="Portão", host=str(cls.tmp / "x.avi"), protocol=db.PROTO_FILE)
        dev.set_channel_count(3)
        db.session().add(dev)
        db.session().commit()
        cls.ch = [c.id for c in dev.channels]

    def setUp(self):
        db.session().execute(delete(db.EventRule))
        db.session().commit()
        auth.set_current(None)  # sem usuário = administrador

    def _rule(self, **kw) -> db.EventRule:
        base = dict(name="r", enabled=True, kind="", channel_id=None, min_priority="Baixa",
                    record_channels="", record_seconds=60, open_live=False, popup=False,
                    ptz_channel_id=None, ptz_preset="", ptz_preset_name="")
        base.update(kw)
        r = db.EventRule(**base)
        db.session().add(r)
        db.session().commit()
        return r

    def _event(self, kind=db.EV_PLATE, priority="Média", channel=None) -> db.Event:
        ev = db.Event(kind=kind, priority=priority, channel_id=channel, title="Teste",
                      created_at=datetime(2026, 11, 12, 10, 0, 0))
        db.session().add(ev)
        db.session().commit()
        return ev

    # --- combinação -------------------------------------------------------------------
    def test_combina_por_tipo_canal_e_prioridade(self):
        any_rule = self._rule(name="qualquer")
        plate = self._rule(name="placa", kind=db.EV_PLATE)
        face = self._rule(name="face", kind=db.EV_FACE)
        cam2 = self._rule(name="cam2", channel_id=self.ch[1])
        high = self._rule(name="alta", min_priority="Alta")
        mid = self._rule(name="media", min_priority="Média")
        off = self._rule(name="desligada", enabled=False)

        ev = self._event(db.EV_PLATE, "Média", self.ch[1])
        got = {r.name for r in rules.matching_rules(ev)}
        self.assertEqual(got, {"qualquer", "placa", "cam2", "media"})

        ev = self._event(db.EV_FACE, "Alta", self.ch[0])
        got = {r.name for r in rules.matching_rules(ev)}
        self.assertEqual(got, {"qualquer", "face", "alta", "media"})

        ev = self._event(db.EV_OFFLINE, "Baixa", None)  # sem canal: só regras de qualquer canal
        got = {r.name for r in rules.matching_rules(ev)}
        self.assertEqual(got, {"qualquer"})
        del any_rule, plate, face, cam2, high, mid, off

    # --- ações ------------------------------------------------------------------------
    def test_acoes_sem_repetir(self):
        self._rule(name="a", record_channels=f"{self.ch[0]},{self.ch[1]}", record_seconds=30,
                   popup=True, open_live=True)
        self._rule(name="b", record_channels=f"{self.ch[1]},{self.ch[2]}", record_seconds=90,
                   popup=True, ptz_channel_id=self.ch[2], ptz_preset="3", ptz_preset_name="Portão")
        self._rule(name="c", kind=db.EV_FACE, popup=True, record_channels=str(self.ch[0]))
        ev = self._event(db.EV_PLATE, "Alta", self.ch[0])
        hooks = FakeHooks()
        done = rules.run_actions(ev, hooks)

        self.assertEqual([c for c in hooks.calls if c[0] == "popup"], [("popup", ev.id)])
        recs = {c[1]: c[2] for c in hooks.calls if c[0] == "record"}
        self.assertEqual(recs, {self.ch[0]: 30, self.ch[1]: 90, self.ch[2]: 90})
        self.assertEqual(len([c for c in hooks.calls if c[0] == "record"]), 3)
        self.assertIn(("live", self.ch[0]), hooks.calls)
        self.assertIn(("ptz", self.ch[2], "3"), hooks.calls)
        self.assertEqual(len(done), 6)
        self.assertTrue(any("Portão" in d for d in done))

    def test_acao_com_erro_nao_para_as_outras(self):
        self._rule(record_channels=str(self.ch[0]), popup=True)
        hooks = FakeHooks()
        hooks.record = mock.Mock(side_effect=RuntimeError("disco cheio"))
        ev = self._event()
        with self.assertLogs("ppsecurity.analytics.rules", "ERROR"):
            done = rules.run_actions(ev, hooks)
        self.assertEqual(done, ["Alerta mostrado na tela"])

    def test_nenhuma_regra(self):
        hooks = FakeHooks()
        self.assertEqual(rules.run_actions(self._event(), hooks), [])
        self.assertEqual(hooks.calls, [])

    # --- tela -------------------------------------------------------------------------
    def test_tela_cria_edita_e_exclui(self):
        from ppsecurity.ui.alarm_rules_page import AlarmRulesPage
        from ppsecurity.ui.widgets import AppState
        state = AppState()
        page = AlarmRulesPage(state)
        page.resize(1300, 820)
        page.show()
        self.app.processEvents()
        self.assertEqual(page.list.count(), 0)

        page.new_rule()
        page.f_name.setText("Placa no portão")
        page.f_kind.setCurrentIndex(page.f_kind.findData(db.EV_PLATE))
        page.f_channel.setCurrentIndex(page.f_channel.findData(self.ch[0]))
        page.f_priority.setCurrentIndex(page.f_priority.findData("Alta"))
        page.f_record.setChecked(True)
        for i in range(page.f_record_list.count()):
            it = page.f_record_list.item(i)
            if it.data(Qt.ItemDataRole.UserRole + 1) in (self.ch[0], self.ch[2]):
                it.setCheckState(Qt.CheckState.Checked)
        page.f_seconds.setValue(120)
        page.f_open_live.setChecked(True)
        page.f_popup.setChecked(False)
        r = page.save_rule()
        self.assertIsNotNone(r)
        r = db.session().get(db.EventRule, r.id)
        self.assertEqual((r.kind, r.channel_id, r.min_priority), (db.EV_PLATE, self.ch[0], "Alta"))
        self.assertEqual(rules.parse_ids(r.record_channels), [self.ch[0], self.ch[2]])
        self.assertEqual(r.record_seconds, 120)
        self.assertTrue(r.open_live)
        self.assertFalse(r.popup)
        self.assertEqual(page.list.count(), 1)

        # editar: desmarca a gravação
        page.f_record.setChecked(False)
        page.f_enabled.setChecked(False)
        page.save_rule()
        r = db.session().get(db.EventRule, r.id)
        self.assertEqual(r.record_channels, "")
        self.assertFalse(r.enabled)
        self.assertEqual(page.list.count(), 1)

        # leitura do formulário volta igual
        page.reload(r.id)
        self.assertEqual(page.f_name.text(), "Placa no portão")
        self.assertFalse(page.f_enabled.isChecked())

        self.assertTrue(page.delete_rule(ask=False))
        self.assertEqual(page.list.count(), 0)
        self.assertIsNone(db.session().get(db.EventRule, r.id))

        state.devices_changed.emit()  # recarrega as câmeras sem erro
        page.close()

    def test_tela_ptz_com_posicoes_e_sem_resposta(self):
        from ppsecurity.ui.alarm_rules_page import AlarmRulesPage
        from ppsecurity.ui.widgets import AppState
        nvr = db.Device(name="NVR", host="10.0.0.9", protocol=db.PROTO_INTELBRAS)
        nvr.set_channel_count(1)
        db.session().add(nvr)
        db.session().commit()
        ptz_ch = nvr.channels[0].id
        try:
            def fake_ok(cid, on_done, on_error):
                on_done([("1", "Portão"), ("2", "Doca")])
                return True

            with mock.patch.object(rules, "load_presets_async", side_effect=fake_ok):
                page = AlarmRulesPage(AppState())
                page.new_rule()
                page.f_name.setText("PTZ")
                page.f_ptz.setChecked(True)
                self.app.processEvents()
                self.assertEqual(page.f_ptz_channel.currentData(), ptz_ch)
                self.assertEqual(page.f_preset.count(), 2)
                page.f_preset.setCurrentIndex(1)
                r = page.save_rule()
            self.assertEqual((r.ptz_channel_id, r.ptz_preset, r.ptz_preset_name),
                             (ptz_ch, "2", "Doca"))

            def fake_fail(cid, on_done, on_error):
                on_error("tempo esgotado")
                return True

            with mock.patch.object(rules, "load_presets_async", side_effect=fake_fail):
                page.load_presets()
                self.app.processEvents()
                self.assertIn("não respondeu", page.ptz_status.text())
                page.f_preset.setEditText("7")
                r = page.save_rule()
            self.assertEqual((r.ptz_preset, r.ptz_preset_name), ("7", "Posição 7"))
            page.close()
        finally:
            db.session().delete(nvr)
            db.session().commit()

    def test_visualizador_nao_edita(self):
        from ppsecurity.ui.alarm_rules_page import AlarmRulesPage
        from ppsecurity.ui.widgets import AppState
        self._rule(name="x")
        with mock.patch.object(auth, "can", return_value=False):
            page = AlarmRulesPage(AppState())
        self.assertFalse(page.btn_save.isEnabled())
        self.assertFalse(page.f_name.isEnabled())
        self.assertIsNone(page.save_rule())

    # --- alerta na tela -----------------------------------------------------------------
    def test_alerta_empilha_e_some(self):
        from ppsecurity.ui.alarm_popup import AlarmCenter
        win = QWidget()
        win.resize(1000, 700)
        win.show()
        center = AlarmCenter()
        opened = []
        center.open_requested.connect(lambda key, ch: opened.append((key, ch)))
        a = center.show(self._event(priority="Média", channel=self.ch[0]), win)
        b = center.show(self._event(priority="Alta", channel=None), win)
        self.app.processEvents()
        self.assertEqual(len(center.toasts), 2)
        self.assertFalse(a.sticky)
        self.assertTrue(a.timer.isActive())
        self.assertTrue(b.sticky)
        self.assertFalse(b.timer.isActive())
        self.assertGreaterEqual(a.y(), b.y() + b.height())  # o mais novo em cima, o anterior desce
        self.assertEqual(a.x() + a.width(), b.x() + b.width())
        a.open_target()
        self.app.processEvents()
        self.assertEqual(opened, [("plates", self.ch[0])])
        self.assertEqual(center.toasts, [b])
        center.dismiss_all()
        self.assertEqual(center.toasts, [])
        win.close()


if __name__ == "__main__":
    unittest.main()
