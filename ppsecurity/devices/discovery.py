"""Busca de câmeras e NVRs ONVIF na rede local (WS-Discovery)."""
import re
import socket
import uuid
from dataclasses import dataclass
from urllib.parse import urlsplit

_MULTICAST = ("239.255.255.250", 3702)

_PROBE = """<?xml version="1.0" encoding="UTF-8"?>
<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope"
 xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing"
 xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
 xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
 <e:Header>
  <w:MessageID>uuid:{msg_id}</w:MessageID>
  <w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>
  <w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>
 </e:Header>
 <e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body>
</e:Envelope>"""


@dataclass
class FoundDevice:
    ip: str
    port: int
    xaddr: str
    model: str


def discover(timeout: float = 3.0) -> list[FoundDevice]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    sock.settimeout(timeout)
    sock.sendto(_PROBE.format(msg_id=uuid.uuid4()).encode("utf-8"), _MULTICAST)

    found: dict[str, FoundDevice] = {}
    try:
        while True:
            data, (ip, _) = sock.recvfrom(65535)
            text = data.decode("utf-8", errors="ignore")
            xaddrs = re.search(r"<[^>]*XAddrs>([^<]+)<", text)
            xaddr = xaddrs.group(1).split()[0] if xaddrs else f"http://{ip}/onvif/device_service"
            port = urlsplit(xaddr).port or 80
            scopes = re.search(r"<[^>]*Scopes>([^<]+)<", text)
            model = ""
            if scopes:
                m = re.search(r"onvif://www\.onvif\.org/(?:hardware|name)/(\S+)", scopes.group(1))
                model = m.group(1) if m else ""
            found[ip] = FoundDevice(ip=ip, port=port, xaddr=xaddr, model=model)
    except socket.timeout:
        pass
    finally:
        sock.close()
    return sorted(found.values(), key=lambda d: tuple(int(p) for p in d.ip.split(".")))
