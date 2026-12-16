import os
import sys
from pathlib import Path

APP_NAME = "PP Security"

# Programa instalado (.exe): a pasta do programa é só leitura; os dados ficam em ProgramData.
FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    BASE_DIR = Path(sys.executable).resolve().parent
    _DEFAULT_DATA = Path(os.environ.get("PROGRAMDATA", str(BASE_DIR))) / APP_NAME
else:
    BASE_DIR = Path(__file__).resolve().parent.parent
    _DEFAULT_DATA = BASE_DIR / "dados"
DATA_DIR = Path(os.environ.get("PPSEC_DATA", _DEFAULT_DATA))
DB_PATH = DATA_DIR / "ppsecurity.db"
SNAPSHOT_DIR = DATA_DIR / "capturas"
EXPORT_DIR = DATA_DIR / "exportados"
EVENTS_DIR = DATA_DIR / "eventos"      # imagens de faces, placas e alarmes
FACES_DIR = DATA_DIR / "cadastro_faces"
# Modelos de IA ficam junto do programa (baixados pelo instalar.bat).
MODELS_DIR = Path(os.environ.get("PPSEC_MODELS", BASE_DIR / "models"))

# Quantas vezes por segundo cada câmera é analisada pela IA.
AI_FPS = 6
# Pasta padrão das gravações; pode ser trocada na tela de Gravação (ex.: outro disco).
DEFAULT_RECORDINGS_DIR = DATA_DIR / "gravacoes"

# Gravação em arquivos de 5 minutos: se algo falhar, perde-se no máximo um trecho curto.
SEGMENT_SECONDS = 300
DEFAULT_RETENTION_DAYS = 30
# Abaixo deste espaço livre no disco, as gravações mais antigas são apagadas antes do prazo.
MIN_FREE_DISK_GB = 5

# Acima deste número de janelas no mosaico, abre o fluxo secundário (mais leve).
# PC fraco (até 4 threads, ex.: i3-2100 do cliente): já a partir de 2 janelas.
WEAK_PC = (os.cpu_count() or 4) <= 4
SUBSTREAM_ABOVE_TILES = 1 if WEAK_PC else 4
# Intervalo da verificação online/offline dos dispositivos, em segundos.
HEALTH_INTERVAL_S = 30


def ensure_dirs() -> None:
    for d in (DATA_DIR, SNAPSHOT_DIR, EXPORT_DIR, EVENTS_DIR, FACES_DIR):
        d.mkdir(parents=True, exist_ok=True)
