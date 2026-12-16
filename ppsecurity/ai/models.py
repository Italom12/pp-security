"""Modelos de IA usados pelo PP Security (todos rodam localmente, sem internet).

Rode `python -m ppsecurity.ai.models` para baixar os que faltam (o instalar.bat já faz isso).
"""
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from ..config import MODELS_DIR


@dataclass(frozen=True)
class ModelInfo:
    file: str
    url: str
    license: str
    purpose: str
    required: bool = True
    member: str = ""  # arquivo dentro do .zip, quando a url é um pacote


BUFFALO_L_URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
BUFFALO_L_LICENSE = "InsightFace: só pesquisa não comercial (ver models/LICENCA_insightface_buffalo_l.md)"

MODELS = {
    "yunet": ModelInfo(
        "face_detection_yunet_2023mar.onnx",
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
        "face_detection_yunet_2023mar.onnx",
        "MIT", "Detecção de rostos"),
    "sface": ModelInfo(
        "face_recognition_sface_2021dec.onnx",
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/"
        "face_recognition_sface_2021dec.onnx",
        "Apache-2.0", "Reconhecimento facial (reserva, mais leve)"),
    "auraface": ModelInfo(
        "auraface_v1_glintr100.onnx",
        "https://huggingface.co/fal/AuraFace-v1/resolve/main/glintr100.onnx",
        "Apache-2.0", "Reconhecimento facial (alternativo, licença comercial livre)", required=False),
    "scrfd": ModelInfo(
        "scrfd_10g_bnkps_buffalo_l.onnx", BUFFALO_L_URL, BUFFALO_L_LICENSE,
        "Detecção de rostos (buffalo_l, padrão)", required=False, member="det_10g.onnx"),
    "arcface_r50": ModelInfo(
        "arcface_w600k_r50_buffalo_l.onnx", BUFFALO_L_URL, BUFFALO_L_LICENSE,
        "Reconhecimento facial (buffalo_l, padrão)", required=False, member="w600k_r50.onnx"),
    "yolox": ModelInfo(
        "yolox_s.onnx",
        "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx",
        "Apache-2.0", "Detecção de pessoas e veículos (reserva)"),
    # RF-DETR (Roboflow, Apache-2.0; ver models/LICENCA_rfdetr.md). Small e Large vêm com o
    # programa (exportados do pacote rfdetr 1.12.1 e quantizados em int8); Nano e Medium são
    # baixados das exportações da onnx-community (mesmos pesos COCO, float32).
    "rfdetr_small": ModelInfo(
        "rfdetr_small_int8.onnx", "", "Apache-2.0",
        "Detecção de pessoas e veículos (RF-DETR Small, padrão)", required=False),
    "rfdetr_small320": ModelInfo(
        "rfdetr_small320_int8.onnx", "", "Apache-2.0",
        "Detecção de pessoas e veículos (RF-DETR Small, entrada 320: PC fraco)", required=False),
    "rfdetr_large": ModelInfo(
        "rfdetr_large_int8.onnx", "", "Apache-2.0",
        "Detecção de pessoas e veículos (RF-DETR Large)", required=False),
    "rfdetr_nano": ModelInfo(
        "rfdetr_nano.onnx",
        "https://huggingface.co/onnx-community/rfdetr_nano-ONNX/resolve/"
        "eae21cee0687a91bcf9fa071605c48d7705d2d91/onnx/model.onnx",
        "Apache-2.0", "Detecção de pessoas e veículos (RF-DETR Nano)", required=False),
    "rfdetr_medium": ModelInfo(
        "rfdetr_medium.onnx",
        "https://huggingface.co/onnx-community/rfdetr_medium-ONNX/resolve/"
        "8553cefdd984bbaeb9d9ca8743d6a6a1c3e29dce/onnx/model.onnx",
        "Apache-2.0", "Detecção de pessoas e veículos (RF-DETR Medium)", required=False),
}


def path(name: str) -> Path:
    return MODELS_DIR / MODELS[name].file


def available(name: str) -> bool:
    p = path(name)
    return p.is_file() and p.stat().st_size > 1024


def missing_required() -> list[str]:
    return [n for n, m in MODELS.items() if m.required and not available(n)]


def download(name: str) -> Path:
    info = MODELS[name]
    target = path(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".part")
    req = urllib.request.Request(info.url, headers={"User-Agent": "PP-Security/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as out:
        while chunk := resp.read(1 << 20):
            out.write(chunk)
    if not info.member:
        tmp.replace(target)
        return target
    # Pacote .zip (buffalo_l): extrai de uma vez todos os arquivos usados que vêm nele.
    import zipfile
    try:
        with zipfile.ZipFile(tmp) as z:
            for other in (n for n, m in MODELS.items() if m.url == info.url and m.member):
                dst = path(other)
                part = dst.with_suffix(".extraindo")
                with z.open(MODELS[other].member) as src, open(part, "wb") as out:
                    while chunk := src.read(1 << 20):
                        out.write(chunk)
                part.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def session_options():
    """Sem a reserva de memória do onnxruntime: o RF-DETR Large cai de ~590 MB para ~50 MB
    (fica ~14% mais lento). Medido em 13/11/2026.
    Sem espera ocupada: entre um quadro e outro as threads dormem em vez de girar. Small rápido,
    6 quadros/s: 1 câmera 18% -> 8% do PC, 4 câmeras 47% -> 31%, detecção ~10% mais lenta
    (14/11/2026; no i7-8700 a CPU ficava perto de 100% até no Small rápido)."""
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.enable_cpu_mem_arena = False
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    opts.add_session_config_entry("session.inter_op.allow_spinning", "0")
    return opts


def providers() -> list[str]:
    """Usa a placa de vídeo quando o onnxruntime tiver suporte; senão, o processador."""
    import onnxruntime as ort
    available_providers = ort.get_available_providers()
    preferred = ["CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider"]
    return [p for p in preferred if p in available_providers] or ["CPUExecutionProvider"]


def main() -> int:
    failed = False
    for name, info in MODELS.items():
        if available(name):
            print(f"[ok]       {info.file}")
            continue
        if not info.url:  # vem junto com o programa (pasta models)
            print(f"[falta]    {info.file} — {info.purpose}: copie a pasta models do programa")
            continue
        print(f"[baixando] {info.file} — {info.purpose} ({info.license})")
        try:
            download(name)
            print("           concluído")
        except Exception as e:  # noqa: BLE001
            print(f"           FALHOU: {e}")
            failed = failed or info.required
    # Placas: o fast-alpr baixa os próprios modelos no primeiro uso; força o download agora.
    try:
        from .plates import PlateReader
        PlateReader()
        print("[ok]       modelos de placas (fast-alpr)")
    except Exception as e:  # noqa: BLE001
        print(f"[aviso]    modelos de placas: {e}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
