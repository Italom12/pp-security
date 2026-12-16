"""Liga a ponte (ppuser.dll/ppkernel.dll) nos arquivos do Qt do programa gerado.

Troca, nas importações de cada DLL/.pyd do PySide6, o nome de cada DLL do Windows listada em
ponte_config.py pelo da ponte (USER32.dll -> ppuser.dll...; mesmo tamanho, troca no lugar) e
copia as pontes para junto.
Assim o Qt 6 abre no Windows 10 1511 (ver gerar_ponte.py).
Uso: python empacotar\\ponte\\aplicar_ponte.py "empacotar\\dist\\PP Security\\_internal"
"""
import shutil
import sys
from pathlib import Path

import pefile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ponte_config import BRIDGES as _CONFIG  # noqa: E402

SWAP = {f"{dll}.dll".encode(): f"{bridge}.dll".encode() for dll, (bridge, _) in _CONFIG.items()}
BRIDGES = tuple(f"{bridge}.dll" for bridge, _ in _CONFIG.values())


_EXPORTS: dict[bytes, tuple[set, set]] = {}


def bridge_exports(name: bytes) -> tuple[set, set]:
    """(nomes, números) que a ponte exporta."""
    if name not in _EXPORTS:
        pe = pefile.PE(str(HERE / name.decode()), fast_load=True)
        pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]])
        syms = pe.DIRECTORY_ENTRY_EXPORT.symbols
        _EXPORTS[name] = ({s.name for s in syms if s.name}, {s.ordinal for s in syms})
        pe.close()
    return _EXPORTS[name]


def patch_file(path: Path) -> int:
    pe = pefile.PE(str(path), fast_load=True)
    pe.parse_data_directories(directories=[
        pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
        pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
    spots = []
    for entry in (getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])
                  + getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", [])):
        new = SWAP.get(entry.dll.lower())
        bridge = new or (entry.dll.lower() if entry.dll.lower().decode() in BRIDGES else None)
        if bridge is not None:  # tudo o que o Qt pede precisa existir na ponte
            names, ords = bridge_exports(bridge)
            for imp in entry.imports:
                if imp.import_by_ordinal and imp.ordinal not in ords:
                    sys.exit(f"ERRO: {path.name} pede {entry.dll.decode()} número {imp.ordinal}; "
                             "acrescente em ORDINALS (ponte_config.py) e rode gerar_ponte.py.")
                if imp.name and imp.name not in names:
                    sys.exit(f"ERRO: {path.name} pede {entry.dll.decode()}!{imp.name.decode()}, "
                             "que a ponte não exporta; rode gerar_ponte.py de novo.")
        if new is not None:
            rva = entry.struct.szName if hasattr(entry.struct, "szName") else entry.struct.Name
            spots.append((pe.get_offset_from_rva(rva), entry.dll, new))
    pe.close()
    if not spots:
        return 0
    data = bytearray(path.read_bytes())
    for offset, old, new in spots:
        assert bytes(data[offset:offset + len(old)]) == old and len(old) == len(new), path
        data[offset:offset + len(new)] = new
    path.write_bytes(bytes(data))
    return len(spots)


def main(internal: Path) -> None:
    qt = internal / "PySide6"
    files = [p for p in qt.rglob("*") if p.suffix.lower() in (".dll", ".pyd")
             and p.name.lower() not in BRIDGES]
    changed = sum(1 for p in files if patch_file(p))
    for name in BRIDGES:  # junto do Qt e na raiz (plugins acham pelo módulo já carregado)
        shutil.copy2(HERE / name, qt / name)
        shutil.copy2(HERE / name, internal / name)
    print(f"Ponte para Windows 10 antigo aplicada em {changed} arquivo(s) do Qt.")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
