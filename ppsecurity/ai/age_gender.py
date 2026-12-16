"""Estimativa de gênero (Homem/Mulher) e faixa etária a partir de um rosto já detectado.

Modelos: classificador de gênero e preditor de idade da Cydral Technology (dlib-models, CC0),
convertidos para ONNX (ver models/LICENCA_age_gender_cydral.md). Eles foram treinados com o
"face chip" do dlib: rosto alinhado pelos 5 pontos do dlib (cantos dos olhos e base do nariz),
com 20% de margem. Aqui o alinhamento usa os 5 pontos do YuNet (centro dos olhos, ponta do nariz
e cantos da boca) levados às mesmas posições do rosto médio do dlib, por uma transformação de
semelhança. O resultado de um quadro só oscila; por isso cada rastro junta vários quadros
(TrackVotes) antes de dar a resposta.
"""
import json
import threading

import cv2
import numpy as np

from ..config import MODELS_DIR

MANIFEST = "age_gender_cydral_manifest.json"
FILES = {"age": "age_cydral_v1.onnx", "gender": "gender_cydral_v1.onnx"}
CHIP_PADDING = 0.2
GENDER_SIZE, AGE_SIZE = 32, 64
MEANS = (122.781998, 117.000999, 104.297997)  # RGB; (byte - média) / 256
MAX_SAMPLES = 12          # quadros por rastro (depois disso a média já não muda)

# Posições do rosto médio do dlib (68 pontos, sem a margem), nos pontos que o YuNet dá:
# centro do olho esquerdo/direito da imagem (média dos 6 pontos de cada olho), ponta do nariz
# (ponto 30) e cantos da boca (48 e 54). Os mesmos valores definem o chip de 5 pontos do dlib.
_TEMPLATE = np.array([[0.225492, 0.215990], [0.754761, 0.215990], [0.490127, 0.515625],
                      [0.254149, 0.780233], [0.726104, 0.780233]], dtype=np.float64)
# Os olhos pesam mais: o chip do dlib usa 4 pontos dos olhos e só 1 do nariz.
_WEIGHTS = np.array([2.0, 2.0, 1.0, 0.5, 0.5])

CHILD, YOUNG, ADULT, ELDER = "Criança", "Jovem", "Adulto", "Idoso"
MAN, WOMAN = "Homem", "Mulher"
AGE_GROUPS = (CHILD, YOUNG, ADULT, ELDER)
GENDERS = (MAN, WOMAN)


def age_group(years: float) -> str:
    """Criança até 12, Jovem 13 a 29, Adulto 30 a 59, Idoso 60 ou mais."""
    if years < 13:
        return CHILD
    if years < 30:
        return YOUNG
    if years < 60:
        return ADULT
    return ELDER


def gender_label(p_male: float) -> str:
    return MAN if p_male > 0.5 else WOMAN


def describe(gender: str, group: str) -> str:
    """Texto curto para cartões: "Homem, adulto"."""
    if gender and group:
        return f"{gender}, {group.lower()}"
    return gender or group


def available() -> bool:
    return all((MODELS_DIR / f).is_file() for f in FILES.values())


def _similarity(src: np.ndarray, dst: np.ndarray, w: np.ndarray) -> np.ndarray:
    """Transformação de semelhança (escala, rotação, deslocamento) por mínimos quadrados com
    pesos (Umeyama). Devolve a matriz 2x3 que leva src em dst."""
    w = w / w.sum()
    mu_s, mu_d = (w[:, None] * src).sum(0), (w[:, None] * dst).sum(0)
    s, d = src - mu_s, dst - mu_d
    cov = (w[:, None] * d).T @ s
    u, sig, vt = np.linalg.svd(cov)
    sign = np.ones(2)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        sign[-1] = -1
    rot = u @ np.diag(sign) @ vt
    var = (w * (s ** 2).sum(1)).sum()
    scale = (sig * sign).sum() / max(var, 1e-9)
    t = mu_d - scale * rot @ mu_s
    return np.hstack([scale * rot, t[:, None]])


def chip_matrix(landmarks: np.ndarray, size: int, padding: float = CHIP_PADDING) -> np.ndarray:
    """Matriz que leva a imagem ao chip `size` x `size` do rosto (5 pontos do YuNet)."""
    dst = (_TEMPLATE + padding) / (1 + 2 * padding) * size
    return _similarity(np.asarray(landmarks, np.float64).reshape(5, 2), dst, _WEIGHTS)


