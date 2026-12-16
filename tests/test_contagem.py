"""Contagem de pessoas robusta: horário, perfis de roupa, exclusões, rastreamento, relatório
por hora e as telas de contagem/perímetro sobre o mosaico."""
import tests.base  # noqa: F401  (precisa vir primeiro)

import csv
import json
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from ppsecurity.ai import appearance, counting
from ppsecurity.ai.tracker import Track
from ppsecurity.core import db
from tests import sim_contagem

ORANGE, BLACK, BLUE, NAVY = (0, 120, 255), (25, 25, 25), (200, 90, 20), (90, 40, 20)
WHITE, GRAY, RED, GREEN = (235, 235, 235), (128, 128, 128), (40, 40, 200), (60, 160, 60)
RNG = np.random.default_rng(11)


def person_img(top, bottom, stripes=None, bright=1.0, h=240, w=100, noise=6):
    """Pessoa sintética: cabeça, roupa de cima (com listras opcionais) e de baixo."""
    img = np.full((h, w, 3), 40, np.uint8)
    img[int(h * .12):int(h * .52), :] = top
    if stripes is not None:
        for y in range(int(h * .12), int(h * .52), 12):
            img[y:y + 6, :] = stripes
    img[int(h * .52):int(h * .92), :] = bottom
    img = img.astype(np.float32) * bright + RNG.normal(0, noise, img.shape)
    return img.clip(0, 255).astype(np.uint8)


def frame_with(people, size=(360, 640)):
    """Quadro com pessoas coladas: [(imagem, x1, y1)]. Devolve (quadro, caixas)."""
    frame = np.full((*size, 3), 70, np.uint8)
    boxes = []
    for img, x, y in people:
        h, w = img.shape[:2]
        frame[y:y + h, x:x + w] = img
        boxes.append((x, y, x + w, y + h))
    return frame, boxes


def profile(name, samples, require="both", strictness=0.5, pid=1, color="", region="upper"):
    return counting.Profile(pid, name, strictness, require,
                            [appearance.describe(s) for s in samples], color, region)


# --- horário -----------------------------------------------------------------------
class HorarioTests(unittest.TestCase):
    def test_dia_todo_por_padrao(self):
        for h in (0, 8, 23):
            self.assertTrue(counting.in_schedule(datetime(2026, 11, 12, h, 59)))
        self.assertEqual(counting.schedule_hours(), list(range(24)))

    def test_horario_comercial(self):
        qui = datetime(2026, 11, 12)  # quinta-feira
        self.assertEqual(qui.weekday(), 3)
        ok = lambda h, m=0, d=qui: counting.in_schedule(  # noqa: E731
            d.replace(hour=h, minute=m), "08:00", "21:00", "1111100")
        self.assertFalse(ok(7, 59))
        self.assertTrue(ok(8, 0))
        self.assertTrue(ok(20, 59))
        self.assertFalse(ok(21, 0), "o fim não entra")
        self.assertFalse(ok(12, 0, datetime(2026, 11, 14)), "sábado desmarcado")
        self.assertEqual(counting.schedule_hours("08:00", "21:00"), list(range(8, 21)))
        self.assertEqual(counting.schedule_hours("08:30", "12:15"), [8, 9, 10, 11, 12])

    def test_passa_da_meia_noite(self):
        # Só sexta marcada: conta sexta 22:00 até sábado 05:59, e não de quinta para sexta.
        days = "0000100"
        sex, sab, qui_noite = datetime(2026, 11, 13), datetime(2026, 11, 14), datetime(2026, 11, 12)
        ok = lambda d, h, m=0: counting.in_schedule(d.replace(hour=h, minute=m),  # noqa: E731
                                                    "22:00", "06:00", days)
        self.assertTrue(ok(sex, 22))
        self.assertTrue(ok(sex, 23, 59))
        self.assertTrue(ok(sab, 0, 30), "madrugada de sábado é o turno de sexta")
        self.assertTrue(ok(sab, 5, 59))
        self.assertFalse(ok(sab, 6))
        self.assertFalse(ok(sab, 22), "sábado à noite não está marcado")
        self.assertFalse(ok(sex, 3), "madrugada de sexta é o turno de quinta (desmarcada)")
        self.assertFalse(ok(qui_noite, 23))
        self.assertFalse(ok(sex, 12))
        self.assertEqual(counting.schedule_hours("22:00", "06:00"), [0, 1, 2, 3, 4, 5, 22, 23])

    def test_texto(self):
        self.assertEqual(counting.schedule_text("00:00", "23:59", "1111111"),
                         "Conta o dia todo, todos os dias.")
        self.assertIn("de segunda a sexta", counting.schedule_text("08:00", "18:00", "1111100"))

    def test_fora_do_horario_nada_e_contado(self):
        cfg = {"id": 1, "points": sim_contagem.LINE, "entry_direction": "A→B",
               "mode": "Entradas e saídas", "exclude_uniform": False,
               "schedule_start": "08:00", "schedule_end": "21:00", "schedule_days": "1111111"}
        night = _walk_and_count(cfg, start=datetime(2026, 11, 12, 22, 30))
        day = _walk_and_count(cfg, start=datetime(2026, 11, 12, 10, 0))
        self.assertEqual(night, [], "fora do horário não registra nada")
        self.assertEqual([(r["direction"], r["counted"]) for r in day], [("Entrada", True)])


def _walk_and_count(cfg, start, img=None, x=300, tid=1, engine=None, profiles=(),
                    y0=20, steps=14, dy=20, fps=6):
    """Uma pessoa (imagem) descendo pela cena e cruzando a linha (y=200 em 640x360)."""
    engine = engine or counting.CounterEngine(cfg)
    img = person_img(ORANGE, BLACK, h=130, w=50) if img is None else img
    t = Track(tid, (0, 0, 1, 1), 0)
    out = []
    now = start
    for i in range(steps):
        y = y0 + i * dy
        if y < 0 or y + img.shape[0] > 360:
            break
        frame, (box,) = frame_with([(img, x, y)])
        t.box = tuple(float(v) for v in box)
        t.points.append(t.anchor)
        counting.update_appearance(frame, [t], i, now)
        out += engine.update(frame, [t], now, i, list(profiles))
        now += timedelta(seconds=1 / fps)
    out += engine.finish([t], now, (640, 360))
    return out


