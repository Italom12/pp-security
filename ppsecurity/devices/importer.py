"""Importação da planilha de dispositivos exportada do Defense IA.

O cabeçalho é localizado pelo nome das colunas (com ou sem acento e '*'),
então funciona tanto com o modelo de importação quanto com a exportação.
"""
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook

from ..core.db import KINDS, PROTO_INTELBRAS, PROTO_ONVIF, PROTO_RTSP

DEFAULT_CHANNELS = {"NVR": 16, "DVR": 16, "Câmera IP": 1}

# Coluna da planilha -> campo. A primeira expressão que bater no cabeçalho vence.
_COLUMNS = {
    "name": ["nome do dispositivo", "nome"],
    "host": ["endereco ip/dominio", "endereco ip", "ip/dominio", "dominio", "ip"],
    "port": ["porta do dispositivo", "porta"],
    "protocol": ["protocolo de acesso", "protocolo"],
    "category": ["categoria do dispositivo", "categoria"],
    "type": ["tipo de dispositivo", "tipo"],
    "organization": ["organizacao"],
    "username": ["nome de usuario", "usuario"],
    "password": ["senha"],
    "channels": ["numero de canais", "canais de video", "qtd de canais", "canais"],
}


@dataclass
class DeviceRecord:
    row: int
    name: str
    host: str
    port: int
    protocol: str
    kind: str
    organization: str
    username: str
    password: str
    channels: int
    warnings: list[str] = field(default_factory=list)


def _norm(text) -> str:
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return text.replace("*", "").strip().lower()


def _find_header(ws) -> tuple[int, dict[str, int]] | None:
    for r, row in enumerate(ws.iter_rows(min_row=1, max_row=30, values_only=True), start=1):
        cells = [_norm(v) for v in row]
        if not any("protocolo" in c for c in cells) or not any("porta" in c for c in cells):
            continue
        # Primeiro só nomes exatos, depois por prefixo; assim "nome" não rouba "nome de usuario".
        mapping: dict[str, int] = {}
        used: set[int] = set()
        for exact in (True, False):
            for fld, names in _COLUMNS.items():
                if fld in mapping:
                    continue
                for name in names:
                    idx = next((i for i, c in enumerate(cells) if i not in used
                                and (c == name if exact else c.startswith(name))), None)
                    if idx is not None:
                        mapping[fld] = idx
                        used.add(idx)
                        break
        return r, mapping
    return None


def _kind(category: str, dev_type: str) -> str:
    text = f"{_norm(category)} {_norm(dev_type)}"
    if "nvr" in text or "nvd" in text:
        return "NVR"
    if any(k in text for k in ("dvr", "xvr", "mhdx", "hdcvi")):
        return "DVR"
    return "Câmera IP"


def _protocol(value: str) -> str:
    v = _norm(value)
    if "onvif" in v:
        return PROTO_ONVIF
    if "rtsp" in v:
        return PROTO_RTSP
    return PROTO_INTELBRAS  # "Intelbras", "Dahua", "Privado" ou vazio


def read_devices(path: str | Path) -> list[DeviceRecord]:
    wb = load_workbook(path, read_only=True, data_only=True)
    records: list[DeviceRecord] = []
    try:
        for ws in wb.worksheets:
            found = _find_header(ws)
            if not found:
                continue
            header_row, cols = found
            if "host" not in cols:
                continue

            def cell(row, key, default=""):
                idx = cols.get(key)
                if idx is None or idx >= len(row) or row[idx] is None:
                    return default
                return str(row[idx]).strip()

            for r, row in enumerate(ws.iter_rows(min_row=header_row + 1, values_only=True),
                                    start=header_row + 1):
                host = cell(row, "host")
                if not host:
                    continue
                kind = _kind(cell(row, "category"), cell(row, "type"))
                warnings = []
                try:
                    port = int(float(cell(row, "port", "37777")))
                except ValueError:
                    port = 37777
                    warnings.append("Porta inválida; usando 37777.")
                try:
                    channels = int(float(cell(row, "channels", "0")))
                except ValueError:
                    channels = 0
                if channels <= 0:
                    channels = DEFAULT_CHANNELS[kind]
                    if kind != "Câmera IP":
                        warnings.append(f"Nº de canais não informado; usando {channels}.")
                password = cell(row, "password")
                if not password:
                    warnings.append("Sem senha: informe na próxima etapa.")
                records.append(DeviceRecord(
                    row=r,
                    name=cell(row, "name") or host,
                    host=host,
                    port=port,
                    protocol=_protocol(cell(row, "protocol")),
                    kind=kind if kind in KINDS else "Câmera IP",
                    organization=cell(row, "organization"),
                    username=cell(row, "username"),
                    password=password,
                    channels=channels,
                    warnings=warnings,
                ))
    finally:
        wb.close()
    return records
