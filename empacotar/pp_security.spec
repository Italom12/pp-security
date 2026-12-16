# Receita do PyInstaller para o PP Security (pasta com o .exe e as bibliotecas).
# Uso: empacotar\gerar_exe.bat
import os
import sysconfig
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
SITE = Path(sysconfig.get_paths()["purelib"])

datas = [
    (str(ROOT / "ppsecurity" / "ui" / "assets"), "ppsecurity/ui/assets"),
    (str(SITE / "wsdl"), "wsdl"),  # ONVIF: o onvif-zeep procura os WSDL ao lado do pacote
]
for pkg in ("fast_alpr", "fast_plate_ocr", "open_image_models", "imageio_ffmpeg", "zeep"):
    datas += collect_data_files(pkg)


hidden = ["PySide6.QtSvg", "pefile", "diagnostico_dll"]  # svg dos estilos; diagnóstico de DLL
hidden.append("ppsec_edicao")

# Edição: PPSEC_SEM_LICENCA=1 (gerar_exe.bat sem_licenca) gera um programa com tudo liberado.
EDICAO = ROOT / "empacotar" / "build" / "edicao"
EDICAO.mkdir(parents=True, exist_ok=True)
(EDICAO / "ppsec_edicao.py").write_text(
    f"SEM_LICENCA = {os.environ.get('PPSEC_SEM_LICENCA') == '1'}\n", encoding="utf-8")
for pkg in ("fast_alpr", "fast_plate_ocr", "open_image_models", "onvif", "zeep", "sqlalchemy.dialects.sqlite"):
    hidden += collect_submodules(pkg)

# Partes do Qt que o programa não usa (deixam o instalador bem menor).
excludes = [
    "tkinter", "matplotlib", "IPython", "pytest",
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.Qt3DCore",
    "PySide6.Qt3DRender", "PySide6.QtMultimedia", "PySide6.QtCharts", "PySide6.QtDataVisualization",
    "PySide6.QtDesigner", "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtBluetooth",
    "PySide6.QtPositioning", "PySide6.QtLocation", "PySide6.QtSensors", "PySide6.QtSerialPort",
    "PySide6.QtTest", "PySide6.QtSql", "PySide6.QtNetworkAuth", "PySide6.QtRemoteObjects",
]

a = Analysis(
    [str(ROOT / "empacotar" / "pp_security.py")],
    pathex=[str(ROOT), str(EDICAO)],
    datas=datas,
    hiddenimports=hidden,
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PP Security",
    icon=str(ROOT / "ppsecurity" / "ui" / "assets" / "app.ico"),
    console=False,
    version=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="PP Security")
