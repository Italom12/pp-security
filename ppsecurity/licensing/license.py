"""Licenças: arquivos assinados (Ed25519) que liberam câmeras e inteligências neste computador.

Licenças são vitalícias e se somam: cada arquivo .ppslic instalado acrescenta quantidades.
Sem nenhuma licença válida o programa roda em modo de demonstração.
"""
import json
import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from sqlalchemy import func, select

from .. import config
from . import ed25519
from .machine import machine_code

try:  # gerado pelo empacotar\pp_security.spec; "gerar_exe.bat sem_licenca" libera tudo
    from ppsec_edicao import SEM_LICENCA
except ImportError:
    SEM_LICENCA = False

# Só a chave pública fica no programa; a privada fica com o fornecedor.
PUBLIC_KEY_HEX = "a99bcddb9f9aaf5b97485b6dd524eecaac1dffa1f8f56d9f010dd577697c1212"
PRODUCT = "PP Security"
EXTENSION = ".ppslic"


@dataclass(frozen=True)
class Limits:
    cameras: int
    face: int
    plate: int
    perimeter: int
    demo: bool = False


DEMO = Limits(cameras=4, face=1, plate=1, perimeter=1, demo=True)
FREE = Limits(cameras=9999, face=9999, plate=9999, perimeter=9999)


@dataclass(frozen=True)
class License:
    id: str
    customer: str
    machine_code: str
    issued: str
    cameras: int
    face: int
    plate: int
    perimeter: int
    note: str = ""
    path: str = ""


# flag do canal -> (campo em Limits, descrição usada nas mensagens)
FEATURES = {
    "face_enabled": ("face", "reconhecimento facial"),
    "plate_enabled": ("plate", "leitura de placas"),
    "perimeter_enabled": ("perimeter", "perímetro (linha virtual e intrusão)"),
}


def license_dir() -> Path:
    return config.DATA_DIR / "licencas"


@lru_cache(maxsize=1)
def current_machine() -> str:
    return machine_code()


def _norm_code(code: str) -> str:
    return str(code).strip().upper()


