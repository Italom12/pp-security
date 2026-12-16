"""Leitura de placas: fast-alpr (detector + OCR) com regras das placas brasileiras.

Formatos aceitos: Mercosul (ABC1D23) e antigo (ABC1234). Erros típicos do OCR em
posições fixas (O↔0, I↔1, B↔8…) são corrigidos, e várias leituras do mesmo veículo
são combinadas por votação para chegar ao resultado mais provável.

Entre o detector e o OCR a placa é endireitada (perspectiva pelos 4 cantos e, se não der,
rotação pelo ângulo das linhas); o OCR lê o recorte original e os endireitados e fica com a
melhor leitura, então a correção nunca piora uma placa que já estava reta.
"""
import re
import threading
from collections import Counter, defaultdict

import cv2
import numpy as np

MERCOSUL = re.compile(r"^[A-Z]{3}[0-9][A-Z][0-9]{2}$")
OLD = re.compile(r"^[A-Z]{3}[0-9]{4}$")

_TO_LETTER = {"0": "O", "1": "I", "2": "Z", "4": "A", "5": "S", "6": "G", "7": "T", "8": "B"}
_TO_DIGIT = {"O": "0", "Q": "0", "D": "0", "U": "0", "I": "1", "L": "1", "J": "1", "Z": "2",
             "A": "4", "S": "5", "G": "6", "T": "7", "B": "8"}


def normalize(text: str) -> str | None:
    """Corrige e valida a leitura; devolve 'ABC1D23'/'ABC1234' ou None se não for placa."""
    raw = re.sub(r"[^A-Z0-9]", "", (text or "").upper())
    if len(raw) != 7:
        return None
    chars = list(raw)
    for i in (0, 1, 2):
        chars[i] = _TO_LETTER.get(chars[i], chars[i])
    for i in (3, 5, 6):
        chars[i] = _TO_DIGIT.get(chars[i], chars[i])
    plate = "".join(chars)
    if MERCOSUL.match(plate) or OLD.match(plate):
        return plate
    return None


def display(plate: str) -> str:
    return f"{plate[:3]}-{plate[3:]}" if OLD.match(plate) else plate


def vote(reads: list[tuple[str, float]]) -> tuple[str, float] | None:
    """Combina leituras (placa, confiança) do mesmo veículo, caractere por caractere."""
    valid = [(p, c) for p, c in reads if p]
    if not valid:
        return None
    by_pos = [defaultdict(float) for _ in range(7)]
    for plate, conf in valid:
        for i, ch in enumerate(plate):
            by_pos[i][ch] += max(conf, 0.05)
    result = "".join(max(pos, key=pos.get) for pos in by_pos)
    if not (MERCOSUL.match(result) or OLD.match(result)):
        result = Counter(p for p, _ in valid).most_common(1)[0][0]
    support = [c for p, c in valid if p == result]
    confidence = sum(support) / len(support) if support else max(c for _, c in valid) * 0.8
    return result, confidence


# --- correção de inclinação e perspectiva antes do OCR ------------------------
# A placa brasileira mede 400 x 130 mm; aceitamos uma faixa larga (placa de moto, recorte).
_ASPECT_MIN, _ASPECT_MAX = 1.6, 5.0


def _order_quad(pts: np.ndarray) -> np.ndarray:
    """Cantos na ordem: sup. esquerdo, sup. direito, inf. direito, inf. esquerdo."""
    pts = np.asarray(pts, np.float32).reshape(4, 2)
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]], np.float32)


def _quad_ok(q: np.ndarray, w: int, h: int) -> bool:
    top, bottom = np.linalg.norm(q[1] - q[0]), np.linalg.norm(q[2] - q[3])
    left, right = np.linalg.norm(q[3] - q[0]), np.linalg.norm(q[2] - q[1])
    if min(top, bottom, left, right) < 4:
        return False
    aspect = (top + bottom) / (left + right)
    area = cv2.contourArea(q)
    return (_ASPECT_MIN <= aspect <= _ASPECT_MAX and area >= 0.25 * w * h
            and max(top, bottom) / min(top, bottom) < 1.8 and max(left, right) / min(left, right) < 1.8)


