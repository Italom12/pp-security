"""Descobre qual DLL falta quando o Qt não carrega ("DLL load failed ... módulo especificado").

Segue as importações de cada arquivo a partir do QtGui/QtWidgets, como o Windows faz ao carregar,
e devolve as DLLs que não estão no pacote nem no Windows deste computador.
"""
import ctypes
import os

import pefile


def _imports(path: str) -> list[tuple[str, list[str]]]:
    """(DLL, funções importadas por nome) de cada importação do arquivo."""
    pe = pefile.PE(path, fast_load=True)
    try:
        pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
        return [(e.dll.decode(errors="replace"), [i.name.decode() for i in e.imports if i.name])
                for e in getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])]
    finally:
        pe.close()


def _system_dll(name: str):
    try:
        return ctypes.WinDLL(name)
    except OSError:
        return None


def _missing_functions(dll, funcs: list[str]) -> list[str]:
    get = ctypes.windll.kernel32.GetProcAddress
    get.restype = ctypes.c_void_p
    get.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    return [f for f in funcs if not get(dll._handle, f.encode())]


ROOTS = ("PySide6/QtGui.pyd", "PySide6/QtWidgets.pyd", "cv2/cv2.pyd",
         "onnxruntime/capi/onnxruntime_pybind11_state.pyd")


def missing_dlls(internal: str, roots=ROOTS) -> list[str]:
    """Lista "arquivo precisa de X.dll" (ou "X.dll!Função") para o que falta no Windows."""
    local: dict[str, str] = {}
    for folder, _, names in os.walk(internal):
        for n in names:
            if n.lower().endswith((".dll", ".pyd")):
                local.setdefault(n.lower(), os.path.join(folder, n))
    problems, seen = [], set()
    todo = [os.path.join(internal, r) for r in roots]
    while todo:
        path = todo.pop()
        if path.lower() in seen or not os.path.exists(path):
            continue
        seen.add(path.lower())
        here = os.path.dirname(path)
        for name, funcs in _imports(path):
            beside = os.path.join(here, name)
            if os.path.exists(beside):
                todo.append(beside)
            elif name.lower() in local:
                todo.append(local[name.lower()])
            else:
                dll = _system_dll(name)
                if dll is None:
                    problems.append(f"{os.path.basename(path)} precisa de {name}")
                else:
                    for f in _missing_functions(dll, funcs):
                        problems.append(f"{os.path.basename(path)} precisa de {name}!{f}")
    return sorted(set(problems))
