"""Leitura de placas: correção de inclinação/perspectiva antes do OCR, conferência das leituras
pelo operador (dados de treino), exportação com autorização e o gerador de placas sintéticas."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import csv
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication, QMessageBox
from sqlalchemy import select

from ppsecurity.ai import plates
from ppsecurity.core import auth, db
from ppsecurity.ui import theme
from ppsecurity.ui.widgets import AppState
from tools import gerar_placas_sinteticas as gen


def _tilted(rng, text, kind, angle, skew, width=200, strength=0.6):
    plate = gen.render_plate(text, kind, (cv2.FONT_HERSHEY_SIMPLEX, 12), rng)
    img, quad = gen.warp_into_scene(plate, angle, skew, width, rng)
    return gen.degrade(img, rng, strength), quad


class CorrecaoGeometricaTests(unittest.TestCase):
    """Sem modelo: a geometria acha os cantos e o ângulo da placa."""

    def test_acha_os_cantos_da_placa_inclinada(self):
        rng = np.random.default_rng(7)
        errs = []
        for i in range(20):
            kind = "mercosul" if i % 2 else "antiga"
            ang = float(rng.uniform(8, 22)) * (1 if i % 3 else -1)
            img, quad = _tilted(rng, gen.random_plate(rng, kind), kind, ang, 0.1, strength=0.3)
            q = plates.plate_quad(img)
            if q is None:
                continue
            errs.append(np.abs(q - plates._order_quad(quad)).max() / img.shape[1])
        self.assertGreaterEqual(len(errs), 15)
        self.assertLess(float(np.median(errs)), 0.06)  # cantos a menos de 6% da largura

    def test_angulo_da_placa(self):
        rng = np.random.default_rng(3)
        for ang in (-20, -10, 12, 22):
            img, _ = _tilted(rng, "ABC1234", "antiga", ang, 0.0, strength=0.2)
            est = plates.skew_angle(img)
            self.assertIsNotNone(est)
            self.assertAlmostEqual(est, ang, delta=4)
            straight = plates.deskew(img, est)
            self.assertLess(abs(plates.skew_angle(straight) or 0), 4)

    def test_recorte_ruim_nao_quebra(self):
        self.assertIsNone(plates.plate_quad(np.zeros((5, 5, 3), np.uint8)))
        self.assertEqual(plates.rectified_candidates(np.full((40, 120, 3), 128, np.uint8)), [])


def _reader():
    try:
        return plates.PlateReader()
    except Exception:
        return None


class LeituraEndireitadaTests(unittest.TestCase):
    """Com o OCR de verdade (pula se o modelo não estiver no cache)."""

    @classmethod
    def setUpClass(cls):
        cls.reader = _reader()
        if cls.reader is None:
            raise unittest.SkipTest("modelo de placas indisponível")

    def test_correcao_melhora_placas_inclinadas(self):
        rng = np.random.default_rng(2026)
        n, base, new = 60, 0, 0
        for i in range(n):
            kind = "mercosul" if i % 2 else "antiga"
            text = gen.random_plate(rng, kind)
            ang = float(rng.uniform(10, 25)) * float(rng.choice([-1, 1]))
            img, _ = _tilted(rng, text, kind, ang, float(rng.uniform(0, 0.25)),
                             int(rng.integers(140, 240)))
            base += plates.normalize(self.reader.read_crop(img, rectify=False)[0]) == text
            new += plates.normalize(self.reader.read_crop(img, rectify=True)[0]) == text
        self.assertGreaterEqual(new, base + 3, f"sem correção {base}/{n}, com correção {new}/{n}")

    def test_api_publica_igual(self):
        frame = np.full((360, 640, 3), 90, np.uint8)
        out = self.reader.read(frame)
        self.assertIsInstance(out, list)
        for box, text, conf in out:
            self.assertEqual(len(box), 4)
            self.assertIsInstance(text, str)
            self.assertIsInstance(conf, float)


class TreinoPlacasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "placas_treino.db")
        dev = db.Device(name="NVR Portaria", host="127.0.0.1")
        dev.set_channel_count(1)
        db.session().add(dev)
        db.session().commit()
        cls.ch = dev.channels[0].id
        auth.set_current(auth.create_user("operador_treino", "senha123", auth.ROLE_OPERATOR))
        rng = np.random.default_rng(1)
        cls.crop = cls.tmp / "recorte.jpg"
        cv2.imwrite(str(cls.crop), gen.render_plate("ABC1D23", "mercosul", rng=rng))
        cls.wide = cls.tmp / "foto.jpg"  # foto antiga: placa no meio, com 60% de margem
        big = np.full((130 * 22 // 10, 400 * 22 // 10, 3), 60, np.uint8)
        big[78:208, 240:640] = gen.render_plate("XYZ9876", "antiga", rng=rng)
        cv2.imwrite(str(cls.wide), big)

    @classmethod
    def tearDownClass(cls):
        auth.set_current(None)

    def _read(self, plate, crop=True):
        r = db.PlateRead(plate=plate, channel_id=self.ch, confidence=0.7,
                         created_at=datetime(2026, 11, 10, 14, 3, 22),
                         image_path=str(self.wide), crop_path=str(self.crop) if crop else "")
        db.session().add(r)
        db.session().commit()
        return r

    def _csv_rows(self):
        from ppsecurity.analytics import plate_training
        with open(plate_training.train_dir() / "annotations.csv", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def test_corrigir_e_confirmar_guardam_linha_e_imagem(self):
        from ppsecurity.analytics import plate_training
        wrong = self._read("ABC1D28")
        right = self._read("ABC1D23")
        before = plate_training.count()
        lb = plate_training.label_read(wrong.id, "abc-1d23", "operador_treino")
        self.assertFalse(lb.confirmed)
        self.assertEqual((lb.original, lb.text, lb.channel_id), ("ABC1D28", "ABC1D23", self.ch))
        self.assertEqual(lb.read_at, wrong.created_at)
        self.assertTrue(Path(lb.crop_path).is_file())
        self.assertEqual(Path(lb.crop_path).parent, plate_training.train_dir() / "images")
        self.assertEqual(db.session().get(db.PlateRead, wrong.id).plate, "ABC1D23")
        lb2 = plate_training.label_read(right.id, None, "operador_treino")
        self.assertTrue(lb2.confirmed)
        # conferir de novo a mesma leitura atualiza, não duplica; o original continua o do OCR
        lb3 = plate_training.label_read(wrong.id, "ABC1D28")
        self.assertEqual(lb3.id, lb.id)
        self.assertTrue(lb3.confirmed)
        self.assertEqual(plate_training.count(), before + 2)
        rows = {r["image_path"]: r["plate_text"] for r in self._csv_rows()}
        self.assertEqual(rows[f"images/{Path(lb2.crop_path).name}"], "ABC1D23")
        self.assertEqual(rows[f"images/{Path(lb.crop_path).name}"], "ABC1D28")
        with self.assertRaises(ValueError):
            plate_training.label_read(right.id, "12345")

    def test_leitura_antiga_sem_recorte_usa_o_miolo_da_foto(self):
        from ppsecurity.analytics import plate_training
        r = self._read("XYZ9876", crop=False)
        lb = plate_training.label_read(r.id)
        img = cv2.imread(lb.crop_path)
        self.assertAlmostEqual(img.shape[1] / img.shape[0], 400 / 130, delta=0.3)

    def test_dialogo_corrigir_leitura(self):
        from ppsecurity.analytics import plate_training
        from ppsecurity.ui.plates_page import CorrectReadDialog
        r = self._read("ABC1D73")
        dlg = CorrectReadDialog(r.id)
        self.assertIn("ABC1D73", dlg.info.text())
        dlg.plate.setText("ABC1D23")
        with mock.patch.object(auth, "audit") as audit:
            self.assertTrue(dlg.save())
        self.assertEqual(plate_training.label_for(r.id).text, "ABC1D23")
        self.assertIn("corrigida", audit.call_args[0][1])
        bad = CorrectReadDialog(self._read("ABC1D23").id)
        bad.plate.setText("???")
        with mock.patch.object(QMessageBox, "warning") as warn:
            self.assertFalse(bad.save())
        warn.assert_called_once()

    def test_tela_conta_e_exporta_com_supervisao(self):
        from ppsecurity.analytics import plate_training
        from ppsecurity.analytics.manager import AnalyticsManager
        from ppsecurity.ui.plates_page import PlatesPage
        plate_training.label_read(self._read("ABC1D23").id)
        manager = AnalyticsManager()
        manager.sync = lambda: None
        page = PlatesPage(AppState(), manager)
        self.addCleanup(page.shutdown)
        n = plate_training.count()
        self.assertIn(f"{n} placas conferidas para treino", page.train_count.text())
        self.assertEqual(page.reads.columnCount(), 7)
        dest = self.tmp / "treino.zip"
        with mock.patch("ppsecurity.ui.authorize.require_supervisor", return_value=False) as sup, \
                mock.patch("ppsecurity.ui.plates_page.QFileDialog.getSaveFileName",
                           return_value=(str(dest), "")) as save:
            self.assertIsNone(page.export_training())
        sup.assert_called_once()
        save.assert_not_called()
        self.assertFalse(dest.exists())
        with mock.patch("ppsecurity.ui.authorize.require_supervisor", return_value=True), \
                mock.patch("ppsecurity.ui.plates_page.QFileDialog.getSaveFileName",
                           return_value=(str(dest), "")), \
                mock.patch.object(QMessageBox, "information"):
            self.assertEqual(page.export_training(), str(dest))
        with zipfile.ZipFile(dest) as z:
            names = z.namelist()
            self.assertIn("treino_placas/annotations.csv", names)
            self.assertEqual(sum(x.startswith("treino_placas/images/") for x in names), n)
        # corrigir pela tela atualiza a lista e o contador
        rid = self._read("ABC1D99").id
        page._reload_reads()
        with mock.patch("ppsecurity.ui.plates_page.CorrectReadDialog.exec",
                        lambda d: d.save()), mock.patch.object(auth, "audit"):
            page.correction_dialog = lambda read_id: _prefilled(read_id, page, "ABC1D23")
            self.assertTrue(page.open_correction(rid))
        self.assertIn(f"{n + 1} placas", page.train_count.text())
        self.assertEqual(page.reads.item(0, 2).text(), "ABC1D23")
        self.assertIn("Corrigida", page.reads.item(0, 6).text())


def _prefilled(read_id, parent, text):
    from ppsecurity.ui.plates_page import CorrectReadDialog
    dlg = CorrectReadDialog(read_id, parent)
    dlg.plate.setText(text)
    return dlg


class GeradorSinteticoTests(unittest.TestCase):
    def test_gera_imagens_e_rotulos(self):
        out = Path(tempfile.mkdtemp())
        csv_path = gen.generate(out, 12, seed=5)
        with open(csv_path, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 12)
        self.assertEqual(set(rows[0]), {"image_path", "plate_text"})
        kinds = set()
        for r in rows:
            self.assertEqual(plates.normalize(r["plate_text"]), r["plate_text"])
            kinds.add(bool(plates.MERCOSUL.match(r["plate_text"])))
            img = cv2.imread(str(out / r["image_path"]))
            self.assertIsNotNone(img)
            self.assertGreater(img.shape[1], img.shape[0])
        self.assertEqual(kinds, {True, False})  # Mercosul e antiga
        self.assertTrue((out / "plate_config_br.yaml").is_file())

    def test_mesma_semente_mesmas_placas(self):
        a = gen.sample(np.random.default_rng(9))[1]
        b = gen.sample(np.random.default_rng(9))[1]
        self.assertEqual(a, b)


if __name__ == "__main__":
    unittest.main()
