"""Gera placas brasileiras sintéticas (Mercosul e modelo antigo) para treinar o OCR de placas.

Saída no formato do treino do fast-plate-ocr (`fast_plate_ocr train --annotations ...`):

    <saida>/images/000001.png ...
    <saida>/annotations.csv        colunas image_path,plate_text (caminho relativo ao CSV)
    <saida>/plate_config_br.yaml   configuração sugerida para um modelo só de placas do Brasil

Cada imagem imita o recorte que o detector entrega: a placa inclinada, em perspectiva, com
borrão, ruído, iluminação irregular, borrão de movimento e compressão JPEG.

Fontes: a fonte oficial do Mercosul (FE-Schrift/FE-Engschrift) não tem licença livre, então
usamos fontes livres parecidas instaladas no Windows (Liberation Sans Narrow, licença OFL, e
DejaVu Sans Condensed, licença Bitstream Vera) e as fontes Hershey do próprio OpenCV quando
elas não existem na máquina.

Uso:  python tools/gerar_placas_sinteticas.py --quantidade 5000 --saida dados/placas_sinteticas
"""
import argparse
import csv
import math
import os
import string
import sys
from pathlib import Path

import cv2
import numpy as np

PLATE_W, PLATE_H = 400, 130          # proporção da placa real (400 x 130 mm)
LETTERS = string.ascii_uppercase
DIGITS = string.digits

# Fontes livres (nome do arquivo em C:\Windows\Fonts). Ausentes = ignoradas.
FREE_FONTS = ("LiberationSansNarrow-Bold.ttf", "DejaVuSansCondensed-Bold.ttf",
              "LiberationSans-Bold.ttf", "NotoSans-Bold.ttf")
HERSHEY = (cv2.FONT_HERSHEY_SIMPLEX, cv2.FONT_HERSHEY_DUPLEX, cv2.FONT_HERSHEY_COMPLEX,
           cv2.FONT_HERSHEY_TRIPLEX)

# Cores (BGR) dos caracteres do Mercosul: particular, comercial, oficial, especial, coleção.
MERCOSUL_INK = ((15, 15, 15), (15, 15, 15), (15, 15, 15), (30, 30, 190), (150, 70, 20),
                (40, 120, 30), (110, 110, 110))
MERCOSUL_BLUE = (153, 51, 0)


def random_plate(rng: np.random.Generator, kind: str) -> str:
    """'ABC1D23' (Mercosul) ou 'ABC1234' (antiga)."""
    s = "".join(rng.choice(list(LETTERS), 3)) + str(rng.integers(10))
    s += rng.choice(list(LETTERS)) if kind == "mercosul" else str(rng.integers(10))
    return s + "".join(str(d) for d in rng.integers(0, 10, 2))


# --- glifos ----------------------------------------------------------------
_glyph_cache: dict = {}


def _ink_bbox(mask: np.ndarray) -> np.ndarray:
    ys, xs = np.nonzero(mask > 40)
    if not len(xs):
        return mask
    return mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def _hershey_glyph(ch: str, face: int, thick: int) -> np.ndarray:
    canvas = np.zeros((160, 160), np.uint8)
    cv2.putText(canvas, ch, (20, 130), face, 4.0, 255, thick, cv2.LINE_AA)
    return _ink_bbox(canvas)


def _qt_glyph(ch: str, font_path: str) -> np.ndarray | None:
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QImage, QPainter
    except ImportError:
        return None
    if QGuiApplication.instance() is None:
        from PySide6.QtWidgets import QApplication  # QApplication serve também a quem usa widgets
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _qt_glyph.app = QApplication([])  # mantém viva
    fid = _qt_glyph.fonts.get(font_path)
    if fid is None:
        fid = _qt_glyph.fonts[font_path] = QFontDatabase.addApplicationFont(font_path)
    families = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
    if not families:
        return None
    img = QImage(200, 200, QImage.Format.Format_Grayscale8)
    img.fill(0)
    p = QPainter(img)
    font = QFont(families[0])
    font.setPixelSize(140)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor(255, 255, 255))
    p.drawText(img.rect(), Qt.AlignmentFlag.AlignCenter, ch)
    p.end()
    arr = np.frombuffer(img.constBits(), np.uint8).reshape(200, img.bytesPerLine())[:, :200].copy()
    return _ink_bbox(arr)


