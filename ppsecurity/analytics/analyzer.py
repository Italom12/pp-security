"""Análise de uma câmera: lê o vídeo e aplica facial, placas, perímetro e contagem.

Roda numa thread própria. Não acessa o banco de dados: recebe uma "foto" da configuração
(ChannelJob) e devolve resultados por um sinal do Qt, tratados na thread da interface.
"""
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

import cv2
import numpy as np

from ..config import AI_FPS
from ..ai import colors, counting, geometry
from ..ai.heatmap import HeatmapAccumulator
from ..ai.objects import PERSON, TARGET_CLASSES
from ..ai.tracker import ByteTracker, IoUTracker
from ..ai.plates import normalize, vote
from ..video.stream import open_capture

READ_TIMEOUT_MS = 8000
# Busca por cor: pessoas e veículos de rua (bicicleta fica de fora).
ATTR_CLASSES = {PERSON, 2, 3, 5, 7}
ATTR_MIN_HEIGHT = 48        # px: menor que isso a cor não é confiável
HEATMAP_FLUSH_S = 60
# Notas do ByteTrack quando o detector não traz as suas (cada modelo em objects.VARIANTS traz).
OBJ_CONF = 0.35       # nota mínima para uma detecção criar um rastro novo
OBJ_LOW_CONF = 0.15   # notas entre esta e OBJ_CONF só continuam rastros (ByteTrack)
MIN_FACE_THRESHOLD = 0.20
FACE_MIN_PX = 36                   # rostos menores não entram na faixa (foto sem detalhe)
# Só contagem (modo leve): a IA olha a faixa em volta das linhas e descansa sem movimento ali.
ROI_MARGIN = 0.3         # faixa: a linha mais esta fração do lado menor do quadro, para cada lado
ROI_MAX_ASPECT = 3.0     # faixa mais comprida que isto é alargada (o detector a deixa quadrada)
MOTION_PIXELS = 0.003    # fração da faixa (reduzida) que precisa mudar para chamar o detector
IDLE_RECHECK_S = 3.0     # mesmo parado, roda o detector a cada tantos segundos
# Duas pessoas encostadas, vistas de cima, às vezes saem numa caixa só (o modelo rápido do PC
# fraco faz mais isso): caixa com o lado maior >= SPLIT_LONG x o tamanho típico de uma pessoa
# nesta câmera e o lado menor <= SPLIT_SHORT x esse tamanho é dividida ao comprido.
SPLIT_LONG = 1.7
SPLIT_SHORT = 1.35
# Automático: se cada detecção leva mais que isto (média), troca para o modelo mais leve. Campo
# 13/11/2026: o Small normal no PC lento (~0,7 s) contou 1 de 7; o Small rápido, 5 a 6. 0,25 s
# segura ~4 quadros/s (14/11: i7-8700 com a CPU em 100% no Large perdia gente com 0,40).
SLOW_DETECT_S = 0.25
LOST_AFTER_S = 1.0       # rastro sem ser visto por este tempo acaba (em segundos, não quadros:
                         # no PC lento 6 quadros eram 5 s e o rastro velho "pegava" outra pessoa)
SLOW_FPS = 2.5  # abaixo disso a contagem/perímetro perdem gente andando rápido
UNKNOWN_AFTER_FRAMES = AI_FPS * 2  # ~2 s sem reconhecer: mostra como desconhecido...
UNKNOWN_AFTER_S = 1.5              # ...ou 1,5 s de relógio (PC lento analisa ~1 quadro/s: 12
                                   # quadros eram 12 s e o rosto só aparecia depois de a pessoa sair)


@dataclass
class ChannelJob:
    channel_id: int
    name: str
    source: str | int
    face: bool = False
    plate: bool = False
    rules: list[dict] = field(default_factory=list)     # perímetro
    counters: list[dict] = field(default_factory=list)  # contagem de pessoas
    attributes: bool = False                            # busca por cor
    heatmap: bool = False
    face_threshold: float = 0.0                         # 0 = padrão do modelo
    face_model: str = ""                                # "" = o modelo facial em uso
    object_model: str = ""                              # detector de pessoas/veículos em uso

    @property
    def needs_objects(self) -> bool:
        return bool(self.rules or self.counters or self.attributes or self.heatmap)