def plate_quad(bgr: np.ndarray) -> np.ndarray | None:
    """Os 4 cantos da placa dentro do recorte do detector, ou None se não der para achar.

    A placa (fundo claro) é a maior região clara do recorte; os caracteres escuros e a faixa
    azul do Mercosul ficam dentro do contorno externo, então não atrapalham.
    """
    if bgr is None or bgr.size == 0 or min(bgr.shape[:2]) < 12:
        return None
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    h, w = gray.shape[:2]
    if float(gray.std()) < 8:  # recorte sem contraste: não há placa para achar
        return None
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    _, th = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, w // 20), max(3, h // 12)))
    th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, k)
    contours, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    c = max(contours, key=cv2.contourArea)
    if cv2.contourArea(c) < 0.25 * w * h or cv2.contourArea(c) > 0.97 * w * h:
        return None  # fundo escuro com letras claras, ou placa colada nas bordas do recorte
    hull = cv2.convexHull(c)
    approx = cv2.approxPolyDP(hull, 0.03 * cv2.arcLength(hull, True), True)
    q = _order_quad(approx) if len(approx) == 4 else None
    if q is None or not _quad_ok(q, w, h):
        q = _order_quad(cv2.boxPoints(cv2.minAreaRect(hull)))
        q[:, 0] = np.clip(q[:, 0], 0, w - 1)
        q[:, 1] = np.clip(q[:, 1], 0, h - 1)
        if not _quad_ok(q, w, h):
            return None
    return _with_mercosul_band(bgr, q)


def _with_mercosul_band(bgr: np.ndarray, q: np.ndarray) -> np.ndarray:
    """No Mercosul a faixa azul de cima é escura e fica fora da região clara: se houver azul logo
    acima do quadrilátero, sobe a borda de cima para incluir a faixa (o OCR foi treinado assim)."""
    if bgr.ndim != 3:
        return q
    up = (q[3] - q[0] + q[2] - q[1]) / 2 * 0.25  # faixa = 1/4 da parte branca
    ext = q.copy()
    ext[0] -= up
    ext[1] -= up
    probe = warp_quad(bgr, np.array([ext[0], ext[1], q[1], q[0]]), (40, 8), margin=0.1)
    b, g, r = (float(probe[..., i].mean()) for i in range(3))
    if b > r + 25 and b > g + 5:
        h, w = bgr.shape[:2]
        ext[:, 0] = np.clip(ext[:, 0], 0, w - 1)
        ext[:, 1] = np.clip(ext[:, 1], 0, h - 1)
        return ext
    return q


