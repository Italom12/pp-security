"""Ao vivo: visualizações salvas, ronda e parede de vídeo (sem mostrar janela)."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ppsecurity.core import db
from ppsecurity.ui import theme, videowall
from ppsecurity.ui.live import LivePage, parse_ids
from ppsecurity.ui.widgets import AppState
from ppsecurity.video import stream


def _make_test_video(path: Path, seconds: int = 2) -> None:
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (320, 180))
    for i in range(seconds * 10):
        frame = np.zeros((180, 320, 3), np.uint8)
        cv2.putText(frame, str(i), (20, 100), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 200, 255), 3)
        out.write(frame)
    out.release()


class AoVivoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "ao_vivo.db")
        video = cls.tmp / "teste.avi"
        _make_test_video(video)
        ids = []
        for n in range(2):
            dev = db.Device(name=f"Câmera {n + 1}", host=str(video), protocol=db.PROTO_FILE)
            dev.set_channel_count(1)
            db.session().add(dev)
            db.session().commit()
            ids.append(dev.channels[0].id)
        cls.ch1, cls.ch2 = ids

    def _process(self, ms: int = 200) -> None:
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def _wait_image(self, tile) -> None:
        for _ in range(50):
            self._process(100)
            if tile._image is not None:
                return
        self.fail("o vídeo de teste não apareceu na janela")

    def _page(self) -> LivePage:
        page = LivePage(AppState())
        page.resize(1400, 800)
        page.show()
        self.addCleanup(page.deleteLater)
        return page

    def _readers(self, grid) -> list:
        return [t.reader for t in grid.tiles if t.reader is not None]

    def test_visualizacao_ronda_e_parede(self):
        a = self._page()
        # Janela 1 vazia, canal 2 na janela 2: a ordem tem de voltar igual.
        a.grid.set_layout(4)
        a.grid.open_channels([self.ch2], start=a.grid.tiles[1])
        a.grid.open_channels([self.ch1], start=a.grid.tiles[3])
        self.assertEqual(a.grid.channel_ids(), [0, self.ch2, 0, self.ch1])
        v1 = a.save_view("Entrada")
        self.assertEqual((v1.layout, v1.channel_ids), (4, f"0,{self.ch2},0,{self.ch1}"))
        # Mesmo nome substitui.
        self.assertEqual(a.save_view("Entrada").id, v1.id)

        a.grid.set_layout(1)
        a.grid.open_channels([self.ch1])
        v2 = a.save_view("Só câmera 1")
        self.assertEqual(parse_ids(v2.channel_ids), [self.ch1])

        # Mosaico vazio não é salvo.
        a.grid.close_all()
        self.assertIsNone(a.save_view("Vazia"))

        # Outra aba reabre a visualização nas janelas certas.
        b = self._page()
        self.assertTrue(b.apply_view(v1.id))
        self.assertEqual(b.grid.count, 4)
        self.assertTrue(b.layout_buttons.button(4).isChecked())
        self.assertEqual(b.grid.channel_ids(), [0, self.ch2, 0, self.ch1])
        self._wait_image(b.grid.tiles[1])

        # Ronda: passo manual, sem esperar o relógio.
        tour = db.Tour(name="Portaria", view_ids=f"{v1.id},{v2.id}", interval_s=10)
        db.session().add(tour)
        db.session().commit()
        self.assertTrue(b.start_tour(tour.id))
        self.assertFalse(b.tour_badge.isHidden())
        self.assertEqual(b.tour_label.text(), "Ronda: Portaria (1/2)")
        b.tour.tick()
        self.assertEqual(b.grid.count, 1)
        self.assertEqual(b.grid.channel_ids(), [self.ch1])
        self.assertEqual(b.tour_label.text(), "Ronda: Portaria (2/2)")
        # Janela ampliada: a ronda espera.
        b.grid.toggle_maximize(b.grid.tiles[0])
        b.tour.tick()
        self.assertEqual(b.grid.count, 1)
        self.assertEqual(b.tour_label.text(), "Ronda pausada: Portaria (2/2)")
        b.grid.toggle_maximize(b.grid.tiles[0])
        b.tour.tick()
        self.assertEqual(b.grid.channel_ids(), [0, self.ch2, 0, self.ch1])
        self.assertEqual(b.tour_label.text(), "Ronda: Portaria (1/2)")
        self.assertTrue(b.tour.timer.isActive())

        # Parede de vídeo no único monitor (offscreen).
        screen = QGuiApplication.screens()[0]
        wall = b.send_to_screen(screen)
        self.assertIs(videowall.wall_on(screen), wall)
        self.assertTrue(wall.isVisible())
        self.assertEqual(wall.grid.channel_ids(), [0, self.ch2, 0, self.ch1])
        self._wait_image(wall.grid.tiles[1])
        # Mandar de novo troca o conteúdo da mesma janela.
        self.assertIs(b.send_to_screen(screen, v2.id), wall)
        self.assertEqual(wall.grid.channel_ids(), [self.ch1])
        wall_readers = self._readers(wall.grid)
        # Esc fecha e libera o vídeo.
        QTest.keyClick(wall, Qt.Key.Key_Escape)
        self._process(100)
        self.assertIsNone(videowall.wall_on(screen))
        self.assertEqual(b.walls, [])
        # A mesma câmera aberta em outra aba divide o vídeo: só fecha quando ninguém mais usa.
        self.assertTrue(all(r._stop or r._users > 0 for r in wall_readers))
        self.assertTrue(any(r._users > 0 for r in wall_readers))

        # Parede aberta + ronda rodando: shutdown encerra tudo.
        wall = b.send_to_screen(screen)
        readers = self._readers(b.grid) + self._readers(wall.grid) + self._readers(a.grid)
        self.assertTrue(readers)
        b.shutdown()
        a.shutdown()
        self.assertFalse(b.tour.running)
        self.assertFalse(b.tour.timer.isActive())
        self.assertIsNone(videowall.wall_on(screen))
        self.assertEqual(self._readers(b.grid), [])
        self.assertTrue(all(r.isFinished() or not r.isRunning() for r in readers))
        self._process(200)
        self.assertEqual(stream._retired, set())


if __name__ == "__main__":
    unittest.main()
