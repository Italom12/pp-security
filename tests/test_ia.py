import tests.base  # noqa: F401  (precisa vir primeiro)

import os
import unittest
from pathlib import Path

import cv2
import numpy as np

from ppsecurity.ai import counting, geometry
from ppsecurity.ai.plates import display, normalize, vote
from ppsecurity.ai.tracker import IoUTracker, containment, iou


class PlacasTests(unittest.TestCase):
    def test_formatos_validos(self):
        self.assertEqual(normalize("ABC1D23"), "ABC1D23")
        self.assertEqual(normalize("abc-1234"), "ABC1234")
        self.assertEqual(display("ABC1234"), "ABC-1234")
        self.assertEqual(display("ABC1D23"), "ABC1D23")

    def test_corrige_confusoes_do_ocr(self):
        self.assertEqual(normalize("A8C1D23"), "ABC1D23")   # 8 na posição de letra
        self.assertEqual(normalize("ABCID2O"), "ABC1D20")   # I/O em posições de número
        self.assertIsNone(normalize("ABC12"))
        self.assertIsNone(normalize("1234567"))

    def test_votacao(self):
        plate, conf = vote([("ABC1D23", 0.9), ("ABC1D28", 0.4), ("ABC1D23", 0.8)])
        self.assertEqual(plate, "ABC1D23")
        self.assertGreater(conf, 0.5)
        self.assertIsNone(vote([]))


class GeometriaTests(unittest.TestCase):
    A, B = (0.0, 5.0), (10.0, 5.0)   # linha horizontal, de A (esquerda) para B (direita)

    def test_travessia_e_sentido(self):
        # Descendo na tela (de cima para baixo) = lado indicado pela seta A→B.
        self.assertEqual(geometry.crossing((5, 4), (5, 6), self.A, self.B), "A→B")
        self.assertEqual(geometry.crossing((5, 6), (5, 4), self.A, self.B), "B→A")
        self.assertIsNone(geometry.crossing((5, 1), (5, 3), self.A, self.B))   # não chegou
        self.assertIsNone(geometry.crossing((15, 4), (15, 6), self.A, self.B))  # fora do segmento

    def test_sentido_desejado(self):
        self.assertTrue(geometry.direction_matches("Ambos", "B→A"))
        self.assertFalse(geometry.direction_matches("A→B", "B→A"))

    def test_area(self):
        square = [(0, 0), (10, 0), (10, 10), (0, 10)]
        self.assertTrue(geometry.point_in_polygon((5, 5), square))
        self.assertFalse(geometry.point_in_polygon((15, 5), square))


class RastreamentoTests(unittest.TestCase):
    def test_iou_e_contencao(self):
        self.assertAlmostEqual(iou((0, 0, 10, 10), (0, 0, 10, 10)), 1.0)
        self.assertEqual(iou((0, 0, 1, 1), (5, 5, 6, 6)), 0.0)
        self.assertAlmostEqual(containment((2, 2, 4, 4), (0, 0, 10, 10)), 1.0)

    def test_mesmo_id_entre_quadros(self):
        tr = IoUTracker(max_missed=2)
        t1 = tr.update([((0, 0, 10, 20), 0)])
        t2 = tr.update([((1, 0, 11, 20), 0)])
        self.assertEqual(t1[0].id, t2[0].id)
        self.assertEqual(len(t2[0].points), 2)
        for _ in range(3):
            tr.update([])
        self.assertEqual(len(tr.tracks), 0)


class FardamentoTests(unittest.TestCase):
    @staticmethod
    def _pessoa(cor_bgr):
        img = np.full((400, 200, 3), 30, np.uint8)
        img[60:240, 30:170] = cor_bgr  # tronco
        return img

    def test_mesma_cor_reconhece_e_outra_nao(self):
        box = (0, 0, 200, 400)
        laranja = counting.signature_from_photo(self._pessoa((0, 120, 255)), box)
        self.assertTrue(counting.wears_uniform(self._pessoa((0, 125, 250)), box, [laranja], 0.6))
        self.assertFalse(counting.wears_uniform(self._pessoa((255, 60, 0)), box, [laranja], 0.6))
        self.assertFalse(counting.wears_uniform(self._pessoa((0, 120, 255)), box, [], 0.6))


