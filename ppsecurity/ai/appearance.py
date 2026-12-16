"""Descrição da roupa de uma pessoa, para os perfis "Quem não contar".

Cada pessoa vira duas regiões (roupa de cima e roupa de baixo). Em cada região guardamos:
- histograma de cor em HSV (tom x saturação, mais os tons sem cor: preto/cinza/branco) e de
  claridade L do Lab; o tom muda pouco com a iluminação, ao contrário do RGB;
- até 3 cores dominantes (k-means em Lab, espaço perceptual) com o peso de cada uma;
- quanto da região cai em cada cor da paleta com nome (para regras "colete laranja");
- textura simples: quantidade de bordas e se elas se repetem em faixas (listrado x liso).

Limites honestos: é só cor e textura. Duas roupas com as mesmas cores (ex.: camisa preta lisa de
cliente e uniforme preto) se confundem; logotipos pequenos não são vistos; luz forte, sombra ou
contraluz mudam as cores. O rigor ajustável e o modo teste existem para isso.
"""
from __future__ import annotations

import json

import cv2
import numpy as np

from . import colors

# Frações da caixa da pessoa (x1, y1, x2, y2): tronco sem cabeça/braços e pernas sem os pés.
UPPER = (0.22, 0.17, 0.78, 0.50)
LOWER = (0.26, 0.56, 0.74, 0.88)
REGIONS = ("upper", "lower")
# Câmera de teto: a pessoa vista de cima dá caixa quase quadrada; o meio é a cabeça/cabelo e a
# camisa aparece nos ombros, dos dois lados (campo 13/11/2026: perfil "roupa de cima" não
# funcionava na câmera de cima). As pernas quase não aparecem: não há "roupa de baixo".
OVERHEAD_ASPECT = 1.4
SHOULDER_L = (0.06, 0.18, 0.36, 0.82)
SHOULDER_R = (0.64, 0.18, 0.94, 0.82)

H_BINS, S_BINS = 18, 3  # cores (tom x saturação, HSV): o tom muda pouco com a luz
GRAY_BINS = 4           # pixels sem cor (preto, cinza escuro, cinza claro, branco)
L_BINS = 8
K_COLORS = 3
SIZE = (24, 32)        # região reduzida antes de calcular (rápido e tira ruído)
# Fundo: as cores do anel logo em volta da caixa (chão, parede) que também aparecem dentro dela
# são descontadas. Na câmera de cima o recorte dos ombros pega muito piso; com ele, clientes de
# roupa qualquer ficavam "parecidos" com o uniforme (campo 13/11/2026).
BG_RING = 0.15         # largura do anel, fração do lado maior da caixa
BG_COLORS = 4
BG_MIN_SHARE = 0.15    # só cores que cobrem ao menos isso do anel (uma pessoa ao lado não conta)
BG_DELTA_E = 18.0      # pixel tão perto assim de uma cor do fundo é fundo
BG_KEEP_MIN = 0.25     # se sobrar menos que isso da região, usa a região toda (roupa da cor do chão)
BG_CORNER = 0.15       # foto já recortada (sem anel): os 4 cantos da caixa são o fundo

# Cordão do crachá (campo 14/11/2026: funcionários com cordão vermelho vivo e camisa escura, como
# muitos clientes). É uma faixa fina perto do pescoço: procurada na resolução real (sem reduzir
# para 24x32, onde some), em pixels de cor viva. Uma camisa inteira da cor não é cordão.
CORD_COLORS = {"vermelho": ((0, 8), (170, 180)), "laranja": ((8, 20),), "amarelo": ((20, 34),),
               "verde": ((34, 85),), "azul": ((85, 130),), "roxo": ((130, 150),),
               "rosa": ((150, 170),)}
CORD_MIN_S, CORD_MIN_V = 120, 70  # vermelho vivo; pele e tons apagados ficam abaixo
CORD_MAX_WIDTH = 160   # região maior que isso é reduzida (vizinho mais próximo: não dilui a linha)
CORD_MIN_FRAC = 0.004  # fração mínima da região com a cor...
CORD_MIN_PIXELS = 6
CORD_MAX_FRAC = 0.15   # ...e máxima (acima disso é a roupa, não um cordão)
CORD_THIN = 0.06       # o cordão é mais fino que isso (fração da largura da região)...
CORD_MAX_THICK = 0.4   # ...então no máximo 40% da cor pode estar em partes grossas
CORD_TOP = (0.06, 0.04, 0.94, 0.96)       # vista de cima: a pessoa toda (pescoço no meio)
CORD_STANDING = (0.12, 0.08, 0.88, 0.55)  # em pé: pescoço e peito

