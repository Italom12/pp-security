"""Reconhecimento facial.

Dois conjuntos de modelos (configuração `face_model`):
- "buffalo_l" (padrão quando os arquivos existem): SCRFD-10G detecta, ArcFace R50 (w600k) gera a
  assinatura. Modelos InsightFace: licença só para pesquisa não comercial (ver models/LICENCA_...).
- "auraface": YuNet detecta, AuraFace (ou SFace, se faltar) gera a assinatura.

As assinaturas de um modelo não servem para o outro: cada vetor guarda o nome do modelo.
"""
import threading
from dataclasses import dataclass

import cv2
import numpy as np

from . import models

BUFFALO = "buffalo_l"
AURAFACE = "auraface"
FACE_MODELS = {
    BUFFALO: "InsightFace buffalo_l",
    AURAFACE: "AuraFace",
}
# Similaridade mínima (cosseno) para considerar a mesma pessoa, por modelo.
DEFAULT_THRESHOLD = {BUFFALO: 0.40, AURAFACE: 0.40, "sface": 0.363}
# Câmera alta na entrada (campo 13/11/2026): os rostos chegam com 45–70 px e um pouco borrados
# (pessoa andando); com 60 px / 35 quase nenhum era comparado com o cadastro.
MIN_FACE_PX = 44          # rostos menores que isso não são comparados
MIN_SHARPNESS = 20.0      # variância do Laplaciano: abaixo disso a imagem está borrada

# SCRFD: lado maior da imagem de entrada. O outro lado segue a proporção (múltiplo de 32), sem
# a faixa preta do quadrado 640x640: mesma escala, menos conta. Rosto de 20 px nessa escala
# ainda é achado (passo 8 da rede).
SCRFD_SIZE = 640
SCRFD_SCORE = 0.5
SCRFD_NMS = 0.4
_SCRFD_STRIDES = (8, 16, 32)
_SCRFD_ANCHORS = 2

# Posição padrão dos 5 pontos (olhos, nariz, cantos da boca) numa imagem 112x112 (ArcFace).
_ARCFACE_DST = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                         [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32)

_shared_lock = threading.Lock()
_shared: dict[str, object] = {}
_active: str | None = None  # escolhido pela interface (configuração face_model)


# --- qual modelo usar ---------------------------------------------------------
def buffalo_available() -> bool:
    return models.available("scrfd") and models.available("arcface_r50")


def default_model() -> str:
    return BUFFALO if buffalo_available() else AURAFACE


def resolve(name: str | None) -> str:
    """Nome válido e com arquivos presentes; senão, o que houver."""
    if name == BUFFALO and buffalo_available():
        return BUFFALO
    if name == AURAFACE:
        return AURAFACE
    return default_model()


def active_model() -> str:
    return resolve(_active)


def set_active_model(name: str) -> str:
    """Troca o modelo em uso (as threads novas passam a usar este). Libera o outro da memória."""
    global _active
    _active = resolve(name)
    with _shared_lock:
        for key in [k for k in _shared if not k.endswith(_active)]:
            _shared.pop(key, None)
    return _active


def model_name(model: str | None = None) -> str:
    """Nome gravado junto das assinaturas: "buffalo_l", "auraface" ou "sface"."""
    model = resolve(model or _active)
    if model == BUFFALO:
        return BUFFALO
    if models.available("auraface"):
        return "auraface"
    if models.available("sface"):
        return "sface"
    raise FileNotFoundError("Modelo de reconhecimento facial não encontrado.")


def _session(name: str):
    import onnxruntime as ort
    opts = models.session_options()
    # O SCRFD declara saídas de 640x640; com entrada retangular o onnxruntime avisa a cada quadro.
    opts.log_severity_level = 3
    return ort.InferenceSession(str(models.path(name)), opts, providers=models.providers())


def _recognizer(model: str):
    """Modelo de reconhecimento compartilhado entre as câmeras (carregar uma vez só)."""
    key = f"rec:{model}"
    with _shared_lock:
        if key not in _shared:
            kind = model_name(model)
            if kind == BUFFALO:
                rec = (kind, _session("arcface_r50"))
            elif kind == "auraface":
                rec = (kind, _session("auraface"))
            else:
                rec = (kind, cv2.FaceRecognizerSF.create(str(models.path("sface")), ""))
            _shared[key] = (rec, threading.Lock())
        return _shared[key]


def _scrfd_session():
    key = f"det:{BUFFALO}"
    with _shared_lock:
        if key not in _shared:
            _shared[key] = _session("scrfd")  # o onnxruntime aceita run() de várias threads
        return _shared[key]


# --- SCRFD ------------------------------------------------------------------------
def _nms(dets: np.ndarray, thresh: float) -> list[int]:
    x1, y1, x2, y2, scores = dets.T
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size:
        i = order[0]
        keep.append(int(i))
        xx1, yy1 = np.maximum(x1[i], x1[order[1:]]), np.maximum(y1[i], y1[order[1:]])
        xx2, yy2 = np.minimum(x2[i], x2[order[1:]]), np.minimum(y2[i], y2[order[1:]])
        inter = np.maximum(0.0, xx2 - xx1 + 1) * np.maximum(0.0, yy2 - yy1 + 1)
        ovr = inter / (areas[i] + areas[order[1:]] - inter)
        order = order[np.where(ovr <= thresh)[0] + 1]
    return keep


