import re
from urllib.parse import quote, urlsplit, urlunsplit

from ..core.db import (
    PROTO_FILE, PROTO_INTELBRAS, PROTO_ONVIF, PROTO_RTSP, PROTO_WEBCAM, Channel,
)


def with_credentials(url: str, username: str, password: str) -> str:
    """Insere usuário/senha numa URL rtsp:// que ainda não os tenha."""
    if not username:
        return url
    parts = urlsplit(url)
    if "@" in parts.netloc:
        return url
    netloc = f"{quote(username, safe='')}:{quote(password, safe='')}@{parts.netloc}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


# Fluxo secundário a partir do endereço do principal, nos padrões conhecidos. Sem isso o mosaico
# abria o principal: 36 câmeras em 1080p deixavam o i7-8700 em ~60% sem nenhuma IA (14/11/2026).
_SUB_PATTERNS = [
    (re.compile(r"([?&]subtype=)0\b", re.I), r"\g<1>1"),                    # Intelbras/Dahua
    (re.compile(r"(/Streaming/Channels/\d+?)01\b", re.I), r"\g<1>02"),     # Hikvision
    (re.compile(r"(/h26[45]/ch\d+/)main\b", re.I), r"\g<1>sub"),           # Hikvision antigo
]


def guess_sub_url(url: str) -> str:
    """O endereço do fluxo secundário, ou "" se o padrão do principal não for conhecido."""
    for pattern, repl in _SUB_PATTERNS:
        sub, n = pattern.subn(repl, url or "", count=1)
        if n:
            return sub
    return ""


def stream_source(channel: Channel, sub: bool = False) -> str | int:
    """Endereço que o leitor de vídeo deve abrir para o canal.

    Devolve um int para webcam (índice do DirectShow) e uma string nos demais casos.
    """
    dev = channel.device
    custom = channel.main_url
    if sub:
        custom = channel.sub_url or guess_sub_url(channel.main_url) or channel.main_url
    if dev.protocol == PROTO_RTSP and not custom:
        custom = (guess_sub_url(dev.host) or dev.host) if sub else dev.host
    if custom:
        return with_credentials(custom, dev.username, dev.password)

    if dev.protocol == PROTO_INTELBRAS:
        # Padrão RTSP dos equipamentos Intelbras/Dahua (NVR, DVR e câmeras IP).
        return with_credentials(
            f"rtsp://{dev.host}:{dev.rtsp_port}/cam/realmonitor"
            f"?channel={channel.number}&subtype={1 if sub else 0}",
            dev.username, dev.password,
        )
    if dev.protocol == PROTO_RTSP:
        return with_credentials(dev.host, dev.username, dev.password)
    if dev.protocol == PROTO_FILE:
        return dev.host
    if dev.protocol == PROTO_WEBCAM:
        try:
            return int(dev.host or 0)
        except ValueError:
            return 0
    if dev.protocol == PROTO_ONVIF:
        raise ValueError(
            f"O canal '{channel.name}' ainda não tem endereço de vídeo. "
            "Use 'Atualizar canais (ONVIF)' na tela de dispositivos."
        )
    raise ValueError(f"Protocolo desconhecido: {dev.protocol}")


def safe_display(source: str | int) -> str:
    """Endereço sem a senha, para mostrar na tela ou em logs."""
    if isinstance(source, int):
        return f"webcam {source}"
    parts = urlsplit(source)
    if "@" not in parts.netloc:
        return source
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit((parts.scheme, f"***@{host}", parts.path, parts.query, parts.fragment))
