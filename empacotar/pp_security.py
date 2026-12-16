"""Ponto de entrada do executável (PyInstaller)."""
import ctypes
import platform
import sys

# DLLs do Windows que a interface (Qt) exige; existem em qualquer Windows 10/11, faltam no 7/8.1.
REQUIRED_DLLS = ("d3d12.dll", "d3d11.dll", "dxgi.dll", "DWrite.dll", "UxTheme.dll")
# Componentes de mídia usados pelo OpenCV; faltam nas edições "N"/"KN" sem o Media Feature Pack.
MEDIA_DLLS = ("mfplat.dll", "mf.dll", "mfreadwrite.dll")
# O Qt 6 chama funções do Windows 10 1703+; a ponte (empacotar/ponte) supre essas funções nas
# versões anteriores, então qualquer Windows 10 serve.
MIN_BUILD = 10240  # Windows 10 versão 1507 (a primeira)


def _missing(names) -> list[str]:
    out = []
    for name in names:
        try:
            ctypes.WinDLL(name)
        except OSError:
            out.append(name)
    return out


def _check_windows() -> str:
    """Devolve a explicação do problema, ou "" se este Windows roda o programa."""
    try:
        build = sys.getwindowsversion().build
    except AttributeError:
        build = 0
    missing = _missing(REQUIRED_DLLS)
    here = f"Este computador: {platform.platform()} (build {build})."
    if missing or build < MIN_BUILD:
        lines = ["O PP Security precisa do Windows 10 ou do Windows 11, 64 bits.", "", here]
        if missing:
            lines.append("Componentes do Windows ausentes: " + ", ".join(missing) + ".")
        lines += ["", "Atualize o Windows deste computador (a atualização para o Windows 10 22H2 é "
                  "gratuita) ou instale o programa em outro PC."]
        return "\n".join(lines)
    media = _missing(MEDIA_DLLS)
    if media:
        return "\n".join([
            "Este Windows é uma edição \"N\" ou \"KN\", que vem sem os recursos de mídia.",
            "", here, "Componentes ausentes: " + ", ".join(media) + ".", "",
            "Instale o \"Pacote de Recursos de Mídia\" (Media Feature Pack) gratuito da Microsoft:",
            "Configurações > Aplicativos > Recursos opcionais > Adicionar um recurso >",
            "\"Media Feature Pack\". Depois reinicie o computador e abra o PP Security de novo.",
        ])
    return ""


def _diagnose(error: Exception) -> str:
    """O Qt não carregou: descobre quais DLLs faltam e grava o diagnóstico num arquivo."""
    import os
    internal = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    try:
        from diagnostico_dll import missing_dlls
        missing = missing_dlls(internal)
    except Exception as e:  # noqa: BLE001 — o diagnóstico nunca pode esconder o erro original
        missing = [f"(não foi possível examinar: {e})"]
    lines = [
        "O PP Security não conseguiu abrir a interface neste computador.",
        "",
        f"Erro: {error}",
        f"Windows: {platform.platform()} (build {getattr(sys.getwindowsversion(), 'build', '?')}).",
        "",
    ]
    if missing:
        lines.append("Arquivos que faltam:")
        lines += [f"  - {m}" for m in missing]
        if any("msvcp" in m.lower() or "vcruntime" in m.lower() for m in missing):
            lines += ["", "Instale o \"Microsoft Visual C++ Redistributable\" (x64) e abra de novo."]
    else:
        lines.append("Nenhum arquivo nem função do Windows faltando foi encontrado.")
    text = "\n".join(lines)
    try:
        folder = os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"), "PP Security", "logs")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "diagnostico.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        text += f"\n\nEste diagnóstico foi salvo em:\n{path}"
    except OSError:
        pass
    return text


if __name__ == "__main__":
    problem = _check_windows() if sys.platform == "win32" else ""
    if problem:
        ctypes.windll.user32.MessageBoxW(None, problem, "PP Security", 0x10)
        sys.exit(1)
    try:
        from ppsecurity.__main__ import run
    except ImportError as e:
        if "DLL load failed" not in str(e):
            raise
        ctypes.windll.user32.MessageBoxW(None, _diagnose(e), "PP Security", 0x10)
        sys.exit(1)
    run()
