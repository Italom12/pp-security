"""Detecção de pessoas e veículos via onnxruntime.

Padrão: RF-DETR (Roboflow, Apache-2.0). Reserva automática: YOLOX-s (Apache-2.0), usada quando o
arquivo do modelo escolhido não existe. A escolha fica na configuração "object_model".
As classes saem sempre na numeração COCO de 80 classes (pessoa = 0, carro = 2...).
"""
import threading
from dataclasses import dataclass

import cv2
import numpy as np

from . import models

PERSON = 0
VEHICLES = {1: "bicicleta", 2: "carro", 3: "moto", 5: "ônibus", 7: "caminhão"}
TARGET_CLASSES = {
    "Pessoas": {PERSON},
    "Veículos": set(VEHICLES),
    "Pessoas e veículos": {PERSON, *VEHICLES},
}

SETTING = "object_model"


@dataclass(frozen=True)
class Variant:
    label: str
    model: str        # chave em models.MODELS
    kind: str         # "rfdetr" ou "yolox"
    size: int         # lado da entrada quadrada (o arquivo pode fixar outro; vale o do arquivo)
    conf: float       # nota mínima para criar um rastro novo (ByteTrack "high")
    low_conf: float   # notas entre esta e conf só continuam rastros (ByteTrack "low")


# Notas calibradas no MOT17 (câmeras fixas, 1080p): conf dá a mesma precisão (~97%) que o
# YOLOX-s tinha em 0,45; as notas do RF-DETR são mais baixas para o mesmo acerto.
VARIANTS = {
    "rfdetr-large": Variant("RF-DETR Large (mais preciso)", "rfdetr_large", "rfdetr", 704,
                            0.35, 0.15),
    "rfdetr-medium": Variant("RF-DETR Medium", "rfdetr_medium", "rfdetr", 576, 0.35, 0.15),
    "rfdetr-small": Variant("RF-DETR Small (mais leve)", "rfdetr_small", "rfdetr", 512, 0.35, 0.15),
    # Small com entrada 320: ~2,6x mais rápido. Na contagem (faixa da linha, pessoas grandes na
    # imagem) foi o melhor no ritmo do i3-2100: 34/36 entradas contra 32/36 do Small 512.
    "rfdetr-small-320": Variant("RF-DETR Small rápido (PC fraco)", "rfdetr_small320", "rfdetr",
                                320, 0.35, 0.15),
    "rfdetr-nano": Variant("RF-DETR Nano (o mais leve)", "rfdetr_nano", "rfdetr", 384, 0.35, 0.15),
    # 14/11/2026, câmera de teto (faixa da linha): YOLOX 0, 0 e 1 pessoas onde o Small achou
    # 1, 3 e 8 e o Large 2, 8 e 9. Fica só como reserva.
    "yolox-s": Variant("YOLOX-s (antigo: não acha pessoas vistas de cima)", "yolox", "yolox",
                       640, 0.45, 0.15),
}
# Padrão: automático. Mede o PC na primeira análise e usa o mais preciso que ele aguenta
# (Large em PC bom; Small em PC fraco, como o i3-2100 do cliente). A supervisão pode fixar um
# modelo em Configuração > Inteligência artificial.
AUTO = "auto"
AUTO_LABEL = "Automático (o mais preciso que o PC aguenta)"
DEFAULT = AUTO
AUTO_LARGE_MAX_MS = 110  # Small até isto num quadro 720p => o Large (~2,4x) cabe em ~6 quadros/s
AUTO_SMALL_MAX_MS = 300  # acima disto (ex.: i3-2100, ~700 ms) usa o Small rápido (entrada 320)
# Os limites acima valem para o PC inteiro: com N câmeras analisando, a medição conta N vezes.
# Campo 14/11/2026: i7-8700 com várias câmeras no Large ficava com a CPU em 100% e perdia gente;
# o Small rápido contou melhor.
FALLBACK = "yolox-s"

# RF-DETR devolve as 91 categorias do COCO (ids 1..90, com buracos); o resto do programa usa 80.
_COCO91 = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25,
           27, 28, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 46, 47, 48, 49, 50, 51,
           52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63, 64, 65, 67, 70, 72, 73, 74, 75, 76, 77,
           78, 79, 80, 81, 82, 84, 85, 86, 87, 88, 89, 90]
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)

_lock = threading.Lock()
_instance = None
_active: str | None = None  # escolhido pela interface (configuração object_model)


# --- qual modelo usar ------------------------------------------------------------------
def resolve(name: str | None) -> str:
    """Variante válida e com arquivo presente; senão a mais precisa que houver; senão o YOLOX-s."""
    for key in (name, *VARIANTS):  # VARIANTS vai da mais precisa à mais leve
        if key in VARIANTS and models.available(VARIANTS[key].model):
            return key
    return FALLBACK


def active_model() -> str:
    """O que está escolhido: AUTO ou uma variante (para a tela e para reiniciar as câmeras)."""
    return AUTO if _active in (None, AUTO) else resolve(_active)


