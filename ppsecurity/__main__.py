import sys
import traceback
from datetime import datetime
from pathlib import Path

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from .config import APP_NAME, DATA_DIR
from .core.db import init_db
from .ui import theme
from .ui.login import ask_login
from .ui.main_window import MainWindow

ERROR_LOG = DATA_DIR / "logs" / "erros.log"


def _log_unhandled(kind, value, tb) -> None:
    """Sem console no .exe: erros inesperados vão para um arquivo e aparecem num aviso."""
    text = "".join(traceback.format_exception(kind, value, tb))
    try:
        ERROR_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(f"\n--- {datetime.now():%d/%m/%Y %H:%M:%S}\n{text}")
    except OSError:
        pass
    sys.__excepthook__(kind, value, tb)
    if QApplication.instance() is not None:
        QMessageBox.warning(None, APP_NAME, f"Ocorreu um erro inesperado: {value}\n\n"
                                            f"Os detalhes foram salvos em {ERROR_LOG}.")


def self_test() -> int:
    """`PP Security.exe --autoteste`: confere se o pacote tem tudo (sem abrir janelas)."""
    lines = []

    def check(name, fn):
        try:
            detail = fn()
            lines.append(f"OK    {name}{': ' + str(detail) if detail else ''}")
        except Exception as e:  # noqa: BLE001
            lines.append(f"FALHA {name}: {e}")

    from .ai import models
    from .recording.ffmpeg import ffmpeg_exe
    check("ffmpeg", ffmpeg_exe)
    check("onnxruntime", lambda: __import__("onnxruntime").get_available_providers())
    check("opencv", lambda: __import__("cv2").__version__)

    def onvif_wsdl():
        import onvif
        wsdl = Path(onvif.__file__).resolve().parent.parent / "wsdl" / "devicemgmt.wsdl"
        if not wsdl.is_file():
            raise FileNotFoundError(wsdl)
        return "WSDL presente"

    def ai_models():
        missing = models.missing_required()
        if missing:
            raise FileNotFoundError("faltando " + ", ".join(missing))
        return "todos presentes"

    check("onvif", onvif_wsdl)
    check("modelos de IA", ai_models)
    check("leitura de placas", lambda: __import__("ppsecurity.ai.plates", fromlist=["x"]).shared() and "carregada")
    check("banco de dados", lambda: init_db() and DATA_DIR)
    check("telas", lambda: MainWindow().close() is not None and "abrem")
    report = "\n".join(lines)
    out = DATA_DIR / "logs" / "autoteste.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    print(report)
    return 0 if "FALHA" not in report else 1


def main() -> int:
    sys.excepthook = _log_unhandled
    if "--autoteste" in sys.argv:
        app = QApplication(sys.argv)  # noqa: F841
        theme.apply(app)
        from .bundled import prepare_alpr_models
        prepare_alpr_models()
        return self_test()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(QIcon(str(theme.ASSETS / "app.ico")))
    theme.apply(app)
    from .bundled import prepare_alpr_models
    prepare_alpr_models()
    from .core.backup import apply_pending_restore
    try:
        if apply_pending_restore():
            QMessageBox.information(None, APP_NAME, "Configuração restaurada do backup.")
    except OSError as e:
        QMessageBox.critical(None, APP_NAME, f"Não foi possível concluir a restauração: {e}")
    init_db()
    if not ask_login():
        return 0
    window = MainWindow()
    window.show()
    return app.exec()


def run() -> None:
    from .ui.shutdown import hard_exit
    code = main()  # ao voltar daqui, gravações, IA e banco já foram encerrados
    hard_exit(code or 0)


if __name__ == "__main__":
    run()
