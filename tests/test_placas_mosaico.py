"""Placas, estacionamento e mapa de calor sobre o mosaico: faixa das últimas placas, histórico,
painel da câmera selecionada e o alarme de placa de grupo com alarme (sem janela)."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication
from sqlalchemy import select

from ppsecurity.core import auth, db
from ppsecurity.ui import theme
from ppsecurity.ui.alarm_bus import alarm_bus
from ppsecurity.ui.widgets import AppState


def _make_test_video(path: Path) -> None:
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (320, 180))
    for i in range(20):
        out.write(np.full((180, 320, 3), 40 + i, np.uint8))
    out.release()


class PlacasMosaicoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "placas_mosaico.db")
        video = cls.tmp / "teste.avi"
        _make_test_video(video)
        dev = db.Device(name="NVR Portaria", host=str(video), protocol=db.PROTO_FILE, online=True)
        dev.set_channel_count(3)
        db.session().add(dev)
        db.session().commit()
        cls.ch1, cls.ch2, cls.ch3 = [c.id for c in dev.channels]
        auth.set_current(auth.create_user("teste_placas", "senha123", auth.ROLE_SUPERVISOR))
        from ppsecurity.analytics.manager import AnalyticsManager
        cls.manager = AnalyticsManager()
        cls.manager.sync = lambda: None  # sem IA de verdade nos testes
        cls.img = cls.tmp / "placa.jpg"
        cv2.imwrite(str(cls.img), np.full((60, 200, 3), 200, np.uint8))
        cls.groups = {g.name: g for g in db.session().scalars(select(db.VehicleGroup))}
        db.session().add(db.Vehicle(plate="BAD1A23", owner="Fulano",
                                    group_id=cls.groups["Lista negra"].id))
        db.session().add(db.Vehicle(plate="VIP2B34", group_id=cls.groups["VIP"].id))
        db.session().commit()
        base = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0)
        cls.base = base
        cls.reads = []
        for i in range(8):  # 8 leituras na câmera 1, a cada minuto
            r = db.PlateRead(plate=f"AAA{i}B{i}{i}", channel_id=cls.ch1, confidence=0.9,
                             created_at=base + timedelta(minutes=i), image_path=str(cls.img))
            db.session().add(r)
            cls.reads.append(r)
        db.session().add(db.PlateRead(plate="BAD1A23", channel_id=cls.ch2, confidence=0.8,
                                      created_at=base + timedelta(hours=3), image_path=str(cls.img)))
        db.session().add(db.PlateRead(plate="VIP2B34", channel_id=cls.ch2, confidence=0.8,
                                      created_at=base - timedelta(days=1)))
        db.session().commit()

    @classmethod
    def tearDownClass(cls):
        auth.set_current(None)

    def setUp(self):
        alarm_bus().reset()

    def _process(self, ms: int = 60) -> None:
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def _plates_page(self):
        from ppsecurity.ui.plates_page import PlatesPage
        page = PlatesPage(AppState(), self.manager)
        self.addCleanup(page.shutdown)
        return page

    # --- placas ------------------------------------------------------------------
    def test_tela_monta_com_mosaico_e_visoes(self):
        from ppsecurity.ui.mosaic import CameraMosaic
        page = self._plates_page()
        self.assertIsInstance(page.mosaic, CameraMosaic)
        self.assertIs(page.mosaic.bottom, page.strip)
        self.assertIs(page.mosaic.side, page.panel)
        self.assertEqual(page.stack.count(), 3)  # câmeras, leituras, veículos e grupos
        page.views.set_current(2)
        self.assertEqual(page.stack.currentIndex(), 2)
        page.groups.setCurrentRow(0)
        self.assertGreaterEqual(page.groups.count(), 4)  # Visão geral, VIP, Lista negra, Alto risco
        self.assertGreater(page.reads.rowCount(), 0)
        self.assertFalse(page.strip_visible())  # sem câmera aberta, sem faixa

    def test_faixa_so_com_uma_camera(self):
        page = self._plates_page()
        page.mosaic.open_channels([self.ch1])
        self._process()
        self.assertTrue(page.strip_visible())
        newest = [r.id for r in sorted(self.reads, key=lambda r: r.created_at, reverse=True)][:6]
        self.assertEqual(page.strip.keys(), newest)
        # Nova leitura nesta câmera entra à esquerda; de outra câmera, não.
        r = db.PlateRead(plate="NEW1C23", channel_id=self.ch1, image_path=str(self.img))
        other = db.PlateRead(plate="OTH1C23", channel_id=self.ch3)
        db.session().add_all([r, other])
        db.session().commit()
        self.manager.plate_read.emit(r.id)
        self.manager.plate_read.emit(other.id)
        self.assertEqual(page.strip.keys()[0], r.id)
        self.assertNotIn(other.id, page.strip.keys())
        self.assertEqual(len(page.strip.keys()), 6)
        # Duas câmeras: some a faixa; o histórico continua no topo e no painel.
        page.mosaic.open_channels([self.ch2])
        self._process()
        self.assertFalse(page.strip_visible())
        page.mosaic.grid.apply_view(4, [self.ch2])
        self._process()
        self.assertTrue(page.strip_visible())
        self.assertEqual(page.strip_channel, self.ch2)
        db.session().delete(r)
        db.session().delete(other)
        db.session().commit()

    def test_clicar_na_faixa_abre_cadastro_preenchido(self):
        from ppsecurity.ui import plates_page as pp
        page = self._plates_page()
        read = db.session().scalars(select(db.PlateRead).where(db.PlateRead.plate == "AAA7B77")).first()
        dlg = page.register_dialog(read.id)
        self.assertIsInstance(dlg, pp.VehicleDialog)
        self.assertEqual(dlg.plate.text(), "AAA7B77")
        self.assertIsNotNone(dlg.new_photo)  # foto da câmera já vem no cadastro
        self.assertIsNone(dlg.vehicle)
        self.assertEqual(dlg.group.currentText(), "Visão geral")  # placa nova não entra com alarme
        known = db.session().scalars(select(db.PlateRead).where(db.PlateRead.plate == "BAD1A23")).first()
        self.assertIsNotNone(page.register_dialog(known.id).vehicle)  # placa já cadastrada: edita
        page.mosaic.open_channels([self.ch1])
        self._process()
        with mock.patch.object(pp.VehicleDialog, "exec", return_value=0) as ex:
            page.strip.item_clicked.emit(page.strip.keys()[0])
        ex.assert_called_once()

    def test_painel_segue_a_camera_e_respeita_a_licenca(self):
        page = self._plates_page()
        page.mosaic.open_channels([self.ch1])
        page.mosaic.open_channels([self.ch2])
        self._process()
        page.mosaic.grid.select(page.mosaic.grid.tiles[1])
        self.assertEqual(page.panel_channel, self.ch2)
        self.assertEqual(page.camera_card.channel_id, self.ch2)
        self.assertTrue(page.enable.isEnabled())
        # As últimas leituras do painel são desta câmera
        texts = [page.recent.item(i).text() for i in range(page.recent.count())]
        self.assertTrue(any("BAD1A23" in t for t in texts))
        page.enable.setChecked(True)
        self.assertTrue(db.session().get(db.Channel, self.ch2).plate_enabled)
        # Demonstração: só 1 câmera com placa. A segunda é recusada.
        page.mosaic.grid.select(page.mosaic.grid.tiles[0])
        self.assertEqual(page.panel_channel, self.ch1)
        with mock.patch("ppsecurity.ui.function_panel.QMessageBox.warning") as warn:
            page.enable.setChecked(True)
        warn.assert_called_once()
        self.assertFalse(page.enable.isChecked())
        self.assertFalse(db.session().get(db.Channel, self.ch1).plate_enabled)
        page.mosaic.grid.select(page.mosaic.grid.tiles[1])
        page.enable.setChecked(False)
        self.assertFalse(db.session().get(db.Channel, self.ch2).plate_enabled)

    def test_historico_filtros(self):
        from ppsecurity.ui import plates_page as pp
        day0 = self.base.replace(hour=0)
        day1 = self.base.replace(hour=23, minute=59)
        self.assertEqual(len(pp.search_reads(day0, day1, channel_id=self.ch1)), 8)
        self.assertEqual(len(pp.search_reads(self.base + timedelta(minutes=2),
                                             self.base + timedelta(minutes=4), channel_id=self.ch1)), 3)
        self.assertEqual([r.plate for r in pp.search_reads(day0, day1, plate_part="aaa-3")], ["AAA3B33"])
        self.assertEqual([r.plate for r in pp.search_reads(day0, day1,
                                                           group_id=self.groups["Lista negra"].id)],
                         ["BAD1A23"])
        self.assertEqual(len(pp.search_reads(day0, day1, group_id=pp.NO_GROUP)), 8)
        self.assertEqual(pp.search_reads(day0 - timedelta(days=1), day1,
                                         group_id=self.groups["VIP"].id)[0].plate, "VIP2B34")

        dlg = pp.PlateHistoryDialog(None, self.ch1)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(dlg.channel.currentData(), self.ch1)
        from PySide6.QtCore import QDateTime
        dlg.d_from.setDateTime(QDateTime(self.base.date(), self.base.time().replace(hour=0)))
        dlg.d_to.setDateTime(QDateTime(self.base.date(), self.base.time().replace(hour=23, minute=59)))
        dlg.plate.setText("B5")
        reads = dlg.search()
        self.assertEqual([r.plate for r in reads], ["AAA5B55"])
        self.assertEqual(dlg.list.count(), 1)
        self.assertFalse(dlg.list.item(0).icon().isNull())  # miniatura da leitura
        last = db.session().scalars(select(db.AuditLog).order_by(db.AuditLog.id.desc())).first()
        self.assertEqual(last.action, "Consulta de placas")  # LGPD: consulta registrada
        self.assertIn("B5", last.detail)
        built = dlg.register_dialog(reads[0].id)
        self.assertEqual(built.plate.text(), "AAA5B55")
        with mock.patch.object(pp.VehicleDialog, "exec", return_value=0) as ex:
            dlg.list.itemClicked.emit(dlg.list.item(0))
        ex.assert_called_once()
        # Grupo: Lista negra em todas as câmeras
        dlg.channel.setCurrentIndex(0)
        dlg.plate.clear()
        dlg.group.setCurrentIndex(dlg.group.findData(self.groups["Lista negra"].id))
        self.assertEqual([r.plate for r in dlg.search()], ["BAD1A23"])

    def test_exportar_csv_pede_supervisao(self):
        from ppsecurity.ui import plates_page as pp
        dlg = pp.PlateHistoryDialog(None)
        self.addCleanup(dlg.deleteLater)
        dlg.d_from.setDateTime(dlg.d_from.dateTime().addDays(-2))
        self.assertTrue(dlg.search())
        out = self.tmp / "leituras.csv"
        with mock.patch("ppsecurity.ui.authorize.require_supervisor", return_value=False) as req, \
                mock.patch.object(pp.QFileDialog, "getSaveFileName", return_value=(str(out), "")) as ask:
            dlg._export_csv()
        req.assert_called_once()
        ask.assert_not_called()
        self.assertFalse(out.exists())
        with mock.patch("ppsecurity.ui.authorize.require_supervisor", return_value=True), \
                mock.patch.object(pp.QFileDialog, "getSaveFileName", return_value=(str(out), "")), \
                mock.patch.object(pp.QMessageBox, "information"):
            dlg._export_csv()
        text = out.read_text(encoding="utf-8-sig")
        self.assertIn("BAD1A23", text)
        self.assertIn("Lista negra", text)
        last = db.session().scalars(select(db.AuditLog).order_by(db.AuditLog.id.desc())).first()
        self.assertEqual(last.action, "Exportação de leituras de placas")

    def test_placa_de_grupo_com_alarme_dispara_o_alarme(self):
        """A leitura vira Event pelo gerenciador; a janela principal pisca a câmera e toca."""
        from ppsecurity.ui.main_window import MainWindow
        with mock.patch("ppsecurity.analytics.alarm.winsound"):
            win = MainWindow()
            self.addCleanup(win.close)
            before = db.session().query(db.Event).count()
            img = cv2.imencode(".jpg", np.full((40, 120, 3), 90, np.uint8))[1].tobytes()
            win.analytics._handle({"type": "plate", "channel_id": self.ch3, "plate": "BAD1A23",
                                   "confidence": 0.93, "image": img, "time": datetime.now()})
            self.assertEqual(db.session().query(db.Event).count(), before + 1)
            ev = db.session().scalars(select(db.Event).order_by(db.Event.id.desc())).first()
            self.assertEqual((ev.kind, ev.priority, ev.channel_id), (db.EV_PLATE, "Alta", self.ch3))
            self.assertIn(self.ch3, alarm_bus().active_channels())
            # Placa sem grupo com alarme: só a leitura, sem evento.
            alarm_bus().reset()
            win.analytics._handle({"type": "plate", "channel_id": self.ch3, "plate": "ZZZ9Z99",
                                   "confidence": 0.9, "image": img, "time": datetime.now()})
            self.assertEqual(db.session().query(db.Event).count(), before + 1)
            self.assertNotIn(self.ch3, alarm_bus().active_channels())
            alarm_bus().reset()

    # --- estacionamento e mapa de calor ---------------------------------------
    def test_estacionamento_painel_segue_a_camera(self):
        from ppsecurity.ui import parking_page as pp
        lot = db.ParkingLot(name="Clientes", capacity=10, entry_channels=str(self.ch1))
        db.session().add(lot)
        db.session().commit()
        self.addCleanup(lambda: (db.session().delete(lot), db.session().commit()))
        page = pp.ParkingPage(AppState(), self.manager)
        self.addCleanup(page.shutdown)
        self.assertEqual(page.stack.count(), 2)
        page.mosaic.open_channels([self.ch1])
        page.mosaic.open_channels([self.ch3])
        self._process()
        page.mosaic.grid.select(page.mosaic.grid.tiles[0])
        self.assertEqual(page.camera_card.channel_id, self.ch1)
        self.assertEqual(page.role_combos[lot.id].currentText(), pp.ROLE_ENTRY)
        page.mosaic.grid.select(page.mosaic.grid.tiles[1])
        self.assertEqual(page.panel_channel, self.ch3)
        self.assertEqual(page.role_combos[lot.id].currentText(), pp.ROLE_NONE)
        page.role_combos[lot.id].setCurrentText(pp.ROLE_EXIT)  # vira saída do estacionamento
        db.session().refresh(lot)
        self.assertEqual(pp.channel_ids(lot.exit_channels), [self.ch3])
        self.assertEqual(page.role_combos[lot.id].currentText(), pp.ROLE_EXIT)
        self.assertTrue(page.set_camera_role(lot.id, self.ch3, pp.ROLE_ENTRY))
        self.assertEqual(pp.channel_ids(lot.entry_channels), [self.ch1, self.ch3])
        self.assertEqual(pp.channel_ids(lot.exit_channels), [])
        page.set_camera_role(lot.id, self.ch3, pp.ROLE_NONE)
        self.assertEqual(pp.channel_ids(lot.entry_channels), [self.ch1])
        page.views.set_current(1)
        self.assertEqual(page.stack.currentIndex(), 1)
        self.assertEqual(page.lot_title.text(), "Clientes")

    def test_mapa_de_calor_painel_segue_a_camera(self):
        from ppsecurity.ai import heatmap
        from ppsecurity.ui.heatmap_page import HeatmapPage
        acc = heatmap.HeatmapAccumulator(self.ch2)
        for i in range(12):
            acc.add(0.5, 0.5 + i * 0.01)
        acc.flush()
        # Os arquivos do mapa são por número de canal: outro teste pode ter gravado no mesmo.
        total2 = int(heatmap.load(self.ch2, date.today(), date.today())[0].sum())
        self.assertGreaterEqual(total2, 12)
        page = HeatmapPage(AppState(), self.manager)
        self.addCleanup(page.shutdown)
        page.mosaic.open_channels([self.ch1])
        page.mosaic.open_channels([self.ch2])
        self._process()
        page.mosaic.grid.select(page.mosaic.grid.tiles[1])
        self.assertEqual(page.panel_channel, self.ch2)
        self.assertEqual(page.camera_card.channel_id, self.ch2)
        self.assertEqual(page.s_total.value.text(), f"{total2:,}".replace(",", "."))
        self.assertEqual(page.channel.currentData(), self.ch2)  # o mapa ampliado acompanha
        page.enable.setChecked(True)
        self.assertTrue(db.session().get(db.Channel, self.ch2).heatmap_enabled)
        page.mosaic.grid.select(page.mosaic.grid.tiles[0])
        self.assertEqual(page.panel_channel, self.ch1)
        self.assertFalse(page.enable.isChecked())
        grid, _ = heatmap.load(self.ch1, date.today(), date.today())  # outro teste pode ter gravado
        self.assertEqual(page.s_total.value.text(), f"{int(grid.sum()):,}".replace(",", "."))
        page.side_period.setCurrentIndex(2)
        page.show_map(self.ch2)
        self.assertEqual(page.stack.currentIndex(), 1)
        self.assertEqual(page.channel.currentData(), self.ch2)
        with mock.patch("ppsecurity.ui.authorize.require_supervisor", return_value=False) as req, \
                mock.patch("ppsecurity.ui.heatmap_page.QFileDialog.getSaveFileName") as ask:
            page._export()
        req.assert_called_once()
        ask.assert_not_called()
        db.session().get(db.Channel, self.ch2).heatmap_enabled = False
        db.session().commit()


if __name__ == "__main__":
    unittest.main()