# --- perfis de roupa ---------------------------------------------------------------
class PerfisTests(unittest.TestCase):
    def test_cima_e_baixo_separados(self):
        farda = profile("Fardamento loja", [person_img(ORANGE, BLACK), person_img(ORANGE, BLACK, bright=0.85)])
        cases = {
            "mesma roupa": (person_img(ORANGE, BLACK), True),
            "mesma roupa na sombra": (person_img(ORANGE, BLACK, bright=0.75), True),
            "mesma camisa, calça azul": (person_img(ORANGE, BLUE), False),
            "camisa vermelha, calça preta": (person_img(RED, BLACK), False),
            "camisa azul": (person_img(BLUE, BLACK), False),
        }
        for name, (img, expected) in cases.items():
            score, matched = farda.score(appearance.describe(img))
            self.assertEqual(matched, expected, f"{name}: nota {score:.2f}")

    def test_o_que_precisa_bater(self):
        only_top = profile("Camisa", [person_img(ORANGE, BLACK)], require="upper")
        only_low = profile("Calça", [person_img(ORANGE, BLACK)], require="lower")
        other_pants = appearance.describe(person_img(ORANGE, BLUE))
        other_shirt = appearance.describe(person_img(GREEN, BLACK))
        self.assertTrue(only_top.score(other_pants)[1], "só cima: calça diferente não importa")
        self.assertFalse(only_top.score(other_shirt)[1])
        self.assertTrue(only_low.score(other_shirt)[1], "só baixo: camisa diferente não importa")
        self.assertFalse(only_low.score(other_pants)[1])

    def test_listrado_e_liso(self):
        listrada = person_img(NAVY, GRAY, stripes=WHITE)
        lisa = person_img(NAVY, GRAY)
        d1, d2 = appearance.describe(listrada), appearance.describe(lisa)
        self.assertEqual(appearance.pattern(d1["upper"]["tex"]), "listrado")
        self.assertEqual(appearance.pattern(d2["upper"]["tex"]), "liso")
        p = profile("Listrada", [listrada], require="upper")
        self.assertTrue(p.score(appearance.describe(person_img(NAVY, GRAY, stripes=WHITE, bright=0.9)))[1])
        self.assertFalse(p.score(d2)[1], "mesma cor, mas lisa: não é o uniforme listrado")

    def test_rigor(self):
        p = profile("Laranja", [person_img(ORANGE, BLACK)], require="upper")
        dark = appearance.describe(person_img(ORANGE, BLACK, bright=0.7))
        p.strictness = 0.2
        self.assertTrue(p.score(dark)[1])
        p.strictness = 1.0
        self.assertFalse(p.score(dark)[1], "rigor máximo exige roupa quase idêntica")

    def test_regra_de_cor_sem_foto(self):
        colete = counting.Profile(5, "Colete laranja", 0.5, "both", [], "laranja", "upper")
        img = person_img(BLUE, BLACK)
        img[40:100, 20:80] = ORANGE  # colete por cima da camisa azul
        self.assertTrue(colete.score(appearance.describe(img))[1])
        self.assertFalse(colete.score(appearance.describe(person_img(BLUE, BLACK)))[1])
        calca = counting.Profile(6, "Calça laranja", 0.5, "both", [], "laranja", "lower")
        self.assertFalse(calca.score(appearance.describe(img))[1], "a cor está em cima, não embaixo")

    def test_teste_com_as_proprias_fotos(self):
        p = profile("Fardamento", [person_img(ORANGE, BLACK, bright=b) for b in (1.0, 0.9, 1.1)])
        hits, total, scores = counting.self_test(p)
        self.assertEqual((hits, total), (3, 3))
        mixed = profile("Misturado", [person_img(ORANGE, BLACK), person_img(BLUE, WHITE)])
        hits, total, _ = counting.self_test(mixed)
        self.assertEqual((hits, total), (0, 2))
        self.assertEqual(counting.self_test(profile("Uma", [person_img(ORANGE, BLACK)]))[1], 0)

    def test_descricao_em_bytes(self):
        d = appearance.describe(person_img(ORANGE, BLACK))
        self.assertEqual(appearance.from_bytes(appearance.to_bytes(d)), d)
        self.assertIsNone(appearance.from_bytes(np.zeros(10, np.float32).tobytes()))
        self.assertIn("cima: laranja liso", appearance.summary(d))

    def test_motor_nao_conta_quem_combina(self):
        farda = profile("Fardamento loja", [person_img(ORANGE, BLACK, h=130, w=50)])
        cfg = {"id": 1, "points": sim_contagem.LINE, "entry_direction": "A→B", "mode": "Só entradas"}
        now = datetime(2026, 11, 12, 10)
        staff = _walk_and_count(cfg, now, person_img(ORANGE, BLACK, h=130, w=50), profiles=[farda])
        client = _walk_and_count(cfg, now, person_img(BLUE, WHITE, h=130, w=50), profiles=[farda])
        self.assertEqual([(r["counted"], r["reason"], r["detail"]) for r in staff],
                         [(False, counting.R_PROFILE, "Fardamento loja")])
        self.assertEqual([r["counted"] for r in client], [True])
        cfg["profile_ids"] = [99]  # a linha usa só outro perfil
        self.assertEqual([r["counted"] for r in _walk_and_count(
            cfg, now, person_img(ORANGE, BLACK, h=130, w=50), profiles=[farda])], [True])