_qt_glyph.fonts = {}


def glyph(ch: str, font) -> np.ndarray:
    """Máscara 0–255 do caractere, recortada na tinta. font = caminho .ttf ou (face, espessura)."""
    key = (ch, font)
    if key not in _glyph_cache:
        g = _qt_glyph(ch, font) if isinstance(font, str) else None
        if g is None:
            face, thick = font if isinstance(font, tuple) else (cv2.FONT_HERSHEY_SIMPLEX, 12)
            g = _hershey_glyph(ch, face, thick)
        _glyph_cache[key] = g
    return _glyph_cache[key]


def available_fonts(include_hershey: bool = True) -> list:
    fonts_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    fonts = [str(fonts_dir / f) for f in FREE_FONTS if (fonts_dir / f).is_file()]
    if include_hershey or not fonts:
        fonts += [(face, t) for face in HERSHEY for t in (10, 13)]
    return fonts


# --- desenho da placa --------------------------------------------------------
def _paste(img, mask, x, y, w, h, color) -> None:
    m = cv2.resize(mask, (max(1, int(w)), max(1, int(h))), interpolation=cv2.INTER_AREA)
    x, y = int(x), int(y)
    roi = img[y:y + m.shape[0], x:x + m.shape[1]]
    m = m[:roi.shape[0], :roi.shape[1]].astype(np.float32)[..., None] / 255.0
    roi[:] = (roi * (1 - m) + np.array(color, np.float32) * m).astype(np.uint8)


def _put_chars(img, text, font, color, x0, x1, y0, y1, gap_after=None, gap=0.0) -> None:
    n = len(text)
    total = x1 - x0 - gap
    cell = total / n
    x = x0
    for i, ch in enumerate(text):
        g = glyph(ch, font)
        h = y1 - y0
        w = min(cell * 0.86, h * g.shape[1] / g.shape[0] * 1.0)
        if ch in "1I":
            w = max(w, cell * 0.18)
        _paste(img, g, x + (cell - w) / 2, y0, w, h, color)
        x += cell
        if gap_after is not None and i == gap_after:
            if gap:
                cy = (y0 + y1) / 2
                cv2.line(img, (int(x + gap * 0.25), int(cy)), (int(x + gap * 0.75), int(cy)), color,
                         max(2, int(h * 0.07)))
            x += gap