# Semelhança de uma região: (W_HIST x histograma² + W_DOM x cores dominantes) x textura.
# O histograma ao quadrado e o ΔE mais exigente espalham as notas: antes, clientes quaisquer
# tiravam 0,77–0,96 contra o uniforme e nem o rigor máximo (0,90) separava (campo 13/11/2026).
# Agora a mesma roupa fica em ~0,8–0,9 e roupas diferentes em ~0,5 ou menos.
W_HIST, W_DOM = 0.6, 0.4
TEX_WEIGHT = 0.3       # textura só tira nota (liso x listrado), não dá nota de graça

PATTERNS = ("liso", "listrado", "estampado")


def _cut(bgr: np.ndarray, box, frac) -> np.ndarray:
    x1, y1, x2, y2 = (float(v) for v in box)
    w, h = x2 - x1, y2 - y1
    H, W = bgr.shape[:2]
    a, b = int(max(0, y1 + h * frac[1])), int(min(H, y1 + h * frac[3]))
    c, d = int(max(0, x1 + w * frac[0])), int(min(W, x1 + w * frac[2]))
    return bgr[a:b, c:d]


def _periodicity(profile: np.ndarray) -> float:
    """0 = sem repetição; perto de 1 = faixas regulares (um pico forte no espectro)."""
    p = profile.astype(np.float32) - float(profile.mean())
    if p.std() < 4:  # sem variação de brilho: nada a repetir
        return 0.0
    spec = np.abs(np.fft.rfft(p)) ** 2
    spec = spec[3:]  # ignora o nível médio e variações lentas (sombra, degradê, vão das pernas)
    total = float(spec.sum())
    if total <= 0:
        return 0.0
    top = np.sort(spec)[-2:].sum()  # o pico pode cair entre duas frequências vizinhas
    return float(top / total)


def texture(region: np.ndarray, legs: bool = False) -> list[float]:
    """[bordas, fração de bordas horizontais, repetição vertical, repetição horizontal].

    legs=True (roupa de baixo): o vão entre as pernas faz bordas verticais que não são
    estampa; ali só contam as bordas horizontais e a repetição de cima para baixo.
    """
    gray = cv2.cvtColor(cv2.resize(region, (32, 48), interpolation=cv2.INTER_AREA),
                        cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0).astype(np.float32)  # ruído do vídeo não é textura
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    ax, ay = np.abs(gx), np.abs(gy)
    if legs:
        ax = np.zeros_like(ax)
        energy = float(2 * ay.mean() / 255.0)
    else:
        energy = float((ax + ay).mean() / 255.0)
    hor = float(ay.sum() / max(1e-6, ax.sum() + ay.sum()))
    return [round(energy, 4), round(hor, 4), round(_periodicity(gray.mean(1)), 4),
            0.0 if legs else round(_periodicity(gray.mean(0)), 4)]


def pattern(tex) -> str:
    """Classifica a textura: liso, listrado ou estampado."""
    if not tex:
        return "liso"
    energy, _hor, per_y, per_x = tex
    if energy < 0.08:
        return "liso"
    if max(per_y, per_x) >= 0.45:
        return "listrado"
    return "estampado"


