"""Dados de treino do OCR de placas: leituras conferidas pelo operador.

Cada leitura confirmada ou corrigida guarda o recorte da placa em DATA_DIR/treino_placas, no
formato do treino do fast-plate-ocr:

    treino_placas/images/<id da leitura>.jpg
    treino_placas/annotations.csv     colunas image_path,plate_text (caminho relativo ao CSV)

Roda só na thread da interface (usa a sessão do banco).
"""
import csv
import zipfile
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from sqlalchemy import func, select

from .. import config
from ..ai.plates import normalize
from ..core.db import PlateLabel, PlateRead, Vehicle, session

CSV_NAME = "annotations.csv"


def train_dir() -> Path:
    return config.DATA_DIR / "treino_placas"


def _read_image(path: str):
    data = np.fromfile(path, dtype=np.uint8)  # funciona com caminhos acentuados
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def _plate_image(read: PlateRead):
    """Recorte justo da placa. Leituras antigas só têm a foto com margem de 60% em volta da
    caixa (analyzer._crop(frame, box, 0.6)); delas tiramos o miolo, que é a placa."""
    if read.crop_path and Path(read.crop_path).is_file():
        return _read_image(read.crop_path)
    if not (read.image_path and Path(read.image_path).is_file()):
        return None
    img = _read_image(read.image_path)
    if img is None:
        return None
    h, w = img.shape[:2]
    f0, f1 = 0.6 / 2.2, 1.6 / 2.2
    return img[int(h * f0):int(h * f1) + 1, int(w * f0):int(w * f1) + 1]


def label_read(read_id: int, text: str | None = None, user: str = "") -> PlateLabel:
    """Confirma a leitura (text None ou igual à lida) ou a corrige para `text`.

    A leitura passa a mostrar a placa certa; o texto original fica no PlateLabel. Levanta
    ValueError se a placa digitada não for válida ou se não houver imagem da placa.
    """
    read = session().get(PlateRead, read_id)
    if read is None:
        raise ValueError("Leitura não encontrada.")
    label = session().scalars(select(PlateLabel).where(PlateLabel.read_id == read_id)).first()
    original = label.original if label is not None else read.plate
    plate = read.plate if text is None else normalize(text)
    if not plate:
        raise ValueError("Placa inválida. Use o formato ABC1D23 (Mercosul) ou ABC-1234.")
    img = _plate_image(read)
    if img is None or not img.size:
        raise ValueError("Esta leitura não tem a imagem da placa; não dá para usar no treino.")
    folder = train_dir() / "images"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{read.id:07d}.jpg"
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        raise ValueError("Não foi possível gravar a imagem da placa.")
    (folder / name).write_bytes(buf.tobytes())
    if label is None:
        label = PlateLabel(read_id=read.id, original=original)
        session().add(label)
    label.channel_id = read.channel_id
    label.read_at = read.created_at
    label.created_at = datetime.now()
    label.text = plate
    label.confirmed = plate == original
    label.crop_path = str(folder / name)
    label.user = user
    if plate != read.plate:
        read.plate = plate
        v = session().scalars(select(Vehicle).where(Vehicle.plate == plate)).first()
        read.vehicle_id = v.id if v else None
    session().commit()
    write_csv()
    return label


def write_csv() -> Path:
    """Reescreve o annotations.csv com todas as leituras conferidas que têm imagem."""
    path = train_dir() / CSV_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["image_path", "plate_text"])
        for lb in session().scalars(select(PlateLabel).order_by(PlateLabel.id)):
            if lb.crop_path and Path(lb.crop_path).is_file():
                w.writerow([f"images/{Path(lb.crop_path).name}", lb.text])
    return path


def label_for(read_id: int) -> PlateLabel | None:
    return session().scalars(select(PlateLabel).where(PlateLabel.read_id == read_id)).first()


def count() -> int:
    """Quantas placas conferidas há para treino."""
    return session().scalar(select(func.count(PlateLabel.id))) or 0


def export_zip(dest) -> int:
    """Grava o zip com as imagens e o CSV. Devolve quantas placas foram."""
    csv_path = write_csv()
    n = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(csv_path, f"treino_placas/{CSV_NAME}")
        for lb in session().scalars(select(PlateLabel).order_by(PlateLabel.id)):
            p = Path(lb.crop_path) if lb.crop_path else None
            if p is not None and p.is_file():
                z.write(p, f"treino_placas/images/{p.name}")
                n += 1
    return n

