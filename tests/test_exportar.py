"""Exportação de vídeo (MP4 a partir dos .mkv gravados) e janela solta de reprodução."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import cv2
from PySide6.QtWidgets import QApplication

from ppsecurity.core import db
from ppsecurity.recording import storage
from ppsecurity.recording.ffmpeg import NO_WINDOW, ffmpeg_exe
from ppsecurity.ui import theme
from ppsecurity.ui.widgets import AppState
from ppsecurity.video.export import plan_export, suggested_name


def _make_segment(folder: Path, start: datetime, seconds: int) -> None:
    """Grava um .mkv de teste (10 quadros/s, um quadro-chave por segundo) com o nome do horário."""
    path = folder / f"{start:{storage.NAME_FORMAT}}{storage.EXT}"
    cmd = [ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=10:duration={seconds}",
           "-c:v", "mpeg4", "-g", "10", "-q:v", "5", str(path)]
    subprocess.run(cmd, check=True, capture_output=True, creationflags=NO_WINDOW, timeout=60)
    end_ts = (start + timedelta(seconds=seconds)).timestamp()
    os.utime(path, (end_ts, end_ts))


def _finished(reader) -> bool:
    try:
        return reader.isFinished()
    except RuntimeError:  # já apagado pelo Qt depois de terminar
        return True


class PlanoTests(unittest.TestCase):
    def test_plano_e_buracos(self):
        t0 = datetime(2026, 1, 1, 10, 0, 0)
        segs = [storage.Segment(Path("a.mkv"), t0, t0 + timedelta(seconds=8)),
                storage.Segment(Path("b.mkv"), t0 + timedelta(seconds=10), t0 + timedelta(seconds=18))]
        plan = plan_export(segs, t0 + timedelta(seconds=5), t0 + timedelta(seconds=13))
        self.assertEqual(len(plan.parts), 2)
        self.assertEqual(plan.gaps, [(t0 + timedelta(seconds=8), t0 + timedelta(seconds=10))])
        self.assertAlmostEqual(plan.recorded_seconds, 6.0)
        self.assertAlmostEqual(plan.parts[0].offset, 5.0)
        self.assertFalse(plan.complete)
        empty = plan_export(segs, t0 + timedelta(seconds=30), t0 + timedelta(seconds=40))
        self.assertFalse(empty.has_recording)
        self.assertEqual(len(empty.gaps), 1)
        self.assertEqual(suggested_name("Caixa 1: entrada/saída", t0), "Caixa 1_ entrada_saída_2026-01-01_10-00-00.mp4")


class ExportarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "exportar.db")
        cls.root = cls.tmp / "gravacoes"
        db.set_setting("recordings_dir", str(cls.root))
        dev = db.Device(name="NVR teste", host="10.9.9.9", protocol=db.PROTO_INTELBRAS)
        dev.set_channel_count(2)
        db.session().add(dev)
        db.session().commit()
        dev.channels[0].name = "Entrada"
        dev.channels[1].name = "Caixa"
        db.session().commit()
        cls.a, cls.b = dev.channels[0].id, dev.channels[1].id
        # Ontem às 10h: canal A tem dois trechos emendados (0–8 s e 8–16 s); B tem um buraco (0–8, 10–18).
        cls.base = (datetime.now() - timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        for ch, offsets in ((cls.a, (0, 8)), (cls.b, (0, 10))):
            folder = storage.channel_dir(cls.root, ch)
            folder.mkdir(parents=True)
            for off in offsets:
                _make_segment(folder, cls.base + timedelta(seconds=off), 8)
        cls.state = AppState()

    def _process(self, ms: int) -> None:
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def _wait(self, cond, ms: int = 5000) -> bool:
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        return cond()

    def _dialog(self, channel_id, start, end):
        from ppsecurity.ui.playback_window import ExportDialog
        dlg = ExportDialog(self.state, channel_id, start)
        dlg.show()
        dlg.set_interval(start, end)
        return dlg

    def test_exportar_mp4_entre_trechos(self):
        start, end = self.base + timedelta(seconds=5), self.base + timedelta(seconds=11)
        dlg = self._dialog(self.a, start, end)
        try:
            self.assertEqual(dlg.camera.currentText(), "NVR teste — Entrada")
            self.assertIsNotNone(dlg.plan)
            self.assertEqual(len(dlg.plan.parts), 2)       # atravessa a emenda dos dois arquivos
            self.assertEqual(dlg.plan.gaps, [])
            self.assertFalse(dlg.warning.isVisible())
            self.assertTrue(dlg.btn_export.isEnabled())
            self.assertTrue(dlg.dest.text().endswith(".mp4"))
            self.assertIn("Entrada_", dlg.dest.text())
            out = self.tmp / "saida" / "clipe.mp4"
            dlg._dest_custom = True
            dlg.dest.setText(str(out))
            with mock.patch("ppsecurity.ui.authorize.require_supervisor", return_value=True) as req:
                self.assertTrue(dlg.export())
                req.assert_called_once_with(dlg, "Exportar vídeo")
            self.assertIsNotNone(dlg.worker)
            self.assertTrue(dlg.progress.isVisible())
            self.assertTrue(self._wait(lambda: dlg.worker is None, 90000), dlg.status.text())
            self.assertEqual(dlg.result_path, out, dlg.status.text())
            self.assertTrue(out.is_file())
            self.assertTrue(dlg.btn_open.isVisible())
            cap = cv2.VideoCapture(str(out))
            try:
                self.assertTrue(cap.isOpened())
                frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
                fps = cap.get(cv2.CAP_PROP_FPS)
            finally:
                cap.release()
            self.assertAlmostEqual(frames / fps, 6.0, delta=0.3)
            logs = db.session().query(db.AuditLog).filter_by(action="Vídeo exportado").all()
            self.assertEqual(len(logs), 1)
            self.assertIn("clipe.mp4", logs[0].detail)
        finally:
            dlg.close()
        self._process(100)

    def test_exportacao_bloqueada_sem_supervisao(self):
        start, end = self.base + timedelta(seconds=1), self.base + timedelta(seconds=4)
        dlg = self._dialog(self.a, start, end)
        try:
            out = self.tmp / "bloqueado.mp4"
            dlg._dest_custom = True
            dlg.dest.setText(str(out))
            with mock.patch("ppsecurity.ui.authorize.require_supervisor", return_value=False):
                self.assertFalse(dlg.export())
            self.assertIsNone(dlg.worker)
            self.assertFalse(out.exists())
            self.assertIn("autorização", dlg.status.text())
        finally:
            dlg.close()
        self._process(100)

    def test_previa_carrega_e_avisos(self):
        start, end = self.base + timedelta(seconds=2), self.base + timedelta(seconds=6)
        dlg = self._dialog(self.a, start, end)
        try:
            reader = dlg.preview.reader
            self.assertIsNotNone(reader)
            self.assertTrue(self._wait(lambda: reader.position is not None and dlg.preview.view._image is not None))
            self.assertAlmostEqual((reader.position - start).total_seconds(), 0.0, delta=0.5)
            self.assertEqual(dlg.preview.slider.maximum(), 40)
            # Tocar até o fim: para sozinho no fim do período.
            dlg.preview.set_playing(True)
            self.assertTrue(self._wait(lambda: dlg.preview.clock.paused, 8000))
            self.assertEqual(dlg.preview.clock.now(), end)

            # Período com buraco (canal B): avisa, mas deixa exportar.
            dlg.camera.setCurrentIndex(dlg.camera.findData(self.b))
            dlg.set_interval(self.base + timedelta(seconds=5), self.base + timedelta(seconds=13))
            self.assertEqual(len(dlg.plan.gaps), 1)
            self.assertTrue(dlg.warning.isVisible())
            self.assertIn("sem gravação", dlg.warning.text())
            self.assertTrue(dlg.btn_export.isEnabled())
            self.assertTrue(self._wait(lambda: _finished(reader), 3000))  # leitor antigo liberado

            # Sem gravação alguma: não deixa exportar.
            dlg.set_interval(self.base + timedelta(minutes=5), self.base + timedelta(minutes=6))
            self.assertFalse(dlg.plan.has_recording)
            self.assertFalse(dlg.btn_export.isEnabled())
            self.assertTrue(dlg.warning.isVisible())
            self.assertIsNone(dlg.preview.reader)

            # Modo "hora final" mantém o período.
            dlg.set_interval(start, end)
            dlg.mode.button(1).click()
            self.assertEqual(dlg.interval(), (start, end))
            self.assertTrue(dlg.end_time.isVisible())
            last = dlg.preview.reader
        finally:
            dlg.close()
        self.assertTrue(self._wait(lambda: _finished(last), 3000))
        self._process(100)

    def test_janela_solta(self):
        from ppsecurity.ui.playback_window import open_playback_window, playback_windows
        when = self.base + timedelta(seconds=3)
        win = open_playback_window(self.state, self.a, when)
        try:
            self.assertIn(win, playback_windows())
            self.assertTrue(win.isVisible())
            self.assertEqual(win.windowTitle(), "Reprodução — Entrada")
            page = win.page
            tile = page.tiles[0]
            self.assertEqual(tile.channel_id, self.a)
            reader = tile.reader
            self.assertIsNotNone(reader)
            self.assertFalse(page.clock.paused)
            self.assertTrue(self._wait(lambda: reader.position is not None))
            self.assertLess(abs((reader.position - when).total_seconds()), 2.0)
            # Os controles da reprodução estão lá.
            for w in (page.calendar, page.timeline, page.btn_play, page.btn_back, page.btn_fwd,
                      page.btn_step, page.speed, page.goto_time):
                self.assertTrue(w.isVisible())
        finally:
            win.close()
        self._process(100)
        self.assertNotIn(win, playback_windows())
        self.assertTrue(_finished(reader))

    def test_janela_solta_padrao_cinco_minutos(self):
        from ppsecurity.ui.playback_window import open_playback_window
        win = open_playback_window(self.state, self.b)
        try:
            now = win.page.clock.now()
            self.assertIsNotNone(now)
            self.assertAlmostEqual((datetime.now() - now).total_seconds(), 300, delta=5)
        finally:
            win.close()
        self._process(100)


if __name__ == "__main__":
    unittest.main()
