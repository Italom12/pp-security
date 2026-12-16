"""Prepara uma pasta de dados temporária antes de qualquer import do programa."""
import os
import tempfile

TEST_DATA = tempfile.mkdtemp(prefix="ppsec_teste_")
os.environ["PPSEC_DATA"] = TEST_DATA
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # abre as telas sem mostrar janela



def _exit_without_teardown(code=0) -> None:
    """O unittest termina com sys.exit; sai direto para o Qt não ser destruído fora de ordem."""
    from ppsecurity.ui.shutdown import hard_exit
    hard_exit(code if isinstance(code, int) else 1)


import sys  # noqa: E402

sys.exit = _exit_without_teardown
