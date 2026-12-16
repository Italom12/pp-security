"""Verificação periódica de dispositivos online/offline."""
import os
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from PySide6.QtCore import QThread, Signal

from ..config import HEALTH_INTERVAL_S
from ..core.db import PROTO_INTELBRAS, PROTO_RTSP, Device


def target_for(device: Device) -> tuple[int, str, int]:
    """(id, host, porta) a testar. Porta 0 indica fonte de teste local."""
    if device.is_test_source:
        return device.id, device.host, 0
    if device.protocol == PROTO_RTSP:
        parts = urlsplit(device.host)
        return device.id, parts.hostname or "", parts.port or 554
    if device.protocol == PROTO_INTELBRAS:
        return device.id, device.host, device.rtsp_port  # é a porta que o vídeo usa
    return device.id, device.host, device.port


def check(host: str, port: int, timeout: float = 2.0) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except socket.timeout:
        return False, "Sem resposta (tempo esgotado)"
    except ConnectionRefusedError:
        return False, f"Porta {port} recusou a conexão"
    except socket.gaierror:
        return False, "Endereço não encontrado"
    except OSError as e:
        return False, f"Erro de rede: {e.strerror or e}"


class HealthMonitor(QThread):
    """Recebe a lista de alvos via set_targets e emite o resultado de cada um."""

    result = Signal(int, bool, str)  # device_id, online, motivo

    def __init__(self, parent=None):
        super().__init__(parent)
        self._targets: list[tuple[int, str, int]] = []
        self._stop = False
        self._wake = False

    def set_targets(self, targets: list[tuple[int, str, int]]) -> None:
        self._targets = list(targets)
        self._wake = True

    def stop(self) -> None:
        self._stop = True
        if not self.wait(10000):
            self.terminate()  # último recurso: evita fechar com a thread ainda rodando
            self.wait()

    def run(self) -> None:
        pool = ThreadPoolExecutor(max_workers=16)
        try:
            while not self._stop:
                self._wake = False
                targets = self._targets
                futures = {pool.submit(self._check_target, host, port): dev_id
                           for dev_id, host, port in targets}
                for fut, dev_id in futures.items():
                    if self._stop:
                        return
                    online, reason = fut.result()
                    self.result.emit(dev_id, online, reason)
                deadline = time.monotonic() + HEALTH_INTERVAL_S
                while not self._stop and not self._wake and time.monotonic() < deadline:
                    self.msleep(200)
        finally:
            # Não espera as verificações pendentes ao fechar o programa.
            pool.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _check_target(host: str, port: int) -> tuple[bool, str]:
        if port == 0:  # fonte de teste: arquivo local ou webcam
            return (True, "") if not host or os.path.exists(host) or host.isdigit() \
                else (False, "Arquivo não encontrado")
        return check(host, port)
