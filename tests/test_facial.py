"""Reconhecimento facial: faixa de rostos, histórico, cadastro a partir da captura, migração do
grupo Colaboradores, gênero e idade, e o alarme de rosto reconhecido (sem janela)."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PySide6.QtCore import QDate, QPoint, Qt, QTime
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from ppsecurity.ai import age_gender as ag
from ppsecurity.ai.tracker import IoUTracker
from ppsecurity.core import auth, db
from ppsecurity.ui import theme
from ppsecurity.ui.alarm_bus import alarm_bus
from ppsecurity.ui.capture_strip import CaptureStrip
from ppsecurity.ui.widgets import AppState

REAL_FACE = Path(os.environ.get("PPSEC_FOTO_ROSTO", "tests/data/rosto_real.jpg"))  # opcional, fora do Git


def _make_test_video(path: Path) -> None:
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (320, 180))
    for i in range(20):
        frame = np.zeros((180, 320, 3), np.uint8)
        cv2.putText(frame, str(i), (20, 100), cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 200, 255), 3)
        out.write(frame)
    out.release()


def _jpg(path: Path, color=(90, 120, 160)) -> str:
    cv2.imwrite(str(path), np.full((96, 96, 3), color, np.uint8))
    return str(path)


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)

    def _process(self, ms: int = 100) -> None:
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)


class FaixaTests(_Base):
    def test_adiciona_limita_desliza_e_clica(self):
        strip = CaptureStrip("Rostos", visible_count=6)
        strip.resize(1000, 260)
        strip.show()
        self.addCleanup(strip.deleteLater)
        img = QImage(80, 80, QImage.Format.Format_RGB32)
        img.fill(0x335577)
        for i in range(8):
            strip.add(i, img, f"Pessoa {i}", "14:00:00\nHomem, adulto")
        self.assertEqual(strip.keys(), [7, 6, 5, 4, 3, 2])  # mais nova à esquerda, só 6
        # Desliza: logo após a chegada, os cartões estão um passo à esquerda do lugar final.
        strip.add(8, img, "Nova")
        first = strip.cards()[0]
        self.assertLess(first.x(), 0)
        self._process(strip.animation_ms + 200)
        self.assertEqual(strip.cards()[0].x(), 0)
        step = strip.card_size().width()
        self.assertGreater(strip.cards()[1].x(), step)
        self.assertEqual(len(strip.cards()), 6)
        # Mesma chave: atualiza o cartão sem empurrar os outros.
        strip.add(8, img, "Fulano", color="#f0605d")
        self.assertEqual(strip.keys()[:2], [8, 7])
        self.assertEqual(strip.cards()[0].title, "Fulano")
        # Clique devolve a chave.
        got = []
        strip.item_clicked.connect(got.append)
        card = strip.cards()[1]
        QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
        self.assertEqual(got, [7])
        hist = []
        strip.history_requested.connect(lambda: hist.append(1))
        strip.history_button.click()
        self.assertEqual(hist, [1])
        strip.clear()
        self.assertEqual(strip.keys(), [])


class GeneroIdadeTests(unittest.TestCase):
    def test_faixas_e_rotulos(self):
        self.assertEqual(ag.age_group(5), ag.CHILD)
        self.assertEqual(ag.age_group(12.9), ag.CHILD)
        self.assertEqual(ag.age_group(13), ag.YOUNG)
        self.assertEqual(ag.age_group(29.9), ag.YOUNG)
        self.assertEqual(ag.age_group(30), ag.ADULT)
        self.assertEqual(ag.age_group(59.9), ag.ADULT)
        self.assertEqual(ag.age_group(60), ag.ELDER)
        self.assertEqual(ag.gender_label(0.9), "Homem")
        self.assertEqual(ag.gender_label(0.2), "Mulher")
        self.assertEqual(ag.describe("Mulher", "Idoso"), "Mulher, idoso")

    def test_chip_e_entrada_da_rede(self):
        img = np.random.default_rng(1).integers(0, 255, (240, 320, 3), dtype=np.uint8)
        lm = np.array([[130, 100], [190, 100], [160, 135], [137, 165], [183, 165]], np.float32)
        for size in (32, 64):
            chip = ag.aligned_chip(img, lm, size)
            self.assertEqual(chip.shape, (size, size, 3))
            self.assertEqual(chip.dtype, np.uint8)
        # Os olhos caem nas posições do rosto médio do dlib, com 20% de margem.
        m = ag.chip_matrix(lm, 64)
        eye = m @ np.array([130, 100, 1.0])
        expected = (np.array([0.225492, 0.215990]) + 0.2) / 1.4 * 64
        np.testing.assert_allclose(eye, expected, atol=1.5)
        x = ag.to_input([np.full((32, 32, 3), 128, np.uint8)])
        self.assertEqual((x.shape, x.dtype), ((1, 3, 32, 32), np.float32))
        np.testing.assert_allclose(x[0, :, 0, 0], (128 - np.array(ag.MEANS)) / 256, rtol=1e-5)

    def test_media_do_rastro(self):
        v = ag.TrackVotes()
        self.assertEqual(v.result(), ("", ""))
        for p, age in [(0.9, 34), (0.8, 36), (0.3, 70), (0.85, 33)]:  # um quadro ruim no meio
            v.add(p, age, 1.0)
        self.assertEqual(v.result(), ("Homem", ag.ADULT))
        for _ in range(30):
            v.add(0.9, 35, 0.5)
        self.assertEqual(len(v), ag.MAX_SAMPLES)

    @unittest.skipUnless(ag.available(), "modelos de gênero e idade ausentes")
    def test_inferencia(self):
        est = ag.shared()
        p, age = est.predict_chips(np.full((32, 32, 3), 120, np.uint8), np.full((64, 64, 3), 120, np.uint8))
        self.assertTrue(0 <= p <= 1)
        self.assertTrue(0 <= age <= 80)
        if REAL_FACE.is_file():  # foto real de um homem adulto
            from ppsecurity.ai.face import FaceEngine
            img = cv2.imread(str(REAL_FACE))
            face = max(FaceEngine().detect(img), key=lambda f: f.width)
            p, age = est.predict(img, face.landmarks)
            self.assertEqual(ag.gender_label(p), "Homem")
            self.assertIn(ag.age_group(age), (ag.YOUNG, ag.ADULT))


class _FakeFace:
    def __init__(self, box):
        self.box, self.score = box, 0.9
        x1, y1, x2, y2 = box
        w = x2 - x1
        lm = [x1 + .3 * w, y1 + .4 * w, x1 + .7 * w, y1 + .4 * w, x1 + .5 * w, y1 + .6 * w,
              x1 + .35 * w, y1 + .8 * w, x1 + .65 * w, y1 + .8 * w]
        self.row = np.array([x1, y1, w, y2 - y1, *lm, 0.9], np.float32)

    @property
    def width(self):
        return self.box[2] - self.box[0]


class _FakeEngine:
    kind, threshold = "auraface", 0.4

    def __init__(self):
        self.boxes = []

    def detect(self, frame):
        return [_FakeFace(b) for b in self.boxes]

    def good_quality(self, frame, face):
        return True

    def embed(self, frame, face):
        return np.ones(4, np.float32) / 2

    def crop(self, frame, face, margin=0.35):
        return np.zeros((40, 40, 3), np.uint8)


class _FakeGallery:
    def __init__(self):
        self.person = None

    @property
    def person_ids(self):
        return [self.person] if self.person else []

    def match(self, vec, model=None):
        return (self.person, 0.8) if self.person else (None, 0.0)


class AnalisadorTests(unittest.TestCase):
    def test_pc_lento_rosto_aparece_em_segundos(self):
        """i3 (~1 quadro/s): o desconhecido vai para a faixa em ~1,5 s, não em 12 quadros."""
        from ppsecurity.analytics import analyzer
        out = []
        ctx = analyzer.SharedContext()
        ctx.gallery = _FakeGallery()
        an = analyzer.ChannelAnalyzer(analyzer.ChannelJob(7, "Cam", "x", face=True), ctx, out.append)
        an.face_engine = _FakeEngine()
        an.face_tracker = IoUTracker(min_iou=0.2, max_missed=6)
        an.age_gender = None
        an._face_prefix = "7-lento"
        an.face_engine.boxes = [(100, 100, 200, 200)]
        clock = iter(float(i) for i in range(100))  # 1 quadro por segundo
        with mock.patch.object(analyzer.time, "monotonic", lambda: next(clock)):
            for _ in range(3):
                an._faces(np.zeros((480, 640, 3), np.uint8))
        self.assertEqual(len([r for r in out if r["type"] == "face"]), 1)
        self.assertEqual(an.face_tracker.max_missed, 1)  # some depois de ~1 s, não de 6 s

    def test_desconhecido_depois_reconhecido_e_genero_idade(self):
        from ppsecurity.analytics.analyzer import ChannelAnalyzer, ChannelJob, SharedContext, UNKNOWN_AFTER_FRAMES
        out = []
        ctx = SharedContext()
        ctx.gallery = _FakeGallery()
        an = ChannelAnalyzer(ChannelJob(7, "Cam", "x", face=True), ctx, out.append)
        an.face_engine = _FakeEngine()
        an.face_tracker = IoUTracker(min_iou=0.2, max_missed=2)
        an.age_gender = mock.Mock()
        an.age_gender.predict.return_value = (0.1, 67.0)
        an._face_prefix = "7-teste"
        frame = np.zeros((480, 640, 3), np.uint8)
        an.face_engine.boxes = [(100, 100, 200, 200)]
        for _ in range(UNKNOWN_AFTER_FRAMES):
            an._faces(frame)
        faces = [r for r in out if r["type"] == "face"]
        self.assertEqual(len(faces), 1)
        self.assertIsNone(faces[0]["person_id"])
        self.assertEqual((faces[0]["gender"], faces[0]["age_group"]), ("Mulher", "Idoso"))
        key = faces[0]["track"]
        ctx.gallery.person = 42           # agora bate com o cadastro: mesma chave do rastro
        an._faces(frame)
        faces = [r for r in out if r["type"] == "face"]
        self.assertEqual((len(faces), faces[1]["person_id"], faces[1]["track"]), (2, 42, key))
        an.face_engine.boxes = []
        for _ in range(4):                # a pessoa saiu: vai o gênero/idade final
            an._faces(frame)
        attrs = [r for r in out if r["type"] == "face_attrs"]
        self.assertEqual(len(attrs), 1)
        self.assertEqual((attrs[0]["track"], attrs[0]["gender"]), (key, "Mulher"))
        an.face_engine.boxes = [(10, 10, 20, 20)]  # rosto minúsculo: não vai para a faixa
        for _ in range(UNKNOWN_AFTER_FRAMES + 3):
            an._faces(frame)
        self.assertEqual(len([r for r in out if r["type"] == "face"]), 2)


class FacialTelaTests(_Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "facial.db")
        auth.set_current(auth.create_user("teste_facial", "senha123", auth.ROLE_OPERATOR))
        video = cls.tmp / "teste.avi"
        _make_test_video(video)
        dev = db.Device(name="NVR facial", host=str(video), protocol=db.PROTO_FILE, online=True)
        dev.set_channel_count(2)
        db.session().add(dev)
        db.session().commit()
        cls.ch1, cls.ch2 = [c.id for c in dev.channels]
        from ppsecurity.analytics.manager import AnalyticsManager
        cls.manager = AnalyticsManager()

    @classmethod
    def tearDownClass(cls):
        auth.set_current(None)

    def setUp(self):
        alarm_bus().reset()

    def _capture(self, when, channel, person=None, gender="", age="") -> db.FaceCapture:
        cap = db.FaceCapture(created_at=when, channel_id=channel, person_id=person, gender=gender,
                             age_group=age, image_path=_jpg(self.tmp / f"cap_{time.time_ns()}.jpg"))
        db.session().add(cap)
        db.session().commit()
        return cap

    def test_grupos_sem_colaboradores(self):
        names = [g.name for g in db.session().query(db.FaceGroup)]
        self.assertNotIn("Colaboradores", names)
        self.assertIn("Lista de bloqueio", names)

    def test_migracao_colaboradores(self):
        s = db.session()
        g = db.FaceGroup(name="Colaboradores", color="#3ecf8e", alarm=False, priority="Baixa")
        p = db.Person(name="Maria Colaboradora", group=g)
        s.add_all([g, p])
        s.delete(s.get(db.Setting, "migr_face_colaboradores"))
        s.commit()
        db._drop_default_staff_group()
        self.assertIsNone(s.query(db.FaceGroup).filter_by(name="Colaboradores").first())
        s.refresh(p)
        self.assertIsNone(p.group_id)  # continua cadastrada, sem grupo
        # Uma vez só: um grupo criado depois com o mesmo nome fica.
        s.add(db.FaceGroup(name="Colaboradores"))
        s.commit()
        db._drop_default_staff_group()
        self.assertIsNotNone(s.query(db.FaceGroup).filter_by(name="Colaboradores").first())
        s.delete(s.query(db.FaceGroup).filter_by(name="Colaboradores").first())
        s.delete(p)
        s.commit()

    def test_faixa_so_com_uma_camera(self):
        from ppsecurity.ui.faces_page import FacesPage
        page = FacesPage(AppState(), self.manager)
        page.resize(1500, 900)
        page.show()
        self.addCleanup(page.shutdown)
        old = self._capture(datetime.now() - timedelta(minutes=1), self.ch1)
        page.mosaic.open_channels([self.ch1])
        self._process(150)
        self.assertTrue(page.strip.isVisible())
        self.assertEqual(page.strip_channel, self.ch1)
        self.assertIn(old.id, page.strip.keys())
        self.assertEqual(page.panel_channel, self.ch1)
        self.assertTrue(page.enable.isEnabled())
        # Rosto novo desta câmera entra na faixa; de outra câmera, não.
        new = self._capture(datetime.now(), self.ch1, gender="Homem", age="Adulto")
        other = self._capture(datetime.now(), self.ch2)
        page._on_face_seen(new.id)
        page._on_face_seen(other.id)
        self.assertEqual(page.strip.keys()[0], new.id)
        self.assertNotIn(other.id, page.strip.keys())
        self.assertEqual(page.strip.cards()[0].title, "Desconhecido")
        self.assertIn("Homem, adulto", page.strip.cards()[0].subtitle)
        # Duas câmeras: some a faixa; o banco de faces continua acessível.
        page.mosaic.open_channels([self.ch2])
        self._process(150)
        self.assertFalse(page.strip.isVisible())
        self.assertEqual(page.strip_channel, 0)
        page.views.set_current(1)
        self.assertEqual(page.stack.currentIndex(), 1)
        self.assertGreaterEqual(page.groups.count(), 3)  # Cadastrados + grupos de alarme
        self.assertTrue(page.groups.item(0).text().startswith("Cadastrados"))

    def test_limiar_e_licenca_no_painel(self):
        from ppsecurity.ui.faces_page import FacesPage
        page = FacesPage(AppState(), self.manager)
        self.addCleanup(page.shutdown)
        page.mosaic.open_channels([self.ch1])
        self._process(100)
        page.threshold.setValue(55)
        self.assertAlmostEqual(db.session().get(db.Channel, self.ch1).face_threshold, 0.55)
        with mock.patch("ppsecurity.ui.function_panel.license.can_enable",
                        return_value=(False, "limite")), \
                mock.patch("ppsecurity.ui.function_panel.QMessageBox.warning") as warn:
            page.enable.setChecked(True)
        self.assertTrue(warn.called)
        self.assertFalse(page.enable.isChecked())
        self.assertFalse(db.session().get(db.Channel, self.ch1).face_enabled)
        page.threshold.setValue(0)

    def test_historico_filtra_e_audita(self):
        from ppsecurity.ui.faces_page import FaceHistoryDialog
        day = datetime(2026, 3, 10)
        a = self._capture(day.replace(hour=9, minute=5), self.ch1, gender="Mulher", age="Jovem")
        b = self._capture(day.replace(hour=14, minute=30), self.ch1, gender="Homem", age="Idoso")
        c = self._capture(day.replace(hour=14, minute=45), self.ch2, gender="Homem", age="Adulto")
        dlg = FaceHistoryDialog(self.manager)
        self.addCleanup(dlg.deleteLater)
        dlg.date.setDate(QDate(2026, 3, 10))
        self.assertEqual(dlg.search(), 3)
        dlg.t_from.setTime(QTime(14, 0))
        dlg.t_to.setTime(QTime(15, 0))
        self.assertEqual(dlg.search(), 2)
        dlg.camera.setCurrentIndex(dlg.camera.findData(self.ch2))
        self.assertEqual(dlg.search(), 1)
        self.assertEqual(dlg.grid.item(0).data(Qt.ItemDataRole.UserRole), c.id)
        dlg.camera.setCurrentIndex(0)
        dlg.gender.setCurrentIndex(dlg.gender.findData("Homem"))
        dlg.age.setCurrentIndex(dlg.age.findData("Idoso"))
        self.assertEqual(dlg.search(), 1)
        self.assertEqual(dlg.grid.item(0).data(Qt.ItemDataRole.UserRole), b.id)
        dlg.t_from.setTime(QTime(0, 0))
        dlg.gender.setCurrentIndex(0)
        dlg.age.setCurrentIndex(0)
        self.assertEqual(dlg.search(), 3)
        self.assertIn(a.id, [dlg.grid.item(i).data(Qt.ItemDataRole.UserRole) for i in range(3)])
        logs = db.session().query(db.AuditLog).filter_by(action="Consulta ao histórico de rostos").all()
        self.assertGreaterEqual(len(logs), 5)
        self.assertEqual(logs[-1].username, "teste_facial")

    def test_cadastro_a_partir_da_captura(self):
        from ppsecurity.ui import faces_page as fp
        cap = self._capture(datetime.now(), self.ch1)
        fake = fp.FacePhoto(np.zeros((80, 80, 3), np.uint8), np.ones(512, np.float32) / 22.6,
                            (20, 20, 60, 60), np.full((5, 2), 40.0))
        with mock.patch.object(fp, "analyze_photo", return_value=fake) as analyze, \
                mock.patch("ppsecurity.ai.face.model_name", return_value="auraface"):
            dlg = fp.PersonDialog(None, None, photos=[cv2.imread(cap.image_path)], capture_id=cap.id)
            self.assertEqual(analyze.call_args.args[1], fp.MIN_FACE_CAPTURE)
            self.assertEqual(len(dlg.new_photos()), 1)
            self.assertFalse(dlg.preview.pixmap().isNull())  # foto com o quadro do rosto
            dlg.name.setText("Pessoa Nova")
            dlg._save()
        person = db.session().query(db.Person).filter_by(name="Pessoa Nova").one()
        self.assertIsNone(person.group_id)  # "Cadastrados"
        self.assertEqual(len(person.faces), 1)
        self.assertTrue(Path(person.faces[0].image_path).is_file())
        db.session().refresh(cap)
        self.assertEqual(cap.person_id, person.id)

        # Foto sem rosto: avisa e não guarda.
        with mock.patch.object(fp, "analyze_photo", side_effect=ValueError("Nenhum rosto")), \
                mock.patch.object(fp.QMessageBox, "warning") as warn:
            dlg = fp.PersonDialog(None, None)
            self.assertFalse(dlg.add_photo(np.zeros((50, 50, 3), np.uint8)))
            self.assertEqual(dlg.new_photos(), [])
            self.assertIn("Nenhum rosto", warn.call_args.args[2])
            dlg.reject()

        # Pelo histórico: clicar no desconhecido abre o cadastro com a foto dele.
        cap2 = self._capture(datetime.now(), self.ch1)
        with mock.patch.object(fp, "register_from_capture", return_value=None) as reg:
            dlg = fp.FaceHistoryDialog(self.manager)
            dlg.open_capture(cap2.id)
            reg.assert_called_once_with(dlg, cap2.id, self.manager)

    @unittest.skipUnless(REAL_FACE.is_file(), "sem foto real de rosto neste computador")
    def test_foto_real_tem_quadro_do_rosto(self):
        from ppsecurity.ui import faces_page as fp
        photo = fp.analyze_photo(cv2.imread(str(REAL_FACE)))
        x1, y1, x2, y2 = photo.box
        self.assertGreater(x2 - x1, 50)
        self.assertEqual(photo.vec.ndim, 1)

    def test_rosto_de_grupo_de_alarme_dispara_alarme(self):
        s = db.session()
        group = s.query(db.FaceGroup).filter_by(name="Lista de bloqueio").one()
        p = db.Person(name="Suspeito", group=group)
        s.add(p)
        s.commit()
        img = cv2.imencode(".jpg", np.full((40, 40, 3), 100, np.uint8))[1].tobytes()
        events, seen = [], []
        self.manager.event_created.connect(events.append)
        self.manager.face_seen.connect(seen.append)
        self.addCleanup(lambda: self.manager.event_created.disconnect(events.append))
        self.addCleanup(lambda: self.manager.face_seen.disconnect(seen.append))
        # O que a janela principal faz com cada evento novo (MainWindow._on_new_event).
        raise_tile = lambda eid: alarm_bus().raise_alarm(s.get(db.Event, eid).channel_id,  # noqa: E731
                                                         s.get(db.Event, eid).priority)
        self.manager.event_created.connect(raise_tile)
        self.addCleanup(lambda: self.manager.event_created.disconnect(raise_tile))
        base = {"type": "face", "channel_id": self.ch1, "model": "auraface", "embedding": None,
                "image": img, "time": datetime.now(), "track": "t-1"}
        with mock.patch("ppsecurity.analytics.alarm.winsound"):
            # Primeiro aparece como desconhecido: nenhum alarme.
            self.manager._handle({**base, "person_id": None, "similarity": 0.0,
                                  "gender": "Homem", "age_group": "Jovem"})
            self.assertEqual(events, [])
            # O mesmo rastro é reconhecido: a captura é atualizada e o alarme dispara.
            self.manager._handle({**base, "person_id": p.id, "similarity": 0.71})
            self.assertEqual(len(events), 1)
            self.assertEqual(seen[0], seen[1])
            ev = s.get(db.Event, events[0])
            self.assertEqual((ev.kind, ev.channel_id, ev.priority), (db.EV_FACE, self.ch1, "Alta"))
            self.assertIn(self.ch1, alarm_bus().active_channels())
            self.assertTrue(alarm_bus().sound_on())
        cap = s.get(db.FaceCapture, seen[0])
        self.assertEqual((cap.person_id, cap.gender, cap.age_group), (p.id, "Homem", "Jovem"))
        # Gênero/idade finais do rastro atualizam a mesma captura.
        self.manager._handle({"type": "face_attrs", "channel_id": self.ch1, "track": "t-1",
                              "gender": "Homem", "age_group": "Adulto"})
        s.refresh(cap)
        self.assertEqual(cap.age_group, "Adulto")
        self.assertEqual(s.query(db.FaceCapture).filter_by(person_id=p.id).count(), 1)

    def test_rostos_sem_cadastro_vencem(self):
        from ppsecurity.analytics.manager import unknown_faces_days
        self.assertEqual(unknown_faces_days(), 7)
        now = datetime.now()
        old = self._capture(now - timedelta(days=8), self.ch1)
        fresh = self._capture(now - timedelta(days=6), self.ch1)
        p = db.Person(name="Conhecido")
        p.faces.append(db.PersonFace(model="m", embedding=b"", image_path="cadastro.jpg"))
        db.session().add(p)
        db.session().commit()
        known_old = self._capture(now - timedelta(days=30), self.ch1, person=p.id)
        known_fresh = self._capture(now - timedelta(days=2), self.ch1, person=p.id)
        old_path = Path(old.image_path)
        old_id, fresh_id = old.id, fresh.id
        known_id, known_fresh_id, person_id = known_old.id, known_fresh.id, p.id
        self.manager.purge_unknown_faces(now)
        s = db.session()
        self.assertIsNone(s.get(db.FaceCapture, old_id))
        self.assertFalse(old_path.exists())
        self.assertIsNotNone(s.get(db.FaceCapture, fresh_id))
        # quem é reconhecido passando também vence no prazo; o cadastro da pessoa fica
        self.assertIsNone(s.get(db.FaceCapture, known_id))
        self.assertIsNotNone(s.get(db.FaceCapture, known_fresh_id))
        self.assertEqual(len(s.get(db.Person, person_id).faces), 1)
        db.set_setting("unknown_faces_days", 3)
        self.manager.purge_unknown_faces(now)
        self.assertIsNone(s.get(db.FaceCapture, fresh_id))
        db.set_setting("unknown_faces_days", 7)

    def _analyzer(self, kind):
        from ppsecurity.analytics.analyzer import ChannelAnalyzer, ChannelJob
        out = []
        an = ChannelAnalyzer(ChannelJob(self.ch1, "Cam", "x", face=True), self.manager.ctx, out.append)
        an.face_engine = _FakeEngine()
        an.face_engine.kind = kind
        an.face_tracker = IoUTracker(min_iou=0.2, max_missed=2)
        an.age_gender = None
        an._face_prefix = "exclusao"
        return an, out

    def test_excluir_pessoa_para_de_reconhecer_na_hora(self):
        from ppsecurity.ai import face
        from ppsecurity.analytics.analyzer import UNKNOWN_AFTER_FRAMES
        from ppsecurity.ui import faces_page as fp
        kind = face.model_name()
        vec = np.random.default_rng(7).standard_normal(512).astype(np.float32)
        vec /= np.linalg.norm(vec)                     # longe de qualquer outro cadastro
        p = db.Person(name="Vai ser excluída")
        p.faces.append(db.PersonFace(model=kind, embedding=face.to_bytes(vec),
                                     image_path=str(self.tmp / "nao_existe.jpg")))
        db.session().add(p)
        db.session().commit()
        pid = p.id
        self.manager.reload_gallery()
        an, out = self._analyzer(kind)
        an.face_engine.embed = lambda frame, f: vec
        an.face_engine.boxes = [(100, 100, 200, 200)]
        an._faces(np.zeros((480, 640, 3), np.uint8))
        faces = [r for r in out if r["type"] == "face"]
        self.assertEqual(faces[-1]["person_id"], pid)
        boxes = [r for r in out if r["type"] == "face_boxes"]
        self.assertEqual(boxes[-1]["boxes"][0][4], pid)
        page = fp.FacesPage(AppState(), self.manager)
        self.addCleanup(page.shutdown)
        with mock.patch.object(page, "_selected_person", return_value=p), \
                mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page._delete_person()
        self.assertNotIn(pid, self.manager.ctx.gallery.person_ids)
        # Mesmo com o rosto ainda na câmera, o próximo quadro já não é dela.
        an._faces(np.zeros((480, 640, 3), np.uint8))
        self.assertIsNone([r for r in out if r["type"] == "face_boxes"][-1]["boxes"][0][4])
        for _ in range(UNKNOWN_AFTER_FRAMES):
            an._faces(np.zeros((480, 640, 3), np.uint8))
        faces = [r for r in out if r["type"] == "face"]
        self.assertIsNone(faces[-1]["person_id"])
        self.assertNotEqual(faces[-1]["track"], faces[0]["track"])  # captura nova, desconhecida
        an.face_engine.boxes = []                      # saiu: a lista vazia vai uma vez só
        an._faces(np.zeros((480, 640, 3), np.uint8))
        an._faces(np.zeros((480, 640, 3), np.uint8))
        boxes = [r for r in out if r["type"] == "face_boxes"]
        self.assertEqual(boxes[-1]["boxes"], [])
        self.assertNotEqual(boxes[-2]["boxes"], [])

    def test_caixa_roxa_no_rosto_reconhecido(self):
        from ppsecurity.ui import faces_page as fp
        p = db.Person(name="Caixa roxa")
        db.session().add(p)
        db.session().commit()
        self.addCleanup(lambda: (db.session().delete(p), db.session().commit()))
        page = fp.FacesPage(AppState(), self.manager)
        page.resize(1500, 900)
        page.show()
        self.addCleanup(page.shutdown)
        page.mosaic.open_channels([self.ch1])
        self._process(150)
        self.manager._handle({"type": "face_boxes", "channel_id": self.ch1,
                              "boxes": [(0.1, 0.1, 0.3, 0.4, p.id), (0.5, 0.5, 0.6, 0.7, None)]})
        tile = next(t for t in page.mosaic.grid.tiles if t.channel_id == self.ch1)
        ov = page._overlays[tile]
        self.assertEqual([name for _box, name in ov.faces], ["Caixa roxa", None])
        img = ov.grab().toImage()
        r = ov.frame_rect()
        x = int(r.left() + 0.1 * r.width())
        y = int(r.top() + 0.25 * r.height())
        colors = {img.pixelColor(x + dx, y).name() for dx in range(-2, 3)}
        self.assertTrue(any(abs(QColor(c).hue() - QColor(fp.FACE_BOX_COLOR).hue()) < 15 and
                            QColor(c).saturation() > 80 for c in colors), colors)
        # Sem notícia do analisador, a caixa some sozinha.
        page._boxes[self.ch1] = (time.monotonic() - fp.FACE_BOX_TTL - 1, page._boxes[self.ch1][1])
        page._expire_boxes()
        self.assertEqual(ov.faces, [])
        self.assertEqual(page.enable.text(), "Ligar reconhecimento")

    def test_recadastro_grava_so_o_que_deu_certo(self):
        from ppsecurity.analytics import face_reenroll as fr
        p = db.Person(name="Recadastro unitário")
        ok = db.PersonFace(model="auraface", embedding=b"velho", image_path="a.jpg")
        bad = db.PersonFace(model="auraface", embedding=b"velho", image_path="b.jpg")
        p.faces += [ok, bad]
        db.session().add(p)
        db.session().commit()
        self.addCleanup(lambda: (db.session().delete(p), db.session().commit()))
        ids = {fid for fid, _ in fr.pending("novo_modelo")}
        self.assertTrue({ok.id, bad.id} <= ids)
        self.assertEqual(fr.apply({ok.id: b"novo", bad.id: None}, "novo_modelo"), (1, 1))
        self.assertEqual((ok.model, ok.embedding), ("novo_modelo", b"novo"))
        self.assertEqual((bad.model, bad.embedding), ("auraface", b"velho"))  # fica o antigo
        self.assertNotIn(ok.id, {fid for fid, _ in fr.pending("novo_modelo")})

    @unittest.skipUnless(REAL_FACE.is_file(), "sem foto real de rosto neste computador")
    def test_troca_de_modelo_refaz_o_cadastro(self):
        from ppsecurity.ai import face
        from ppsecurity.analytics.face_reenroll import switch_face_model
        if not face.buffalo_available():
            self.skipTest("modelos buffalo_l ausentes")
        self.manager._reenroll_timer.stop()
        self.manager.face_reenroll.wait(60)
        self._process(50)
        photo = self.tmp / "pessoa_recadastro.jpg"
        photo.write_bytes(REAL_FACE.read_bytes())
        old = face.FaceEngine("auraface")
        used, f, _ = old.find_main_face(cv2.imread(str(photo)))
        old_vec = old.embed(used, f)
        p = db.Person(name="Recadastro real")
        good = db.PersonFace(model="auraface", embedding=face.to_bytes(old_vec),
                             image_path=str(photo))
        gone = db.PersonFace(model="auraface", embedding=face.to_bytes(old_vec),
                             image_path=str(self.tmp / "sumiu.jpg"))
        p.faces += [good, gone]
        s = db.session()
        s.add(p)
        s.commit()
        self.addCleanup(lambda: (s.delete(p), s.commit()))
        switch_face_model(self.manager, "auraface")
        self.manager.face_reenroll.wait(60)
        self._process(100)
        # Com o AuraFace, a galeria só tem vetores AuraFace e reconhece a pessoa.
        self.assertEqual(self.manager.ctx.gallery.model, "auraface")
        self.assertEqual(self.manager.ctx.gallery.match(old_vec, "auraface")[0], p.id)

        done = []
        self.manager.face_reenroll.finished.connect(lambda a, b: done.append((a, b)))
        with mock.patch("ppsecurity.ui.authorize.require_supervisor", return_value=True), \
                mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            from ppsecurity.ui import faces_page as fp
            page = fp.FacesPage(AppState(), self.manager)
            self.addCleanup(page.shutdown)
            page.face_model.setCurrentIndex(page.face_model.findData("buffalo_l"))
            page._choose_face_model()
        self.assertEqual(db.get_setting("face_model"), "buffalo_l")
        self.assertEqual(face.active_model(), "buffalo_l")
        self.assertTrue(self.manager.face_reenroll.running() or done)  # roda fora da interface
        self.manager.face_reenroll.wait(60)
        end = time.monotonic() + 10
        while not done and time.monotonic() < end:
            self._process(50)
        self.assertTrue(done)
        self.assertGreaterEqual(done[0][0], 1)
        self.assertIn("Cadastro refeito", page.reenroll_label.text())
        s.refresh(good)
        s.refresh(gone)
        self.assertEqual(good.model, "buffalo_l")
        self.assertEqual(gone.model, "auraface")       # foto sumiu: fica o vetor antigo
        new_vec = face.from_bytes(good.embedding)
        g = self.manager.ctx.gallery
        self.assertEqual(g.model, "buffalo_l")
        self.assertEqual(g.person_ids.count(p.id), 1)
        pid, sim = g.match(new_vec, "buffalo_l")
        self.assertEqual(pid, p.id)
        self.assertGreater(sim, 0.99)
        self.assertEqual(g.match(new_vec, "auraface"), (None, 0.0))
        # O cadastro novo usa o mesmo modelo da galeria.
        self.assertEqual(fp.enroll_engine().kind, "buffalo_l")


if __name__ == "__main__":
    unittest.main()