class SharedContext:
    """Dados atualizados pela interface e lidos pelas threads (troca de referência é atômica)."""

    def __init__(self):
        from ..ai.face import Gallery
        self.gallery = Gallery.empty()
        self.uniforms: list[np.ndarray] = []
        self.profiles: list = []  # perfis "Quem não contar" (counting.Profile)
        self.keep_unknown_faces = True  # desconhecidos vão para a faixa e o histórico (prazo curto)


def _jpeg(img: np.ndarray, quality: int = 88) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else b""


def _crop(img: np.ndarray, box, margin: float = 0.15) -> np.ndarray:
    x1, y1, x2, y2 = box
    mx, my = (x2 - x1) * margin, (y2 - y1) * margin
    h, w = img.shape[:2]
    return img[int(max(0, y1 - my)):int(min(h, y2 + my)), int(max(0, x1 - mx)):int(min(w, x2 + mx))]


def _annotated(img: np.ndarray, box, lines=None) -> np.ndarray:
    out = img.copy()
    x1, y1, x2, y2 = (int(v) for v in box)
    cv2.rectangle(out, (x1, y1), (x2, y2), (58, 163, 242), 3)
    for pts in lines or []:
        cv2.polylines(out, [np.array(pts, np.int32)], len(pts) > 2, (93, 96, 240), 3)
    return out


class _Grabber(threading.Thread):
    """Lê o vídeo sem parar e guarda só o quadro mais recente (a IA nunca fica atrasada)."""

    def __init__(self, source):
        super().__init__(daemon=True)
        self.source = source
        self.stop_flag = False
        self.frame: np.ndarray | None = None
        self.frame_no = 0
        self.error = ""

    def run(self):
        is_file = isinstance(self.source, str) and os.path.isfile(self.source)
        while not self.stop_flag:
            cap = open_capture(self.source, READ_TIMEOUT_MS)
            if cap is None or not cap.isOpened():
                self.error = "Sem sinal da câmera"
                if cap is not None:
                    cap.release()
                time.sleep(3)
                continue
            self.error = ""
            fps = cap.get(cv2.CAP_PROP_FPS) or 25
            fails = 0
            kept_at = 0.0
            while not self.stop_flag:
                ok = cap.grab()
                if not ok:
                    fails += 1
                    if is_file and fails < 3:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        continue
                    break
                fails = 0
                # A IA usa até AI_FPS quadros/s: só esses passam pela conversão de cor (cara).
                now = time.monotonic()
                if now - kept_at >= 0.8 / AI_FPS:
                    ok, frame = cap.retrieve()
                    if ok:
                        kept_at = now
                        self.frame = frame
                        self.frame_no += 1
                if is_file:
                    time.sleep(1.0 / fps if 1 <= fps <= 120 else 0.04)
            cap.release()
            if not self.stop_flag:
                self.error = "Conexão perdida"
                time.sleep(3)


