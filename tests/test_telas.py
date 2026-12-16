"""Abre o programa inteiro sem mostrar janela e passa por todas as telas.

Pega erros de digitação, imports e chamadas erradas do Qt antes de alguém usar.
"""
import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from ppsecurity.core import auth, db
from ppsecurity.ui import theme
from ppsecurity.ui.catalog import FEATURES
from ppsecurity.ui.main_window import MainWindow
from ppsecurity.ui.workspace import page_meta


def _make_test_video(path: Path, seconds: int = 2) -> None:
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (320, 180))
    for i in range(seconds * 10):
        frame = np.zeros((180, 320, 3), np.uint8)
        cv2.putText(frame, str(i), (20, 100), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 200, 255), 3)
        out.write(frame)
    out.release()


class TelasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "telas.db")
        video = cls.tmp / "teste.avi"
        _make_test_video(video)
        dev = db.Device(name="Câmera de teste", host=str(video), protocol=db.PROTO_FILE)
        dev.set_channel_count(1)
        db.session().add(dev)
        db.session().commit()
        cls.channel_id = dev.channels[0].id

    def _process(self, ms: int = 300) -> None:
        import time
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def _keys(self, win) -> list[str]:
        return [page_meta(p)["key"] for p in win.workspace.pages()]

    def test_todas_as_telas(self):
        win = MainWindow()
        win.show()
        # A Configuração sempre pede a senha da supervisão: aqui um supervisor "digita" a senha.
        gate = mock.patch("ppsecurity.ui.authorize.ask_supervisor", return_value="supervisor")
        asked = gate.start()
        try:
            # Cada função abre numa aba; as únicas não duplicam ao clicar de novo.
            for f in FEATURES:
                win.open_page(f.key)
                self._process(100)
            # Dispositivos, gravação, usuários etc. ficam dentro da Configuração (uma aba só).
            self.assertIs(win.open_page("devices"), win.settings)
            self.assertEqual(win.settings.current_key(), "devices")
            self.assertEqual(self._keys(win).count("settings"), 1)
            self.assertNotIn("devices", self._keys(win))
            self.assertEqual(asked.call_count, 1, "com a aba aberta não pede a senha de novo")
            self.assertEqual(self._keys(win)[0], "home")
            # Fechar a Configuração tranca: abrir de novo pede a senha outra vez.
            win.close_page(win.settings)
            win.open_page("recording")
            self.assertEqual(asked.call_count, 2)
            self.assertEqual(win.settings.current_key(), "recording")
            asked.return_value = None  # senha recusada: não abre
            win.close_page(win.settings)
            self.assertIsNone(win.open_page("settings"))
            self.assertNotIn("settings", self._keys(win))

            # Ao vivo abre várias abas, numeradas.
            second = win.open_page("live")
            self.assertEqual(self._keys(win).count("live"), 2)
            self.assertEqual(page_meta(second)["title"], "Ao vivo 2")

            # Ao vivo: abre o canal de teste e confere que chegou imagem.
            live = win.go("live")
            self.assertIs(live, second)
            for n in (1, 4, 9, 16, 64, 4):
                live.grid.set_layout(n)
            live.grid.open_channels([self.channel_id])
            tile = live.grid.tiles[0]
            for _ in range(50):
                self._process(100)
                if tile._image is not None:
                    break
            self.assertIsNotNone(tile._image, "o vídeo de teste não apareceu na janela")
            self.assertIsNotNone(tile.snapshot())
            live.grid.toggle_maximize(tile)
            live.grid.toggle_maximize(tile)
            # Câmera de teste não tem PTZ: o painel fica desabilitado.
            self.assertIn("não tem controle PTZ", live.ptz.status.text())
            self.assertFalse(live.ptz.presets.isEnabled())

            # Puxar a aba para fora: vira janela solta; depois volta para a principal.
            win.detach_page(live, QPoint(200, 200))
            self._process(100)
            self.assertEqual(len(win.floating), 1)
            self.assertIs(win.workspace_of(live), win.floating[0].workspace)
            self.assertIsNotNone(live.grid.tiles[0]._image)
            win.attach_page(live)
            self._process(100)
            self.assertIs(win.workspace_of(live), win.workspace)
            self.assertEqual(len(win.floating), 0, "janela solta vazia deve fechar")

            # Fechar a janela solta fecha as abas dela.
            win.detach_page(second, QPoint(100, 100))
            win.floating[0].close()
            self._process(100)
            self.assertNotIn(second, win.instances)

            # A tela inicial não fecha.
            win.close_page(win.home)
            self.assertIn("home", self._keys(win))

            # Telas que recarregam dados.
            win.devices.reload()
            win.recording.reload()
            win.home.refresh()

            # Operacional: só vê as telas permitidas e não abre as outras.
            auth.set_current(auth.create_user("visual", "senha123", auth.ROLE_OPERATOR))
            win.apply_permissions()
            self.assertTrue(win.home.tiles["settings"].isHidden())
            self.assertFalse(win.home.tiles["live"].isHidden())
            self.assertNotIn("settings", self._keys(win))
            self.assertIsNone(win.open_page("users"))
            self.assertNotIn("users", self._keys(win))
        finally:
            gate.stop()
            auth.set_current(None)
            win.close()
            self._process(200)


if __name__ == "__main__":
    unittest.main()