class Scrfd:
    """Detector SCRFD-10G (buffalo_l): caixa + 5 pontos, decodificado como no InsightFace."""

    def __init__(self, size: int = SCRFD_SIZE, score: float = SCRFD_SCORE):
        self.session = _scrfd_session()
        self.input_name = self.session.get_inputs()[0].name
        self.size, self.score = size, score
        self._centers: dict[tuple, np.ndarray] = {}

    def _anchor_centers(self, h: int, w: int, stride: int) -> np.ndarray:
        key = (h, w, stride)
        if key not in self._centers:
            c = np.stack(np.mgrid[:h, :w][::-1], axis=-1).astype(np.float32)
            c = (c * stride).reshape(-1, 2)
            self._centers[key] = np.stack([c] * _SCRFD_ANCHORS, axis=1).reshape(-1, 2)
        return self._centers[key]

    def input_shape(self, h: int, w: int) -> tuple[int, int, float]:
        scale = self.size / max(h, w)
        ih = int(np.ceil(h * scale / 32) * 32)
        iw = int(np.ceil(w * scale / 32) * 32)
        return ih, iw, scale

    def detect(self, bgr: np.ndarray) -> np.ndarray:
        """Linhas no formato do YuNet: x, y, largura, altura, 5 pontos (x, y), nota."""
        h, w = bgr.shape[:2]
        ih, iw, scale = self.input_shape(h, w)
        nh, nw = max(1, round(h * scale)), max(1, round(w * scale))
        img = np.zeros((ih, iw, 3), np.uint8)
        img[:nh, :nw] = cv2.resize(bgr, (nw, nh))
        blob = cv2.dnn.blobFromImage(img, 1.0 / 128.0, (iw, ih), (127.5, 127.5, 127.5), swapRB=True)
        outs = self.session.run(None, {self.input_name: blob})
        n = len(_SCRFD_STRIDES)
        boxes, kpss, scores = [], [], []
        for i, stride in enumerate(_SCRFD_STRIDES):
            sc = outs[i].reshape(-1)
            keep = np.where(sc >= self.score)[0]
            if not keep.size:
                continue
            centers = self._anchor_centers(ih // stride, iw // stride, stride)[keep]
            d = outs[i + n].reshape(-1, 4)[keep] * stride
            k = outs[i + 2 * n].reshape(-1, 10)[keep] * stride
            boxes.append(np.hstack([centers - d[:, :2], centers + d[:, 2:]]))
            kpss.append(np.tile(centers, 5) + k)
            scores.append(sc[keep])
        if not scores:
            return np.zeros((0, 15), np.float32)
        boxes = np.vstack(boxes) / scale
        kpss = np.vstack(kpss) / scale
        scores = np.concatenate(scores)
        keep = _nms(np.hstack([boxes, scores[:, None]]), SCRFD_NMS)
        b, k, s = boxes[keep], kpss[keep], scores[keep]
        return np.hstack([b[:, :2], b[:, 2:] - b[:, :2], k, s[:, None]]).astype(np.float32)


def _umeyama(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Semelhança (escala, rotação, deslocamento) por mínimos quadrados, como o
    SimilarityTransform do scikit-image usado no norm_crop do InsightFace."""
    src, dst = src.astype(np.float64), dst.astype(np.float64)
    mu_s, mu_d = src.mean(0), dst.mean(0)
    s, d = src - mu_s, dst - mu_d
    u, sig, vt = np.linalg.svd(d.T @ s / len(src))
    sign = np.ones(2)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        sign[-1] = -1
    rot = u @ np.diag(sign) @ vt
    scale = (sig * sign).sum() / max((s ** 2).sum() / len(src), 1e-12)
    t = mu_d - scale * rot @ mu_s
    return np.hstack([scale * rot, t[:, None]])


def norm_crop(bgr: np.ndarray, landmarks: np.ndarray, size: int = 112) -> np.ndarray:
    """Rosto alinhado 112x112 pelos 5 pontos (arcface norm_crop)."""
    m = _umeyama(np.asarray(landmarks, np.float32).reshape(5, 2), _ARCFACE_DST * (size / 112.0))
    return cv2.warpAffine(bgr, m, (size, size), borderValue=0.0)


# --- motor ------------------------------------------------------------------------
@dataclass
class Face:
    box: tuple[int, int, int, int]   # x1, y1, x2, y2
    score: float
    row: np.ndarray                  # linha no formato do YuNet (caixa + 5 pontos + score)

    @property
    def width(self) -> int:
        return self.box[2] - self.box[0]

    @property
    def landmarks(self) -> np.ndarray:
        """5 pontos (x, y): olho esquerdo e direito da imagem, nariz, cantos da boca."""
        return self.row[4:14].reshape(5, 2).astype(np.float32)


class FaceEngine:
    """Um por thread (o detector do OpenCV não pode ser compartilhado)."""

    def __init__(self, model: str | None = None):
        self.model = resolve(model or _active)
        if self.model == BUFFALO:
            self.detector = Scrfd()
        else:
            if not models.available("yunet"):
                raise FileNotFoundError("Modelo de detecção de rostos não encontrado.")
            self.detector = cv2.FaceDetectorYN.create(str(models.path("yunet")), "", (320, 320),
                                                      0.8, 0.3, 100)
        (self.kind, self._model), self._lock = _recognizer(self.model)
        self.threshold = DEFAULT_THRESHOLD[self.kind]

    def detect(self, bgr: np.ndarray) -> list[Face]:
        h, w = bgr.shape[:2]
        if self.model == BUFFALO:
            rows = self.detector.detect(bgr)
        else:
            self.detector.setInputSize((w, h))
            _, rows = self.detector.detect(bgr)
        faces = []
        if rows is None:
            return faces
        for row in rows:
            x, y, fw, fh = row[:4]
            box = (max(0, int(x)), max(0, int(y)), min(w, int(x + fw)), min(h, int(y + fh)))
            if box[2] > box[0] and box[3] > box[1]:
                faces.append(Face(box, float(row[-1]), row))
        return faces

    @staticmethod
    def good_quality(bgr: np.ndarray, face: Face) -> bool:
        if face.width < MIN_FACE_PX:
            return False
        x1, y1, x2, y2 = face.box
        crop = cv2.cvtColor(bgr[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
        if crop.size == 0 or cv2.Laplacian(crop, cv2.CV_64F).var() < MIN_SHARPNESS:
            return False
        # Olhos muito próximos em relação à largura = rosto de perfil.
        lm = face.row[4:14].reshape(5, 2)
        eye_dist = np.linalg.norm(lm[0] - lm[1])
        return eye_dist > 0.25 * face.width

    def embed(self, bgr: np.ndarray, face: Face) -> np.ndarray:
        with self._lock:
            if self.kind == "sface":
                aligned = self._model.alignCrop(bgr, face.row)
                vec = self._model.feature(aligned).flatten()
            else:
                lm = face.row[4:14].reshape(5, 2).astype(np.float32)
                if self.kind == BUFFALO:
                    aligned = norm_crop(bgr, lm)
                else:
                    matrix, _ = cv2.estimateAffinePartial2D(lm, _ARCFACE_DST, method=cv2.LMEDS)
                    if matrix is None:
                        raise ValueError("Não foi possível alinhar o rosto.")
                    aligned = cv2.warpAffine(bgr, matrix, (112, 112), borderValue=0.0)
                rgb = cv2.cvtColor(aligned, cv2.COLOR_BGR2RGB).astype(np.float32)
                blob = ((rgb - 127.5) / 127.5).transpose(2, 0, 1)[None]
                name = self._model.get_inputs()[0].name
                vec = self._model.run(None, {name: blob})[0].flatten()
        vec = vec.astype(np.float32)
        return vec / (np.linalg.norm(vec) + 1e-9)

    def find_main_face(self, bgr: np.ndarray) -> tuple[np.ndarray, Face | None, int]:
        """Maior rosto da foto. Se a foto for um recorte justo no rosto, o detector precisa de
        margem: tenta de novo com borda. Devolve (imagem usada, rosto, borda acrescentada)."""
        faces = self.detect(bgr)
        pad = 0
        if not faces:
            pad = max(bgr.shape[:2]) // 3
            bgr = cv2.copyMakeBorder(bgr, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
            faces = self.detect(bgr)
        if not faces:
            return bgr, None, pad
        return bgr, max(faces, key=lambda f: f.width), pad

    def crop(self, bgr: np.ndarray, face: Face, margin: float = 0.35) -> np.ndarray:
        x1, y1, x2, y2 = face.box
        mx, my = int((x2 - x1) * margin), int((y2 - y1) * margin)
        h, w = bgr.shape[:2]
        return bgr[max(0, y1 - my):min(h, y2 + my), max(0, x1 - mx):min(w, x2 + mx)].copy()


class Gallery:
    """Assinaturas das pessoas cadastradas, para comparar rapidamente (produto de matrizes).
    Só compara vetores do mesmo modelo."""

    def __init__(self, person_ids: list[int], vectors: np.ndarray, model: str = ""):
        self.person_ids = person_ids
        self.vectors = vectors  # (N, D), normalizados
        self.model = model

    @classmethod
    def empty(cls) -> "Gallery":
        return cls([], np.zeros((0, 1), np.float32))

    def match(self, vec: np.ndarray, model: str | None = None) -> tuple[int | None, float]:
        if not self.person_ids or self.vectors.shape[1] != vec.shape[0]:
            return None, 0.0
        if model and self.model and model != self.model:
            return None, 0.0
        sims = self.vectors @ vec
        i = int(np.argmax(sims))
        return self.person_ids[i], float(sims[i])


def to_bytes(vec: np.ndarray) -> bytes:
    return vec.astype(np.float32).tobytes()


def from_bytes(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype=np.float32)
