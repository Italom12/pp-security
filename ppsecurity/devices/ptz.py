"""Controle PTZ (mover, zoom, posições salvas) por ONVIF.

Câmeras e NVRs Intelbras/Dahua também respondem ONVIF (normalmente na porta 80), então o
mesmo código serve para todos. As chamadas são feitas fora da thread da interface.
"""
import threading
from dataclasses import dataclass

from .onvif_client import TIMEOUT_S

_cache_lock = threading.Lock()
_cache: dict[tuple, "PtzClient"] = {}


@dataclass(frozen=True)
class PtzTarget:
    host: str
    port: int
    username: str
    password: str
    channel_index: int  # 0 = primeiro canal do aparelho


class PtzClient:
    def __init__(self, t: PtzTarget):
        from onvif import ONVIFCamera
        from zeep.transports import Transport
        try:
            cam = ONVIFCamera(t.host, t.port, t.username, t.password,
                              transport=Transport(timeout=TIMEOUT_S, operation_timeout=TIMEOUT_S))
        except TypeError:
            cam = ONVIFCamera(t.host, t.port, t.username, t.password)
        media = cam.create_media_service()
        self.ptz = cam.create_ptz_service()
        # Um perfil por fonte de vídeo; pega o do canal pedido.
        seen, tokens = set(), []
        for p in media.GetProfiles():
            vsc = getattr(p, "VideoSourceConfiguration", None)
            src = getattr(vsc, "SourceToken", None) or p.token
            if src not in seen:
                seen.add(src)
                tokens.append(p.token)
        if not tokens:
            raise RuntimeError("O dispositivo não informou perfis de vídeo.")
        self.token = tokens[min(t.channel_index, len(tokens) - 1)]
        self.lock = threading.Lock()

    def move(self, pan: float, tilt: float, zoom: float) -> None:
        with self.lock:
            req = self.ptz.create_type("ContinuousMove")
            req.ProfileToken = self.token
            req.Velocity = {"PanTilt": {"x": pan, "y": tilt}, "Zoom": {"x": zoom}}
            self.ptz.ContinuousMove(req)

    def stop(self) -> None:
        with self.lock:
            self.ptz.Stop({"ProfileToken": self.token, "PanTilt": True, "Zoom": True})

    def presets(self) -> list[tuple[str, str]]:
        with self.lock:
            items = self.ptz.GetPresets({"ProfileToken": self.token}) or []
        return [(p.token, getattr(p, "Name", None) or f"Posição {p.token}") for p in items]

    def goto(self, preset_token: str) -> None:
        with self.lock:
            self.ptz.GotoPreset({"ProfileToken": self.token, "PresetToken": preset_token})

    def save_preset(self, name: str) -> str:
        with self.lock:
            return self.ptz.SetPreset({"ProfileToken": self.token, "PresetName": name})


def target_for_channel(channel) -> PtzTarget | None:
    """Alvo PTZ de um canal, ou None se o aparelho não falar ONVIF (teste, URL RTSP)."""
    from ..core.db import PROTO_INTELBRAS, PROTO_ONVIF
    dev = channel.device
    if dev.protocol == PROTO_ONVIF:
        port = dev.port
    elif dev.protocol == PROTO_INTELBRAS:
        port = dev.onvif_port or 80
    else:
        return None
    return PtzTarget(dev.host, port, dev.username, dev.password, max(0, channel.number - 1))


def forget(t: PtzTarget) -> None:
    """Descarta a conexão guardada (ex.: depois de um erro) para reconectar na próxima vez."""
    with _cache_lock:
        _cache.pop(t, None)


def client(t: PtzTarget) -> PtzClient:
    with _cache_lock:
        c = _cache.get(t)
    if c is None:
        c = PtzClient(t)  # fora da trava: conectar pode demorar
        with _cache_lock:
            _cache[t] = c
    return c