def canonical(payload: dict) -> bytes:
    """Bytes exatos que são assinados (ordem das chaves fixa)."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def sign_payload(payload: dict, secret: bytes) -> dict:
    """Monta o conteúdo do arquivo .ppslic (usado pela ferramenta do fornecedor)."""
    return {"payload": payload, "signature": ed25519.sign(secret, canonical(payload)).hex()}


def parse(data, machine: str | None = None, public_key_hex: str | None = None) -> License:
    """Valida o conteúdo de um arquivo de licença. Erros saem como ValueError em português."""
    bad = ValueError("O arquivo não é uma licença do PP Security válida. "
                     "Confira se escolheu o arquivo .ppslic enviado pelo fornecedor.")
    try:
        if isinstance(data, bytes):
            data = data.decode("utf-8-sig")
        doc = json.loads(data)
        payload = doc["payload"]
        signature = bytes.fromhex(doc["signature"])
        if not isinstance(payload, dict):
            raise bad
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise bad from None
    public = bytes.fromhex(public_key_hex or PUBLIC_KEY_HEX)
    if not ed25519.verify(public, canonical(payload), signature):
        raise ValueError("A assinatura desta licença não confere. O arquivo foi alterado ou não "
                         "foi emitido pelo fornecedor. Peça um novo arquivo de licença.")
    try:
        lic = License(
            id=str(payload["license_id"]),
            customer=str(payload.get("customer", "")),
            machine_code=_norm_code(payload["machine_code"]),
            issued=str(payload.get("issued", "")),
            cameras=max(0, int(payload.get("cameras", 0))),
            face=max(0, int(payload.get("face", 0))),
            plate=max(0, int(payload.get("plate", 0))),
            perimeter=max(0, int(payload.get("perimeter", 0))),
            note=str(payload.get("note", "")),
        )
    except (KeyError, TypeError, ValueError):
        raise bad from None
    if payload.get("product", PRODUCT) != PRODUCT:
        raise bad
    here = _norm_code(machine or current_machine())
    if lic.machine_code != here:
        raise ValueError(f"Esta licença foi emitida para outro computador (código "
                         f"{lic.machine_code}). O código deste computador é {here}. "
                         f"Envie este código ao fornecedor para receber a licença correta.")
    return lic


def load(path) -> License:
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise ValueError(f"Não foi possível ler o arquivo de licença: {e}") from None
    lic = parse(raw)
    return License(**{**lic.__dict__, "path": str(path)})


_cache: tuple[tuple, list[License]] | None = None


def installed() -> list[License]:
    """Licenças válidas para este computador. A mesma licença copiada duas vezes conta uma vez."""
    global _cache
    folder = license_dir()
    files = sorted(folder.glob(f"*{EXTENSION}")) if folder.is_dir() else []
    key = tuple((str(f), f.stat().st_mtime_ns) for f in files) + (current_machine(),)
    if _cache is not None and _cache[0] == key:
        return list(_cache[1])
    found: dict[str, License] = {}
    for f in files:
        try:
            lic = load(f)
        except ValueError:
            continue  # arquivo inválido ou de outro computador: ignorado
        found.setdefault(lic.id, lic)
    result = sorted(found.values(), key=lambda x: (x.issued, x.id))
    _cache = (key, result)
    return list(result)


def limits() -> Limits:
    if SEM_LICENCA:
        return FREE
    lics = installed()
    if not lics:
        return DEMO
    return Limits(cameras=sum(x.cameras for x in lics), face=sum(x.face for x in lics),
                  plate=sum(x.plate for x in lics), perimeter=sum(x.perimeter for x in lics))


def usage() -> Limits:
    from ..core.db import Channel, session
    s = session()

    def count(*where) -> int:
        return s.scalar(select(func.count(Channel.id)).where(*where)) or 0

    return Limits(cameras=count(),
                  face=count(Channel.face_enabled.is_(True)),
                  plate=count(Channel.plate_enabled.is_(True)),
                  perimeter=count(Channel.perimeter_enabled.is_(True)))


def customer_name() -> str:
    names = []
    for lic in installed():
        if lic.customer and lic.customer not in names:
            names.append(lic.customer)
    return ", ".join(names)


def _cameras(n: int) -> str:
    return "1 câmera" if n == 1 else f"{n} câmeras"


def can_enable(feature: str, channel_id) -> tuple[bool, str]:
    from ..core.db import Channel, session
    if feature not in FEATURES:
        return True, ""
    field, label = FEATURES[feature]
    column = getattr(Channel, feature)
    in_use = session().scalar(select(func.count(Channel.id)).where(
        column.is_(True), Channel.id != channel_id)) or 0
    lim = limits()
    allowed = getattr(lim, field)
    if in_use < allowed:
        return True, ""
    who = "O modo de demonstração permite" if lim.demo else "Sua licença permite"
    buy = "adquira uma licença" if lim.demo else "adquira mais licenças"
    if allowed == 0:
        return False, (f"Sua licença não inclui {label}. Para usar, adquira uma licença "
                       f"com este recurso.")
    if allowed == 1:
        used = "ela já está em uso"
    else:
        used = f"as {allowed} já estão em uso"
    return False, (f"{who} {_cameras(allowed)} com {label} e {used}. "
                   f"Desligue em outra câmera ou {buy}.")


def can_add_channels(n: int) -> tuple[bool, str]:
    if n <= 0:
        return True, ""
    lim = limits()
    used = usage().cameras
    if used + n <= lim.cameras:
        return True, ""
    who = "O modo de demonstração permite" if lim.demo else "Sua licença permite"
    buy = "adquira uma licença" if lim.demo else "adquira mais licenças"
    free = max(0, lim.cameras - used)
    rest = "não sobra nenhuma" if free == 0 else (
        "sobra 1" if free == 1 else f"sobram {free}")
    return False, (f"{who} {_cameras(lim.cameras)} e {used} já estão cadastradas, então "
                   f"{rest}. Para adicionar {_cameras(n)}, exclua câmeras que não usa "
                   f"ou {buy}.")


def install(path) -> License:
    """Valida e copia o arquivo para a pasta de licenças. ValueError com mensagem clara se falhar."""
    lic = load(path)
    if any(x.id == lic.id for x in installed()):
        raise ValueError(f"A licença {lic.id} já está instalada neste computador.")
    folder = license_dir()
    folder.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(c for c in lic.id if c.isalnum() or c in "-_") or "sem_id"
    target = folder / f"licenca_{safe_id}{EXTENSION}"
    try:
        shutil.copyfile(path, target)
    except OSError as e:
        raise ValueError(f"Não foi possível copiar a licença para {folder}: {e}") from None
    return License(**{**lic.__dict__, "path": str(target)})