# --- outras exclusões ----------------------------------------------------------------
class ExclusoesTests(unittest.TestCase):
    BASE = {"id": 1, "points": sim_contagem.LINE, "entry_direction": "A→B", "mode": "Só entradas",
            "exclude_uniform": False}

    def test_nao_conta_a_mesma_pessoa_de_novo(self):
        cfg = dict(self.BASE, dedupe_minutes=10)
        eng = counting.CounterEngine(cfg)
        t0 = datetime(2026, 11, 12, 10)
        red = person_img(RED, BLACK, h=130, w=50)
        first = _walk_and_count(cfg, t0, red, engine=eng, tid=1)
        again = _walk_and_count(cfg, t0 + timedelta(minutes=4), red, engine=eng, tid=2, x=320)
        other = _walk_and_count(cfg, t0 + timedelta(minutes=5), person_img(GREEN, BLUE, h=130, w=50),
                                engine=eng, tid=3)
        later = _walk_and_count(cfg, t0 + timedelta(minutes=30), red, engine=eng, tid=4)
        self.assertEqual([r["counted"] for r in first], [True])
        self.assertEqual([(r["counted"], r["reason"]) for r in again], [(False, counting.R_REPEAT)])
        self.assertEqual([r["counted"] for r in other], [True], "outra roupa conta")
        self.assertEqual([r["counted"] for r in later], [True], "passado o tempo, conta de novo")
        # Sem a opção, a mesma pessoa conta duas vezes.
        eng2 = counting.CounterEngine(dict(self.BASE))
        twice = (_walk_and_count(self.BASE, t0, red, engine=eng2, tid=1)
                 + _walk_and_count(self.BASE, t0 + timedelta(minutes=4), red, engine=eng2, tid=2))
        self.assertEqual([r["counted"] for r in twice], [True, True])

    def test_zona_ignorada(self):
        # Zona do lado esquerdo (balcão): quem surge nela e cruza a linha não conta.
        zone = [[0.0, 0.0], [0.35, 0.0], [0.35, 1.0], [0.0, 1.0]]
        cfg = dict(self.BASE, ignore_zones=[zone])
        now = datetime(2026, 11, 12, 10)
        inside = _walk_and_count(cfg, now, x=120)    # pés em x≈145 de 640 (0,23)
        outside = _walk_and_count(cfg, now, x=400)
        self.assertEqual([(r["counted"], r["reason"]) for r in inside], [(False, counting.R_ZONE)])
        self.assertEqual([r["counted"] for r in outside], [True])

    def test_tamanho_e_tempo_minimos(self):
        now = datetime(2026, 11, 12, 10)
        small = _walk_and_count(dict(self.BASE, min_height=0.5), now)  # pessoa tem 36% da altura
        self.assertEqual([r["reason"] for r in small], [counting.R_SMALL])
        quick = _walk_and_count(dict(self.BASE, min_seconds=30), now)
        self.assertEqual([r["reason"] for r in quick], [counting.R_SHORT])
        ok = _walk_and_count(dict(self.BASE, min_seconds=0.5), now)
        self.assertEqual([r["counted"] for r in ok], [True])

    def test_sentido(self):
        now = datetime(2026, 11, 12, 10)
        up = dict(y0=230, dy=-20)
        self.assertEqual(_walk_and_count(dict(self.BASE, mode="Só entradas"), now, **up), [])
        self.assertEqual([r["direction"] for r in _walk_and_count(
            dict(self.BASE, mode="Só saídas"), now, **up)], ["Saída"])
        self.assertEqual(_walk_and_count(dict(self.BASE, mode="Só saídas"), now), [])
        self.assertEqual([r["direction"] for r in _walk_and_count(
            dict(self.BASE, mode="Entradas e saídas", entry_direction="B→A"), now)], ["Saída"])


