import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication

from ppsecurity.video import stream


def _video(path: Path, frames: int = 120) -> None:
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 30, (320, 240))
    for i in range(frames):
        img = np.full((240, 320, 3), i % 255, np.uint8)
        out.write(img)
    out.release()


class LeitorDeVideoTests(unittest.TestCase):
    """Janela escondida não prepara imagem e a tela recebe no máximo DISPLAY_FPS quadros/s."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.tmp = Path(tempfile.mkdtemp())
        cls.path = cls.tmp / "teste.avi"
        _video(cls.path)

    def _count(self, display: bool, seconds: float = 2.0) -> tuple[int, bool]:
        reader = stream.StreamReader(str(self.path))
        reader.display = display
        shown = []
        reader.frame_ready.connect(lambda: shown.append(reader.take_frame()))
        reader.start()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)
        decoded = reader.last_frame is not None
        reader._stop = True
        reader.wait(5000)
        return len([s for s in shown if s is not None]), decoded

    def test_escondida_nao_desenha(self):
        shown, decoded = self._count(display=False)
        self.assertEqual(shown, 0)
        self.assertTrue(decoded, "continua lendo (IA, foto e modo teste usam o último quadro)")

    def test_limite_de_quadros_na_tela(self):
        shown, _ = self._count(display=True, seconds=2.0)
        self.assertGreater(shown, 10)
        self.assertLessEqual(shown, stream.DISPLAY_FPS * 2 + 2)


    def test_aba_escondida_fecha_a_camera(self):
        from unittest import mock
        with mock.patch.object(stream, "HIDDEN_PAUSE_S", 0.3):
            reader = stream.StreamReader(str(self.path))
            reader.start()
            time.sleep(0.8)
            reader.display = False
            time.sleep(1.0)
            frame_before = reader.last_frame
            time.sleep(1.5)  # fechada: não chega quadro novo
            self.assertIs(reader.last_frame, frame_before)
            reader.display = True  # voltou a aparecer: reabre
            end = time.monotonic() + 5
            while reader.last_frame is frame_before and time.monotonic() < end:
                time.sleep(0.05)
            self.assertIsNot(reader.last_frame, frame_before)
            reader._stop = True
            reader.wait(5000)

    def test_quadros_na_tela_pelo_tamanho_do_mosaico(self):
        self.assertEqual([stream.display_fps_for(n) for n in (1, 4, 9, 16, 25, 36, 64)],
                         [15, 15, 12, 8, 6, 6, 6])


class MemoriaDosModelosTests(unittest.TestCase):
    def test_sem_reserva_de_memoria(self):
        from ppsecurity.ai import models
        self.assertFalse(models.session_options().enable_cpu_mem_arena)


if __name__ == "__main__":
    unittest.main()