def background_colors(bgr: np.ndarray, box) -> np.ndarray | None:
    """Cores (Lab do OpenCV, 0–255) do anel em volta da caixa: o chão/parede daquela posição."""
    x1, y1, x2, y2 = (float(v) for v in box)
    H, W = bgr.shape[:2]
    m = BG_RING * max(x2 - x1, y2 - y1)
    X1, Y1, X2, Y2 = (int(max(0, x1 - m)), int(max(0, y1 - m)), int(min(W, x2 + m)),
                      int(min(H, y2 + m)))
    a, b, c, d = int(max(0, x1)), int(max(0, y1)), int(min(W, x2)), int(min(H, y2))
    if X2 - X1 < 8 or Y2 - Y1 < 8:
        return None
    ring = np.ones((Y2 - Y1, X2 - X1), bool)
    ring[b - Y1:d - Y1, a - X1:c - X1] = False
    if ring.sum() < 0.1 * ring.size:  # foto recortada na pessoa (ou caixa na borda): usa os cantos
        ring[:] = False
        cy, cx = max(1, int((d - b) * BG_CORNER)), max(1, int((c - a) * BG_CORNER))
        for ys in (slice(b - Y1, b - Y1 + cy), slice(d - Y1 - cy, d - Y1)):
            for xs in (slice(a - X1, a - X1 + cx), slice(c - X1 - cx, c - X1)):
                ring[ys, xs] = True
    step = max(1, int(np.sqrt(ring.sum() / 600)))  # ~600 pixels bastam
    pix = bgr[Y1:Y2:step, X1:X2:step][ring[::step, ::step]]
    if len(pix) < 20:
        return None
    lab = cv2.cvtColor(pix.reshape(-1, 1, 3), cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    k = min(BG_COLORS, len(lab))
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 15, 1.0)
    cv2.setRNGSeed(7)
    _c, labels, centers = cv2.kmeans(lab, k, None, criteria, 2, cv2.KMEANS_PP_CENTERS)
    share = np.bincount(labels.ravel(), minlength=k) / len(lab)
    keep = centers[share >= BG_MIN_SHARE]
    return keep if len(keep) else None


def _not_background(lab: np.ndarray, bg: np.ndarray | None) -> np.ndarray:
    """Máscara (por pixel) do que não é fundo; tudo True se sobraria pouco."""
    keep = np.ones(len(lab), bool)
    if bg is None:
        return keep
    # Lab do OpenCV: L vai de 0 a 255; passa para a escala de ΔE (0–100)
    scale = np.array([100 / 255, 1, 1], np.float32)
    dist = np.linalg.norm((lab[:, None, :] - bg[None, :, :]) * scale, axis=2).min(1)
    keep = dist > BG_DELTA_E
    return keep if keep.mean() >= BG_KEEP_MIN else np.ones(len(lab), bool)


def describe_region(region: np.ndarray | None, legs: bool = False,
                    bg: np.ndarray | None = None) -> dict | None:
    if region is None or region.size == 0 or min(region.shape[:2]) < 6:
        return None
    small = cv2.resize(region, SIZE, interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
    hsv = cv2.cvtColor(cv2.GaussianBlur(small, (3, 3), 0), cv2.COLOR_BGR2HSV)
    keep = _not_background(lab, bg)
    lab = lab[keep]
    hh, ss, vv = (hsv[..., i].ravel().astype(np.float32)[keep] for i in range(3))
    chroma = (ss >= 45) & (vv >= 45)
    hs, _, _ = np.histogram2d(hh[chroma], ss[chroma], bins=[H_BINS, S_BINS],
                              range=[[0, 180], [45, 256]])
    # o tom é circular (vermelho fica nas duas pontas): espalha um pouco para os vizinhos
    hs = hs + 0.5 * (np.roll(hs, 1, 0) + np.roll(hs, -1, 0))
    gray, _ = np.histogram(vv[~chroma], bins=GRAY_BINS, range=(0, 256))
    hist = np.concatenate([hs.ravel(), gray.astype(np.float64) * 2]).astype(np.float32)
    hist /= max(1e-6, hist.sum())
    lh, _ = np.histogram(lab[:, 0], bins=L_BINS, range=(0, 256))
    lh = lh.astype(np.float32) / max(1, lh.sum())

    k = min(K_COLORS, len(lab))
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 15, 1.0)
    cv2.setRNGSeed(7)  # mesmo resultado sempre para a mesma imagem
    _c, labels, centers = cv2.kmeans(lab, k, None, criteria, 2, cv2.KMEANS_PP_CENTERS)
    weights = np.bincount(labels.ravel(), minlength=k).astype(np.float32) / len(lab)
    dom = []
    for c, w in sorted(zip(centers.tolist(), weights.tolist()), key=lambda cw: -cw[1]):
        if w >= 0.08:  # costuras e sombras pequenas ficam de fora
            # Lab "de verdade": L 0–100, a/b com sinal.
            dom.append([round(c[0] * 100 / 255, 1), round(c[1] - 128, 1), round(c[2] - 128, 1),
                        round(w, 3)])
    pal = np.bincount(colors.classify_pixels(hsv).ravel()[keep], minlength=len(colors.PALETTE))
    pal = (pal / max(1, pal.sum())).astype(np.float32)
    return {"hist": [round(float(v), 5) for v in hist],
            "l": [round(float(v), 5) for v in lh],
            "dom": dom,
            "pal": [round(float(v), 4) for v in pal],
            "tex": texture(region, legs)}


