"""Imagem secundária (fluxo extra) das câmeras de um NVR/DVR Intelbras/Dahua, pela API HTTP.

O mosaico com várias janelas abre a imagem secundária; com 36 câmeras quase todo o processador
vai em decodificar esse vídeo. Baixar a resolução e as imagens por segundo dela alivia o PC sem
deixar de ver ao vivo. Pedido do cliente (13/11/2026): mudar todas de uma vez ou por NVR.

Leitura: configManager.cgi?action=getConfig&name=Encode (table.Encode[i].ExtraFormat[0].Video.*,
i = canal - 1). Mudança: configManager.cgi?action=setConfig&Encode[i].ExtraFormat[0].Video.X=...
"""
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

GET_PATH = "/cgi-bin/configManager.cgi?action=getConfig&name=Encode"
SET_PATH = "/cgi-bin/configManager.cgi?action=setConfig&"


@dataclass(frozen=True)
class SubStream:
    width: int
    height: int
    fps: int
    bitrate: int = 0  # kbps

    @property
    def label(self) -> str:
        return f"{self.width}×{self.height}, {self.fps} imagens/s"


# Opções da tela (NTSC, padrão dos equipamentos Intelbras no Brasil).
PRESETS = {
    "Leve (352×240, 10 imagens/s)": SubStream(352, 240, 10, 256),
    "Média (704×480, 15 imagens/s)": SubStream(704, 480, 15, 512),
}

_LINE = re.compile(r"^table\.Encode\[(\d+)\]\.ExtraFormat\[0\]\.Video\.(Width|Height|FPS|BitRate)=(.+)$")


def parse_substreams(text: str) -> dict[int, SubStream]:
    """Canal (1, 2, ...) -> imagem secundária atual, a partir da resposta do getConfig."""
    found: dict[int, dict[str, int]] = {}
    for line in text.splitlines():
        m = _LINE.match(line.strip())
        if not m:
            continue
        try:
            value = int(float(m.group(3).strip()))
        except ValueError:
            continue
        found.setdefault(int(m.group(1)) + 1, {})[m.group(2)] = value
    return {ch: SubStream(v["Width"], v["Height"], v.get("FPS", 0), v.get("BitRate", 0))
            for ch, v in sorted(found.items()) if "Width" in v and "Height" in v}


def set_query(channel: int, sub: SubStream) -> str:
    i = channel - 1
    fields = {"Width": sub.width, "Height": sub.height, "FPS": sub.fps}
    if sub.bitrate:
        fields["BitRate"] = sub.bitrate
    return "&".join(f"Encode[{i}].ExtraFormat[0].Video.{k}={v}" for k, v in fields.items())


def _get(url: str, username: str, password: str, timeout: float) -> str:
    manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    manager.add_password(None, url, username, password)
    opener = urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(manager),
                                         urllib.request.HTTPBasicAuthHandler(manager))
    with opener.open(url, timeout=timeout) as resp:
        return resp.read(2_000_000).decode("utf-8", errors="ignore")


def fetch_substreams(host: str, port: int, username: str, password: str,
                     timeout: float = 6.0) -> dict[int, SubStream]:
    """Lê a imagem secundária de todos os canais. ConnectionError com mensagem se falhar."""
    try:
        return parse_substreams(_get(f"http://{host}:{port or 80}{GET_PATH}", username, password,
                                     timeout))
    except urllib.error.HTTPError as e:
        raise ConnectionError("usuário ou senha recusados" if e.code == 401 else
                              f"o aparelho respondeu erro {e.code}") from None
    except (urllib.error.URLError, OSError, ValueError):
        raise ConnectionError("o aparelho não respondeu") from None


def apply_substream(host: str, port: int, username: str, password: str, channel: int,
                    sub: SubStream, timeout: float = 6.0) -> str:
    """Muda a imagem secundária de um canal. Devolve "" se deu certo, senão o motivo."""
    url = f"http://{host}:{port or 80}{SET_PATH}{set_query(channel, sub)}"
    try:
        text = _get(urllib.parse.quote(url, safe=":/?&=[]."), username, password, timeout)
    except urllib.error.HTTPError as e:
        return "usuário sem permissão" if e.code in (401, 403) else f"erro {e.code}"
    except (urllib.error.URLError, OSError, ValueError):
        return "o aparelho não respondeu"
    return "" if text.strip().upper().startswith("OK") else "a câmera não aceitou essa resolução"
