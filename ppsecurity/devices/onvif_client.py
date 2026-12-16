"""Leitura dos canais de vídeo de um dispositivo ONVIF (perfil S)."""
from dataclasses import dataclass


@dataclass
class OnvifChannel:
    name: str
    main_url: str
    sub_url: str


TIMEOUT_S = 8


def fetch_channels(host: str, port: int, username: str, password: str) -> list[OnvifChannel]:
    # Importados aqui para não pesar a abertura do programa.
    from onvif import ONVIFCamera
    from zeep.transports import Transport

    # Sem isso o zeep espera até 300 s por um aparelho que não responde.
    transport = Transport(timeout=TIMEOUT_S, operation_timeout=TIMEOUT_S)
    try:
        cam = ONVIFCamera(host, port, username, password, transport=transport)
    except TypeError:  # versão do onvif-zeep sem o parâmetro transport
        cam = ONVIFCamera(host, port, username, password)
    media = cam.create_media_service()
    profiles = media.GetProfiles()

    # Cada fonte de vídeo (canal) costuma ter 2+ perfis: o 1º é o principal, o 2º o secundário.
    by_source: dict[str, list[str]] = {}
    for profile in profiles:
        vsc = getattr(profile, "VideoSourceConfiguration", None)
        source = getattr(vsc, "SourceToken", None) or profile.token
        uri = media.GetStreamUri({
            "StreamSetup": {"Stream": "RTP-Unicast", "Transport": {"Protocol": "RTSP"}},
            "ProfileToken": profile.token,
        }).Uri
        by_source.setdefault(source, []).append(uri)

    channels = []
    for i, uris in enumerate(by_source.values(), start=1):
        channels.append(OnvifChannel(
            name=f"Canal {i}",
            main_url=uris[0],
            sub_url=uris[1] if len(uris) > 1 else "",
        ))
    return channels