def aligned_chip(bgr: np.ndarray, landmarks: np.ndarray, size: int,
                 padding: float = CHIP_PADDING) -> np.ndarray:
    """Chip RGB uint8 (size, size, 3), alinhado como o get_face_chip do dlib.

    Quando o rosto é bem maior que o chip, recorta num tamanho intermediário e reduz com
    média de área (o dlib também reduz em pirâmide para não serrilhar)."""
    m = chip_matrix(landmarks, size, padding)
    scale = float(np.hypot(m[0, 0], m[0, 1]))  # pixels do chip por pixel da imagem
    k = 1
    while scale * k < 0.5 and k < 16:
        k *= 2
    big = m.copy()
    big[:, :] *= k
    chip = cv2.warpAffine(bgr, big, (size * k, size * k), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))
    if k > 1:
        chip = cv2.resize(chip, (size, size), interpolation=cv2.INTER_AREA)
    return np.ascontiguousarray(cv2.cvtColor(chip, cv2.COLOR_BGR2RGB))


def to_input(chips: list[np.ndarray] | np.ndarray) -> np.ndarray:
    """Chips RGB uint8 (N, H, W, 3) para a entrada da rede: float32 (N, 3, H, W)."""
    batch = np.asarray(chips, dtype=np.float32)
    if batch.ndim == 3:
        batch = batch[None]
    batch -= np.asarray(MEANS, dtype=np.float32)
    batch /= np.float32(256.0)
    return np.ascontiguousarray(batch.transpose(0, 3, 1, 2))


def expected_age(probs: np.ndarray, weights: np.ndarray) -> np.ndarray:
    return np.asarray(probs, np.float32).reshape(-1, len(weights)) @ weights.astype(np.float32)


_lock = threading.Lock()
_shared: "AgeGenderEstimator | None" = None


def shared() -> "AgeGenderEstimator":
    """Um só par de modelos para todas as câmeras (são pequenos e rápidos)."""
    global _shared
    with _lock:
        if _shared is None:
            _shared = AgeGenderEstimator()
        return _shared


class AgeGenderEstimator:
    def __init__(self):
        if not available():
            raise FileNotFoundError("Modelos de gênero e idade não encontrados na pasta models.")
        import onnxruntime as ort
        manifest = {}
        path = MODELS_DIR / MANIFEST
        if path.is_file():
            manifest = json.loads(path.read_text(encoding="utf-8"))
        age_spec = manifest.get("models", {}).get("age", {})
        gender_spec = manifest.get("models", {}).get("gender", {})
        self.age_weights = np.asarray(age_spec.get("age_weights") or [0.25] + list(range(1, 81)),
                                      dtype=np.float32)
        labels = gender_spec.get("labels") or ["female", "male"]
        self.male_index = labels.index("male")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1  # roda junto com outras câmeras: uma thread cada
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
        prov = ["CPUExecutionProvider"]
        self._age = ort.InferenceSession(str(MODELS_DIR / FILES["age"]), opts, providers=prov)
        self._gender = ort.InferenceSession(str(MODELS_DIR / FILES["gender"]), opts, providers=prov)
        self._run_lock = threading.Lock()

    def predict_chips(self, gender_chip: np.ndarray, age_chip: np.ndarray) -> tuple[float, float]:
        """(probabilidade de ser homem, idade estimada em anos)."""
        with self._run_lock:
            g = self._gender.run(None, {self._gender.get_inputs()[0].name: to_input(gender_chip)})[0]
            a = self._age.run(None, {self._age.get_inputs()[0].name: to_input(age_chip)})[0]
        return float(g[0, self.male_index]), float(expected_age(a, self.age_weights)[0])

    def predict(self, bgr: np.ndarray, landmarks: np.ndarray) -> tuple[float, float]:
        lm = np.asarray(landmarks, np.float64).reshape(5, 2)
        return self.predict_chips(aligned_chip(bgr, lm, GENDER_SIZE), aligned_chip(bgr, lm, AGE_SIZE))


class TrackVotes:
    """Junta as estimativas de vários quadros da mesma pessoa (média ponderada pela qualidade)."""

    def __init__(self):
        self.p_male: list[float] = []
        self.ages: list[float] = []
        self.weights: list[float] = []

    def __len__(self) -> int:
        return len(self.p_male)

    @property
    def full(self) -> bool:
        return len(self) >= MAX_SAMPLES

    def add(self, p_male: float, age: float, weight: float = 1.0) -> None:
        if self.full:  # troca a amostra mais fraca, se a nova for melhor
            i = int(np.argmin(self.weights))
            if weight <= self.weights[i]:
                return
            del self.p_male[i], self.ages[i], self.weights[i]
        self.p_male.append(float(p_male))
        self.ages.append(float(age))
        self.weights.append(max(1e-3, float(weight)))

    def result(self) -> tuple[str, str]:
        """(gênero, faixa etária), ou ("", "") sem nenhuma amostra."""
        if not self.p_male:
            return "", ""
        w = np.asarray(self.weights)
        # Idade: mediana ponderada (um quadro ruim não puxa a média para longe).
        order = np.argsort(self.ages)
        ages, cw = np.asarray(self.ages)[order], np.cumsum(w[order])
        age = float(ages[np.searchsorted(cw, cw[-1] / 2)])
        p = float(np.average(self.p_male, weights=w))
        return gender_label(p), age_group(age)