REAL_FACE = Path(os.environ.get("PPSEC_FOTO_ROSTO", "tests/data/rosto_real.jpg"))  # opcional, fora do Git


class GaleriaTests(unittest.TestCase):
    def test_so_compara_o_mesmo_modelo(self):
        from ppsecurity.ai.face import Gallery
        v = np.array([1, 0, 0], np.float32)
        g = Gallery([5], v[None], "buffalo_l")
        self.assertEqual(g.match(v, "buffalo_l"), (5, 1.0))
        self.assertEqual(g.match(v, "auraface"), (None, 0.0))   # mesma dimensão, outro modelo
        self.assertEqual(g.match(np.ones(4, np.float32), "buffalo_l"), (None, 0.0))

    def test_alinhamento_e_escolha_do_modelo(self):
        from ppsecurity.ai import face
        dst = face._ARCFACE_DST
        m = face._umeyama(dst * 2 + 10, dst)            # escala 2 e deslocamento 10: desfaz
        np.testing.assert_allclose(m, [[0.5, 0, -5], [0, 0.5, -5]], atol=1e-6)
        img = np.random.default_rng(1).integers(0, 255, (300, 300, 3), np.uint8)
        self.assertEqual(face.norm_crop(img, dst * 2 + 10).shape, (112, 112, 3))
        self.assertEqual(face.resolve("qualquer"), face.default_model())
        self.assertEqual(face.resolve("auraface"), "auraface")


@unittest.skipUnless(REAL_FACE.is_file(), "sem foto real de rosto neste computador")
class BuffaloTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ppsecurity.ai import face
        if not face.buffalo_available():
            raise unittest.SkipTest("modelos buffalo_l ausentes")
        cls.engine = face.FaceEngine("buffalo_l")
        cls.img = cv2.imread(str(REAL_FACE))

    def _vec(self, img):
        used, f, _ = self.engine.find_main_face(img)
        self.assertIsNotNone(f)
        return self.engine.embed(used, f)

    def test_scrfd_acha_o_rosto_com_5_pontos(self):
        self.assertEqual(self.engine.kind, "buffalo_l")
        faces = self.engine.detect(self.img)
        self.assertEqual(len(faces), 1)
        f = faces[0]
        x1, y1, x2, y2 = f.box
        self.assertGreater(x2 - x1, 50)
        self.assertGreater(f.score, 0.5)
        lm = f.landmarks
        self.assertEqual(lm.shape, (5, 2))
        self.assertTrue(((lm[:, 0] > x1) & (lm[:, 0] < x2) & (lm[:, 1] > y1) & (lm[:, 1] < y2)).all())
        self.assertLess(lm[0, 0], lm[1, 0])          # olho esquerdo da imagem primeiro
        self.assertLess(lm[:2, 1].max(), lm[3:, 1].min())  # olhos acima da boca
        # Num quadro grande de câmera (1080p) o mesmo rosto é achado no mesmo lugar.
        frame = np.full((1080, 1920, 3), 60, np.uint8)
        h, w = self.img.shape[:2]
        frame[500:500 + h, 900:900 + w] = self.img
        big = self.engine.detect(frame)
        self.assertEqual(len(big), 1)
        self.assertLess(abs(big[0].box[0] - 900 - x1), 6)
        self.assertLess(abs(big[0].box[1] - 500 - y1), 6)

    def test_mesmo_rosto_parecido_e_outro_diferente(self):
        v = self._vec(self.img)
        self.assertEqual(v.shape, (512,))
        self.assertAlmostEqual(float(np.linalg.norm(v)), 1.0, places=4)
        self.assertGreater(float(v @ self._vec(cv2.flip(self.img, 1))), 0.8)
        self.assertGreater(float(v @ self._vec(cv2.resize(self.img, None, fx=0.6, fy=0.6))), 0.8)
        # Outra imagem (ruído) alinhada nos mesmos pontos: bem abaixo do limiar.
        noise = np.random.default_rng(3).integers(0, 255, self.img.shape, np.uint8)
        f = self.engine.detect(self.img)[0]
        other = self.engine.embed(noise, f)
        self.assertLess(float(v @ other), self.engine.threshold)


