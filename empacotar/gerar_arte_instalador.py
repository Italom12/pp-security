"""Gera as imagens do instalador (Inno Setup) nas cores do programa.

- empacotar/arte/lateral.bmp: faixa da esquerda nas telas de boas-vindas e conclusão
- empacotar/arte/topo.bmp: selo no canto superior direito das demais telas
Tamanhos para 100% e 200% de escala (o Inno escolhe conforme o monitor).
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")

from PySide6.QtCore import QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QColor, QFont, QGuiApplication, QImage, QLinearGradient, QPainter, QRadialGradient,
)

OUT = Path(__file__).resolve().parent / "arte"
NAVY_TOP, NAVY_BOTTOM = QColor("#1a2232"), QColor("#0d121c")


def _badge(p: QPainter, r: QRectF) -> None:
    g = QLinearGradient(r.topLeft(), r.bottomRight())
    g.setColorAt(0, QColor("#ffbd4a"))
    g.setColorAt(1, QColor("#e0860b"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    p.drawRoundedRect(r, r.width() * 0.24, r.width() * 0.24)
    f = QFont("Segoe UI Variable Display")
    f.setPixelSize(int(r.height() * 0.42))
    f.setWeight(QFont.Weight.ExtraBold)
    p.setFont(f)
    p.setPen(QColor("#1d1405"))
    p.drawText(r, Qt.AlignmentFlag.AlignCenter, "PP")


def _glow(p: QPainter, w: int, h: int, cx: float, cy: float, radius: float, color: str, alpha: int):
    g = QRadialGradient(QPointF(w * cx, h * cy), max(w, h) * radius)
    c = QColor(color)
    c.setAlpha(alpha)
    g.setColorAt(0, c)
    c.setAlpha(0)
    g.setColorAt(1, c)
    p.fillRect(0, 0, w, h, g)


def side(scale: int) -> QImage:
    w, h = 164 * scale, 314 * scale
    img = QImage(w, h, QImage.Format.Format_RGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    bg = QLinearGradient(0, 0, 0, h)
    bg.setColorAt(0, NAVY_TOP)
    bg.setColorAt(1, NAVY_BOTTOM)
    p.fillRect(0, 0, w, h, bg)
    _glow(p, w, h, 0.15, 0.05, 0.75, "#f5a524", 70)
    _glow(p, w, h, 1.0, 1.0, 0.8, "#6366f1", 80)
    s = scale
    _badge(p, QRectF(24 * s, 36 * s, 64 * s, 64 * s))
    f = QFont("Segoe UI Variable Display")
    f.setPixelSize(22 * s)
    f.setWeight(QFont.Weight.DemiBold)
    p.setFont(f)
    p.setPen(QColor("#edf1f7"))
    p.drawText(QRectF(24 * s, 116 * s, w - 30 * s, 60 * s),
               Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop, "PP Security")
    f.setPixelSize(12 * s)
    f.setWeight(QFont.Weight.Normal)
    p.setFont(f)
    p.setPen(QColor("#b8c1d0"))
    p.drawText(QRectF(24 * s, 148 * s, w - 40 * s, 120 * s),
               Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
               "Câmeras, gravação e inteligência artificial no seu computador.")
    p.setPen(QColor(255, 255, 255, 30))
    p.drawLine(24 * s, h - 40 * s, w - 24 * s, h - 40 * s)
    p.end()
    return img


def small(scale: int) -> QImage:
    n = 55 * scale
    img = QImage(n, n, QImage.Format.Format_RGB32)
    img.fill(QColor("#ffffff"))  # o topo do assistente é branco
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    _badge(p, QRectF(4 * scale, 4 * scale, 47 * scale, 47 * scale))
    p.end()
    return img


def main() -> int:
    app = QGuiApplication(sys.argv)  # noqa: F841
    OUT.mkdir(parents=True, exist_ok=True)
    ok = True
    for scale, suffix in ((1, ""), (2, "_200")):
        ok &= side(scale).save(str(OUT / f"lateral{suffix}.bmp"))
        ok &= small(scale).save(str(OUT / f"topo{suffix}.bmp"))
    print("arte gerada" if ok else "falha ao gerar a arte")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