class AnalisadorContagemTests(unittest.TestCase):
    def test_analisador_conta_e_exclui_perfil(self):
        """Caminho completo da thread da câmera: detector -> ByteTrack -> motor -> resultado."""
        from ppsecurity.ai.objects import PERSON, Detection
        from ppsecurity.analytics.analyzer import ChannelAnalyzer, ChannelJob, SharedContext

        class Det:
            def __init__(self, img):
                self.img, self.y = img, 0

            def frame(self):
                self.y += 20
                f, (box,) = frame_with([(self.img, 300, self.y)])
                self.box = box
                return f

            def detect(self, frame, classes, conf=0.45):
                return [Detection(tuple(float(v) for v in self.box), PERSON, 0.9)]

        cfg = {"id": 7, "points": sim_contagem.LINE, "entry_direction": "A→B",
               "mode": "Entradas e saídas", "exclude_uniform": True}
        results = {}
        for name, img in (("cliente", person_img(BLUE, WHITE, h=130, w=50)),
                          ("farda", person_img(ORANGE, BLACK, h=130, w=50))):
            out = []
            ctx = SharedContext()
            ctx.profiles = [profile("Fardamento", [person_img(ORANGE, BLACK, h=130, w=50)])]
            an = ChannelAnalyzer(ChannelJob(1, "Porta", "x", counters=[cfg]), ctx, out.append)
            det = Det(img)
            an.detector = det
            from ppsecurity.ai.tracker import ByteTracker
            an.obj_tracker = ByteTracker(max_missed=3)
            an.count_engines = [counting.CounterEngine(cfg)]
            an.classes = {PERSON}
            an._count_region = lambda w, h: None  # o detector falso devolve caixas do quadro todo
            for _ in range(10):
                an.frame_no += 1
                an._objects(det.frame())
            results[name] = [(r["direction"], r["counted"], r["reason"]) for r in out
                             if r["type"] == "count"]
        self.assertEqual(results["cliente"], [("Entrada", True, "")])
        self.assertEqual(results["farda"], [("Entrada", False, counting.R_PROFILE)])

    def test_bytetrack_usa_as_notas_do_detector(self):
        """Cada detector (RF-DETR, YOLOX) traz as suas notas de rastro novo / continuação."""
        from ppsecurity.ai import objects
        from ppsecurity.analytics.analyzer import ChannelAnalyzer, ChannelJob, SharedContext

        calls = []

        class Fake:
            conf, low_conf = 0.33, 0.12

            def detect(self, frame, classes, conf=None):
                calls.append(conf)
                return []

        cfg = {"id": 1, "points": sim_contagem.LINE, "entry_direction": "A→B",
               "mode": "Entradas e saídas"}
        an = ChannelAnalyzer(ChannelJob(1, "Porta", "x", counters=[cfg]), SharedContext(),
                             lambda r: None)
        with mock.patch.object(objects, "shared", return_value=Fake()):
            an._load_models()
        self.assertEqual((an.obj_tracker.high, an.obj_tracker.low), (0.33, 0.12))
        an._objects(np.zeros((360, 640, 3), np.uint8))
        self.assertEqual(calls, [0.12])
        # Padrão de fábrica: automático (Large ou Small conforme o PC); sem arquivo, YOLOX-s.
        self.assertEqual(objects.DEFAULT, objects.AUTO)
        self.assertEqual(objects.VARIANTS["rfdetr-large"].conf, 0.35)
        self.assertEqual(objects.VARIANTS["yolox-s"].conf, 0.45)


    def test_modo_leve_faixa_da_linha_e_descanso(self):
        """Só contagem: detector recebe só a faixa da linha e não roda com a faixa parada."""
        from ppsecurity.ai import objects
        from ppsecurity.analytics.analyzer import ChannelAnalyzer, ChannelJob, SharedContext
        seen = []

        class Fake:
            conf, low_conf = 0.35, 0.15

            def detect(self, img, classes, conf=None):
                seen.append(img.shape[:2])
                return [objects.Detection((10.0, 20.0, 60.0, 140.0), 0, 0.9)]

        cfg = {"id": 1, "points": [(0.2, 0.5), (0.8, 0.5)], "entry_direction": "A→B",
               "mode": "Entradas e saídas"}
        an = ChannelAnalyzer(ChannelJob(1, "Porta", "x", counters=[cfg]), SharedContext(),
                             lambda r: None)
        with mock.patch.object(objects, "shared", return_value=Fake()):
            an._load_models()
        frame = np.zeros((720, 1280, 3), np.uint8)
        x1, y1, x2, y2 = an._count_region(1280, 720)
        self.assertLess((x2 - x1) * (y2 - y1), 0.8 * 1280 * 720)
        an._objects(frame)
        self.assertEqual(seen, [(y2 - y1, x2 - x1)])
        t = an.obj_tracker.tracks[0]
        self.assertEqual(t.box, (10.0 + x1, 20.0 + y1, 60.0 + x1, 140.0 + y1))  # volta ao quadro
        an._objects(frame)  # nada mudou: descansa
        self.assertEqual(len(seen), 1)
        moved = frame.copy()
        moved[300:420, 500:600] = 255
        an._objects(moved)
        self.assertEqual(len(seen), 2)
        # Com perímetro junto, analisa o quadro inteiro.
        an.job.rules = [{"id": 9}]
        self.assertIsNone(an._count_region(1280, 720))

    def test_automatico_troca_para_mais_leve_se_ficar_lento(self):
        from ppsecurity.ai import models, objects
        from ppsecurity.analytics import analyzer
        an = analyzer.ChannelAnalyzer(analyzer.ChannelJob(1, "x", "x"), analyzer.SharedContext(),
                                      lambda r: None)
        an.detector = mock.Mock(name="det")
        an.detector.name = "rfdetr-small"
        an._status = lambda text: None
        with mock.patch.object(models, "available", lambda n: True),                 mock.patch.object(objects, "_active", objects.AUTO),                 mock.patch.object(objects, "_auto_choice", "rfdetr-small"),                 mock.patch.object(objects, "shared", lambda: "leve"):
            for _ in range(12):
                an._check_speed(0.7)  # 0,7 s por detecção com as câmeras abertas
            self.assertEqual(an.detector, "leve")
            self.assertEqual(objects._auto_choice, "rfdetr-small-320")
        with mock.patch.object(objects, "_active", "rfdetr-small"):  # fixado: não troca
            self.assertIsNone(objects.lighter_auto("rfdetr-small"))

    def test_escolha_automatica_do_modelo(self):
        from ppsecurity.ai import models, objects
        with mock.patch.object(models, "available", lambda n: True),                 mock.patch.object(objects, "_auto_choice", None),                 mock.patch.object(objects, "_auto_ms", None),                 mock.patch.object(objects, "_auto_cameras", 1),                 mock.patch.object(objects, "ObjectDetector") as det,                 mock.patch("time.perf_counter", side_effect=[0.0, 0.9]):  # 300 ms por quadro
            self.assertEqual(objects.auto_choice(), "rfdetr-small")
        with mock.patch.object(models, "available", lambda n: True),                 mock.patch.object(objects, "_auto_choice", None),                 mock.patch.object(objects, "_auto_ms", None),                 mock.patch.object(objects, "_auto_cameras", 1),                 mock.patch.object(objects, "ObjectDetector") as det,                 mock.patch("time.perf_counter", side_effect=[0.0, 0.15]):  # 50 ms por quadro
            self.assertEqual(objects.auto_choice(), "rfdetr-large")
        with mock.patch.object(models, "available", lambda n: True),                 mock.patch.object(objects, "_auto_choice", None),                 mock.patch.object(objects, "_auto_ms", None),                 mock.patch.object(objects, "_auto_cameras", 1),                 mock.patch.object(objects, "ObjectDetector") as det,                 mock.patch("time.perf_counter", side_effect=[0.0, 2.1]):  # 700 ms (i3-2100)
            self.assertEqual(objects.auto_choice(), "rfdetr-small-320")
        # Campo 14/11: i7-8700 (Small ~50 ms) com várias câmeras no Large ficava com a CPU em
        # 100%. A medição vale para o PC inteiro: divide pelo número de câmeras, sem medir de novo.
        with mock.patch.object(models, "available", lambda n: True),                 mock.patch.object(objects, "_auto_choice", None),                 mock.patch.object(objects, "_auto_ms", 50.0),                 mock.patch.object(objects, "_auto_cameras", 1),                 mock.patch.object(objects, "ObjectDetector") as det:
            self.assertEqual(objects.auto_choice(), "rfdetr-large")
            objects.set_auto_cameras(4)
            self.assertEqual(objects.auto_choice(), "rfdetr-small")
            objects.set_auto_cameras(8)
            self.assertEqual(objects.auto_choice(), "rfdetr-small-320")
            det.assert_not_called()
        del det


