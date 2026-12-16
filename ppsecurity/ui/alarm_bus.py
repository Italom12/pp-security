"""Alarme do programa todo: som em laço e câmeras piscando em vermelho nos mosaicos da função.

Cada alarme tem um tipo (facial, placa, perímetro, estacionamento, dispositivo offline, outros).
Cada mosaico diz quais tipos mostra: o facial pisca só no mosaico do reconhecimento facial, a
placa só no de placas e assim por diante. Ao vivo e contagem não piscam.

- Evento novo: `raise_alarm(canal, prioridade, tipo)` liga o som (uma vez só) e marca o canal.
- "Desligar alarme sonoro" chama `silence()`: para o som, mas as câmeras continuam piscando.
- Clicar na janela de vídeo chama `acknowledge(canal, tipos)`: para de piscar em todos os
  mosaicos que mostram aqueles tipos.
"""
from PySide6.QtCore import QObject, Signal

from ..analytics import alarm as sound
from ..core.db import EV_FACE, EV_LINE, EV_OFFLINE, EV_PARKING, EV_PLATE, EV_ZONE

K_FACE = "facial"
K_PLATE = "placa"
K_PERIMETER = "perimetro"
K_PARKING = "estacionamento"
K_OFFLINE = "offline"
K_OTHER = "outros"

# tipo do Event (db.EV_*) -> tipo do alarme
EVENT_KINDS = {EV_FACE: K_FACE, EV_PLATE: K_PLATE, EV_LINE: K_PERIMETER, EV_ZONE: K_PERIMETER,
               EV_PARKING: K_PARKING, EV_OFFLINE: K_OFFLINE}
# tipo do alarme -> (título do aviso, função dona do alarme)
KIND_INFO = {
    K_FACE: ("Reconhecimento facial", "faces"),
    K_PLATE: ("Placa", "plates"),
    K_PERIMETER: ("Perímetro", "perimeter"),
    K_PARKING: ("Estacionamento", "parking"),
    K_OFFLINE: ("Dispositivo offline", "events"),
    K_OTHER: ("Evento", "events"),
}
# Só estes piscam a janela da câmera (offline e outros: só som e aviso)
TILE_KINDS = frozenset({K_FACE, K_PLATE, K_PERIMETER, K_PARKING})
# Liga/desliga da câmera (coluna do Channel) -> tipo de alarme que ele gera
FEATURE_KINDS = {"face_enabled": K_FACE, "plate_enabled": K_PLATE,
                 "perimeter_enabled": K_PERIMETER}


def kind_of_event(event_kind: str | None) -> str:
    return EVENT_KINDS.get(event_kind or "", K_OTHER)


def kind_title(kind: str) -> str:
    return KIND_INFO.get(kind, KIND_INFO[K_OTHER])[0]


def kind_page(kind: str) -> str:
    """Chave da função (catálogo) onde o alarme deste tipo aparece."""
    return KIND_INFO.get(kind, KIND_INFO[K_OTHER])[1]


class AlarmBus(QObject):
    alarm_raised = Signal(int)      # canal
    alarm_cleared = Signal(int)     # canal (não sobrou alarme nele)
    raised = Signal(int, str)       # canal, tipo
    cleared = Signal(int, str)      # canal, tipo (o operador clicou na janela)
    sound_changed = Signal(bool)    # som tocando ou não

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active: dict[int, set[str]] = {}
        self._sound = False

    def raise_alarm(self, channel_id: int | None, priority: str, kind: str = K_OTHER) -> None:
        if channel_id:
            ch = int(channel_id)
            self._active.setdefault(ch, set()).add(kind)
            self.raised.emit(ch, kind)
            self.alarm_raised.emit(ch)
        if not self._sound and sound.sound_allowed(priority) and sound.start_loop():
            self._sound = True
            self.sound_changed.emit(True)

    def acknowledge(self, channel_id: int, kinds=None) -> None:
        """Para de piscar o canal (só os tipos dados; None = todos)."""
        current = self._active.get(channel_id)
        if not current:
            return
        gone = set(current) if kinds is None else current & set(kinds)
        if not gone:
            return
        current -= gone
        if not current:
            del self._active[channel_id]
        for k in sorted(gone):
            self.cleared.emit(channel_id, k)
        if not current:
            self.alarm_cleared.emit(channel_id)

    def acknowledge_kind(self, kind: str) -> None:
        for ch in [c for c, ks in self._active.items() if kind in ks]:
            self.acknowledge(ch, {kind})

    def feature_off(self, channel_id: int, attr: str) -> None:
        """A função foi desligada na câmera: o alarme dela para (e o som, se não sobrou nenhum)."""
        kind = FEATURE_KINDS.get(attr)
        if kind is not None and self.is_active(channel_id, {kind}):
            self.acknowledge(channel_id, {kind})
            if not self._active:
                self.silence()

    def silence(self) -> None:
        if self._sound:
            self._sound = False
            sound.stop_loop()
            self.sound_changed.emit(False)

    def active_channels(self, kinds=None) -> set[int]:
        if kinds is None:
            return set(self._active)
        wanted = set(kinds)
        return {c for c, ks in self._active.items() if ks & wanted}

    def kinds_of(self, channel_id: int) -> set[str]:
        return set(self._active.get(channel_id, ()))

    def is_active(self, channel_id: int | None, kinds) -> bool:
        return bool(channel_id) and bool(self._active.get(channel_id, set()) & set(kinds))

    def sound_on(self) -> bool:
        return self._sound

    def reset(self) -> None:
        """Desliga o som e para todas as piscadas (usado nos testes)."""
        self.silence()
        for ch in list(self._active):
            self.acknowledge(ch)


_bus: AlarmBus | None = None


def alarm_bus() -> AlarmBus:
    global _bus
    if _bus is None:
        _bus = AlarmBus()
    return _bus