def set_active_model(name: str | None) -> str:
    """Troca a variante em uso (as câmeras reiniciadas passam a usá-la)."""
    global _active, _instance
    _active = AUTO if name in (None, "", AUTO) else resolve(name)
    with _lock:
        if _instance is not None and _instance.name != _concrete():
            _instance = None
    return _active


_auto_choice: str | None = None
_auto_ms: float | None = None  # Small num quadro 720p, medido uma vez com o PC folgado
_auto_cameras = 1              # câmeras que usam a IA ao mesmo tempo (set_auto_cameras)


def set_auto_cameras(n: int) -> None:
    """Quantas câmeras analisam juntas; mudou, o automático escolhe de novo (sem medir de novo)."""
    global _auto_cameras, _auto_choice
    n = max(1, n)
    if n != _auto_cameras:
        with _lock:
            _auto_cameras = n
            _auto_choice = None


def _concrete() -> str:
    """A variante que de fato roda. No automático, a escolhida pela medição (ou Small antes dela)."""
    if _active not in (None, AUTO):
        return resolve(_active)
    return _auto_choice or resolve("rfdetr-small")


LIGHTER = {"rfdetr-large": "rfdetr-small", "rfdetr-small": "rfdetr-small-320"}


def lighter_auto(current: str | None) -> str | None:
    """No automático, passa para o modelo mais leve (a análise ficou lenta com as câmeras
    abertas; a medição da abertura é feita com o PC folgado). Devolve o novo ou None."""
    global _auto_choice
    if _active not in (None, AUTO):
        return None  # a supervisão fixou um modelo: respeita
    nxt = LIGHTER.get(current or "")
    if nxt is None or not models.available(VARIANTS[nxt].model):
        return None
    with _lock:
        _auto_choice = nxt
    return nxt


def auto_choice() -> str:
    """Mede o Small neste PC uma vez e decide entre Large, Small e Small rápido, conforme o
    número de câmeras analisando. Roda numa thread da IA."""
    global _auto_choice, _auto_ms
    if _auto_choice is None:
        import time
        small = resolve("rfdetr-small")
        choice = small
        if small == "rfdetr-small" and models.available(VARIANTS["rfdetr-large"].model):
            if _auto_ms is None:
                det = ObjectDetector(small)
                frame = np.random.default_rng(0).integers(0, 255, (720, 1280, 3), np.uint8)
                det.detect(frame, {PERSON})
                started = time.perf_counter()
                for _ in range(3):
                    det.detect(frame, {PERSON})
                _auto_ms = (time.perf_counter() - started) / 3 * 1000
            ms = _auto_ms * _auto_cameras
            if ms <= AUTO_LARGE_MAX_MS:
                choice = "rfdetr-large"
            elif ms > AUTO_SMALL_MAX_MS and models.available(VARIANTS["rfdetr-small-320"].model):
                choice = "rfdetr-small-320"
        _auto_choice = choice
    return _auto_choice


def load_object_model() -> str:
    """Lê a configuração na thread da interface (o banco não é usado nas threads da IA)."""
    from ..core.db import get_setting
    return set_active_model(get_setting(SETTING, "") or DEFAULT)


@dataclass
class Detection:
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 em pixels
    cls: int
    score: float


def shared() -> "ObjectDetector":
    """Um detector para todas as câmeras (o onnxruntime aceita chamadas de várias threads)."""
    global _instance
    with _lock:
        if _active in (None, AUTO):
            auto_choice()
        name = _concrete()
        if _instance is None or _instance.name != name:
            _instance = ObjectDetector(name)
        return _instance


NESTED = 0.75  # caixa com 75% ou mais dentro de outra da mesma classe, de nota maior: repetida


def drop_nested(dets: list[Detection]) -> list[Detection]:
    """Tira caixas repetidas da mesma pessoa (uma menor dentro da maior).

    Vista de cima, o detector às vezes dá o corpo inteiro e, dentro dele, só a cabeça e os ombros.
    A caixa de dentro virava "criança de colo" e a pessoa deixava de ser contada (campo,
    13/11/2026). O NMS não pega: a sobreposição (IoU) entre as duas é baixa.
    """
    from .tracker import containment
    kept: list[Detection] = []
    for d in sorted(dets, key=lambda d: -d.score):
        if not any(k.cls == d.cls and containment(d.box, k.box) >= NESTED for k in kept):
            kept.append(d)
    return kept