def render_plate(text: str, kind: str = "mercosul", font=None, rng=None) -> np.ndarray:
    """Placa de frente, 400x130 px, BGR. kind = 'mercosul' ou 'antiga'."""
    rng = rng or np.random.default_rng()
    font = font if font is not None else (cv2.FONT_HERSHEY_SIMPLEX, 12)
    W, H = PLATE_W, PLATE_H
    if kind == "mercosul":
        img = np.full((H, W, 3), 245, np.uint8)
        band = int(H * 0.2)
        img[:band] = MERCOSUL_BLUE
        ink = MERCOSUL_INK[int(rng.integers(len(MERCOSUL_INK)))]
        word = "BRASIL"
        tw = cv2.getTextSize(word, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)[0][0]
        cv2.putText(img, word, ((W - tw) // 2, band - 7), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                    (255, 255, 255), 2, cv2.LINE_AA)
        cv2.rectangle(img, (W - 42, 5), (W - 14, band - 5), (40, 150, 0), -1)  # bandeira
        cv2.rectangle(img, (14, 5), (36, band - 5), (180, 120, 40), -1)        # símbolo Mercosul
        _put_chars(img, text, font, ink, 18, W - 18, int(H * 0.30), int(H * 0.88))
        cv2.putText(img, "BR", (6, H - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.35, ink, 1, cv2.LINE_AA)
    else:
        red = rng.random() < 0.2  # aluguel/comercial antiga: fundo vermelho, letras brancas
        bg, ink = ((40, 40, 170), (240, 240, 240)) if red else ((195, 195, 190), (20, 20, 20))
        img = np.full((H, W, 3), bg, np.uint8)
        city = str(rng.choice(["SAO PAULO - SP", "RECIFE - PE", "CURITIBA - PR", "SALVADOR - BA",
                               "BELO HORIZONTE - MG", "FORTALEZA - CE"]))
        tw = cv2.getTextSize(city, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)[0][0]
        cv2.putText(img, city, ((W - tw) // 2, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, ink, 1, cv2.LINE_AA)
        _put_chars(img, text, font, ink, 16, W - 16, int(H * 0.25), int(H * 0.88), gap_after=2, gap=30)
    cv2.rectangle(img, (1, 1), (W - 2, H - 2), (25, 25, 25), 3)
    return img


# --- cena: perspectiva e recorte "do detector" -------------------------------
def warp_into_scene(plate: np.ndarray, angle: float, skew: float, width: int, rng,
                    margin: float = 0.06) -> tuple[np.ndarray, np.ndarray]:
    """Gira a placa `angle` graus, aplica perspectiva (`skew` 0–0.3) e devolve o recorte
    retangular em volta dela (como a caixa do detector) e os 4 cantos da placa nesse recorte."""
    h, w = plate.shape[:2]
    scale = width / w
    pw, ph = w * scale, h * scale
    pts = np.array([[-pw / 2, -ph / 2], [pw / 2, -ph / 2], [pw / 2, ph / 2], [-pw / 2, ph / 2]], np.float32)
    # perspectiva: um lado da placa fica menor (placa vista de lado) e um pouco de cisalhamento
    k = skew * float(rng.choice([-1, 1]))
    pts[:, 1] *= np.where(pts[:, 0] * k > 0, 1 - abs(k), 1.0)
    pts[:, 0] += pts[:, 1] * float(rng.uniform(-skew, skew)) * 0.8
    a = math.radians(angle)
    rot = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]], np.float32)
    pts = pts @ rot.T
    x0, y0 = pts.min(0)
    x1, y1 = pts.max(0)
    bw, bh = x1 - x0, y1 - y0
    mx = bw * margin * float(rng.uniform(0.3, 1.5))
    my = bh * margin * float(rng.uniform(0.3, 1.5))
    pts += np.array([mx - x0, my - y0], np.float32)
    out_w, out_h = int(round(bw + 2 * mx)), int(round(bh + 2 * my))
    src = np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float32)
    M = cv2.getPerspectiveTransform(src, pts)
    bg = _background(out_h, out_w, rng)
    warped = cv2.warpPerspective(plate, M, (out_w, out_h), flags=cv2.INTER_AREA)
    mask = cv2.warpPerspective(np.full((h, w), 255, np.uint8), M, (out_w, out_h), flags=cv2.INTER_AREA)
    m = mask.astype(np.float32)[..., None] / 255.0
    scene = (bg * (1 - m) + warped * m).astype(np.uint8)
    return scene, pts


def _background(h, w, rng) -> np.ndarray:
    """Para-choque/carroceria: cor lisa com gradiente e um pouco de textura."""
    base = rng.integers(20, 230, 3).astype(np.float32)
    grad = np.linspace(float(rng.uniform(0.6, 1.0)), float(rng.uniform(0.6, 1.2)), h, dtype=np.float32)
    img = base[None, None, :] * grad[:, None, None] * np.ones((h, w, 1), np.float32)
    img += rng.normal(0, 6, (h, w, 1)).astype(np.float32)
    return np.clip(img, 0, 255).astype(np.uint8)


def degrade(img: np.ndarray, rng, strength: float = 1.0) -> np.ndarray:
    """Iluminação, borrão, borrão de movimento, ruído e JPEG."""
    out = img.astype(np.float32)
    h, w = out.shape[:2]
    # iluminação irregular (sombra/farol)
    gx = np.linspace(float(rng.uniform(0.5, 1.2)), float(rng.uniform(0.5, 1.2)), w, dtype=np.float32)
    out *= gx[None, :, None] ** strength
    out = out * float(rng.uniform(0.7, 1.15)) + float(rng.uniform(-25, 25)) * strength
    out = np.clip(out, 0, 255).astype(np.uint8)
    if rng.random() < 0.5 * strength:
        k = int(rng.choice([3, 5]))
        out = cv2.GaussianBlur(out, (k, k), 0)
    if rng.random() < 0.35 * strength:
        n = int(rng.integers(3, 9))
        kernel = np.zeros((n, n), np.float32)
        kernel[n // 2, :] = 1.0 / n
        M = cv2.getRotationMatrix2D((n / 2 - 0.5, n / 2 - 0.5), float(rng.uniform(0, 180)), 1)
        kernel = cv2.warpAffine(kernel, M, (n, n))
        kernel /= max(kernel.sum(), 1e-6)
        out = cv2.filter2D(out, -1, kernel)
    noise = rng.normal(0, float(rng.uniform(2, 10)) * strength, out.shape)
    out = np.clip(out.astype(np.float32) + noise, 0, 255).astype(np.uint8)
    q = int(rng.integers(35, 90))
    ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, q])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if ok else out