def warp_quad(bgr: np.ndarray, quad: np.ndarray, size: tuple[int, int], margin: float = 0.03) -> np.ndarray:
    """Endireita o quadrilátero da placa para (largura, altura), com uma pequena margem."""
    w, h = size
    mx, my = w * margin, h * margin
    dst = np.array([[mx, my], [w - mx, my], [w - mx, h - my], [mx, h - my]], np.float32)
    M = cv2.getPerspectiveTransform(_order_quad(quad), dst)
    return cv2.warpPerspective(bgr, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def skew_angle(bgr: np.ndarray) -> float | None:
    """Inclinação da placa em graus (positivo = desce para a direita), pelas linhas longas
    (bordas e base dos caracteres) com Hough; sem linhas, pelos momentos da região clara."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    h, w = gray.shape[:2]
    edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 50, 150)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=max(15, w // 6),
                            minLineLength=max(10, w // 3), maxLineGap=max(3, w // 30))
    angles, weights = [], []
    for x1, y1, x2, y2 in (lines.reshape(-1, 4) if lines is not None else []):
        a = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        a = (a + 90) % 180 - 90
        if abs(a) <= 35:
            angles.append(a)
            weights.append(np.hypot(x2 - x1, y2 - y1))
    if angles:
        order = np.argsort(angles)
        cum = np.cumsum(np.asarray(weights)[order])
        return float(np.asarray(angles)[order][np.searchsorted(cum, cum[-1] / 2)])  # mediana ponderada
    _, th = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    m = cv2.moments(th, binaryImage=True)
    if m["m00"] < 0.1 * w * h:
        return None
    a = 0.5 * np.degrees(np.arctan2(2 * m["mu11"], m["mu20"] - m["mu02"]))
    return float(a) if abs(a) <= 35 else None


def deskew(bgr: np.ndarray, angle: float) -> np.ndarray:
    """Gira o recorte para deixar a placa reta e corta o que sobra das bordas."""
    h, w = bgr.shape[:2]
    a = np.radians(abs(angle))
    c, s = np.cos(a), np.sin(a)
    # tamanho da placa que, girada, ocupa exatamente o recorte (w = pw·c + ph·s; h = pw·s + ph·c)
    det = c * c - s * s
    if det > 0.2:
        pw, ph = (w * c - h * s) / det, (h * c - w * s) / det
    else:
        pw, ph = w, h
    if pw < 8 or ph < 4:
        pw, ph = w, h
    M = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    rot = cv2.warpAffine(bgr, M, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    x0, y0 = int(max(0, (w - pw) / 2 - 1)), int(max(0, (h - ph) / 2 - 1))
    return rot[y0:h - y0, x0:w - x0]


def rectified_candidates(bgr: np.ndarray, size: tuple[int, int] = (140, 70)) -> list[tuple[str, np.ndarray]]:
    """Versões endireitadas do recorte para o OCR tentar, além do recorte original."""
    out = []
    try:
        quad = plate_quad(bgr)
        if quad is not None:
            out.append(("perspectiva", warp_quad(bgr, quad, size)))
        angle = skew_angle(bgr)
        if angle is not None and abs(angle) >= 2.0:
            out.append(("rotacao", deskew(bgr, angle)))
    except cv2.error:
        pass
    return out


def _score(text: str, conf: float) -> float:
    """Leitura que vira placa válida vale mais que uma confiança um pouco maior."""
    return conf + (0.25 if normalize(text) else 0.0)


class PlateReader:
    """fast-alpr separado em detector e OCR, para endireitar a placa entre os dois.
    Uma instância compartilhada, protegida por trava."""

    DETECTOR = "yolo-v9-t-384-license-plate-end2end"
    OCR = "global-plates-mobile-vit-v2-model"
    rectify = True

    def __init__(self):
        from fast_alpr import ALPR
        self._alpr = ALPR(detector_model=self.DETECTOR, ocr_model=self.OCR)
        self._detector, self._ocr = self._alpr.detector, self._alpr.ocr
        cfg = getattr(getattr(self._ocr, "ocr_model", None), "config", None)
        self.ocr_size = (getattr(cfg, "img_width", 140), getattr(cfg, "img_height", 70))
        self._lock = threading.Lock()

    def _ocr_one(self, crop) -> tuple[str, float]:
        res = self._ocr.predict(crop)
        if res is None or not getattr(res, "text", ""):
            return "", 0.0
        conf = getattr(res, "confidence", 0.0)
        if isinstance(conf, (list, tuple)):
            conf = sum(conf) / len(conf) if conf else 0.0
        try:
            conf = float(conf)
        except (TypeError, ValueError):
            conf = 0.0
        return res.text, conf

    def read_crop(self, crop, rectify: bool | None = None) -> tuple[str, float]:
        """OCR do recorte da placa: tenta o original e as versões endireitadas e fica com a
        melhor leitura. Devolve (texto bruto, confiança 0–1)."""
        best = self._ocr_one(crop)
        if rectify if rectify is not None else self.rectify:
            for _name, img in rectified_candidates(crop, self.ocr_size):
                cand = self._ocr_one(img)
                if _score(*cand) > _score(*best):
                    best = cand
        return best

    def read(self, bgr) -> list[tuple[tuple, str, float]]:
        """Lista de (caixa x1,y1,x2,y2, texto bruto, confiança 0–1)."""
        out = []
        with self._lock:
            detections = self._detector.predict(bgr) or []
            h, w = bgr.shape[:2]
            for det in detections:
                bb = det.bounding_box
                x1, y1, x2, y2 = max(bb.x1, 0), max(bb.y1, 0), min(bb.x2, w), min(bb.y2, h)
                if x2 - x1 < 4 or y2 - y1 < 4:
                    continue
                text, conf = self.read_crop(bgr[y1:y2, x1:x2])
                if text:
                    out.append(((bb.x1, bb.y1, bb.x2, bb.y2), text, conf))
        return out


_shared_lock = threading.Lock()
_shared: PlateReader | None = None


def shared() -> PlateReader:
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = PlateReader()
        return _shared
