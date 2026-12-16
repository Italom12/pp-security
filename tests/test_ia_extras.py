"""Busca por cor, mapa de calor, ocorrências e estacionamento."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication
from sqlalchemy import select

from ppsecurity.ai import colors, heatmap
from ppsecurity.ai.objects import PERSON, Detection
from ppsecurity.ai.tracker import IoUTracker
from ppsecurity.analytics.analyzer import ChannelAnalyzer, ChannelJob, SharedContext
from ppsecurity.core import auth, db
from ppsecurity.ui import theme


def _patch(rgb, size=40) -> np.ndarray:
    img = np.zeros((size, size, 3), np.uint8)
    img[:] = rgb[::-1]  # RGB -> BGR
    return img


class CoresTests(unittest.TestCase):
    AMOSTRAS = {
        "preto": [(10, 10, 10), (30, 35, 40)],
        "branco": [(245, 245, 245), (225, 230, 235)],
        "cinza": [(128, 128, 128), (90, 95, 100)],
        "vermelho": [(200, 30, 30), (170, 20, 40)],
        "laranja": [(255, 128, 0), (240, 120, 30)],
        "amarelo": [(240, 220, 20), (255, 200, 40)],
        "verde": [(40, 160, 40), (20, 100, 60)],
        "azul": [(20, 80, 200), (30, 40, 120)],
        "roxo": [(120, 40, 160), (90, 50, 140)],
        "rosa": [(255, 105, 180), (240, 150, 170)],
        "marrom": [(110, 60, 30), (140, 90, 50)],
        "bege": [(230, 210, 180), (210, 190, 150)],
    }

    def test_paleta_completa(self):
        self.assertEqual(set(self.AMOSTRAS), set(colors.PALETTE))

    def test_cor_dominante(self):
        for name, samples in self.AMOSTRAS.items():
            for rgb in samples:
                self.assertEqual(colors.dominant_color(_patch(rgb)), name, f"{name} {rgb}")

    def test_ruido_nao_muda_a_cor(self):
        img = _patch((20, 80, 200)).astype(np.int16)
        img += np.random.default_rng(1).integers(-20, 20, img.shape, dtype=np.int16)
        img[:6, :6] = (255, 255, 255)  # um reflexo pequeno
        self.assertEqual(colors.dominant_color(np.clip(img, 0, 255).astype(np.uint8)), "azul")

    def test_pessoa_e_veiculo(self):
        frame = np.full((400, 300, 3), 60, np.uint8)
        box = (50, 20, 250, 380)                      # pessoa de 200 x 360
        frame[90:200, 50:250] = (0, 0, 200)           # camisa vermelha (BGR)
        frame[220:330, 50:250] = (130, 60, 20)        # calça azul
        self.assertEqual(colors.person_colors(frame, box), ("vermelho", "azul"))
        car = np.full((200, 400, 3), (240, 240, 240), np.uint8)
        self.assertEqual(colors.vehicle_color(car, (0, 0, 400, 200)), "branco")
        self.assertEqual(colors.dominant_color(np.zeros((2, 2, 3), np.uint8)), "")


class MapaDeCalorTests(unittest.TestCase):
    def test_acumula_grava_e_carrega(self):
        acc = heatmap.HeatmapAccumulator(901)
        today = datetime.now()
        for _ in range(5):
            acc.add(0.5, 0.99, today)       # pés no meio, embaixo
        acc.add(0.0, 0.0, today)
        acc.flush()
        path = heatmap.path_for(901, today.date())
        self.assertTrue(path.is_file())
        self.assertFalse(path.with_name(path.name + ".tmp").exists())
        acc.add(0.5, 0.99, today)           # segundo flush soma ao arquivo
        acc.flush()
        grid, days = heatmap.load(901, today.date() - timedelta(days=6), today.date())
        self.assertEqual(days, 1)
        self.assertEqual(grid.shape, (heatmap.ROWS, heatmap.COLS))
        self.assertEqual(grid.dtype, np.float32)
        self.assertEqual(grid[heatmap.ROWS - 1, heatmap.COLS // 2], 6)
        self.assertEqual(grid[0, 0], 1)
        self.assertEqual(grid.sum(), 7)

    def test_virada_do_dia(self):
        acc = heatmap.HeatmapAccumulator(902)
        ontem = datetime.now() - timedelta(days=1)
        acc.day = ontem.date()
        acc.add(0.1, 0.1, ontem)
        acc.add(0.1, 0.1, datetime.now())   # vira o dia: ontem é gravado
        acc.flush()
        g1, _ = heatmap.load(902, ontem.date(), ontem.date())
        g2, _ = heatmap.load(902, date.today(), date.today())
        self.assertEqual((g1.sum(), g2.sum()), (1, 1))

    def test_desenho(self):
        grid = np.zeros((heatmap.ROWS, heatmap.COLS), np.float32)
        grid[10, 20] = 50
        out = heatmap.render(grid, None, (480, 270))
        self.assertEqual(out.shape, (270, 480, 3))
        base = np.full((360, 640, 3), 100, np.uint8)
        self.assertEqual(heatmap.render(grid, base).shape, (360, 640, 3))
        empty = heatmap.render(np.zeros_like(grid), None, (96, 54))
        self.assertEqual(len(np.unique(empty.reshape(-1, 3), axis=0)), 1)  # só o fundo


class _FakeDetector:
    """Uma pessoa andando para a direita (camisa verde, calça preta)."""

    def __init__(self):
        self.x = 100

    def detect(self, frame, classes, conf=0.45):
        self.x += 4
        return [Detection((self.x, 60, self.x + 100, 300), PERSON, 0.9)]


class AnalisadorTests(unittest.TestCase):
    def test_aparicao_e_mapa(self):
        out = []
        job = ChannelJob(903, "Teste", "x", attributes=True, heatmap=True)
        an = ChannelAnalyzer(job, SharedContext(), out.append)
        an.detector = _FakeDetector()
        an.obj_tracker = IoUTracker(min_iou=0.2, max_missed=2)
        an.classes = {PERSON}
        an.heat = heatmap.HeatmapAccumulator(903)
        an._heat_flushed = 0
        for _ in range(6):
            frame = np.full((360, 640, 3), 70, np.uint8)
            x = an.detector.x + 4
            frame[90:170, x:x + 100] = (40, 170, 40)    # tronco verde
            frame[200:280, x:x + 100] = (15, 15, 15)    # pernas pretas
            an._objects(frame)
        an.detector.detect = lambda *a, **k: []  # pessoa sai da imagem
        for _ in range(4):
            an._objects(np.full((360, 640, 3), 70, np.uint8))
        sightings = [r for r in out if r["type"] == "sighting"]
        self.assertEqual(len(sightings), 1)  # uma só por rastro
        s = sightings[0]
        self.assertEqual((s["kind"], s["color_top"], s["color_bottom"]), ("pessoa", "verde", "preto"))
        self.assertTrue(s["image"].startswith(b"\xff\xd8"))
        an.heat.flush()
        grid, _ = heatmap.load(903, date.today(), date.today())
        self.assertGreaterEqual(grid.sum(), 1)  # no máximo uma vez por segundo por pessoa
        self.assertLessEqual(grid.sum(), 2)


class TelasExtrasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "extras.db")
        dev = db.Device(name="NVR Portaria", host="10.0.0.9", protocol=db.PROTO_INTELBRAS)
        dev.set_channel_count(3)
        db.session().add(dev)
        db.session().commit()
        cls.ch = [c.id for c in dev.channels]
        auth.set_current(auth.create_user("teste_extras", "senha123", auth.ROLE_ADMIN))
        from ppsecurity.analytics.manager import AnalyticsManager
        cls.manager = AnalyticsManager()

    @classmethod
    def tearDownClass(cls):
        auth.set_current(None)  # não deixa o usuário logado para os outros testes

    def test_aparicao_pelo_gerenciador(self):
        got = []
        self.manager.sighting_added.connect(got.append)
        img = cv2.imencode(".jpg", np.full((40, 20, 3), 128, np.uint8))[1].tobytes()
        self.manager._handle({"type": "sighting", "channel_id": self.ch[0], "kind": "veículo",
                              "color_top": "vermelho", "color_bottom": "", "image": img,
                              "time": datetime.now()})
        self.assertEqual(len(got), 1)
        s = db.session().get(db.Sighting, got[0])
        self.assertEqual((s.kind, s.color_top), ("veículo", "vermelho"))
        self.assertTrue(Path(s.image_path).is_file())

        from ppsecurity.ui.investigation_page import InvestigationPage
        page = InvestigationPage(_State(), self.manager)
        page.a_vehicle.setChecked(True)
        page.a_top.setCurrentIndex(page.a_top.findData("vermelho"))
        page.search_sightings()
        self.assertEqual(page.a_grid.count(), 1)
        page.a_top.setCurrentIndex(page.a_top.findData("azul"))
        page.search_sightings()
        self.assertEqual(page.a_grid.count(), 0)

    def test_estacionamento(self):
        from ppsecurity.ui import parking_page as pp
        entrada, saida = self.ch[1], self.ch[2]
        lot = db.ParkingLot(name="Clientes", capacity=2, entry_channels=str(entrada),
                            exit_channels=str(saida), alarm_full=True)
        db.session().add(lot)
        now = datetime.now()
        reads = [("ABC1D23", entrada, 50), ("ABC1D23", entrada, 49),  # leitura repetida
                 ("ABC1D23", saida, 30), ("ABC1D23", entrada, 10),
                 ("XYZ9876", entrada, 20),
                 ("OLD1234", entrada, 60 * 30)]                        # mais de 24 h: não conta
        for plate, ch, minutes in reads:
            db.session().add(db.PlateRead(plate=plate, channel_id=ch,
                                          created_at=now - timedelta(minutes=minutes)))
        db.session().commit()
        inside = pp.inside(lot, now)
        self.assertEqual(set(inside), {"ABC1D23", "XYZ9876"})
        self.assertEqual(inside["ABC1D23"][0], now - timedelta(minutes=10))  # desde a última entrada

        events = []
        self.manager.event_created.connect(events.append)
        page = pp.ParkingPage(_State(), self.manager)
        self.assertEqual(page.big.text(), "2")
        self.assertEqual(events, [])  # já estava lotado ao abrir: não alarma
        out = db.PlateRead(plate="XYZ9876", channel_id=saida, created_at=now + timedelta(seconds=1))
        db.session().add(out)
        db.session().commit()
        page.on_plate_read(out.id)
        self.assertEqual(page.big.text(), "1")
        back = db.PlateRead(plate="XYZ9876", channel_id=entrada, created_at=now + timedelta(seconds=2))
        db.session().add(back)
        db.session().commit()
        page.on_plate_read(back.id)
        self.assertEqual(page.big.text(), "2")
        self.assertEqual(len(events), 1)
        ev = db.session().get(db.Event, events[0])
        self.assertEqual((ev.kind, ev.priority), (pp.EV_PARKING_FULL, "Média"))
        db.session().delete(lot)
        db.session().commit()

    def test_ocorrencia_e_exportacao(self):
        from ppsecurity.ui import cases
        img = self.tmp / "foto.jpg"
        cv2.imwrite(str(img), np.full((60, 80, 3), 90, np.uint8))
        read = db.PlateRead(plate="QWE1R23", channel_id=self.ch[0], image_path=str(img))
        ev = db.Event(kind=db.EV_LINE, title="Linha portão", channel_id=self.ch[0])
        sight = db.Sighting(channel_id=self.ch[0], kind="pessoa", color_top="azul",
                            color_bottom="preto", image_path=str(img))
        db.session().add_all([read, ev, sight])
        db.session().commit()
        case = cases.new_case("Furto no estoque", "Caixa sumiu <b>às 14h</b>")
        self.assertEqual(case.status, cases.CASE_OPEN)
        cases.add_ref(case, cases.KIND_PLATE, read.id)
        cases.add_ref(case, cases.KIND_PLATE, read.id)  # repetido não duplica
        cases.add_ref(case, cases.KIND_EVENT, ev.id)
        cases.add_ref(case, cases.KIND_SIGHTING, sight.id)
        cases.add_note(case, "Cliente de camisa azul saiu às 14h05.")
        self.assertEqual(len(case.items), 4)
        self.assertIn("QWE1R23", case.items[0].note)
        self.assertIn("azul", case.items[2].note)

        folder = cases.export_case(case, self.tmp / "export")
        html = (folder / "relatorio.html").read_text(encoding="utf-8")
        self.assertIn("Furto no estoque", html)
        self.assertIn("&lt;b&gt;", html)  # texto do usuário escapado
        self.assertIn("camisa azul", html)
        self.assertEqual(len(list((folder / "imagens").iterdir())), 2)
        last = db.session().scalars(select(db.AuditLog).order_by(db.AuditLog.id.desc())).first()
        self.assertEqual(last.action, "Exportação de ocorrência")

        from ppsecurity.ui.investigation_page import InvestigationPage
        page = InvestigationPage(_State())
        page.c_filter.setCurrentIndex(2)
        page._reload_cases(case.id)
        self.assertEqual(page.c_items.rowCount(), 4)
        page._toggle_case_status()
        self.assertEqual(case.status, cases.CASE_CLOSED)

    def test_mapa_de_calor_tela(self):
        from ppsecurity.ui.heatmap_page import HeatmapPage
        acc = heatmap.HeatmapAccumulator(self.ch[0])
        for i in range(30):
            acc.add(0.3 + i * 0.01, 0.8)
        acc.flush()
        page = HeatmapPage(_State(), self.manager)
        page.channel.setCurrentIndex(page.channel.findData(self.ch[0]))
        page.set_snapshot(self.ch[0], np.full((360, 640, 3), 80, np.uint8))
        self.assertEqual(page.c_total.value.text(), "30")
        self.assertEqual(page.rendered.shape, (360, 640, 3))
        page.period.setCurrentIndex(2)
        page.refresh()


def _State():
    from ppsecurity.ui.widgets import AppState
    return AppState()


if __name__ == "__main__":
    unittest.main()
