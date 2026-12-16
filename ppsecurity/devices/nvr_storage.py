"""Capacidade do HD de um NVR/DVR Intelbras/Dahua, pela API HTTP (CGI) do aparelho.

Só leitura: o programa nunca muda a configuração do NVR.
"""
import urllib.error
import urllib.request

STORAGE_PATH = "/cgi-bin/storageDevice.cgi?action=getDeviceAllInfo"


def parse_storage_info(text: str) -> tuple[float, float] | None:
    """(GB livres, GB totais) somando todos os discos da resposta, ou None se não há disco."""
    total = used = 0.0
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        if not sep:
            continue
        try:
            number = float(value.strip())
        except ValueError:
            continue
        if key.endswith(".TotalBytes"):
            total += number
        elif key.endswith(".UsedBytes"):
            used += number
    if total <= 0:
        return None
    return max(0.0, total - used) / 1024 ** 3, total / 1024 ** 3


def fetch_disk_info(host: str, port: int, username: str, password: str,
                    timeout: float = 4.0) -> tuple[float, float] | None:
    """Consulta o NVR (autenticação Digest). Devolve None se não respondeu ou não tem HD."""
    url = f"http://{host}:{port or 80}{STORAGE_PATH}"
    manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    manager.add_password(None, url, username, password)
    opener = urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(manager),
                                         urllib.request.HTTPBasicAuthHandler(manager))
    try:
        with opener.open(url, timeout=timeout) as resp:
            text = resp.read(200_000).decode("utf-8", errors="ignore")
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return parse_storage_info(text)
