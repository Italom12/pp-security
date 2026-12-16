"""Som de alarme (gerado na hora, sem depender de arquivos externos).

O som toca em laço até alguém desligar; quem controla é o AlarmBus (ui/alarm_bus.py).
"""
import math
import struct
import wave

try:
    import winsound
except ImportError:  # fora do Windows o alarme fica só visual
    winsound = None

from ..config import DATA_DIR
from ..core.db import get_setting

_SOUND = DATA_DIR / "alarme_laco.wav"


def _make_sound() -> None:
    rate = 22050
    frames = bytearray()
    for beep in range(3):  # três bipes: 880 Hz / 660 Hz alternados
        freq = 880 if beep % 2 == 0 else 660
        for i in range(int(rate * 0.22)):
            fade = min(1.0, i / 300, (rate * 0.22 - i) / 300)
            frames += struct.pack("<h", int(12000 * fade * math.sin(2 * math.pi * freq * i / rate)))
        frames += b"\x00\x00" * int(rate * 0.08)
    frames += b"\x00\x00" * int(rate * 0.6)  # pausa antes de repetir o laço
    _SOUND.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(_SOUND), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))


def sound_allowed(priority: str) -> bool:
    """Respeita as opções "tocar som de alarme" e "tocar também nos de prioridade baixa"."""
    if get_setting("alarm_sound", "1") != "1":
        return False
    return priority != "Baixa" or get_setting("alarm_sound_low", "0") == "1"


def start_loop() -> bool:
    """Começa o som em laço. Devolve False quando não há como tocar (fora do Windows)."""
    if winsound is None:
        return False
    if not _SOUND.is_file():
        _make_sound()
    winsound.PlaySound(str(_SOUND), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
    return True


def stop_loop() -> None:
    if winsound is not None:
        winsound.PlaySound(None, 0)


def play_alarm(priority: str) -> None:
    """Toca o alarme sonoro (em laço, até "Desligar alarme sonoro")."""
    from ..ui.alarm_bus import alarm_bus
    alarm_bus().raise_alarm(None, priority)