STREET = Path(__file__).parent / "data" / "pedestres_cc0.jpg"  # CC0, ver tests/data/LEIA-ME.md


class DetectorObjetosTests(unittest.TestCase):
    """RF-DETR (padrão) e YOLOX-s (reserva) numa foto real de rua com pedestres, carros e ônibus."""

    @classmethod
    def setUpClass(cls):
        cls.img = cv2.imread(str(STREET))

    def _check(self, name):
        from ppsecurity.ai import models, objects
        v = objects.VARIANTS[name]
        if not models.available(v.model):
            self.skipTest(f"{v.model} ausente")
        det = objects.ObjectDetector(name)
        self.assertEqual(det.name, name)
        self.assertEqual((det.conf, det.low_conf), (v.conf, v.low_conf))
        h, w = self.img.shape[:2]
        dets = det.detect(self.img, {objects.PERSON, *objects.VEHICLES})
        people = [d for d in dets if d.cls == objects.PERSON]
        vehicles = [d for d in dets if d.cls in (2, 5, 7)]
        self.assertGreaterEqual(len(people), 4, name)
        self.assertGreaterEqual(len(vehicles), 3, name)
        for d in dets:
            x1, y1, x2, y2 = d.box
            self.assertTrue(0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h, d)
            self.assertGreaterEqual(d.score, det.conf)
            self.assertIn(d.cls, {objects.PERSON, *objects.VEHICLES})
        # Pessoas em pé: caixa mais alta que larga.
        tall = [d for d in people if d.score > 0.8]
        self.assertTrue(tall and all(d.box[3] - d.box[1] > d.box[2] - d.box[0] for d in tall))
        # Só as classes pedidas; nota baixa (ByteTrack) traz pelo menos as mesmas pessoas.
        only_people = det.detect(self.img, {objects.PERSON}, conf=det.low_conf)
        self.assertTrue(all(d.cls == objects.PERSON for d in only_people))
        self.assertGreaterEqual(len(only_people), len(people))
        self.assertEqual(det.detect(np.zeros((360, 640, 3), np.uint8), {objects.PERSON}), [])
        # Quadro de câmera 1080p com a foto num canto: a pessoa maior continua lá.
        frame = np.full((1080, 1920, 3), 90, np.uint8)
        frame[100:100 + h, 200:200 + w] = self.img
        big = max(people, key=lambda d: d.score)
        moved = [d for d in det.detect(frame, {objects.PERSON})
                 if iou(d.box, (big.box[0] + 200, big.box[1] + 100,
                                big.box[2] + 200, big.box[3] + 100)) > 0.5]
        self.assertTrue(moved, name)

    def test_rfdetr_small(self):
        self._check("rfdetr-small")

    def test_rfdetr_large(self):
        self._check("rfdetr-large")

    def test_yolox_reserva(self):
        self._check("yolox-s")

    def test_escolha_e_reserva(self):
        from unittest import mock

        from ppsecurity.ai import models, objects
        has = {k: models.available(v.model) for k, v in objects.VARIANTS.items()}
        settings = {objects.SETTING: "rfdetr-large"}
        try:
            mock.patch("ppsecurity.core.db.get_setting",
                       lambda k, d="": settings.get(k, d)).start()
            expected = "rfdetr-large" if has["rfdetr-large"] else objects.resolve(None)
            self.assertEqual(objects.load_object_model(), expected)
            self.assertEqual(objects.shared().name, expected)
            self.assertEqual(objects.resolve("nao-existe"), objects.resolve(objects.DEFAULT))
            # Sem o arquivo do RF-DETR, cai no YOLOX-s automaticamente.
            with mock.patch.object(models, "available", lambda n: n == "yolox"):
                self.assertEqual(objects.resolve("rfdetr-small"), objects.FALLBACK)
        finally:
            mock.patch.stopall()
            objects.set_active_model(None)


if __name__ == "__main__":
    unittest.main()
