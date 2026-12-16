"""Ferramenta do fornecedor: gera um arquivo de licença assinado para um cliente.

Uso (na pasta do projeto):
    python tools/gerar_licenca.py --cliente "Loja X" --codigo A1B2C-3D4E5-F6A7B-8C9D0 \
        --cameras 60 --facial 2 --placas 2 --perimetro 0

A chave privada fica fora do projeto, em
%USERPROFILE%\\PP Security - chaves de licenca\\chave_privada.txt
"""
import argparse
import datetime
import json
import os
import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ppsecurity.licensing import ed25519  # noqa: E402
from ppsecurity.licensing.license import PRODUCT, PUBLIC_KEY_HEX, sign_payload  # noqa: E402

DEFAULT_KEY = Path(os.environ.get("USERPROFILE", str(Path.home()))) / \
    "PP Security - chaves de licenca" / "chave_privada.txt"
CODE_RE = re.compile(r"^[0-9A-F]{5}(-[0-9A-F]{5}){3}$")


def build(customer: str, code: str, cameras: int, face: int, plate: int, perimeter: int,
          note: str, secret: bytes, license_id: str | None = None,
          issued: str | None = None) -> dict:
    payload = {
        "product": PRODUCT,
        "license_id": license_id or uuid.uuid4().hex[:12].upper(),
        "customer": customer,
        "machine_code": code.strip().upper(),
        "issued": issued or datetime.date.today().isoformat(),
        "cameras": cameras,
        "face": face,
        "plate": plate,
        "perimeter": perimeter,
        "note": note,
    }
    return sign_payload(payload, secret)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Gera uma licença do PP Security.")
    ap.add_argument("--cliente", required=True, help="nome do cliente")
    ap.add_argument("--codigo", required=True, help="código do computador (tela Licença)")
    ap.add_argument("--cameras", type=int, default=0, help="câmeras (canais) liberadas")
    ap.add_argument("--facial", type=int, default=0, help="câmeras com reconhecimento facial")
    ap.add_argument("--placas", type=int, default=0, help="câmeras com leitura de placas")
    ap.add_argument("--perimetro", type=int, default=0, help="canais com perímetro")
    ap.add_argument("--obs", default="", help="observação livre (ex.: número do pedido)")
    ap.add_argument("--chave", default=str(DEFAULT_KEY), help="arquivo da chave privada")
    ap.add_argument("--saida", default=".", help="pasta onde salvar o arquivo .ppslic")
    args = ap.parse_args(argv)

    code = args.codigo.strip().upper()
    if not CODE_RE.match(code):
        ap.error("código do computador inválido; formato esperado XXXXX-XXXXX-XXXXX-XXXXX")
    if min(args.cameras, args.facial, args.placas, args.perimetro) < 0:
        ap.error("as quantidades não podem ser negativas")
    try:
        secret = bytes.fromhex(Path(args.chave).read_text(encoding="utf-8").strip())
    except (OSError, ValueError) as e:
        ap.error(f"não foi possível ler a chave privada em {args.chave}: {e}")
    if ed25519.public_key(secret).hex() != PUBLIC_KEY_HEX:
        print("Aviso: esta chave privada não corresponde à chave pública embutida no "
              "programa; a licença será recusada.", file=sys.stderr)

    doc = build(args.cliente, code, args.cameras, args.facial, args.placas, args.perimetro,
                args.obs, secret)
    out_dir = Path(args.saida)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"licenca_{doc['payload']['license_id']}.ppslic"
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Licença gerada: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
