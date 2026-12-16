"""Quais DLLs do Windows ganham ponte, o nome da ponte e as funções com equivalente antigo.

O nome da ponte tem o MESMO tamanho do nome original: o aplicar_ponte.py troca o nome no lugar,
dentro das importações dos arquivos do Qt.
"""

# DLL do Windows -> (ponte, função antiga que sempre existe, para o Windows carregar a DLL real
# junto com a ponte; None = a ponte já usa essa DLL)
BRIDGES = {
    "user32": ("ppuser", None),
    "kernel32": ("ppkernel", None),
    "gdi32": ("ppi32", None),
    "d3d12": ("ppd12", "D3D12CreateDevice"),
    "uiautomationcore": ("ppautomationcore", "UiaHostProviderFromHwnd"),
    "shell32": ("ppell32", "SHGetFolderPathW"),
    "advapi32": ("ppvapi32", "RegOpenKeyExW"),
    "ole32": ("ppe32", "CoInitializeEx"),
    "dwmapi": ("ppmapi", "DwmIsCompositionEnabled"),
    "uxtheme": ("pptheme", "IsThemeActive"),
}

# Funções novas (depois do Windows 10 1511, build 10586) com equivalente em fallbacks.c.
FALLBACKS = {
    "user32": [
        "GetDpiForWindow", "GetDpiForSystem", "GetSystemDpiForProcess", "GetSystemMetricsForDpi",
        "SystemParametersInfoForDpi", "AdjustWindowRectExForDpi", "EnableNonClientDpiScaling",
        "SetProcessDpiAwarenessContext", "SetThreadDpiAwarenessContext",
        "GetThreadDpiAwarenessContext", "GetWindowDpiAwarenessContext",
        "AreDpiAwarenessContextsEqual", "IsValidDpiAwarenessContext",
        "GetAwarenessFromDpiAwarenessContext", "GetDpiFromDpiAwarenessContext",
        "GetDpiAwarenessContextForProcess", "SetThreadDpiHostingBehavior",
        "LogicalToPhysicalPointForPerMonitorDPI", "PhysicalToLogicalPointForPerMonitorDPI",
    ],
    "kernel32": [
        "SetThreadDescription", "GetThreadDescription", "SetThreadInformation",
        "GetThreadInformation",
    ],
    "d3d12": ["D3D12SerializeVersionedRootSignature"],
    "uiautomationcore": ["UiaRaiseNotificationEvent"],
}

for _dll, (_bridge, _anchor) in BRIDGES.items():
    assert len(_bridge) == len(_dll), (_dll, _bridge)

# Funções que o Qt importa pelo NÚMERO (ordinal), não pelo nome. A ponte exporta o mesmo número.
# O aplicar_ponte.py confere e falha se aparecer um número que a ponte não tem.
ORDINALS = {
    "d3d12": [101, 102],
    "shell32": [6, 155, 727],
    "uxtheme": [47],
}
