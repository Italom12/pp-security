import shutil
import subprocess
import sys

# Esconde a janela preta do ffmpeg no Windows.
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def ffmpeg_exe() -> str:
    """Caminho do ffmpeg: o que vem no pacote imageio-ffmpeg ou um instalado no sistema."""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        found = shutil.which("ffmpeg")
        if found:
            return found
    raise FileNotFoundError("ffmpeg não encontrado. Rode o instalar.bat novamente.")
