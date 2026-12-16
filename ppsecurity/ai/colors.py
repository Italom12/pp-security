"""Cor dominante de roupas e veículos, numa paleta fixa com nomes em português.

Classifica cada pixel pelo HSV e devolve a cor mais frequente. Simples e rápido; sombras e
iluminação forte podem puxar a cor para preto/cinza/branco, por isso a busca é por "parecido".
"""
import cv2
import numpy as np

PALETTE = ["preto", "branco", "cinza", "vermelho", "laranja", "amarelo", "verde", "azul", "roxo",
           "rosa", "marrom", "bege"]

# Cor de exemplo (hex) de cada nome, para pintar amostras na tela.
SWATCH = {
    "preto": "#1b1d22", "branco": "#f4f5f7", "cinza": "#8a9099", "vermelho": "#d93b3b",
    "laranja": "#f08a24", "amarelo": "#f2d33a", "verde": "#3fae5a", "azul": "#3b72d9",
    "roxo": "#8b5cc7", "rosa": "#f07ab8", "marrom": "#7a4f2c", "bege": "#d9c39a",
}


def classify_pixels(hsv: np.ndarray) -> np.ndarray:
    """Índice em PALETTE para cada pixel (H de 0 a 180, S e V de 0 a 255, como no OpenCV)."""
    h = hsv[..., 0].astype(np.int16)
    s = hsv[..., 1].astype(np.int16)
    v = hsv[..., 2].astype(np.int16)
    idx = PALETTE.index
    red = (h < 8) | (h >= 170)
    conditions = [
        v < 50,                                                  # preto
        (s < 45) & (v >= 195),                                   # branco
        (h >= 8) & (h < 32) & (s < 110) & (v >= 140),            # bege (tons de areia/creme)
        s < 45,                                                  # cinza
        (h < 25) & (v < 160) & ~((h < 8) & (s >= 150)),          # marrom (laranja/vermelho escuro)
        red & (s < 140) & (v >= 150),                            # rosa claro
        red,                                                     # vermelho
        h < 20,                                                  # laranja
        h < 34,                                                  # amarelo
        h < 85,                                                  # verde
        h < 130,                                                 # azul
        h < 150,                                                 # roxo
    ]
    choices = [idx("preto"), idx("branco"), idx("bege"), idx("cinza"), idx("marrom"), idx("rosa"),
               idx("vermelho"), idx("laranja"), idx("amarelo"), idx("verde"), idx("azul"),
               idx("roxo")]
    return np.select(conditions, choices, default=idx("rosa"))  # 150–170: magenta/rosa


def dominant_color(bgr: np.ndarray) -> str:
    """Nome da cor predominante na região, ou "" se a região for pequena demais."""
    if bgr is None or bgr.size == 0 or min(bgr.shape[:2]) < 4:
        return ""
    small = cv2.resize(bgr, (24, 24), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (3, 3), 0)  # tira ruído e costuras
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    counts = np.bincount(classify_pixels(hsv).ravel(), minlength=len(PALETTE))
    return PALETTE[int(counts.argmax())]


def _region(bgr, box, fx1, fy1, fx2, fy2) -> np.ndarray:
    x1, y1, x2, y2 = (float(v) for v in box)
    w, h = x2 - x1, y2 - y1
    H, W = bgr.shape[:2]
    a, b = int(max(0, y1 + h * fy1)), int(min(H, y1 + h * fy2))
    c, d = int(max(0, x1 + w * fx1)), int(min(W, x1 + w * fx2))
    return bgr[a:b, c:d]


def person_colors(bgr: np.ndarray, box) -> tuple[str, str]:
    """(roupa de cima, roupa de baixo) da pessoa na caixa."""
    top = _region(bgr, box, 0.25, 0.20, 0.75, 0.48)     # tronco, sem cabeça nem braços
    bottom = _region(bgr, box, 0.28, 0.58, 0.72, 0.85)  # pernas, sem os pés
    return dominant_color(top), dominant_color(bottom)


def vehicle_color(bgr: np.ndarray, box) -> str:
    """Cor da lataria: faixa central-inferior, abaixo dos vidros e acima das rodas."""
    return dominant_color(_region(bgr, box, 0.15, 0.45, 0.85, 0.75))
