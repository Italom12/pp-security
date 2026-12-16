"""Gera as "pontes" (ppuser.dll, ppkernel.dll, ppd12.dll...) que deixam o Qt 6 abrir no
Windows 10 antigo (1511).

O Qt 6 importa funções que só existem a partir do Windows 10 1607/1703/1709 (GetDpiForWindow,
SetThreadDescription, D3D12SerializeVersionedRootSignature, UiaRaiseNotificationEvent...). No 1511
o Windows recusa carregar o Qt ("procedimento não encontrado"). Cada ponte exporta TODAS as funções
de uma DLL do Windows (lista em ponte_config.py): cada uma pula para a função verdadeira; se ela
não existir, usa um equivalente antigo (fallbacks.c) ou devolve 0. O aplicar_ponte.py troca o nome
da DLL do Windows pelo da ponte nas importações do Qt.

Uso (precisa do Zig: pip install ziglang):
    python empacotar\\ponte\\gerar_ponte.py <python-com-ziglang>
As DLLs geradas ficam guardadas em empacotar\\ponte.
"""
import ctypes
import os
import subprocess
import sys
from pathlib import Path

import pefile

HERE = Path(__file__).resolve().parent
SYSTEM = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"

sys.path.insert(0, str(HERE))
from ponte_config import BRIDGES, FALLBACKS, ORDINALS  # noqa: E402


def exports(dll: str) -> list[str]:
    pe = pefile.PE(str(SYSTEM / f"{dll}.dll"), fast_load=True)
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]])
    names = sorted({e.name.decode() for e in pe.DIRECTORY_ENTRY_EXPORT.symbols if e.name})
    pe.close()
    return [n for n in names if n.isidentifier()]


def generate(dll: str) -> Path:
    names = exports(dll)
    fb = set(FALLBACKS.get(dll, []))
    for n in fb:  # garante as funções novas mesmo se este Windows não tiver alguma
        if n not in names:
            names.append(n)
    names.sort()
    out, anchor = BRIDGES[dll]
    c = [f"/* Gerado por gerar_ponte.py: ponte para {dll}.dll. Não editar à mão. */",
         "#include <windows.h>", '#include "fallbacks.h"', ""]
    for n in names:
        c.append(f"void *ptr_{n};")
        c.append(f'__asm__(".text\\n.globl stub_{n}\\nstub_{n}:\\n jmp *ptr_{n}(%rip)\\n");')
    ordinals = ORDINALS.get(dll, [])
    for o in ordinals:  # funções que o Qt pede pelo número
        c.append(f"void *ptr_ord_{o};")
        c.append(f'__asm__(".text\\n.globl stub_ord_{o}\\nstub_ord_{o}:\\n jmp *ptr_ord_{o}(%rip)\\n");')
    c.append("")
    c.append("static const WORD ORDS[] = {" + ", ".join(str(o) for o in ordinals or [0]) + "};")
    c.append("static void **const ORD_PTRS[] = {"
             + ", ".join(f"&ptr_ord_{o}" for o in ordinals or []) + ("" if ordinals else "0") + "};")
    c.append("static const char *const NAMES[] = {")
    c += [f'    "{n}",' for n in names]
    c.append("};")
    c.append("static void **const PTRS[] = {")
    c += [f"    &ptr_{n}," for n in names]
    c.append("};")
    c.append("static void *const FALLBACK[] = {")
    c += [f"    (void *)fb_{n}," if n in fb else "    0," for n in names]
    c.append("};")
    c.append(f"""
BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID reserved)
{{
    (void)inst; (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {{
        HMODULE real = GetModuleHandleA("{dll}.dll");
        int simulate = ponte_simulate_old_windows();
        for (unsigned i = 0; i < sizeof(NAMES) / sizeof(NAMES[0]); i++) {{
            void *p = real ? (void *)GetProcAddress(real, NAMES[i]) : 0;
            if (FALLBACK[i] && (!p || simulate))
                p = FALLBACK[i];
            *PTRS[i] = p ? p : (void *)ponte_missing;
        }}
        for (unsigned i = 0; i < {len(ordinals)}; i++) {{
            void *p = real ? (void *)GetProcAddress(real, (LPCSTR)(ULONG_PTR)ORDS[i]) : 0;
            *ORD_PTRS[i] = p ? p : (void *)ponte_missing;
        }}
    }}
    return TRUE;
}}
""")
    if anchor:  # usa uma função antiga da DLL real: o Windows a carrega antes da ponte
        c.append(f"extern void *__imp_{anchor};")
        c.append(f"void *volatile ponte_anchor = &__imp_{anchor};")
    src = HERE / f"{out}.c"
    src.write_text("\n".join(c), encoding="utf-8")
    deff = HERE / f"{out}.def"
    deff.write_text(f"LIBRARY {out}.dll\nEXPORTS\n" + "".join(f"    {n} = stub_{n}\n" for n in names)
                    + "".join(f"    ord_{o} = stub_ord_{o} @{o} NONAME\n" for o in ordinals),
                    encoding="utf-8")
    return src


def main() -> None:
    zig_python = sys.argv[1] if len(sys.argv) > 1 else sys.executable
    for dll in BRIDGES:
        src = generate(dll)
        out = BRIDGES[dll][0]
        cmd = [zig_python, "-m", "ziglang", "cc", "-target", "x86_64-windows-gnu", "-shared", "-O2",
               "-o", str(HERE / f"{out}.dll"), str(src), str(HERE / "fallbacks.c"),
               str(HERE / f"{out}.def"), "-luser32", "-lgdi32", "-lkernel32", f"-l{dll}"]
        print(" ".join(cmd))
        subprocess.run(cmd, check=True, cwd=HERE)
        for junk in (HERE / f"{out}.lib", HERE / f"{out}.pdb"):
            junk.unlink(missing_ok=True)
        ctypes.WinDLL(str(HERE / f"{out}.dll"))  # carrega para conferir
        print("OK", out + ".dll")


if __name__ == "__main__":
    main()
