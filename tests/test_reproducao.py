"""Reprodução sincronizada: dois canais com gravações curtas de verdade (.mkv gerados pelo ffmpeg)."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtWidgets import QApplication

from ppsecurity.core import db
from ppsecurity.recording import storage
from ppsecurity.recording.ffmpeg import NO_WINDOW, ffmpeg_exe
from ppsecurity.ui import theme
from ppsecurity.ui.widgets import AppState
from ppsecurity.video.playback import STATUS_GAP, MasterClock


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


class ClockTests(unittest.TestCase):
    def test_relogio_mestre(self):
        clock = MasterClock()
        self.assertIsNone(clock.now())
        t0 = datetime(2026, 1, 1, 12, 0, 0)
        clock.seek(t0)
        self.assertEqual(clock.now(), t0)  # começa pausado
        clock.set_speed(4.0)
        clock.set_paused(False)
        time.sleep(0.25)
        clock.set_paused(True)
        elapsed = (clock.now() - t0).total_seconds()
        self.assertAlmostEqual(elapsed, 1.0, delta=0.4)
        gen = clock.generation
        clock.advance(0.1)
        self.assertEqual(clock.generation, gen)  # quadro a quadro não reposiciona os arquivos


class ReproducaoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "reproducao.db")
        cls.root = cls.tmp / "gravacoes"
        db.set_setting("recordings_dir", str(cls.root))
        dev = db.Device(name="DVR teste", host="10.9.9.9", protocol=db.PROTO_INTELBRAS)
        dev.set_channel_count(2)
        db.session().add(dev)
        db.session().commit()
        cls.a, cls.b = dev.channels[0].id, dev.channels[1].id
        # Ontem: canal A tem 0–8 s e 10–18 s; canal B só 0–8 s.
        cls.base = (datetime.now() - timedelta(days=1)).replace(microsecond=0)
        for ch, offsets in ((cls.a, (0, 10)), (cls.b, (0,))):
            folder = storage.channel_dir(cls.root, ch)
            folder.mkdir(parents=True)
            for off in offsets:
                _make_segment(folder, cls.base + timedelta(seconds=off), 8)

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

    def _near(self, reader, target: datetime, tol: float = 0.35) -> bool:
        return reader.position is not None and abs((reader.position - target).total_seconds()) <= tol

    def test_varios_canais_sincronizados(self):
        from ppsecurity.ui.playback_page import PlaybackPage
        page = PlaybackPage(AppState())
        page.resize(1280, 800)
        page.show()
        readers = []
        try:
            page.set_layout(4)
            self.assertEqual(page.count, 4)
            self.assertTrue(page.open_channel(self.a, page.tiles[0]))
            self.assertTrue(page.open_channel(self.b, page.tiles[1]))
            ta, tb = page.tiles[0], page.tiles[1]
            readers = [ta.reader, tb.reader]
            self.assertTrue(all(r is not None and r.isRunning() for r in readers))

            # O calendário marca o dia com gravação; a linha do tempo mostra os dois canais.
            day = self.base.date()
            self.assertEqual(page.calendar.selectedDate().toPython(), day)
            page.select(ta)
            self.assertEqual(len(page.timeline.segments), 2)
            self.assertEqual(len(page.timeline.others), 1)

            # Salto: as duas janelas vão ao mesmo horário.
            target = self.base + timedelta(seconds=3)
            page.seek(target)
            self.assertTrue(self._wait(lambda: self._near(ta.reader, target) and self._near(tb.reader, target)),
                            f"posições {ta.reader.position} e {tb.reader.position}, alvo {target}")

            # Reproduzir: as duas andam juntas com o relógio.
            page.set_playing(True)
            self._process(1500)
            now = page.clock.now()
            self.assertGreater((now - target).total_seconds(), 1.0)
            for r in (ta.reader, tb.reader):
                self.assertTrue(self._near(r, now, 0.5), f"leitor em {r.position}, relógio {now}")

            # Pausar: o relógio e as janelas param.
            page.set_playing(False)
            self._process(300)
            frozen = page.clock.now()
            pos = (ta.reader.position, tb.reader.position)
            self._process(500)
            self.assertEqual(page.clock.now(), frozen)
            self.assertEqual((ta.reader.position, tb.reader.position), pos)

            # Quadro a quadro avança um pouco, sem voltar a tocar.
            page.step()
            self._process(300)
            self.assertTrue(page.clock.paused)
            self.assertGreater(ta.reader.position, pos[0])

            # Retomar.
            page.toggle_play()
            self.assertFalse(page.clock.paused)
            self._process(600)
            self.assertGreater(ta.reader.position, pos[0] + timedelta(seconds=0.3))

            # Horário em que só o canal A tem gravação: B avisa e A segue.
            gap = self.base + timedelta(seconds=12)
            page.set_playing(False)
            page.seek(gap)
            self.assertTrue(self._wait(lambda: self._near(ta.reader, gap) and tb.reader.status == STATUS_GAP))
            self.assertEqual(tb._status, STATUS_GAP)
            # B volta sozinho quando o horário comum chega a uma gravação dele.
            page.seek(self.base + timedelta(seconds=1))
            self.assertTrue(self._wait(lambda: tb.reader.status == "" and tb._image is not None))

            # Captura vai para a janela selecionada.
            page.select(tb)
            page._snapshot(page.selected)

            # Mudar para 1 janela libera o leitor da janela escondida.
            page.set_layout(1)
            self.assertIsNone(tb.reader)
            self.assertTrue(self._wait(lambda: _finished(readers[1]), 3000))

            # open_at com uma janela só usa a primeira.
            when = self.base + timedelta(seconds=5)
            page.open_at(self.b, when)
            self.assertEqual(ta.channel_id, self.b)
            self.assertTrue(self._wait(lambda: self._near(ta.reader, when, 1.0)))
            readers.append(ta.reader)
        finally:
            page.shutdown()
        for r in readers:
            self.assertTrue(_finished(r))
        self.assertTrue(all(t.reader is None for t in page.tiles))
        self.assertEqual(page._retiring, [])
        page.close()
        self._process(100)


if __name__ == "__main__":
    unittest.main()