class ChannelAnalyzer(threading.Thread):
    def __init__(self, job: ChannelJob, ctx: SharedContext, emit):
        super().__init__(daemon=True, name=f"ia-canal-{job.channel_id}")
        self.job = job
        self.ctx = ctx
        self.emit = emit          # função(dict) chamada desta thread; o Qt leva à interface
        self.stop_flag = False
        self.frame_no = 0
        self._fired: set = set()  # (regra/contador, rastro, sentido) já disparados
        self.heat: HeatmapAccumulator | None = None

    def stop(self) -> None:
        self.stop_flag = True

    def _status(self, text: str) -> None:
        self.emit({"type": "status", "channel_id": self.job.channel_id, "text": text})

    def run(self) -> None:
        try:
            self._load_models()
        except Exception as e:  # noqa: BLE001
            self._status(f"Erro ao carregar IA: {e}")
            return
        grabber = _Grabber(self.job.source)
        grabber.start()
        last_no = -1
        last_status = None
        interval = 1.0 / AI_FPS
        done_at: deque = deque(maxlen=20)  # quando cada quadro terminou (mede a velocidade real)
        try:
            while not self.stop_flag:
                started = time.monotonic()
                status = grabber.error or self._speed_status(done_at)
                if status != last_status:
                    self._status(status)
                    last_status = status
                frame = grabber.frame
                if frame is None or grabber.frame_no == last_no:
                    time.sleep(0.05)
                    continue
                last_no = grabber.frame_no
                self.frame_no += 1
                try:
                    self._process(frame)
                except Exception as e:  # noqa: BLE001 — um quadro ruim não derruba a câmera
                    self._status(f"Erro na análise: {e}")
                    last_status = None
                done_at.append(time.monotonic())
                rest = interval - (time.monotonic() - started)
                if rest > 0:
                    time.sleep(rest)
        finally:
            grabber.stop_flag = True
            if self.heat is not None:
                try:
                    self.heat.flush()
                except OSError:
                    pass

    def _speed_status(self, done_at) -> str:
        """Com o PC lento a pessoa "pula" entre quadros; avisa para trocar de detector."""
        if not self.job.needs_objects or len(done_at) < done_at.maxlen:
            return "Analisando"
        if self.frame_no % done_at.maxlen == 0:  # recalcula de vez em quando (status estável)
            fps = (len(done_at) - 1) / max(1e-6, done_at[-1] - done_at[0])
            self._speed_text = "Analisando" if fps >= SLOW_FPS else (
                f"Analisando devagar ({fps:.1f} quadros/s).".replace(".", ",", 1)
                + " Use um detector mais leve em Configuração > Inteligência artificial")
        return getattr(self, "_speed_text", "Analisando")

    # --- modelos ----------------------------------------------------------
    def _load_models(self) -> None:
        self.face_engine = self.detector = self.plate_reader = None
        if self.job.face:
            from ..ai.face import FaceEngine
            self.face_engine = FaceEngine(self.job.face_model or None)
            if self.job.face_threshold > 0:  # abaixo de 20% qualquer rosto "seria" alguém
                self.face_engine.threshold = max(MIN_FACE_THRESHOLD, self.job.face_threshold)
            self.face_tracker = IoUTracker(min_iou=0.2, max_missed=AI_FPS)
            self.age_gender = None
            try:
                from ..ai import age_gender
                self.age_gender = age_gender.shared()
            except Exception:  # noqa: BLE001 — sem os modelos, o facial funciona sem gênero/idade
                self.age_gender = None
            self._face_prefix = f"{self.job.channel_id}-{time.time_ns()}"
        if self.job.needs_objects:
            from ..ai import objects
            self.detector = objects.shared()
            # ByteTrack: previsão do movimento + detecções fracas (pessoa meio encoberta) só
            # continuam rastros; mediu menos contagens duplicadas/perdidas (tests/sim_contagem.py).
            self.obj_tracker = ByteTracker(
                min_iou=0.2, max_missed=AI_FPS, high=getattr(self.detector, "conf", OBJ_CONF),
                low=getattr(self.detector, "low_conf", OBJ_LOW_CONF))
            self.count_engines = [counting.CounterEngine(c) for c in self.job.counters]
            classes = set()
            for r in self.job.rules:
                classes |= TARGET_CLASSES.get(r["targets"], {PERSON})
            if self.job.counters or self.job.heatmap:
                classes.add(PERSON)
            if self.job.attributes:
                classes |= ATTR_CLASSES
            self.classes = classes
        if self.job.heatmap:
            self.heat = HeatmapAccumulator(self.job.channel_id)
            self._heat_flushed = time.monotonic()
        if self.job.plate:
            from ..ai import plates
            self.plate_reader = plates.shared()
            self.plate_tracker = IoUTracker(min_iou=0.1, max_missed=AI_FPS * 2)

    # --- quadro a quadro --------------------------------------------------
    def _process(self, frame: np.ndarray) -> None:
        if self.detector is not None:
            self._objects(frame)
        if self.face_engine is not None:
            self._faces(frame)
        if self.plate_reader is not None:
            self._plates(frame)

    def _count_region(self, w: int, h: int) -> tuple[int, int, int, int] | None:
        """Só contagem: a faixa do quadro em volta das linhas. None: analisa o quadro inteiro."""
        job = self.job
        if not job.counters or job.rules or job.attributes or job.heatmap:
            return None
        pts = [(x * w, y * h) for c in job.counters for x, y in c.get("points", [])]
        if len(pts) < 2:
            return None
        m = ROI_MARGIN * min(w, h)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x1, x2 = min(xs) - m, max(xs) + m
        y1, y2 = min(ys) - m, max(ys) + m
        rw, rh = x2 - x1, y2 - y1
        if rw > ROI_MAX_ASPECT * rh:
            y1, y2 = y1 - (rw / ROI_MAX_ASPECT - rh) / 2, y2 + (rw / ROI_MAX_ASPECT - rh) / 2
        elif rh > ROI_MAX_ASPECT * rw:
            x1, x2 = x1 - (rh / ROI_MAX_ASPECT - rw) / 2, x2 + (rh / ROI_MAX_ASPECT - rw) / 2
        x1, y1, x2, y2 = int(max(0, x1)), int(max(0, y1)), int(min(w, x2)), int(min(h, y2))
        if (x2 - x1) * (y2 - y1) > 0.8 * w * h or x2 - x1 < 32 or y2 - y1 < 32:
            return None
        return x1, y1, x2, y2

    def _moving(self, frame, region) -> bool:
        """Algo mudou na faixa desde o último quadro analisado? (barato: imagem de 160 px)"""
        x1, y1, x2, y2 = region
        part = frame[y1:y2, x1:x2]
        size = (160, max(1, int(160 * part.shape[0] / part.shape[1])))
        gray = cv2.GaussianBlur(cv2.cvtColor(cv2.resize(part, size, interpolation=cv2.INTER_AREA),
                                             cv2.COLOR_BGR2GRAY), (5, 5), 0)
        prev, self._motion_prev = getattr(self, "_motion_prev", None), gray
        if prev is None or prev.shape != gray.shape:
            return True
        return np.count_nonzero(cv2.absdiff(gray, prev) > 18) >= MOTION_PIXELS * gray.size

    def _check_speed(self, cost: float) -> None:
        """Detecção lenta demais no automático: passa para o modelo mais leve (uma vez por nível)."""
        self._det_cost = 0.8 * getattr(self, "_det_cost", cost) + 0.2 * cost
        self._det_n = getattr(self, "_det_n", 0) + 1
        if self._det_n < 10 or self._det_cost <= SLOW_DETECT_S:
            return
        from ..ai import objects
        if objects.lighter_auto(getattr(self.detector, "name", None)):
            self.detector = objects.shared()
            self._det_n, self._det_cost = 0, 0.0
            self._status("Analisando (troquei para um modelo mais leve: o PC está lento)")

    def _refresh_detector(self) -> None:
        """No automático, o modelo muda quando muda o número de câmeras: pega o atual."""
        from ..ai import objects
        if self.job.object_model == objects.AUTO:
            det = objects.shared()
            if det is not self.detector:
                self.detector, self._det_n, self._det_cost = det, 0, 0.0

    def _detect_region(self, frame, region) -> list:
        x1, y1, x2, y2 = region
        dets = self.detector.detect(frame[y1:y2, x1:x2], self.classes,
                                    conf=getattr(self.detector, "low_conf", OBJ_LOW_CONF))
        for d in dets:
            b = d.box
            d.box = (b[0] + x1, b[1] + y1, b[2] + x1, b[3] + y1)
        return self._split_merged(dets)

    def _split_merged(self, dets: list) -> list:
        """Divide caixa de pessoa que tem duas (ou três) pessoas encostadas dentro."""
        sizes = getattr(self, "_person_sizes", None)
        if sizes is None:
            sizes = self._person_sizes = deque(maxlen=60)
        for d in dets:  # aprende o tamanho de uma pessoa: caixas firmes e quase quadradas
            w, h = d.box[2] - d.box[0], d.box[3] - d.box[1]
            if d.cls == PERSON and d.score >= 0.5 and 0.75 <= w / max(h, 1e-6) <= 1.33:
                sizes.append((w * h) ** 0.5)
        if len(sizes) < 5:
            return dets
        typical = float(np.median(sizes))
        out = []
        for d in dets:
            x1, y1, x2, y2 = d.box
            w, h = x2 - x1, y2 - y1
            long_, short = max(w, h), min(w, h)
            if d.cls != PERSON or long_ < SPLIT_LONG * typical or short > SPLIT_SHORT * typical:
                out.append(d)
                continue
            n = min(3, max(2, round(long_ / typical)))
            for k in range(n):
                if w >= h:
                    box = (x1 + w * k / n, y1, x1 + w * (k + 1) / n, y2)
                else:
                    box = (x1, y1 + h * k / n, x2, y1 + h * (k + 1) / n)
                out.append(type(d)(box, d.cls, d.score))
        return out

    def _objects(self, frame) -> None:
        h, w = frame.shape[:2]
        region = self._count_region(w, h)
        if region is not None:
            moving = self._moving(frame, region)
            idle_for = time.monotonic() - getattr(self, "_detected_at", 0.0)
            if not moving and idle_for < IDLE_RECHECK_S:
                return  # ninguém andando na faixa: poupa o processador
            now_s = time.monotonic()
            gap = now_s - getattr(self, "_detected_at", now_s)
            if 0 < gap < IDLE_RECHECK_S:  # quadros por segundo de verdade -> quadros de tolerância
                self._det_gap = 0.7 * getattr(self, "_det_gap", gap) + 0.3 * gap
                self.obj_tracker.max_missed = max(1, round(LOST_AFTER_S / self._det_gap))
            self._detected_at = now_s
            self._refresh_detector()
            dets = self._detect_region(frame, region)
            self._check_speed(time.monotonic() - now_s)
        else:
            self._refresh_detector()
            dets = self.detector.detect(frame, self.classes,
                                        conf=getattr(self.detector, "low_conf", OBJ_LOW_CONF))
        tracks = self.obj_tracker.update([(d.box, d.cls, d.score) for d in dets])
        now = datetime.now()

        for rule in self.job.rules:
            pts = geometry.to_pixels(rule["points"], w, h)
            wanted = TARGET_CLASSES.get(rule["targets"], {PERSON})
            for t in tracks:
                if t.cls not in wanted or len(t.points) < 2:
                    continue
                key = (rule["id"], t.id)
                if key in self._fired:
                    continue
                if rule["kind"] == "Linha" and len(pts) >= 2:
                    d = geometry.crossing(t.points[-2], t.points[-1], pts[0], pts[1])
                    if d and geometry.direction_matches(rule["direction"], d):
                        self._fire_rule(rule, t, frame, pts, d)
                elif rule["kind"] == "Área" and len(pts) >= 3:
                    since_key = f"zone_{rule['id']}"
                    if geometry.point_in_polygon(t.anchor, pts):
                        since = t.data.setdefault(since_key, now)
                        if (now - since).total_seconds() >= rule["dwell_s"]:
                            self._fire_rule(rule, t, frame, pts, "")
                    else:
                        t.data.pop(since_key, None)

        if self.job.counters:
            self._count(frame, tracks, now)

        if self.job.attributes:
            self._attributes(frame, tracks, now)
        if self.heat is not None:
            self._heatmap(tracks, w, h, now)

        ended = {t.id for t in self.obj_tracker.ended}
        if ended:
            self._fired = {k for k in self._fired if k[1] not in ended}

    def _count(self, frame, tracks, now) -> None:
        """Contagem de pessoas: cada linha tem seu motor (horário, exclusões, perfis)."""
        if any(e.active(now) for e in self.count_engines):
            counting.update_appearance(frame, tracks, self.frame_no, now)
        profiles = self.ctx.profiles
        h, w = frame.shape[:2]
        for engine in self.count_engines:
            results = engine.update(frame, tracks, now, self.frame_no, profiles)
            results += engine.finish(self.obj_tracker.ended, now, (w, h))
            for r in results:
                r["channel_id"] = self.job.channel_id
                self.emit(r)

    def _attributes(self, frame, tracks, now) -> None:
        """Guarda o maior recorte de cada rastro; ao fim do rastro, uma aparição com as cores."""
        for t in tracks:
            if t.cls not in ATTR_CLASSES:
                continue
            x1, y1, x2, y2 = t.box
            area = (x2 - x1) * (y2 - y1)
            if y2 - y1 < ATTR_MIN_HEIGHT or area <= t.data.get("attr_area", 0):
                continue
            if t.cls == PERSON:
                top, bottom = colors.person_colors(frame, t.box)
            else:
                top, bottom = colors.vehicle_color(frame, t.box), ""
            if not top:
                continue
            t.data.update(attr_area=area, attr_time=now, attr_colors=(top, bottom),
                          attr_img=_crop(frame, t.box, 0.08).copy())
        for t in self.obj_tracker.ended:
            if "attr_img" in t.data and t.hits >= 3:  # ignora detecções de um instante
                self.emit_sighting(t)

    def emit_sighting(self, track) -> None:
        top, bottom = track.data["attr_colors"]
        self.emit({"type": "sighting", "channel_id": self.job.channel_id,
                   "kind": "pessoa" if track.cls == PERSON else "veículo",
                   "color_top": top, "color_bottom": bottom,
                   "image": _jpeg(track.data["attr_img"]), "time": track.data["attr_time"]})

    def _heatmap(self, tracks, w, h, now) -> None:
        """Pés de cada pessoa, no máximo uma vez por segundo por rastro."""
        mono = time.monotonic()
        for t in tracks:
            if t.cls != PERSON or mono - t.data.get("heat_t", -1e9) < 1.0:
                continue
            t.data["heat_t"] = mono
            x, y = t.anchor
            self.heat.add(x / w, y / h, now)
        if mono - self._heat_flushed >= HEATMAP_FLUSH_S:
            self._heat_flushed = mono
            self.heat.flush()

    def _fire_rule(self, rule, track, frame, pts, direction) -> None:
        self._fired.add((rule["id"], track.id))
        self.emit({
            "type": "perimeter", "channel_id": self.job.channel_id, "rule_id": rule["id"],
            "rule_name": rule["name"], "kind": rule["kind"], "priority": rule["priority"],
            "direction": direction, "target": "Pessoa" if track.cls == PERSON else "Veículo",
            "time": datetime.now(), "image": _jpeg(_annotated(frame, track.box, [pts])),
        })

    def _faces(self, frame) -> None:
        """Cada rosto (rastro) gera uma captura: reconhecida assim que bater com o cadastro, ou
        "desconhecida" depois de ~2 s na câmera (ou ao sair). Se um desconhecido for reconhecido
        depois, a mesma captura é atualizada (mesma chave `track`). Gênero e idade são a média
        dos quadros do rastro e seguem por último, quando a pessoa sai."""
        now_s = time.monotonic()
        gap = now_s - getattr(self, "_faces_at", now_s)
        self._faces_at = now_s
        if 0 < gap < IDLE_RECHECK_S:  # rosto some por ~1 s de relógio, não por N quadros
            self._face_gap = 0.7 * getattr(self, "_face_gap", gap) + 0.3 * gap
            self.face_tracker.max_missed = max(1, round(LOST_AFTER_S / self._face_gap))
        faces = self.face_engine.detect(frame)
        tracks = self.face_tracker.update([(f.box, 0) for f in faces])
        gallery = self.ctx.gallery
        for t in tracks:
            face = faces[t.data["det"]]
            if face.width < FACE_MIN_PX:
                continue
            quality = face.score * face.width
            self._face_attributes(frame, face, t, quality)
            if quality > t.data.get("best_q", 0):
                t.data["best_q"] = quality
                t.data["best_img"] = self.face_engine.crop(frame, face)
            if t.data.get("done") and t.data.get("person") not in gallery.person_ids:
                # A pessoa foi excluída (ou perdeu as fotos) com o rosto ainda na câmera: o rastro
                # volta a ser desconhecido, com chave nova (vira outra captura na faixa).
                t.data.update(done=False, shown=False, person=None, seen=0,
                              gen=t.data.get("gen", 0) + 1)
            if t.data.get("done"):
                continue
            t.data["seen"] = t.data.get("seen", 0) + 1
            t.data.setdefault("first_s", now_s)
            if self.face_engine.good_quality(frame, face):
                vec = self.face_engine.embed(frame, face)
                person_id, sim = gallery.match(vec, self.face_engine.kind)  # só o mesmo modelo
                if person_id is not None and sim >= self.face_engine.threshold:
                    t.data["done"], t.data["person"] = True, person_id
                    self._emit_face(t, person_id, sim, vec, self.face_engine.crop(frame, face))
                    continue
                if quality > t.data.get("vec_q", 0):
                    t.data["vec_q"], t.data["vec"] = quality, vec
            waited = t.data["seen"] >= UNKNOWN_AFTER_FRAMES or (
                t.data["seen"] >= 2 and now_s - t.data["first_s"] >= UNKNOWN_AFTER_S)
            if self.ctx.keep_unknown_faces and not t.data.get("shown") and waited:
                self._emit_face(t, None, 0.0, t.data.get("vec"), t.data["best_img"])
        for t in self.face_tracker.ended:
            if self.ctx.keep_unknown_faces and not t.data.get("done") and not t.data.get("shown") \
                    and "best_img" in t.data and t.data.get("seen", 0) >= 2:
                self._emit_face(t, None, 0.0, t.data.get("vec"), t.data["best_img"])
            if (t.data.get("shown") or t.data.get("done")) and t.data.get("votes"):
                gender, age = t.data["votes"].result()
                self.emit({"type": "face_attrs", "channel_id": self.job.channel_id,
                           "track": self._face_key(t), "gender": gender, "age_group": age})
        self._emit_face_boxes(frame, tracks, faces)

    def _emit_face_boxes(self, frame, tracks, faces) -> None:
        """Caixas dos rostos para desenhar sobre o vídeo (0 a 1). A tela apaga sozinha as que
        não forem renovadas; quando o último rosto sai, manda a lista vazia uma vez."""
        h, w = frame.shape[:2]
        boxes = []
        for t in tracks:
            x1, y1, x2, y2 = faces[t.data["det"]].box
            boxes.append((x1 / w, y1 / h, x2 / w, y2 / h, t.data.get("person")))
        if boxes or getattr(self, "_face_boxes_sent", False):
            self.emit({"type": "face_boxes", "channel_id": self.job.channel_id, "boxes": boxes})
        self._face_boxes_sent = bool(boxes)

    def _face_key(self, track) -> str:
        gen = track.data.get("gen", 0)
        return f"{self._face_prefix}-{track.id}" + (f"-{gen}" if gen else "")

    def _face_attributes(self, frame, face, track, quality) -> None:
        """Gênero e idade deste quadro, somados aos anteriores do mesmo rastro."""
        if self.age_gender is None:
            return
        from ..ai.age_gender import TrackVotes
        votes = track.data.setdefault("votes", TrackVotes())
        if votes.full:
            return
        lm = face.row[4:14].reshape(5, 2)
        if np.linalg.norm(lm[0] - lm[1]) < 0.25 * face.width:  # de perfil: o alinhamento falha
            return
        p_male, age = self.age_gender.predict(frame, lm)
        votes.add(p_male, age, quality)

    def _emit_face(self, track, person_id, sim, vec, crop) -> None:
        track.data["shown"] = True
        gender, age = track.data["votes"].result() if track.data.get("votes") else ("", "")
        self.emit({"type": "face", "channel_id": self.job.channel_id, "person_id": person_id,
                   "similarity": sim, "model": self.face_engine.kind,
                   "embedding": vec.tobytes() if vec is not None else None,
                   "image": _jpeg(crop), "time": datetime.now(), "track": self._face_key(track),
                   "gender": gender, "age_group": age})

    def _plates(self, frame) -> None:
        reads = self.plate_reader.read(frame)
        tracks = self.plate_tracker.update([(box, 2) for box, _text, _conf in reads])
        for t in tracks:
            box, text, conf = reads[t.data["det"]]
            plate = normalize(text)
            if plate:
                t.data.setdefault("reads", []).append((plate, conf))
                if conf >= t.data.get("best_conf", -1):
                    t.data["best_conf"] = conf
                    t.data["best_img"] = _crop(frame, box, 0.6)
                    t.data["best_crop"] = _crop(frame, box, 0.0).copy()  # o que o OCR leu (treino)
            if len(t.data.get("reads", [])) >= 4 and not t.data.get("emitted"):
                self._emit_plate(t)
        for t in self.plate_tracker.ended:
            if t.data.get("reads") and not t.data.get("emitted"):
                self._emit_plate(t)

    def _emit_plate(self, track) -> None:
        track.data["emitted"] = True
        result = vote(track.data["reads"])
        if result is None:
            return
        plate, conf = result
        crop = track.data.get("best_crop")
        self.emit({"type": "plate", "channel_id": self.job.channel_id, "plate": plate,
                   "confidence": conf, "image": _jpeg(track.data["best_img"]),
                   "crop": _jpeg(crop, 95) if crop is not None and crop.size else b"",
                   "time": datetime.now()})
