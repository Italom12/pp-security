"""Gera o ícone do programa (selo âmbar com "PP") em ppsecurity/ui/assets/app.ico e app.png."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")

from PySide6.QtCore import QRectF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QLinearGradient, QPainter  # noqa: E402

ASSETS = Path(__file__).resolve().parent.parent / "ppsecurity" / "ui" / "assets"


def draw(size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    r = QRectF(size * 0.04, size * 0.04, size * 0.92, size * 0.92)
    g = QLinearGradient(r.topLeft(), r.bottomRight())
    g.setColorAt(0, QColor("#ffbd4a"))
    g.setColorAt(1, QColor("#e0860b"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    p.drawRoundedRect(r, size * 0.24, size * 0.24)
    font = QFont("Segoe UI Variable Display", 1)
    font.setPixelSize(int(size * 0.42))
    font.setWeight(QFont.Weight.ExtraBold)
    p.setFont(font)
    p.setPen(QColor("#1d1405"))
    p.drawText(r, Qt.AlignmentFlag.AlignCenter, "PP")
    p.end()
    return img


def main() -> int:
    app = QGuiApplication(sys.argv)  # noqa: F841  (fontes precisam da aplicação)
    ASSETS.mkdir(parents=True, exist_ok=True)
    draw(256).save(str(ASSETS / "app.png"))
    ok = draw(256).save(str(ASSETS / "app.ico"))
    print("ícone gerado" if ok else "falha ao gerar .ico")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
