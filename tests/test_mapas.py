"""Tela de mapas: criar planta, pôr câmeras, mover, alarme e excluir."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import tempfile
import time
import unittest
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QApplication

from ppsecurity.core import db
from ppsecurity.ui import theme
from ppsecurity.ui.widgets import CHANNEL_MIME, AppState


class MapasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "mapas.db")
        on = db.Device(name="Portaria", host="10.0.0.2", online=True)
        on.set_channel_count(2)
        off = db.Device(name="Fundos", host="10.0.0.3", online=False)
        off.set_channel_count(1)
        db.session().add_all([on, off])
        db.session().commit()
        cls.ch = [on.channels[0].id, on.channels[1].id, off.channels[0].id]
        cls.image = cls.tmp / "planta.png"
        img = np.full((400, 600, 3), 235, np.uint8)
        cv2.rectangle(img, (20, 20), (580, 380), (40, 40, 40), 4)
        cv2.imwrite(str(cls.image), img)

    def _process(self, ms: int = 100) -> None:
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def test_fluxo_completo(self):
        from ppsecurity.ui.maps_page import MAPS_DIR, MapsPage, create_map

        page = MapsPage(AppState())
        page.resize(1200, 760)
        page.show()
        self._process()
        page.grab()  # estado vazio desenha sem erro

        plan = create_map("Térreo", self.image)
        self.assertTrue(Path(plan.image_path).exists())
        self.assertEqual(Path(plan.image_path).parent.resolve(), MAPS_DIR.resolve())
        segundo = create_map("Estacionamento", self.image)
        page.reload_maps(plan.id)
        self.assertEqual(page.current_plan().id, plan.id)
        self.assertFalse(page.canvas.pixmap.isNull())

        # Soltar canais (mesmo método do arrastar da árvore)
        pins = page.canvas.add_pins([self.ch[0], self.ch[2]], 0.25, 0.5)
        self.assertEqual(len(pins), 2)
        self.assertEqual(len(db.session().get(db.MapPlan, plan.id).pins), 2)
        # Soltar o mesmo canal de novo só muda o lugar
        page.canvas.add_pins([self.ch[0]], 0.7, 0.3)
        self.assertEqual(len(plan.pins), 2)

        # Arrastar de verdade pela árvore: evento de soltar com o MIME dos canais
        md = QMimeData()
        md.setData(CHANNEL_MIME, str(self.ch[1]).encode("ascii"))
        drop_at = page.canvas.to_screen(0.5, 0.8)
        ev = QDropEvent(drop_at, Qt.DropAction.CopyAction, md, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
        page.canvas.dropEvent(ev)
        novo = next(p for p in plan.pins if p.channel_id == self.ch[1])
        self.assertAlmostEqual(novo.x, 0.5, places=2)
        self.assertAlmostEqual(novo.y, 0.8, places=2)

        # Mover e girar
        pin = pins[1]
        page.canvas.move_pin(pin, 0.9, 1.4)
        db.session().expire_all()
        pin = db.session().get(db.MapPin, pin.id)
        self.assertEqual((round(pin.x, 3), pin.y), (0.9, 1.0))
        page.canvas.rotate_pin(pin, 370)
        self.assertEqual(pin.angle, 10)
        self.assertIs(page.canvas.pin_at(page.canvas.to_screen(0.9, 1.0)), pin)

        # Alarme: pisca aqui e marca o outro mapa se a câmera também estiver nele
        page.canvas.plan = db.session().get(db.MapPlan, segundo.id)
        page.canvas.add_pins([self.ch[2]], 0.5, 0.5)
        page.canvas.plan = db.session().get(db.MapPlan, plan.id)
        page.flash_channel(self.ch[2], "Alta")
        self.assertIn(self.ch[2], page.canvas.flashes)
        self.assertTrue(page.canvas._flash_timer.isActive())
        self.assertIn(segundo.id, page._alert_maps)
        self._process(150)
        page.refresh_status()
        page.grab()

        # Excluir
        image = Path(plan.image_path)
        page.delete_current()
        self.assertIsNone(db.session().get(db.MapPlan, plan.id))
        self.assertFalse(image.exists())
        self.assertEqual(db.session().query(db.MapPin).filter_by(map_id=plan.id).count(), 0)
        self.assertEqual(page.current_plan().id, segundo.id)
        page.close()


if __name__ == "__main__":
    unittest.main()
