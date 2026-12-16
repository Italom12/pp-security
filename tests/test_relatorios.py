"""Relatórios: dados de cada relatório, exportação em CSV e PDF e a tela."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import csv
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtWidgets import QApplication
from sqlalchemy import select

from ppsecurity import reports
from ppsecurity.core import auth, db


def seed(now: datetime | None = None) -> None:
    """Dados de exemplo dos últimos dias (também usado para as capturas de tela)."""
    now = now or datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    s = db.session()
    cams = []
    for n, online in ((1, True), (2, True), (3, False)):
        dev = db.Device(name=f"Câmera {n}", host=f"10.0.0.{n}", online=online,
                        offline_reason="" if online else "Sem resposta na porta 554")
        dev.set_channel_count(1)
        s.add(dev)
        cams.append(dev)
    s.commit()
    ch1, ch2 = cams[0].channels[0].id, cams[1].channels[0].id
    kinds = [db.EV_FACE, db.EV_PLATE, db.EV_LINE, db.EV_ZONE]
    for i in range(40):
        t = now - timedelta(days=i % 7, hours=(i * 5) % 9)
        ev = db.Event(kind=kinds[i % 4], priority=db.PRIORITIES[i % 3], channel_id=ch1 if i % 2 else ch2,
                      title=f"Evento {i}", created_at=t)
        if i % 3 == 0:
            ev.status, ev.handled_by = db.EVENT_DONE, ("ana" if i % 2 else "bruno")
            ev.handled_at = t + timedelta(minutes=4 + i % 10)
        elif i % 5 == 0:
            ev.status, ev.handled_by = db.EVENT_CLAIMED, "ana"
        s.add(ev)
    for i in range(5):
        s.add(db.Event(kind=db.EV_OFFLINE, priority="Média", title="Câmera 3 ficou offline",
                       created_at=now - timedelta(days=i)))
    s.add(db.Event(kind=db.EV_OFFLINE, priority="Média", title="Câmera 1 ficou offline",
                   created_at=now - timedelta(days=2)))
    black = s.scalars(select(db.VehicleGroup).where(db.VehicleGroup.name == "Lista negra")).first()
    s.add(db.Vehicle(plate="QRS4E56", owner="Desconhecido", group=black))
    s.add(db.Vehicle(plate="ABC1234", owner="João Silva"))
    plates = ["ABC1234", "QRS4E56", "BRA2E19", "PPS0A11", "ABC1234", "BRA2E19", "ABC1234"]
    for i in range(60):
        s.add(db.PlateRead(plate=plates[i % len(plates)], channel_id=ch1, confidence=0.9,
                           created_at=now - timedelta(days=i % 6, hours=i % 10)))
    vip = s.scalars(select(db.FaceGroup).where(db.FaceGroup.name == "VIP")).first()
    p1 = db.Person(name="Maria Souza", group=vip)
    p2 = db.Person(name="Carlos Lima")
    s.add_all([p1, p2])
    s.commit()
    for i in range(18):
        s.add(db.FaceCapture(person_id=(p1.id if i % 3 else p2.id) if i % 6 else None,
                             channel_id=ch2, created_at=now - timedelta(days=i % 5, hours=i % 4)))
    counter = db.PeopleCounter(channel_id=ch2, name="Porta principal")
    s.add(counter)
    s.commit()
    for i in range(120):
        s.add(db.CountRecord(counter_id=counter.id, direction=db.COUNT_IN if i % 4 else db.COUNT_OUT,
                             counted=i % 11 != 0, reason="" if i % 11 else "Fardamento",
                             created_at=now - timedelta(days=i % 7, hours=i % 8)))
    for i in range(12):
        s.add(db.AuditLog(username="ana" if i % 2 else "admin", action=["Login", "Vídeo exportado",
                          "Evento tratado"][i % 3], detail=f"detalhe {i}",
                          created_at=now - timedelta(hours=i * 7)))
    s.commit()


class RelatoriosTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "relatorios.db")
        seed()
        cls.admin = auth.create_user("chefe", "senha123", auth.ROLE_ADMIN, "Chefe")
        cls.viewer = auth.create_user("visita", "senha123", auth.ROLE_OPERATOR)
        auth.set_current(cls.admin)

    def setUp(self):
        auth.set_current(self.admin)
        self.start, self.end = reports.period_range("Últimos 7 dias")

    def tearDown(self):
        auth.set_current(None)  # não deixa usuário logado para os outros testes

    def test_periodos(self):
        from datetime import date
        today = date(2026, 11, 12)
        a, b = reports.period_range("Hoje", today=today)
        self.assertEqual((a, b), (datetime(2026, 11, 12), datetime(2026, 11, 13)))
        a, b = reports.period_range("Este mês", today=today)
        self.assertEqual(a, datetime(2026, 11, 1))
        a, b = reports.period_range("Personalizado", date(2026, 11, 10), date(2026, 11, 3))
        self.assertEqual((a, b), (datetime(2026, 11, 3), datetime(2026, 11, 11)))
        self.assertEqual(reports.fmt_duration(30), "30 s")
        self.assertEqual(reports.fmt_duration(3900), "1 h 5 min")

    def test_eventos(self):
        r = reports.build(reports.R_EVENTS, self.start, self.end)
        self.assertEqual(r.metrics[0][1], "46")
        self.assertEqual(len(r.chart), 7)
        self.assertEqual(sum(v for _, v in r.chart), 46)
        users = {row[1]: row for row in r.rows if row[0] == "Atendido por"}
        self.assertIn("ana", users)
        self.assertIn("min", r.metrics[3][1])
        self.assertIn("46 eventos", r.summary)
        hoje = reports.build(reports.R_EVENTS, *reports.period_range("Hoje"))
        self.assertEqual(len(hoje.chart), 24)  # um dia só: por hora

    def test_eventos_por_canal(self):
        ch = db.session().scalars(select(db.Channel).order_by(db.Channel.id)).first()
        r = reports.build(reports.R_EVENTS, self.start, self.end, channel_id=ch.id)
        self.assertEqual(r.metrics[0][1], "20")
        r = reports.build(reports.R_EVENTS, self.start, self.end, device_id=ch.device_id)
        self.assertEqual(r.metrics[0][1], "20")

    def test_placas(self):
        r = reports.build(reports.R_PLATES, self.start, self.end)
        self.assertEqual(r.metrics[0][1], "60")
        self.assertEqual(r.metrics[1][1], "4")
        self.assertEqual(r.rows[0][0], "ABC-1234")  # mais vista, com traço no formato antigo
        self.assertIn("Lista negra", r.summary)
        self.assertGreater(int(r.metrics[2][1]), 0)

    def test_faces_registra_auditoria(self):
        before = db.session().query(db.AuditLog).filter_by(action="Relatório facial").count()
        r = reports.build(reports.R_FACES, self.start, self.end)
        self.assertEqual(r.metrics[0][1], "15")
        self.assertEqual(r.rows[-1][0], "Desconhecidos")
        self.assertIn("VIP", r.summary)
        after = db.session().query(db.AuditLog).filter_by(action="Relatório facial").count()
        self.assertEqual(after, before + 1)

    def test_contagem(self):
        r = reports.build(reports.R_COUNTING, self.start, self.end)
        self.assertEqual(r.rows[0][0], "Porta principal")
        entradas, saidas, nao = r.rows[0][2], r.rows[0][3], r.rows[0][4]
        self.assertEqual(entradas + saidas + nao, 120)
        self.assertEqual(sum(v for _, v in r.chart), entradas)

    def test_disponibilidade(self):
        r = reports.build(reports.R_DEVICES, self.start, self.end)
        self.assertEqual(r.metrics[1][1], "1")
        self.assertEqual(r.rows[0][0], "Câmera 3")  # offline primeiro
        self.assertEqual(r.rows[0][3], 5)
        self.assertEqual(r.metrics[2][1], "6")

    def test_registro_so_para_admin(self):
        r = reports.build(reports.R_AUDIT, self.start, self.end)
        self.assertGreaterEqual(len(r.rows), 12)
        auth.set_current(self.viewer)
        self.assertNotIn(reports.R_AUDIT, [k.key for k in reports.available_reports()])
        with self.assertRaises(PermissionError):
            reports.build(reports.R_AUDIT, self.start, self.end)

    def test_exportar_csv_e_pdf(self):
        out = self.tmp / "exportados"
        for key in (reports.R_EVENTS, reports.R_PLATES, reports.R_DEVICES):
            r = reports.build(key, self.start, self.end)
            c = reports.export_csv(r, out / f"{key}.csv")
            p = reports.export_pdf(r, out / f"{key}.pdf", "chefe")
            self.assertTrue(c.exists() and p.exists())
            self.assertTrue(c.read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertTrue(p.read_bytes().startswith(b"%PDF"))
            with c.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f, delimiter=";"))
            self.assertEqual(rows[0], r.columns)
            self.assertEqual(len(rows), len(r.rows) + 1)

    def test_tela(self):
        from ppsecurity.ui.reports_page import ReportsPage
        from ppsecurity.ui.widgets import AppState
        page = ReportsPage(AppState())
        page.resize(1300, 820)
        self.assertIsNotNone(page.report)
        for kind in reports.REPORTS:
            self.assertTrue(page.select_report(kind.key))
            self.assertEqual(page.report.key, kind.key)
        page.select_period("Hoje")
        self.assertEqual(len(page.report.chart), 24)
        before = db.session().query(db.AuditLog).filter_by(action="Relatório exportado").count()
        self.assertTrue(page.export_csv(self.tmp / "tela.csv").exists())
        self.assertTrue(page.export_pdf(self.tmp / "tela.pdf").exists())
        after = db.session().query(db.AuditLog).filter_by(action="Relatório exportado").count()
        self.assertEqual(after, before + 2)
        page.grab()

    def test_tela_sem_permissao(self):
        from ppsecurity.ui.reports_page import ReportsPage
        from ppsecurity.ui.widgets import AppState
        auth.set_current(self.viewer)
        page = ReportsPage(AppState())
        self.assertFalse(page.select_report(reports.R_AUDIT))
        # O operacional vê o botão de exportar; a exportação pede a senha da supervisão.
        self.assertFalse(page.b_csv.isHidden())


if __name__ == "__main__":
    unittest.main()