# --- rastreamento ----------------------------------------------------------------------
class RastreamentoContagemTests(unittest.TestCase):
    def test_bytetrack_reduz_contagem_dupla(self):
        """Mede em cenas sintéticas: rastreador antigo x novo (ver tests/sim_contagem.py)."""
        old_over = new_over = old_err = new_err = 0
        for seed in (3, 4, 5, 6, 7):
            for name, gt, old, _iou, byte in sim_contagem.table(seed):
                for g, o, b in zip(gt, old, byte):
                    old_over += max(0, o - g)
                    new_over += max(0, b - g)
                    old_err += abs(o - g)
                    new_err += abs(b - g)
                if name != "detector falhando":
                    self.assertEqual(byte, gt, f"{name} (semente {seed})")
        self.assertEqual(new_over, 0, "o motor novo não contou ninguém a mais")
        self.assertGreater(old_over, 10, "o antigo contava saídas falsas")
        self.assertLess(new_err, old_err / 5)

    def test_pc_lento_ainda_conta(self):
        """Câmera de cima e poucos quadros/s: a pessoa anda mais que o corpo entre quadros."""
        from datetime import datetime, timedelta

        import numpy as np
        from ppsecurity.ai.tracker import ByteTracker
        cfg = {"id": 1, "points": [(0.25, 0.5), (0.75, 0.5)], "entry_direction": "A→B",
               "mode": "Entradas e saídas", "exclude_uniform": False}
        frame = np.zeros((720, 1280, 3), np.uint8)
        eng, tr = counting.CounterEngine(cfg), ByteTracker(max_missed=6, high=0.35)
        now, total, size = datetime(2026, 11, 13, 10), 0, 110
        for person in range(10):
            x = 400 + person * 50
            for y in list(range(160 + person * 7, 600, 120)) + [None] * 8:  # ~1,1 corpo por quadro
                dets = [] if y is None else [((x - size / 2, y - size / 2, x + size / 2,
                                               y + size / 2), 0, 0.6)]
                tracks = tr.update(dets)
                for t in tracks:
                    t.data.setdefault("first_seen", now)
                res = eng.update(frame, tracks, now, 0, []) + eng.finish(tr.ended, now, (1280, 720))
                total += sum(r["counted"] for r in res)
                now += timedelta(seconds=0.5)
        self.assertEqual(total, 10)

    def test_vista_de_cima_sem_crianca_de_colo_falsa(self):
        """Campo 13/11/2026: caixa da cabeça dentro da do corpo virava "criança de colo"."""
        from ppsecurity.ai.objects import Detection, drop_nested
        body = Detection((100.0, 100.0, 200.0, 190.0), 0, 0.8)
        head = Detection((120.0, 110.0, 180.0, 160.0), 0, 0.5)
        other = Detection((260.0, 100.0, 360.0, 190.0), 0, 0.7)
        self.assertEqual(drop_nested([head, body, other]), [body, other])

    def test_duas_pessoas_numa_caixa_sao_divididas(self):
        """Duas pessoas encostadas numa caixa só (modelo rápido do PC fraco) viram duas."""
        from ppsecurity.ai.objects import Detection
        from ppsecurity.analytics.analyzer import ChannelAnalyzer, ChannelJob, SharedContext
        an = ChannelAnalyzer(ChannelJob(1, "Teto", "x", counters=[{"id": 1, "points": []}]),
                             SharedContext(), lambda r: None)
        alone = [Detection((x, 100.0, x + 100.0, 200.0), 0, 0.8) for x in (0, 300, 600, 900, 1200)]
        an._split_merged(alone)  # aprende: uma pessoa tem ~100 px
        pair = Detection((100.0, 300.0, 300.0, 400.0), 0, 0.7)  # 200 x 100: duas lado a lado
        cart = Detection((500.0, 300.0, 640.0, 420.0), 0, 0.7)  # 140 x 120: uma só
        out = an._split_merged([pair, cart])
        self.assertEqual([d.box for d in out], [(100.0, 300.0, 200.0, 400.0),
                                                (200.0, 300.0, 300.0, 400.0), cart.box])

    def test_roupa_de_cima_vista_de_cima_nos_ombros(self):
        """Câmera de teto: a camisa é lida dos lados da cabeça, não no meio (cabelo)."""
        from ppsecurity.ai import appearance
        img = np.zeros((200, 200, 3), np.uint8)
        img[:] = (40, 120, 250)                # camisa laranja (BGR) nos ombros
        img[70:130, 75:125] = (20, 20, 20)     # cabeça/cabelo escuro no meio
        box = (40, 40, 160, 160)               # quase quadrada: vista de cima
        desc = appearance.describe(img, box)
        self.assertIsNone(desc["lower"])
        self.assertGreater(appearance.color_coverage(desc, "laranja", "upper"), 0.8)
        self.assertGreater(appearance.color_coverage(  # o jeito antigo pegava o cabelo
            {"upper": appearance.describe_region(appearance._cut(img, box, appearance.UPPER))},
            "preto", "upper"), 0.3)

    def test_chao_nao_faz_cliente_parecer_uniforme(self):
        """Campo 13/11/2026: o piso nos ombros deixava qualquer cliente "igual" ao uniforme."""
        from ppsecurity.ai import appearance, counting
        floor = (200, 185, 190)  # piso claro (BGR)

        def person(shirt, cx):
            img = np.zeros((300, 400, 3), np.uint8)
            img[:] = floor
            cv2.ellipse(img, (cx, 150), (55, 40), 0, 0, 360, shirt, -1)  # ombros
            cv2.circle(img, (cx, 150), 22, (25, 25, 25), -1)             # cabeça
            return img, (cx - 60, 95, cx + 60, 205)

        uniform = [appearance.describe(*person((30, 30, 200), 200))]  # camisa vermelha
        prof = counting.Profile(1, "Uniforme", 0.5, "upper", uniform)
        _s, same = prof.score(appearance.describe(*person((40, 40, 190), 180)))
        _s, client = prof.score(appearance.describe(*person((120, 60, 20), 220)))  # azul
        self.assertTrue(same)
        self.assertFalse(client)
        # a mesma foto já recortada (cadastro antigo): o fundo sai pelos cantos
        img, (x1, y1, x2, y2) = person((30, 30, 200), 200)
        cropped = appearance.describe(img[y1:y2, x1:x2])
        self.assertTrue(counting.Profile(1, "U", 0.5, "upper", [cropped]).score(
            appearance.describe(*person((40, 40, 190), 180)))[1])

    def test_cordao_do_cracha(self):
        """Campo 14/11/2026: funcionário de camisa escura (como muitos clientes) e cordão vermelho."""
        from ppsecurity.ai import appearance, counting

        def person(shirt, cord, cx=200):
            img = np.zeros((300, 400, 3), np.uint8)
            img[:] = (200, 185, 190)
            cv2.ellipse(img, (cx, 150), (55, 40), 0, 0, 360, shirt, -1)
            if cord:  # cordão em volta do pescoço, 3 px
                cv2.ellipse(img, (cx, 150), (27, 25), 0, 0, 360, (30, 30, 220), 3)
            cv2.circle(img, (cx, 150), 22, (25, 25, 25), -1)
            return appearance.describe(img, (cx - 60, 95, cx + 60, 205))

        navy = (70, 35, 25)
        emp, client = person(navy, True), person(navy, False)
        red_shirt = person((30, 30, 220), False)
        self.assertTrue(appearance.has_cord(emp, "vermelho"))
        self.assertFalse(appearance.has_cord(client, "vermelho"))
        self.assertFalse(appearance.has_cord(red_shirt, "vermelho"))  # camisa inteira não é cordão

        # roupa + cordão: o cliente de camisa igual continua contando
        both = counting.Profile(1, "Fardamento", 0.5, "upper", [emp], cord="vermelho")
        self.assertIs(counting.best_profile([emp, client, emp, client], [both])[0], both)
        self.assertIsNone(counting.best_profile([client] * 4, [both])[0])
        # só o cordão (sem fotos)
        cord_only = counting.Profile(2, "Crachá", 0.5, "upper", [], cord="vermelho")
        self.assertIs(counting.best_profile([client, emp, client, client], [cord_only])[0], cord_only)
        self.assertIsNone(counting.best_profile([red_shirt] * 4, [cord_only])[0])

    def test_ponto_da_pessoa_vista_de_cima(self):
        from ppsecurity.ai.tracker import Track
        top = Track(1, (100, 100, 200, 190), 0)  # quase quadrada: câmera de teto -> centro
        self.assertEqual(top.anchor, (150, 145))
        side = Track(2, (100, 100, 150, 250), 0)  # alta: câmera de lado -> pés
        self.assertEqual(side.anchor, (125, 250))
        top.box = (100, 100, 150, 250)  # a escolha fica (o ponto não pula no meio)
        self.assertEqual(top.anchor, (125, 175))

    def test_parado_nao_pula_para_quem_chega(self):
        """Funcionário parado na ponta da linha não "vira" a pessoa que entra (saída falsa)."""
        from ppsecurity.ai.tracker import ByteTracker
        tr = ByteTracker(max_missed=2, high=0.35)
        still = (400.0, 200.0, 480.0, 280.0)
        for _ in range(4):
            tr.update([(still, 0, 0.8)])
        sid = tr.tracks[0].id
        tr.update([])  # some um quadro
        tr.update([((560.0, 40.0, 640.0, 120.0), 0, 0.8)])  # alguém chega a ~2,3 corpos
        self.assertNotIn(sid, [t.id for t in tr.tracks if t.missed == 0])

    def test_pessoa_impressa_no_totem_nao_conta(self):
        """Campo con4 (14/11): figura de cartaz em cima da linha, caixa ora inteira, ora só a
        metade de cima: os pés "pulavam" a linha. A caixa não anda, então não é travessia."""
        from datetime import datetime
        cfg = {"id": 1, "points": [[0, 200 / 360], [1, 200 / 360]], "mode": "Entradas e saídas",
               "exclude_uniform": False}
        engine = counting.CounterEngine(cfg)
        frame = np.zeros((360, 640, 3), np.uint8)
        t = Track(7, (300, 120, 350, 260), 0)
        out = []
        for i in range(30):
            t.box = (300, 120, 350, 260) if i % 4 < 2 else (300, 120, 350, 175)  # inteira / metade
            t.points.append(t.anchor)
            counting.update_appearance(frame, [t], i, datetime(2026, 11, 14, 10))
            out += engine.update(frame, [t], datetime(2026, 11, 14, 10), i, [])
        self.assertEqual(out, [])
        # Quem anda de verdade conta, mesmo com os pés cortados na beira de baixo da imagem.
        t = Track(8, (300, 60, 350, 190), 0)
        out = []
        for i in range(12):
            t.box = (300, 60 + 25 * i, 350, min(360, 190 + 25 * i))
            t.points.append(t.anchor)
            counting.update_appearance(frame, [t], i, datetime(2026, 11, 14, 10))
            out += engine.update(frame, [t], datetime(2026, 11, 14, 10), i, [])
        self.assertEqual([r["counted"] for r in out], [True])

    def test_parada_na_linha_nao_gera_saida(self):
        frames, gin, gout = sim_contagem.scenes(3)["parada na linha"]
        self.assertEqual(sim_contagem.run_new(frames), (gin, gout))
        self.assertEqual(sim_contagem.run_old(frames), (1, 1), "o antigo contava uma saída falsa")


