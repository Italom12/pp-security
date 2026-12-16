"""Gravação por agenda e por evento: agenda semanal e limpeza dos trechos sem alarme."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtWidgets import QApplication

from ppsecurity.core import db
from ppsecurity.recording import recorder, storage


class ModosTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "modos.db")
        db.set_setting("recordings_dir", str(cls.tmp / "gravacoes"))
        dev = db.Device(name="Cam", host="10.0.0.9", protocol=db.PROTO_RTSP)
        dev.set_channel_count(1)
        db.session().add(dev)
        db.session().commit()
        cls.channel = dev.channels[0]

    def test_agenda(self):
        monday_9 = datetime(2026, 11, 9, 9, 30)  # segunda-feira
        sunday_9 = datetime(2026, 11, 15, 9, 30)
        self.assertTrue(recorder.schedule_active(db.BUSINESS_HOURS, monday_9))
        self.assertFalse(recorder.schedule_active(db.BUSINESS_HOURS, sunday_9))
        self.assertFalse(recorder.schedule_active("0" * 168, monday_9))
        self.assertTrue(recorder.schedule_active("", monday_9))  # sem agenda: horário comercial

    def test_evento_guarda_so_perto_do_alarme(self):
        ch = self.channel
        ch.record_mode = db.RECORD_EVENT
        db.session().commit()
        folder = storage.channel_dir(recorder.recordings_root(), ch.id)
        folder.mkdir(parents=True, exist_ok=True)
        base = datetime.now().replace(microsecond=0) - timedelta(minutes=30)
        for i in range(60):  # 10 minutos em trechos de 10 s
            start = base + timedelta(seconds=10 * i)
            (folder / f"{start:{storage.NAME_FORMAT}}{storage.EXT}").write_bytes(b"x")
        alarm = base + timedelta(minutes=5)
        rec = recorder.RecorderManager()
        try:
            db.session().add(db.RecordKeep(channel_id=ch.id, start=alarm - timedelta(seconds=10),
                                           end=alarm + timedelta(seconds=30)))
            db.session().commit()
            rec.prune_event_buffers()
        finally:
            rec.stop_all()
        left = sorted(storage.parse_start(p) for p in folder.glob(f"*{storage.EXT}"))
        self.assertEqual(len(left), 4)  # trechos de 10 s cobrindo de 10 s antes a 30 s depois
        self.assertLessEqual(left[0], alarm - timedelta(seconds=10))
        self.assertGreaterEqual(left[-1], alarm + timedelta(seconds=20))


def _segment(folder: Path, start: datetime, size: int = 1) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / f"{start:{storage.NAME_FORMAT}}{storage.EXT}"
    p.write_bytes(b"x" * size)
    return p


class ArmazenamentoPorNvrTests(unittest.TestCase):
    """Dias de gravação por NVR: limpeza com prazo próprio e estimativa de quantos dias cabem."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "nvr.db")
        cls.root = cls.tmp / "gravacoes"
        db.set_setting("recordings_dir", str(cls.root))
        db.set_setting("retention_days", 10)
        cls.a = db.Device(name="NVR A", host="10.0.0.1", protocol=db.PROTO_INTELBRAS,
                          retention_days=2)
        cls.a.set_channel_count(2)
        cls.b = db.Device(name="NVR B", host="10.0.0.2", protocol=db.PROTO_INTELBRAS)
        cls.b.set_channel_count(1)
        db.session().add_all([cls.a, cls.b])
        db.session().commit()

    def test_prazo_por_dispositivo(self):
        by_device, by_channel = recorder.retention_map()
        self.assertEqual(by_device[self.a.id], 2)
        self.assertEqual(by_device[self.b.id], 10)  # 0 = padrão geral
        self.assertEqual(recorder.device_retention(self.b), 10)
        for ch in self.a.channels:
            self.assertEqual(by_channel[ch.id], 2)
        self.assertEqual(by_channel[self.b.channels[0].id], 10)

    def test_limpeza_respeita_prazo_de_cada_nvr(self):
        now = datetime.now().replace(microsecond=0)
        a1 = storage.channel_dir(self.root, self.a.channels[0].id)
        a2 = storage.channel_dir(self.root, self.a.channels[1].id)
        b1 = storage.channel_dir(self.root, self.b.channels[0].id)
        old_a = _segment(a1, now - timedelta(days=5))
        kept_a = _segment(a1, now - timedelta(days=1))
        newest_a = _segment(a1, now - timedelta(minutes=10))
        only_a2 = _segment(a2, now - timedelta(days=3))  # vencido, mas é o único do canal
        old_b = _segment(b1, now - timedelta(days=5))
        very_old_b = _segment(b1, now - timedelta(days=12))
        _, by_channel = recorder.retention_map()
        removed = storage.cleanup(self.root, recorder.retention_days(), 0, by_channel)
        self.assertEqual(removed, 3)
        self.assertFalse(old_a.exists(), "NVR A guarda só 2 dias")
        self.assertTrue(kept_a.exists())
        self.assertTrue(newest_a.exists())
        self.assertFalse(only_a2.exists(), "o prazo vale mesmo para o único trecho do canal")
        self.assertTrue(old_b.exists(), "NVR B usa o padrão de 10 dias")
        self.assertFalse(very_old_b.exists())
        # Faltando espaço, apaga do mais antigo para o mais novo, mas nunca o último de cada canal.
        removed = storage.cleanup(self.root, 1000, 10 ** 9, by_channel)
        self.assertEqual(removed, 1)
        self.assertFalse(kept_a.exists())
        self.assertTrue(newest_a.exists())
        self.assertTrue(old_b.exists())

    def test_medicao_do_ritmo(self):
        root = self.tmp / "medida"
        ch = 77
        now = datetime.now().replace(microsecond=0)
        folder = storage.channel_dir(root, ch)
        for i in range(12):  # 1 h de trechos de 5 min, 1 MB cada
            _segment(folder, now - timedelta(minutes=60 - 5 * i), 1024 * 1024)
        _segment(folder, now - timedelta(days=2), 50 * 1024 * 1024)  # fora da janela de 24 h
        rate, hours = storage.usage_rate(root, [ch])
        self.assertAlmostEqual(hours, 1.0, delta=0.05)
        self.assertAlmostEqual(rate / (1024 * 1024), 12.0, delta=0.7)
        self.assertEqual(storage.usage_rate(root, [999]), (0.0, 0.0))
        self.assertEqual(storage.folder_size(root), 62 * 1024 * 1024)

    def test_hd_do_nvr(self):
        from ppsecurity.devices.nvr_storage import parse_storage_info
        gb = 1024 ** 3
        text = (f"list.info[0].Detail[0].TotalBytes={4000 * gb}.000000\r\n"
                f"list.info[0].Detail[0].UsedBytes={1000 * gb}.000000\r\n"
                f"list.info[1].Detail[0].TotalBytes={2000 * gb}\r\n"
                f"list.info[1].Detail[0].UsedBytes={2000 * gb}\r\n"
                "list.info[0].State=Success\r\n")
        free, total = parse_storage_info(text)
        self.assertAlmostEqual(total, 6000)
        self.assertAlmostEqual(free, 3000)
        self.assertIsNone(parse_storage_info("Error\r\nBad Request!"))

    def test_estimativa_de_dias(self):
        gb = 1024 ** 3
        rate = gb  # 1 GB por hora = 24 GB por dia
        self.assertAlmostEqual(storage.estimate_days(rate, 240 * gb), 10.0)
        # Outro NVR guardando 5 dias ocupa 120 GB: sobram 5 dias.
        self.assertAlmostEqual(storage.estimate_days(rate, 240 * gb, [(rate, 5)]), 5.0)
        # Se o outro pede mais do que cabe, vale a parte proporcional (o mais antigo é sobrescrito).
        self.assertAlmostEqual(storage.estimate_days(rate, 240 * gb, [(rate, 100)]), 5.0)
        self.assertIsNone(storage.estimate_days(0, 240 * gb))
        fits = storage.estimate_all({1: rate, 2: rate, 3: 0.0}, {1: 2, 2: 100, 3: 30}, 240 * gb)
        self.assertAlmostEqual(fits[1], 5.0)   # 2 dias pedidos cabem (5 >= 2)
        self.assertAlmostEqual(fits[2], 8.0)   # 240 - 48 do NVR 1 = 192 GB = 8 dias < 100
        self.assertIsNone(fits[3])

    def test_tela_de_gravacao(self):
        from ppsecurity.ui.recording_page import RecordingPage
        from ppsecurity.ui.widgets import AppState
        rec = recorder.RecorderManager()
        try:
            page = RecordingPage(AppState(), rec)
            self.assertEqual(page.dev_table.rowCount(), 2)
            self.assertTrue(page.dev_table.isColumnHidden(4))  # "HD do NVR" só quando responde
            deadline = datetime.now() + timedelta(seconds=10)
            while page.meter.last is None and datetime.now() < deadline:
                self.app.processEvents()
            self.assertIsNotNone(page.meter.last)
            page._on_measured(page.meter.last)
            self.assertIn("Disco das gravações", page.measure_note.text())
            page._on_nvr_disk(self.a.id, (320.0, 1863.0))
            self.assertFalse(page.dev_table.isColumnHidden(4))
            self.assertIn("HD do NVR", page.dev_table.item(0, 4).text())
            spin = page.dev_table.cellWidget(0, 1)
            spin.setValue(7)
            self.assertEqual(db.session().get(db.Device, self.a.id).retention_days, 7)
            page.grab()
        finally:
            rec.stop_all()


if __name__ == "__main__":
    unittest.main()
