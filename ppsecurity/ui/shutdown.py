"""Encerramento limpo do Qt.

Ao sair, o Python destrói os objetos em ordem qualquer; se a aplicação Qt for destruída antes
das janelas, o Windows acusa "parou de funcionar". Por isso as janelas são fechadas primeiro e,
depois que tudo foi salvo e parado, o processo termina direto (hard_exit), sem essa fase.
"""
import gc
import os
import sys

import shiboken6
from PySide6.QtWidgets import QApplication


def destroy_qt() -> None:
    app = QApplication.instance()
    if app is None:
        return
    for w in app.topLevelWidgets():
        if shiboken6.isValid(w):
            w.close()
    app.processEvents()
    for w in app.topLevelWidgets():
        if shiboken6.isValid(w):
            shiboken6.delete(w)
    app.processEvents()
    gc.collect()  # objetos Qt soltos (timers, centrais) somem enquanto a aplicação existe
    app.processEvents()


def hard_exit(code: int) -> None:
    destroy_qt()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (AttributeError, OSError):
            pass
    os._exit(code)