class ObjectDetector:
    def __init__(self, name: str | None = None):
        name = resolve(name or _concrete())
        v = VARIANTS[name]
        if not models.available(v.model):
            raise FileNotFoundError("Modelo de detecção de pessoas/veículos não encontrado.")
        import onnxruntime as ort
        self.name, self.variant = name, v
        self.conf, self.low_conf = v.conf, v.low_conf
        self.session = ort.InferenceSession(str(models.path(v.model)), models.session_options(),
                                            providers=models.providers())
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        h, w = inp.shape[2:4]
        self.input_hw = (h, w) if isinstance(h, int) and isinstance(w, int) else (v.size, v.size)
        outs = [o.name for o in self.session.get_outputs()]
        if v.kind == "rfdetr":
            # Exportação oficial: dets/labels. onnx-community (Transformers.js): pred_boxes/logits.
            self._box_out = "dets" if "dets" in outs else "pred_boxes"
            self._cls_out = "labels" if "labels" in outs else "logits"
            n_cls = self.session.get_outputs()[outs.index(self._cls_out)].shape[-1]
            # coluna de cada classe COCO-80 na saída do modelo
            self._cols = np.array(_COCO91 if n_cls == 91 else range(80))
        else:
            grids, strides = [], []
            for stride in (8, 16, 32):
                size = v.size // stride
                xv, yv = np.meshgrid(np.arange(size), np.arange(size))
                grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
                strides.append(np.full((size * size, 1), stride))
            self._grids = np.concatenate(grids).astype(np.float32)
            self._strides = np.concatenate(strides).astype(np.float32)

    def detect(self, bgr: np.ndarray, classes: set[int], conf: float | None = None) -> list[Detection]:
        """Caixas das classes pedidas com nota >= conf (padrão: a nota de rastro novo do modelo)."""
        conf = self.conf if conf is None else conf
        wanted = sorted(c for c in classes if 0 <= c < 80)
        if not wanted:
            return []
        if self.variant.kind == "rfdetr":
            boxes, cls_ids, scores = self._rfdetr(bgr, wanted, conf)
            nms_iou = 0.7  # DETR já evita repetidas; só tira as sobras quase iguais
        else:
            boxes, cls_ids, scores = self._yolox(bgr, wanted, conf)
            nms_iou = 0.45
        if not len(scores):
            return []
        result = []
        for c in np.unique(cls_ids):
            idx = np.where(cls_ids == c)[0]
            rects = [[float(b[0]), float(b[1]), float(b[2] - b[0]), float(b[3] - b[1])]
                     for b in boxes[idx]]
            kept = cv2.dnn.NMSBoxes(rects, scores[idx].tolist(), conf, nms_iou)
            for k in np.array(kept).flatten():
                i = idx[int(k)]
                result.append(Detection(tuple(float(v) for v in boxes[i]), int(c), float(scores[i])))
        return drop_nested(result)

    def _rfdetr(self, bgr, wanted, conf):
        h, w = bgr.shape[:2]
        ih, iw = self.input_hw
        img = cv2.resize(bgr, (iw, ih), interpolation=cv2.INTER_LINEAR)
        x = (img[:, :, ::-1].astype(np.float32) * (1 / 255.0) - _MEAN) / _STD
        blob = np.ascontiguousarray(x.transpose(2, 0, 1)[None])
        out_boxes, out_logits = self.session.run([self._box_out, self._cls_out],
                                                 {self.input_name: blob})
        logits = out_logits[0][:, self._cols[wanted]]
        best = logits.argmax(1)
        scores = 1 / (1 + np.exp(-logits[np.arange(len(best)), best]))
        keep = scores >= conf
        if not keep.any():
            return np.empty((0, 4)), np.empty(0, int), np.empty(0)
        c = out_boxes[0][keep]  # cx, cy, w, h de 0 a 1
        boxes = np.stack([(c[:, 0] - c[:, 2] / 2) * w, (c[:, 1] - c[:, 3] / 2) * h,
                          (c[:, 0] + c[:, 2] / 2) * w, (c[:, 1] + c[:, 3] / 2) * h], 1)
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, w)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, h)
        return boxes, np.array(wanted)[best[keep]], scores[keep]

    def _yolox(self, bgr, wanted, conf):
        size = self.variant.size
        h, w = bgr.shape[:2]
        ratio = min(size / h, size / w)
        nh, nw = int(h * ratio), int(w * ratio)
        padded = np.full((size, size, 3), 114, dtype=np.uint8)
        padded[:nh, :nw] = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        blob = padded.transpose(2, 0, 1)[None].astype(np.float32)
        out = self.session.run(None, {self.input_name: blob})[0][0]

        xy = (out[:, :2] + self._grids) * self._strides
        wh = np.exp(out[:, 2:4]) * self._strides
        cls_scores = out[:, 5:] * out[:, 4:5]
        cls_ids = cls_scores.argmax(1)
        scores = cls_scores[np.arange(len(cls_ids)), cls_ids]
        keep = (scores >= conf) & np.isin(cls_ids, wanted)
        if not keep.any():
            return np.empty((0, 4)), np.empty(0, int), np.empty(0)
        xy, wh, cls_ids, scores = xy[keep], wh[keep], cls_ids[keep], scores[keep]
        boxes = np.concatenate([xy - wh / 2, xy + wh / 2], 1) / ratio
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, w)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, h)
        return boxes, cls_ids, scores