def describe(bgr: np.ndarray, box=None, only: str | None = None) -> dict:
    """Descrição da pessoa na caixa. Sem caixa = a imagem toda é a pessoa.

    only="upper"/"lower": a imagem é só uma peça de roupa (foto da camisa, da calça…).
    """
    if box is None:
        h, w = bgr.shape[:2]
        box = (0, 0, w, h)
    if only in REGIONS:
        h, w = bgr.shape[:2]
        piece = bgr[int(h * 0.1):int(h * 0.9), int(w * 0.1):int(w * 0.9)]
        return {"upper": describe_region(piece) if only == "upper" else None,
                "lower": describe_region(piece, True) if only == "lower" else None}
    bg = background_colors(bgr, box)
    if is_overhead(box):
        upper = describe_region(shoulders(bgr, box), bg=bg)
        if upper:
            upper["tex"] = None  # os dois ombros lado a lado fazem uma "costura": não é estampa
        return {"upper": upper, "lower": None,
                "cord": cord_colors(_cut(bgr, box, CORD_TOP), bg)}
    return {"upper": describe_region(_cut(bgr, box, UPPER), bg=bg),
            "lower": describe_region(_cut(bgr, box, LOWER), True, bg=bg),
            "cord": cord_colors(_cut(bgr, box, CORD_STANDING), bg)}


def cord_colors(region: np.ndarray, bg: np.ndarray | None = None) -> dict:
    """Cores vivas que aparecem como detalhe fino (cordão) na região: {cor: fração}."""
    if region is None or region.size == 0 or min(region.shape[:2]) < 8:
        return {}
    if region.shape[1] > CORD_MAX_WIDTH:
        k = CORD_MAX_WIDTH / region.shape[1]
        region = cv2.resize(region, (CORD_MAX_WIDTH, max(1, int(region.shape[0] * k))),
                            interpolation=cv2.INTER_NEAREST)
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    vivid = (s >= CORD_MIN_S) & (v >= CORD_MIN_V)
    if bg is not None:  # expositor/produto da mesma cor no chão em volta não é cordão
        lab = cv2.cvtColor(region, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
        scale = np.array([100 / 255, 1, 1], np.float32)
        dist = np.linalg.norm((lab[:, None, :] - bg[None, :, :]) * scale, axis=2).min(1)
        vivid &= (dist > BG_DELTA_E).reshape(vivid.shape)
    # Linha fina: some quase toda numa "abertura" com um quadrado de ~6% da largura. Mancha
    # (logo, estampa, sacola, placa ao fundo) sobrevive.
    k = max(3, int(CORD_THIN * region.shape[1]) | 1)
    kernel = np.ones((k, k), np.uint8)
    out = {}
    for name, ranges in CORD_COLORS.items():
        hit = np.zeros_like(vivid)
        for lo, hi in ranges:
            hit |= (h >= lo) & (h < hi)
        mask = (hit & vivid).astype(np.uint8)
        n = int(mask.sum())
        frac = n / vivid.size
        if n < CORD_MIN_PIXELS or frac < CORD_MIN_FRAC:
            continue
        thick = int(cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel).sum())
        if thick <= CORD_MAX_THICK * n:
            out[name] = round(frac, 4)
    return out


def has_cord(desc: dict, color: str) -> bool:
    """Cordão dessa cor visível: aparece, mas fino (não é a roupa inteira)."""
    frac = (desc.get("cord") or {}).get(color, 0.0)
    return 0 < frac <= CORD_MAX_FRAC


def is_overhead(box) -> bool:
    w, h = box[2] - box[0], box[3] - box[1]
    return h < OVERHEAD_ASPECT * max(w, 1e-6)


def shoulders(bgr: np.ndarray, box) -> np.ndarray:
    """Os dois lados da cabeça (pessoa vista de cima), lado a lado numa imagem só."""
    left, right = _cut(bgr, box, SHOULDER_L), _cut(bgr, box, SHOULDER_R)
    if left.size == 0 or right.size == 0:
        return left if left.size else right
    h = min(left.shape[0], right.shape[0])
    return np.hstack([left[:h], right[:h]])


