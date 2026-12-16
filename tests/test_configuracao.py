"""Configuração: autorização da supervisão, liberação da aba e acerto de data e hora."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock
from pathlib import Path

from PySide6.QtWidgets import QApplication, QLabel
from sqlalchemy import select

from ppsecurity.core import auth, db
from ppsecurity.devices import timesync
from ppsecurity.ui import authorize, settings_page
from ppsecurity.ui.widgets import AppState


class FakeDeviceMgmt:
    """Serviço devicemgmt de mentira: guarda o que foi chamado."""

    def __init__(self, log: list):
        self.log = log

    def create_type(self, name):
        return SimpleNamespace(_name=name)

    def SetNTP(self, req):
        self.log.append(("SetNTP", req))

    def SetSystemDateAndTime(self, req):
        self.log.append(("SetSystemDateAndTime", req))


CALLS: dict[str, list] = {}


def fake_connect(host, port, username, password):
    if host == "10.0.0.99":
        raise ConnectionError("timed out")
    if password != "ok1":
        raise RuntimeError("Sender not Authorized")
    log = CALLS.setdefault(f"{host}:{port}", [])
    return SimpleNamespace(create_devicemgmt_service=lambda: FakeDeviceMgmt(log))


class AutorizacaoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "config.db")
        cls.chefe = auth.create_user("Chefe", "senha123", auth.ROLE_SUPERVISOR, "Chefe Silva")
        cls.ana = auth.create_user("ana", "senha123", auth.ROLE_OPERATOR, "Ana")
        dev = db.Device(name="NVR", host="10.0.0.5", protocol=db.PROTO_INTELBRAS)
        dev.set_channel_count(1)
        db.session().add(dev)
        db.session().commit()

    def tearDown(self):
        auth.set_current(None)
        settings_page.lock_settings()

    def _audits(self, action: str) -> list:
        return [a for a in db.session().scalars(select(db.AuditLog)) if a.action == action]

    def test_supervisor_passa_direto(self):
        auth.set_current(self.chefe)
        self.assertTrue(authorize.is_supervisor())
        with mock.patch.object(authorize, "ask_supervisor", side_effect=AssertionError("abriu")):
            self.assertTrue(authorize.require_supervisor(None, "Exportar vídeo"))

    def test_operador_precisa_da_senha_de_um_supervisor(self):
        auth.set_current(self.ana)
        self.assertFalse(authorize.is_supervisor())
        self.assertTrue(authorize.is_supervisor(self.chefe))
        dlg = authorize.SupervisorDialog("Exportar vídeo")
        self.assertIn("Para exportar vídeo é preciso a senha da supervisão", dlg.reason.text())
        self.assertFalse(dlg.check_credentials("chefe", "errada1"))
        self.assertTrue(dlg.error.isVisibleTo(dlg))
        self.assertFalse(dlg.check_credentials("ana", "senha123"))  # operacional não autoriza
        self.assertIn("não é da supervisão", dlg.error.text())
        self.assertFalse(dlg.check_credentials("", ""))
        self.assertTrue(dlg.check_credentials(" CHEFE ", "senha123"))
        self.assertEqual(dlg.supervisor, "chefe")
        self.assertIs(auth.current(), self.ana, "conferir a senha não troca o usuário logado")
        dlg.deleteLater()

        with mock.patch.object(authorize, "ask_supervisor", return_value="chefe"):
            self.assertTrue(authorize.require_supervisor(None, "Exportar vídeo"))
        entry = self._audits("Autorizado pela supervisão")[-1]
        self.assertEqual(entry.username, "ana")  # o registro fica no nome do operador
        self.assertEqual(entry.detail, "Exportar vídeo — por chefe")
        with mock.patch.object(authorize, "ask_supervisor", return_value=None):
            self.assertFalse(authorize.require_supervisor(None, "Exportar vídeo"))
        self.assertIs(auth.current(), self.ana)

    def test_bloqueio_por_tentativas_vale_na_autorizacao(self):
        auth.set_current(self.ana)
        for _ in range(auth.MAX_ATTEMPTS):
            authorize.check_credentials("chefe", "errada1")
        user, reason = authorize.check_credentials("chefe", "senha123")
        self.assertIsNone(user)
        self.assertIn("bloqueado", reason)
        self.chefe.locked_until = None
        self.chefe.failed_attempts = 0
        db.session().commit()

    def test_atalho_para_testes(self):
        auth.set_current(self.ana)
        with mock.patch("ppsecurity.ui.authorize.require_supervisor", return_value=True):
            self.assertTrue(authorize.require_supervisor(None, "Exportar imagem"))

    def test_liberacao_da_configuracao(self):
        gate = settings_page.SettingsGate()
        never = mock.Mock(side_effect=AssertionError("não devia perguntar"))
        auth.set_current(self.ana)
        self.assertFalse(gate.open(None, ask=never))  # o operacional nem chega a ver a janela
        auth.set_current(self.chefe)
        self.assertFalse(gate.is_open())
        self.assertFalse(gate.open(None, ask=mock.Mock(return_value=None)))  # cancelou
        self.assertFalse(gate.is_open())
        asked = mock.Mock(return_value="chefe")
        self.assertTrue(gate.open(None, ask=asked), "pede a senha mesmo logado como supervisão")
        asked.assert_called_once()
        self.assertTrue(gate.is_open())
        self.assertTrue(gate.open(None, ask=never))  # liberada: não pergunta de novo
        self.assertEqual(self._audits("Configuração aberta")[-1].detail, "autorizado por chefe")
        outro = auth.create_user("outro", "senha123", auth.ROLE_SUPERVISOR)
        auth.set_current(outro)
        self.assertFalse(gate.is_open(), "trocar de usuário tranca a configuração")
        auth.set_current(self.chefe)
        self.assertTrue(gate.is_open())
        gate.lock()
        self.assertFalse(gate.is_open())
        # As funções de módulo usam a mesma trava.
        with mock.patch.object(authorize, "ask_supervisor", return_value="chefe"):
            self.assertTrue(settings_page.open_settings(None))
        self.assertTrue(settings_page.GATE.is_open())
        settings_page.lock_settings()
        self.assertFalse(settings_page.GATE.is_open())

    def test_tela_de_configuracao(self):
        auth.set_current(self.chefe)
        state = AppState()
        pages = {
            "devices": ("Dispositivos", "", QLabel("dispositivos")),
            "recording": ("Gravação", "", QLabel("gravação")),
            "users": ("Usuários e permissões", "", QLabel("usuários")),
        }
        page = settings_page.SettingsPage(state, pages, auto_timesync=False)
        page.resize(1200, 760)
        self.assertEqual(page.keys, ["devices", "recording", "users", "timesync", "storage", "ai", "quality"])
        self.assertEqual(page.current_key(), "devices")
        self.assertIs(page.page("users"), pages["users"][2])
        self.assertIs(pages["users"][2].parentWidget(), page.stack)  # foi movida para dentro
        self.assertTrue(page.select("storage"))
        self.assertEqual(page.current_key(), "storage")
        self.assertFalse(page.select("nada"))
        page.storage_section.open_recording.emit()
        self.assertEqual(page.current_key(), "recording")
        page.select("timesync")
        self.assertEqual(page.timesync_section.table.rowCount(), 1)
        page.grab()
        page.shutdown()


class SincronizacaoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "hora.db")
        cls.nvr = db.Device(name="NVR", host="10.0.0.9", protocol=db.PROTO_INTELBRAS,
                            onvif_port=8080, username="admin")
        cls.nvr.password = "ok1"
        cls.nvr.set_channel_count(2)
        cls.cam = db.Device(name="Cam", host="10.0.0.10", protocol=db.PROTO_ONVIF, port=8899,
                            username="admin")
        cls.cam.password = "ok1"
        cls.cam.set_channel_count(1)
        cls.rtsp = db.Device(name="URL", host="rtsp://10.0.0.11/x", protocol=db.PROTO_RTSP)
        cls.rtsp.set_channel_count(1)
        cls.fora = db.Device(name="Fora do ar", host="10.0.0.99", protocol=db.PROTO_ONVIF)
        cls.fora.password = "ok1"
        cls.fora.set_channel_count(1)
        db.session().add_all([cls.nvr, cls.cam, cls.rtsp, cls.fora])
        db.session().commit()

    def setUp(self):
        CALLS.clear()

    def _wait(self, mgr: timesync.TimeSyncManager, seconds: float = 10) -> None:
        deadline = datetime.now() + timedelta(seconds=seconds)
        while mgr.running() and datetime.now() < deadline:
            self.app.processEvents()
        self.app.processEvents()

    def test_fuso_posix(self):
        brasilia = datetime(2026, 11, 12, 10, 0, tzinfo=timezone(timedelta(hours=-3)))
        self.assertEqual(timesync.posix_timezone(brasilia), "UTC3")
        self.assertEqual(timesync.posix_timezone(brasilia.astimezone(timezone(timedelta(hours=2)))),
                         "UTC-2")
        self.assertEqual(timesync.posix_timezone(
            brasilia.astimezone(timezone(timedelta(hours=5, minutes=30)))), "UTC-5:30")
        self.assertEqual(timesync.posix_timezone(brasilia.astimezone(timezone.utc)), "UTC0")

    def test_acerto_manual(self):
        ok, msg = timesync.sync_device(self.nvr, connect=fake_connect)
        self.assertTrue(ok, msg)
        self.assertIn("Acertado para", msg)
        log = CALLS["10.0.0.9:8080"]  # Intelbras usa a porta ONVIF, não a 37777
        self.assertEqual([name for name, _ in log], ["SetSystemDateAndTime"])
        req = log[0][1]
        self.assertEqual(req.DateTimeType, "Manual")
        self.assertFalse(req.DaylightSavings)
        self.assertEqual(req.TimeZone["TZ"], timesync.posix_timezone())
        now_utc = datetime.now(timezone.utc)
        self.assertEqual(req.UTCDateTime["Date"]["Year"], now_utc.year)
        self.assertEqual(req.UTCDateTime["Date"]["Month"], now_utc.month)
        self.assertIn(req.UTCDateTime["Time"]["Hour"], {now_utc.hour, (now_utc.hour - 1) % 24})
        ok, _ = timesync.sync_device(self.cam, connect=fake_connect)
        self.assertTrue(ok)
        self.assertIn("10.0.0.10:8899", CALLS)  # ONVIF usa dev.port

    def test_acerto_por_ntp(self):
        ok, msg = timesync.sync_device(self.nvr, "a.ntp.br", connect=fake_connect)
        self.assertTrue(ok)
        self.assertIn("NTP a.ntp.br", msg)
        log = CALLS["10.0.0.9:8080"]
        self.assertEqual([name for name, _ in log], ["SetNTP", "SetSystemDateAndTime"])
        self.assertEqual(log[0][1]["NTPManual"], [{"Type": "DNS", "DNSname": "a.ntp.br"}])
        self.assertFalse(log[0][1]["FromDHCP"])
        self.assertEqual(log[1][1].DateTimeType, "NTP")
        self.assertEqual(timesync.ntp_address("192.168.0.1"),
                         {"Type": "IPv4", "IPv4Address": "192.168.0.1"})

    def test_erros_viram_mensagens(self):
        ok, msg = timesync.sync_device(self.rtsp, connect=fake_connect)
        self.assertFalse(ok)
        self.assertEqual(msg, timesync.NO_ONVIF_MSG)
        self.assertIsNone(timesync.target_for(self.rtsp))
        ok, msg = timesync.sync_device(self.fora, connect=fake_connect)
        self.assertFalse(ok)
        self.assertIn("Sem resposta", msg)
        self.nvr.password = "errada"
        try:
            ok, msg = timesync.sync_device(self.nvr, connect=fake_connect)
        finally:
            self.nvr.password = "ok1"
        self.assertFalse(ok)
        self.assertIn("recusou", msg)

    def test_gerente_em_segundo_plano(self):
        state = AppState()
        mgr = timesync.TimeSyncManager(state, connect=fake_connect, auto_start=False)
        synced: list = []
        summary: list = []
        mgr.device_synced.connect(lambda i, ok, m: synced.append((i, ok)))
        mgr.finished.connect(lambda ok, fail, skipped: summary.append((ok, fail, skipped)))
        self.assertEqual(mgr.sync_all(), 3)  # o RTSP é ignorado
        self.assertTrue(mgr.running())
        self.assertEqual(mgr.sync_all(), 0, "não acumula pedidos enquanto roda")
        self._wait(mgr)
        self.assertFalse(mgr.running())
        self.assertEqual(summary, [(2, 1, 1)])
        self.assertEqual(dict(synced), {self.nvr.id: True, self.cam.id: True, self.fora.id: False})
        self.assertTrue(mgr.last_result(self.nvr.id).ok)
        self.assertFalse(mgr.last_result(self.rtsp.id).ok)
        # O resultado fica guardado para a próxima abertura do programa.
        other = timesync.TimeSyncManager(connect=fake_connect, auto_start=False)
        last = other.last_result(self.nvr.id)
        self.assertTrue(last.ok)
        self.assertLess(datetime.now() - last.when, timedelta(minutes=1))
        self.assertIsNone(other.last_result(9999))

        # Dispositivo novo: só ele é acertado quando o cadastro muda.
        synced.clear()
        novo = db.Device(name="Novo", host="10.0.0.12", protocol=db.PROTO_ONVIF, port=80)
        novo.password = "ok1"
        novo.set_channel_count(1)
        db.session().add(novo)
        db.session().commit()
        state.devices_changed.emit()
        self._wait(mgr)
        self.assertEqual(synced, [(novo.id, True)])
        self.assertIn("10.0.0.12:80", CALLS)
        mgr.set_auto_enabled(False)
        self.assertFalse(mgr.auto_enabled())
        mgr.set_ntp_server(" a.ntp.br ")
        self.assertEqual(mgr.ntp_server(), "a.ntp.br")
        mgr.shutdown()
        other.shutdown()


if __name__ == "__main__":
    unittest.main()
