"""Ajustes do programa instalado (.exe): modelos de placa que vêm junto com o instalador.

O fast-alpr procura os modelos em ~/.cache e baixaria da internet se não achar. O instalador
traz uma cópia em models/alpr; na primeira execução de cada usuário ela é copiada para lá.
"""
import shutil
from pathlib import Path

from .config import MODELS_DIR

ALPR_CACHES = ("fast-plate-ocr", "open-image-models")


def prepare_alpr_models() -> None:
    src_root = MODELS_DIR / "alpr"
    if not src_root.is_dir():
        return
    cache = Path.home() / ".cache"
    for name in ALPR_CACHES:
        src, dst = src_root / name, cache / name
        if src.is_dir() and not dst.exists():
            try:
                shutil.copytree(src, dst)
            except OSError:
                pass  # sem permissão: o fast-alpr tenta baixar quando houver internet
