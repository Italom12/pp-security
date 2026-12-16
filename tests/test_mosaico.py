"""Mosaico de câmeras: pastas, renomear, alarme piscando, relógio e CameraMosaic (sem janela)."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import re
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ppsecurity.core import auth, db
from ppsecurity.ui import theme
from ppsecurity.ui.alarm_bus import K_FACE, alarm_bus
from ppsecurity.ui.live import LivePage, overlay_clock_text, tile_ticker
from ppsecurity.ui.mosaic import CameraBrowser, CameraMosaic, KIND_FOLDER
from ppsecurity.ui.widgets import AppState
from ppsecurity.video import stream


def _make_test_video(path: Path, seconds: int = 2) -> None:
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (320, 180))
    for i in range(seconds * 10):
        frame = np.zeros((180, 320, 3), np.uint8)
        cv2.putText(frame, str(i), (20, 100), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 200, 255), 3)
        out.write(frame)
    out.release()


class MosaicoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "mosaico.db")
        video = cls.tmp / "teste.avi"
        _make_test_video(video)
        cls.ids = []
        for n in range(2):
            dev = db.Device(name=f"NVR {n + 1}", host=str(video), protocol=db.PROTO_FILE, online=True)
            dev.set_channel_count(2)
            db.session().add(dev)
            db.session().commit()
            cls.ids += [c.id for c in dev.channels]
        cls.ch1, cls.ch2, cls.ch3, cls.ch4 = cls.ids

    def setUp(self):
        alarm_bus().reset()

    def _process(self, ms: int = 100) -> None:
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    # --- pastas ------------------------------------------------------------------
    def test_pastas_criar_adicionar_remover(self):
        state = AppState()
        browser = CameraBrowser(state)
        folder = browser.create_folder("Salão de loja L1")
        self.assertIsNotNone(folder)
        self.assertEqual(folder.created_by, "sistema")
        self.assertEqual(browser.add_to_folder(folder.id, [self.ch2, self.ch1]), 2)
        self.assertEqual(browser.add_to_folder(folder.id, [self.ch1, self.ch3]), 1)  # repetido não entra
        self.assertEqual(browser.folder_channel_ids(folder.id), [self.ch2, self.ch1, self.ch3])
        # A pasta aparece na árvore com as câmeras na ordem e com o botão "+".
        item = browser.item_for(KIND_FOLDER, folder.id)
        self.assertIsNotNone(item)
        self.assertEqual([item.child(i).text(0) for i in range(3)],
                         [db.session().get(db.Channel, c).name for c in (self.ch2, self.ch1, self.ch3)])
        self.assertIsNotNone(browser.tree.itemWidget(item, 1))
        # Soltar canais sobre a pasta (mesmo caminho do arrastar) adiciona.
        browser.tree.channels_dropped.emit(folder.id, [self.ch4])
        self.assertEqual(browser.folder_channel_ids(folder.id)[-1], self.ch4)
        # Escolha pela lista de marcação: fica exatamente com os marcados.
        browser.set_folder_channels(folder.id, [self.ch1, self.ch4])
        self.assertEqual(browser.folder_channel_ids(folder.id), [self.ch1, self.ch4])
        self.assertTrue(browser.remove_from_folder(folder.id, self.ch1))
        self.assertEqual(browser.folder_channel_ids(folder.id), [self.ch4])
        self.assertTrue(browser.rename_folder(folder.id, "Salão L1"))
        self.assertEqual(browser.item_for(KIND_FOLDER, folder.id).text(0), "Salão L1")
        self.assertTrue(browser.delete_folder(folder.id))
        self.assertIsNone(browser.item_for(KIND_FOLDER, folder.id))
        self.assertEqual(db.session().query(db.CameraFolderItem).count(), 0)

    def test_pasta_abre_as_cameras_na_ordem(self):
        state = AppState()
        browser = CameraBrowser(state)
        folder = browser.create_folder("Estacionamento", [self.ch3, self.ch1])
        got = []
        browser.channels_activated.connect(got.append)
        item = browser.item_for(KIND_FOLDER, folder.id)
        browser.tree.itemClicked.emit(item, 0)
        self.assertEqual(got, [[self.ch3, self.ch1]])
        # Duplo clique numa câmera e num NVR
        ch_item = item.child(0)
        browser.tree.itemDoubleClicked.emit(ch_item, 0)
        self.assertEqual(got[-1], [self.ch3])
        browser.delete_folder(folder.id)

    def test_renomear_camera(self):
        state = AppState()
        changed = []
        state.devices_changed.connect(lambda: changed.append(1))
        browser = CameraBrowser(state)
        self.assertTrue(browser.rename_channel(self.ch1, "Entrada principal"))
        self.assertEqual(db.session().get(db.Channel, self.ch1).name, "Entrada principal")
        self.assertEqual(changed, [1])
        log = db.session().query(db.AuditLog).filter_by(action="Câmera renomeada").all()
        self.assertTrue(log and "Entrada principal" in log[-1].detail)
        self.assertIn("Entrada principal",
                      [browser.item_for("channel", self.ch1).text(0)])
        self.assertFalse(browser.rename_channel(self.ch1, "   "))

    def test_busca_filtra_a_arvore(self):
        browser = CameraBrowser(AppState())
        browser.set_filter("NVR 2")
        self.assertIsNone(browser.item_for("device", db.session().get(db.Channel, self.ch1).device_id))
        self.assertIsNotNone(browser.item_for("device", db.session().get(db.Channel, self.ch3).device_id))
        browser.set_filter("")
        self.assertIsNotNone(browser.item_for("channel", self.ch1))

    # --- alarme ----------------------------------------------------------------------
    def test_alarme_pisca_e_som(self):
        with mock.patch("ppsecurity.analytics.alarm.winsound") as ws:
            bus = alarm_bus()
            sounds = []
            bus.sound_changed.connect(sounds.append)
            page = LivePage(AppState())
            page.resize(1200, 700)
            page.show()
            self.addCleanup(page.deleteLater)
            # Mosaico de uma função que mostra o alarme facial (o ao vivo puro não pisca).
            page.grid.set_alarm_kinds({K_FACE})
            page.grid.open_channels([self.ch1, self.ch2])
            tile1, tile2 = page.grid.tiles[0], page.grid.tiles[1]
            self._process(50)

            bus.raise_alarm(self.ch1, "Alta", K_FACE)
            bus.raise_alarm(self.ch1, "Alta", K_FACE)  # repetido: o som não começa duas vezes
            self.assertEqual(ws.PlaySound.call_count, 1)
            self.assertTrue(bus.sound_on())
            self.assertEqual(sounds, [True])
            self.assertEqual(bus.active_channels(), {self.ch1})
            self.assertTrue(tile1.alarming)
            self.assertFalse(tile2.alarming)
            self.assertTrue(tile1.alarm_border_visible)  # acende na hora
            tile_ticker().tick_blink()
            self.assertFalse(tile1.alarm_border_visible)  # e pisca
            tile_ticker().tick_blink()
            self.assertTrue(tile1.alarm_border_visible)

            # Desligar o som não para de piscar.
            bus.silence()
            self.assertFalse(bus.sound_on())
            self.assertEqual(sounds, [True, False])
            ws.PlaySound.assert_called_with(None, 0)
            self.assertTrue(tile1.alarming)

            # Clicar na janela reconhece: para em todos os mosaicos.
            other = LivePage(AppState())
            self.addCleanup(other.deleteLater)
            other.grid.set_alarm_kinds({K_FACE})
            other.grid.open_channels([self.ch1])
            tile_ticker().tick_blink()
            self.assertTrue(other.grid.tiles[0].alarming)
            QTest.mouseClick(tile1, Qt.MouseButton.LeftButton)
            self.assertFalse(tile1.alarming)
            self.assertFalse(tile1.alarm_border_visible)
            self.assertFalse(other.grid.tiles[0].alarming)
            self.assertEqual(bus.active_channels(), set())

            # Dispositivo offline: só o som.
            bus.raise_alarm(None, "Média")
            self.assertTrue(bus.sound_on())
            self.assertEqual(bus.active_channels(), set())
            # Prioridade baixa não toca por padrão.
            bus.silence()
            bus.raise_alarm(self.ch2, "Baixa", K_FACE)
            self.assertFalse(bus.sound_on())
            self.assertTrue(tile2.alarming)
            bus.reset()
            page.shutdown()
            other.shutdown()

    # --- relógio -----------------------------------------------------------------------
    def test_relogio_na_janela(self):
        self.assertEqual(overlay_clock_text(datetime(2026, 11, 12, 14, 3, 22)), "12/11/2026 14:03:22")
        mosaic = CameraMosaic(AppState())
        self.addCleanup(mosaic.deleteLater)
        tile_ticker().tick_clock()
        self.assertRegex(mosaic.grid.tiles[0].clock_text, r"^\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2}$")

    # --- CameraMosaic --------------------------------------------------------------------
    def test_camera_mosaic(self):
        state = AppState()
        mosaic = CameraMosaic(state, default_layout=9)
        mosaic.resize(1200, 700)
        mosaic.show()
        self.addCleanup(mosaic.deleteLater)
        shown, selected = [], []
        mosaic.channels_changed.connect(shown.append)
        mosaic.selected_channel.connect(selected.append)
        self.assertEqual(mosaic.grid.count, 9)
        self.assertTrue(mosaic.layout_selector.buttons.button(9).isChecked())
        mosaic.open_channels([self.ch1, self.ch2])
        self._process(50)
        self.assertEqual(mosaic.channel_ids(), [self.ch1, self.ch2])
        self.assertEqual(shown[-1][:3], [self.ch1, self.ch2, 0])
        self.assertIn(self.ch1, selected)
        # Clicar numa pasta da árvore abre no mosaico.
        folder = mosaic.browser.create_folder("Caixas", [self.ch3])
        mosaic.browser.activate_folder(folder.id)
        self.assertIn(self.ch3, mosaic.channel_ids())
        mosaic.browser.delete_folder(folder.id)
        readers = [t.reader for t in mosaic.grid.tiles if t.reader is not None]
        self.assertTrue(readers)
        mosaic.shutdown()
        self.assertEqual(mosaic.channel_ids(), [])
        self._process(200)
        self.assertEqual(stream._retired, set())  # leitores encerrados (e já destruídos)

    def test_reproduzir_abre_janela_solta(self):
        state = AppState()
        mosaic = CameraMosaic(state)
        self.addCleanup(mosaic.deleteLater)
        mosaic.open_channels([self.ch1])
        fake = mock.MagicMock()
        with mock.patch("ppsecurity.ui.playback_window.open_playback_window",
                        return_value=fake) as opener:
            mosaic.grid.tiles[0].btn_play.click()
        opener.assert_called_once_with(state, self.ch1, None)
        self.assertIn(fake, mosaic.grid._playback_windows)
        mosaic.shutdown()
        fake.close.assert_called_once()

    def test_renomear_atualiza_titulo_da_janela(self):
        state = AppState()
        mosaic = CameraMosaic(state)
        self.addCleanup(mosaic.deleteLater)
        mosaic.open_channels([self.ch2])
        old = db.session().get(db.Channel, self.ch2).name
        self.assertTrue(mosaic.browser.rename_channel(self.ch2, "Doca de carga"))
        self.assertEqual(mosaic.grid.tiles[0].title.text(), "Doca de carga")
        mosaic.browser.rename_channel(self.ch2, old)
        mosaic.shutdown()

    def test_mosaico_com_paineis(self):
        from PySide6.QtWidgets import QLabel
        side, bottom = QLabel("lado"), QLabel("embaixo")
        mosaic = CameraMosaic(AppState(), side=side, bottom=bottom, show_browser=False)
        mosaic.show()
        self.addCleanup(mosaic.deleteLater)
        self.assertFalse(mosaic.browser.isVisibleTo(mosaic))
        self.assertTrue(bottom.isVisibleTo(mosaic))
        mosaic.set_bottom_visible(False)
        self.assertFalse(bottom.isVisibleTo(mosaic))
        self.assertEqual(mosaic.splitter.count(), 3)
        mosaic.shutdown()


if __name__ == "__main__":
    unittest.main()