def to_bytes(desc: dict) -> bytes:
    return json.dumps(desc, separators=(",", ":")).encode("utf-8")


def from_bytes(data: bytes | None) -> dict | None:
    if not data:
        return None
    try:
        desc = json.loads(bytes(data).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None  # assinatura antiga (histograma do fardamento): não serve aqui
    return desc if isinstance(desc, dict) else None


# --- comparação -------------------------------------------------------------
def _bhatt(a, b) -> float:
    a = np.asarray(a, np.float32)
    b = np.asarray(b, np.float32)
    return float(np.sqrt(np.clip(a * b, 0, None)).sum())  # 1 = iguais, 0 = nada em comum


def _delta_e(c1, c2) -> float:
    # Claro/escuro pesa menos: a mesma roupa muda de brilho entre sol e sombra.
    return float(np.sqrt((0.7 * (c1[0] - c2[0])) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2))


def _dominant_similarity(da, db) -> float:
    if not da or not db:
        return 0.0

    def one_way(x, y):
        total = sum(c[3] for c in x) or 1.0
        # ΔE até ~4: mesma cor; acima de ~30: cores diferentes.
        return sum(c[3] * max(0.0, 1.0 - max(0.0, min(_delta_e(c, d) for d in y) - 4) / 26)
                   for c in x) / total

    return 0.5 * (one_way(da, db) + one_way(db, da))


def _texture_similarity(ta, tb) -> float:
    if not ta or not tb:
        return 1.0  # sem textura (pessoa vista de cima): não decide
    pa, pb = pattern(ta), pattern(tb)
    if pa == pb:
        return 1.0
    if "liso" in (pa, pb) and "listrado" in (pa, pb):
        return 0.0
    return 0.4


def region_similarity(a: dict | None, b: dict | None) -> float | None:
    """0 a 1. None quando uma das regiões não existe (foto só da camisa, pessoa cortada…)."""
    if not a or not b:
        return None
    hist = _bhatt(a["hist"], b["hist"]) ** 2
    dom = _dominant_similarity(a["dom"], b["dom"])
    tex = _texture_similarity(a.get("tex"), b.get("tex"))
    return (W_HIST * hist + W_DOM * dom) * (1 - TEX_WEIGHT + TEX_WEIGHT * tex)


def person_similarity(a: dict, b: dict, require: str = "both") -> float | None:
    """Semelhança entre duas pessoas. require: "both" (as duas partes), "upper" ou "lower"."""
    up = region_similarity(a.get("upper"), b.get("upper")) if require != "lower" else None
    low = region_similarity(a.get("lower"), b.get("lower")) if require != "upper" else None
    found = [s for s in (up, low) if s is not None]
    if not found:
        return None
    # "As duas partes": a pior parte decide (camisa igual e calça diferente não basta).
    return min(found) if require == "both" else found[0]


def color_coverage(desc: dict, color: str, region: str) -> float:
    """Fração da região com a cor da paleta (0 a 1). region: "upper", "lower" ou "any"."""
    if color not in colors.PALETTE:
        return 0.0
    i = colors.PALETTE.index(color)
    regs = REGIONS if region == "any" else (region,)
    return max((float(desc[r]["pal"][i]) for r in regs if desc.get(r)), default=0.0)


def summary(desc: dict) -> str:
    """Texto curto para a tela: "cima: azul listrado; baixo: preto liso"."""
    parts = []
    for key, label in (("upper", "cima"), ("lower", "baixo")):
        d = desc.get(key)
        if not d:
            continue
        pal = d["pal"]
        name = colors.PALETTE[int(np.argmax(pal))]
        parts.append(f"{label}: {name} {pattern(d.get('tex'))}")
    return "; ".join(parts)


def swatches(region: dict | None) -> list[tuple[str, float]]:
    """Cores dominantes da região como (#rrggbb, peso), para mostrar na tela."""
    out = []
    for L, a, b, w in (region or {}).get("dom", []):
        lab = np.uint8([[[round(L * 255 / 100), round(a + 128), round(b + 128)]]])
        bgr = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)[0, 0]
        out.append((f"#{int(bgr[2]):02x}{int(bgr[1]):02x}{int(bgr[0]):02x}", float(w)))
    return out
