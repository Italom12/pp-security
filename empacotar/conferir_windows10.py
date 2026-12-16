"""Confere se o programa gerado abre em qualquer Windows 10/11 (desde a versão 1507).

Lê as DLLs que cada arquivo do pacote importa e falha se alguma não vier no pacote nem existir
no Windows 10 original. Foi assim que o Qt 6.10+ quebrou: passou a exigir o icuuc.dll, que só
existe a partir do Windows 10 1703.
Uso: python empacotar\\conferir_windows10.py "empacotar\\dist\\PP Security"
"""
import os
import sys

import pefile

# DLLs presentes em qualquer Windows 10 (1507+) e 11, 64 bits.
WINDOWS10 = {
    "advapi32.dll", "authz.dll", "avicap32.dll", "avrt.dll", "bcrypt.dll", "comctl32.dll",
    "comdlg32.dll", "crypt32.dll", "d2d1.dll", "d3d11.dll", "d3d12.dll", "d3d9.dll", "dbghelp.dll",
    "dnsapi.dll", "dwmapi.dll", "dwrite.dll", "dxgi.dll", "gdi32.dll", "imagehlp.dll", "imm32.dll",
    "iphlpapi.dll", "kernel32.dll", "mpr.dll", "mscms.dll", "msimg32.dll", "msvcrt.dll",
    "ncrypt.dll", "netapi32.dll", "ntdll.dll", "ole32.dll", "oleaut32.dll", "opengl32.dll",
    "propsys.dll", "rpcrt4.dll", "secur32.dll", "setupapi.dll", "shell32.dll", "shlwapi.dll",
    "uiautomationcore.dll", "user32.dll", "userenv.dll", "uxtheme.dll", "version.dll",
    "winhttp.dll", "winmm.dll", "ws2_32.dll", "wtsapi32.dll", "wininet.dll", "normaliz.dll",
    "psapi.dll", "powrprof.dll", "cfgmgr32.dll", "hid.dll", "dinput8.dll", "xinput1_4.dll",
    "glu32.dll", "winspool.drv", "ntmarta.dll", "wldap32.dll", "dxva2.dll", "evr.dll",
    "shcore.dll", "dcomp.dll", "windowscodecs.dll", "credui.dll", "cryptbase.dll",
    "bcryptprimitives.dll", "mswsock.dll", "wintrust.dll", "netutils.dll", "srvcli.dll",
}
# Recursos de mídia: existem no Windows comum; nas edições N/KN só com o Media Feature Pack
# (o programa avisa ao abrir).
MEDIA = {"mf.dll", "mfplat.dll", "mfreadwrite.dll", "mfuuid.dll", "mfcore.dll"}
# Conjuntos de API do Windows 10 1507 (api-ms-win-crt-* vêm com o Windows 10).
API_SETS = (
    "api-ms-win-crt-", "api-ms-win-core-path-l1-1-0", "api-ms-win-core-synch-l1-2-0",
    "api-ms-win-core-winrt-l1-1-0", "api-ms-win-core-winrt-error-l1-1-", "api-ms-win-core-winrt-string-l1-1-0",
    "api-ms-win-shcore-scaling-l1-1-", "api-ms-win-core-",
)


def system_ok(name: str) -> bool:
    return name in WINDOWS10 or name in MEDIA or name.startswith(API_SETS)


def check(folder: str) -> list[str]:
    local, files = set(), []
    for root, _, names in os.walk(folder):
        for n in names:
            if n.lower().endswith((".dll", ".pyd", ".exe")):
                local.add(n.lower())
                files.append(os.path.join(root, n))
    problems = []
    for path in files:
        try:
            pe = pefile.PE(path, fast_load=True)
            pe.parse_data_directories(directories=[
                pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
        except pefile.PEFormatError:
            continue
        for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", []):
            dll = entry.dll.decode(errors="replace").lower()
            if dll not in local and not system_ok(dll):
                problems.append(f"{os.path.relpath(path, folder)} precisa de {dll}")
        pe.close()
    return problems


if __name__ == "__main__":
    problems = check(sys.argv[1])
    if problems:
        print("ERRO: o pacote não abriria em todos os Windows 10/11:")
        for p in problems:
            print("  -", p)
        sys.exit(1)
    print("OK: o pacote abre em qualquer Windows 10/11 64 bits.")