def sample(rng, kind: str | None = None, font=None, max_angle: float = 25.0,
           max_skew: float = 0.25, degrade_strength: float = 1.0) -> tuple[np.ndarray, str]:
    """Uma placa sintética pronta (recorte BGR) e o seu texto."""
    kind = kind or ("mercosul" if rng.random() < 0.6 else "antiga")
    text = random_plate(rng, kind)
    if font is None:
        fonts = available_fonts()
        font = fonts[int(rng.integers(len(fonts)))]
    plate = render_plate(text, kind, font, rng)
    scene, _quad = warp_into_scene(plate, float(rng.uniform(-max_angle, max_angle)),
                                   float(rng.uniform(0, max_skew)), int(rng.integers(110, 260)), rng)
    return degrade(scene, rng, degrade_strength), text


def generate(out_dir, n: int, seed: int = 0, **kw) -> Path:
    """Grava n imagens em out_dir/images e o out_dir/annotations.csv. Devolve o CSV."""
    out = Path(out_dir)
    (out / "images").mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    csv_path = out / "annotations.csv"
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["image_path", "plate_text"])
        for i in range(n):
            img, text = sample(rng, **kw)
            name = f"images/{i + 1:06d}.png"
            cv2.imwrite(str(out / name), img)
            w.writerow([name, text])
    (out / "plate_config_br.yaml").write_text(PLATE_CONFIG_BR, encoding="utf-8")
    return csv_path


PLATE_CONFIG_BR = """\
# Placas do Brasil: 7 caracteres (ABC1D23 ou ABC1234).
max_plate_slots: 7
alphabet: '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ_'
pad_char: '_'
img_height: 70
img_width: 140
keep_aspect_ratio: false
interpolation: linear
image_color_mode: grayscale
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Gera placas brasileiras sintéticas para treino do OCR.")
    ap.add_argument("--quantidade", "-n", type=int, default=1000)
    ap.add_argument("--saida", "-o", default="placas_sinteticas")
    ap.add_argument("--semente", type=int, default=0)
    ap.add_argument("--angulo-max", type=float, default=25.0)
    a = ap.parse_args(argv)
    path = generate(a.saida, a.quantidade, a.semente, max_angle=a.angulo_max)
    print(f"{a.quantidade} placas em {path.parent} (rótulos em {path.name})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