# --- banco: relatório por hora, exportação, telas -----------------------------------------
class FakeManager(QObject):
    count_recorded = Signal(int)
    status_changed = Signal(int, str)

    def __init__(self):
        super().__init__()
        self.status = {}
        self.syncs = 0
        self.reloads = 0

    def sync(self):
        self.syncs += 1

    def reload_profiles(self):
        self.reloads += 1

    reload_uniforms = reload_profiles


def _make_video(path: Path) -> None:
    out = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 10, (640, 360))
    for i in range(20):
        frame, _ = frame_with([(person_img(ORANGE, BLACK, h=150, w=60), 200 + i * 3, 120)])
        out.write(frame)
    out.release()


class BancoETelasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ppsecurity.ui import theme
        cls.app = QApplication.instance() or QApplication([])
        theme.apply(cls.app)
        cls.tmp = Path(tempfile.mkdtemp())
        db.init_db(cls.tmp / "contagem.db")
        video = cls.tmp / "pessoa.avi"
        _make_video(video)
        dev = db.Device(name="NVR Loja", host=str(video), protocol=db.PROTO_FILE, online=True)
        dev.set_channel_count(2)
        db.session().add(dev)
        db.session().commit()
        cls.ch1, cls.ch2 = [c.id for c in dev.channels]

    def _process(self, ms=100):
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.01)

    def _counter(self, **kw):
        c = db.PeopleCounter(channel_id=self.ch1, name=kw.pop("name", "Porta"),
                             points=json.dumps(sim_contagem.LINE), **kw)
        db.session().add(c)
        db.session().commit()
        return c

    def test_novo_contador_conta_o_dia_todo(self):
        c = self._counter(name="Nova")
        self.assertEqual((c.schedule_start, c.schedule_end, c.schedule_days),
                         ("00:00", "23:59", "1111111"))
        from ppsecurity.analytics.counting_data import counter_config
        cfg = counter_config(c)
        self.assertEqual((cfg["ignore_zones"], cfg["dedupe_minutes"], cfg["profile_ids"]), ([], 0, []))

    def test_relatorio_por_hora_e_exportacao(self):
        from openpyxl import load_workbook
        from ppsecurity.analytics import counting_data as cd
        c = self._counter(name="Entrada loja", schedule_start="08:00", schedule_end="12:00")
        day = datetime(2026, 11, 10)
        add = lambda h, m, d="Entrada", ok=True, reason="", when=day: db.session().add(  # noqa: E731
            db.CountRecord(counter_id=c.id, created_at=when.replace(hour=h, minute=m), direction=d,
                           counted=ok, reason=reason))
        for m in (5, 20, 40):
            add(8, m)
        add(9, 10)
        add(9, 15, "Saída")
        add(10, 0, ok=False, reason=counting.R_PROFILE)
        add(15, 0)  # fora do horário: não aparece nas horas
        add(8, 30, when=day - timedelta(days=1))  # dia anterior
        add(9, 30, when=day - timedelta(days=7))  # semana anterior
        db.session().commit()

        rep = cd.hourly_report([c.id], date(2026, 11, 10))
        self.assertEqual(rep.hours, [8, 9, 10, 11])
        by = {r["hour"]: r for r in rep.rows}
        self.assertEqual((by[8]["entries"], by[9]["entries"], by[9]["exits"]), (3, 1, 1))
        self.assertEqual(by[10]["excluded"], 1)
        self.assertEqual(by[8]["prev_entries"], 1, "comparação com o dia anterior")
        self.assertEqual(rep.totals, {"entries": 4, "exits": 1, "excluded": 1})
        self.assertEqual(rep.reasons, {counting.R_PROFILE: 1})
        week = cd.hourly_report([c.id], date(2026, 11, 10), compare=cd.COMPARE_WEEK)
        self.assertEqual(week.prev_start, date(2026, 11, 3))
        self.assertEqual({r["hour"]: r["prev_entries"] for r in week.rows}[9], 1)
        period = cd.hourly_report([c.id], date(2026, 11, 9), date(2026, 11, 10))
        self.assertEqual(period.totals["entries"], 5)
        self.assertEqual((period.prev_start, period.prev_end), (date(2026, 11, 7), date(2026, 11, 8)))

        path = cd.export_csv(rep, self.tmp / "hora.csv")
        with path.open(encoding="utf-8-sig") as f:
            rows = list(csv.reader(f, delimiter=";"))
        self.assertEqual(rows[1], ["Contador", "Entrada loja"])
        head = rows.index(["Hora", "Entradas", "Saídas", "Não contados", "Entradas (comparação)",
                           "Saídas (comparação)", "Variação das entradas"])
        self.assertEqual(rows[head + 1][:4], ["08:00–09:00", "3", "0", "0"])
        self.assertEqual(rows[head + 1][6], "+200%")
        self.assertEqual(rows[-1][:3], ["Total", "4", "1"])
        xpath = cd.export_xlsx(rep, self.tmp / "hora.xlsx")
        ws = load_workbook(xpath).active
        values = [[c.value for c in r] for r in ws.iter_rows()]
        flat = [v for r in values for v in r]
        self.assertIn("Contagem de pessoas por hora", flat)
        hour_row = next(r for r in values if r[0] == "09:00–10:00")
        self.assertEqual(hour_row[1:3], [1, 1])
        self.assertEqual(next(r for r in values if r[0] == "Total")[1], 4)
        self.assertEqual(len(ws._charts), 1)

    def test_perimetro_gera_evento_e_alarme(self):
        """Intrusão vira Event pelo manager e o alarme (pisca + som) chega ao mosaico."""
        from ppsecurity.analytics.manager import AnalyticsManager
        from ppsecurity.ui.alarm_bus import alarm_bus
        from ppsecurity.ui.main_window import MainWindow
        alarm_bus().reset()
        mgr = AnalyticsManager()
        fake_win = mock.MagicMock()
        mgr.event_created.connect(lambda ev_id: MainWindow._on_new_event(fake_win, ev_id))
        with mock.patch("ppsecurity.analytics.alarm.winsound"), \
                mock.patch("ppsecurity.analytics.manager.play_alarm"):
            mgr._handle({"type": "perimeter", "channel_id": self.ch2, "rule_id": 1,
                         "rule_name": "Cerca dos fundos", "kind": "Área", "priority": "Alta",
                         "direction": "", "target": "Pessoa", "time": datetime.now(),
                         "image": b""})
            ev = db.session().scalars(db.select(db.Event).order_by(db.Event.id.desc())).first()
            self.assertEqual((ev.kind, ev.channel_id, ev.title),
                             (db.EV_ZONE, self.ch2, "Cerca dos fundos: Pessoa"))
            self.assertIn(self.ch2, alarm_bus().active_channels(), "a janela da câmera pisca")
            self.assertTrue(alarm_bus().sound_on())
            alarm_bus().reset()
        mgr.stop_all()

    def test_contagem_gravada_com_perfil(self):
        from ppsecurity.analytics.manager import AnalyticsManager
        c = self._counter(name="Gravação")
        mgr = AnalyticsManager()
        mgr._handle({"type": "count", "counter_id": c.id, "channel_id": self.ch1,
                     "direction": "Entrada", "counted": False, "reason": counting.R_PROFILE,
                     "detail": "Segurança", "profile_id": 3, "score": 0.81,
                     "time": datetime.now()})
        rec = db.session().scalars(db.select(db.CountRecord).order_by(db.CountRecord.id.desc())).first()
        self.assertEqual((rec.reason, rec.detail, rec.profile_id, rec.score),
                         (counting.R_PROFILE, "Segurança", 3, 0.81))
        mgr.stop_all()

    def test_tela_de_contagem_no_mosaico(self):
        from ppsecurity.ui.rules_pages import CountingPage, label_people
        from ppsecurity.ui.widgets import AppState
        mgr = FakeManager()
        page = CountingPage(AppState(), mgr)
        page.resize(1500, 900)
        page.show()
        self.assertIsNotNone(page.mosaic.browser)
        page.mosaic.open_channels([self.ch1])
        tile = page.grid.tiles[0]
        page.grid.select(tile)
        self._process(300)
        self.assertEqual(page.channel_id, self.ch1)
        self.assertEqual(page.side_stack.currentIndex(), 1)

        # Desenha a linha direto sobre o vídeo.
        before = len(db.session().get(db.Channel, self.ch1).counters)
        self.assertTrue(page._draw("Linha", "new"))
        ov = page.overlay(tile)
        self.assertEqual(ov.mode, "Linha")
        ov.click((0.1, 0.55))
        ov.click((0.9, 0.55))
        ch = db.session().get(db.Channel, self.ch1)
        self.assertEqual(len(ch.counters), before + 1)
        counter = page.current
        self.assertEqual(json.loads(counter.points), [[0.1, 0.55], [0.9, 0.55]])
        self.assertTrue(any(s["kind"] == "Linha" for s in ov.shapes))

        # Zona ignorada e horário.
        page._draw("Zona", "zone")
        for pt in ((0.0, 0.0), (0.3, 0.0), (0.3, 0.5)):
            ov.click(pt)
        ov.close_shape()
        self.assertEqual(len(json.loads(page.current.ignore_zones)), 1)
        self.assertTrue(any(s["kind"] == "Zona" for s in ov.shapes))
        from PySide6.QtCore import QTime
        page.f_start.setTime(QTime(22, 0))
        page.f_end.setTime(QTime(6, 0))
        for b, on in zip(page.f_days, "1111100"):
            b.setChecked(on == "1")
        page.f_dedupe.setValue(15)
        page.f_min_h.setValue(20)
        page._save()
        c = db.session().get(db.PeopleCounter, counter.id)
        self.assertEqual((c.schedule_start, c.schedule_end, c.schedule_days, c.dedupe_minutes),
                         ("22:00", "06:00", "1111100", 15))
        self.assertAlmostEqual(c.min_height, 0.2)
        self.assertIn("meia-noite", page.f_sched_text.text())
        self.assertGreater(mgr.syncs, 0)

        # Perfis: foto da roupa, teste com as fotos e etiqueta do modo teste.
        page.show_view(1)
        pv = page.profiles_view
        pv._new()
        self.assertIsNotNone(pv.current)
        for b in (1.0, 0.9):
            pv.add_image(person_img(ORANGE, BLACK, bright=b))
        pv.add_image(person_img(ORANGE, BLACK, bright=1.1))
        self.assertEqual(pv.run_self_test(), (3, 3))
        self.assertIn("3 de 3", pv.test_result.text())
        from ppsecurity.analytics.counting_data import load_profiles
        profiles = load_profiles()
        frame, boxes = frame_with([(person_img(ORANGE, BLACK, h=150, w=60), 100, 150),
                                   (person_img(BLUE, WHITE, h=150, w=60), 400, 150)])
        labels = label_people(frame, boxes, profiles)
        self.assertTrue(labels[0]["excluded"])
        self.assertTrue(labels[0]["text"].startswith("Não conta: Fardamento loja"))
        self.assertFalse(labels[1]["excluded"])
        page._show_test(tile, labels) if page.test_mode.isChecked() else None
        page.test_mode.blockSignals(True)
        page.test_mode.setChecked(True)
        page.test_mode.blockSignals(False)
        page._show_test(tile, labels)
        self.assertEqual(len(page.overlay(tile).labels), 2)

        # Relatório por hora: exporta sem pedir a supervisão (só números).
        page.show_view(2)
        page.report.select_counter(counter.id)
        with mock.patch("ppsecurity.ui.authorize.require_supervisor") as sup:
            out = page.report.export("csv", str(self.tmp / "tela.csv"))
            sup.assert_not_called()
        self.assertTrue(out.is_file())
        self.assertEqual(page.report.rep.hours, [0, 1, 2, 3, 4, 5, 22, 23])
        page.shutdown()
        page.close()

    def test_tela_de_perimetro_no_mosaico(self):
        from ppsecurity.ui.rules_pages import PerimeterPage
        from ppsecurity.ui.widgets import AppState
        mgr = FakeManager()
        page = PerimeterPage(AppState(), mgr)
        page.resize(1400, 850)
        page.show()
        page.mosaic.open_channels([self.ch2])
        tile = page.grid.tiles[0]
        page.grid.select(tile)
        self._process(200)
        self.assertEqual(page.channel_id, self.ch2)
        page._draw("Área", "new")
        ov = page.overlay(tile)
        for pt in ((0.2, 0.2), (0.8, 0.2), (0.8, 0.8), (0.2, 0.8)):
            ov.click(pt)
        ov.click((0.2, 0.2))  # clicar no primeiro ponto fecha a área
        r = page.current
        self.assertEqual((r.kind, len(json.loads(r.points))), ("Área", 4))
        page.f_dwell.setValue(5)
        page.f_targets.setCurrentText("Pessoas e veículos")
        page._save()
        self.assertEqual((page.current.dwell_s, page.current.targets), (5, "Pessoas e veículos"))
        page._draw("Linha", "new")
        ov.click((0.1, 0.5))
        ov.click((0.9, 0.5))
        self.assertEqual(page.current.kind, "Linha")
        page.f_direction.setCurrentText("B→A")
        page._save()
        self.assertEqual(page.current.direction, "B→A")
        self.assertEqual(len(ov.shapes), 2)
        with mock.patch("ppsecurity.licensing.license.can_enable", return_value=(True, "")):
            page.active.setChecked(True)
        self.assertTrue(db.session().get(db.Channel, self.ch2).perimeter_enabled)
        page.shutdown()
        page.close()


if __name__ == "__main__":
    unittest.main()
