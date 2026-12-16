"""Leitura de vídeo (RTSP, arquivo ou webcam) em uma thread por janela."""
import os
import socket
import threading
import time
from urllib.parse import urlsplit

# RTSP por TCP evita imagem quebrada em redes com perda de pacotes.
# Precisa ser definido antes da primeira captura do OpenCV.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtCore import QThread, Signal  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402

RECONNECT_DELAY_S = 3.0
OPEN_TIMEOUT_MS = 6000
READ_TIMEOUT_MS = 6000
DISPLAY_FPS = 15  # quadros mostrados por segundo em cada janela (o resto só é decodificado)
# Fechar a câmera de aba escondida (e reabrir ao voltar) deixava a troca de aba lenta: o OpenCV
# abre um vídeo por vez e, com muitas câmeras, ficava "Conectando…" (campo 13/11/2026).
# None = nunca fecha; a aba escondida só deixa de desenhar.
HIDDEN_PAUSE_S: float | None = None
# Medido (13/11/2026), mosaico 6x6 com 36 câmeras 704x480 a 25 quadros/s, CPU do processo:
# 30 quadros/s na tela ~120% de um núcleo; 6 na tela ~80%. Quase tudo o que sobra é decodificar
# (o vídeo da câmera não deixa pular quadros). Limitar as threads do FFmpeg não ajudou ao vivo e
# a placa de vídeo (D3D11) gastou mais processador que decodificar no processador.


def display_fps_for(tiles: int) -> int:
    """Quadros por segundo na tela conforme o tamanho do mosaico (36 câmeras pesam muito)."""
    return 15 if tiles <= 4 else 12 if tiles <= 9 else 8 if tiles <= 16 else 6


def reachable(source, timeout: float = 2.0) -> bool:
    """Testa rápido se a câmera responde antes de abrir o vídeo.

    O OpenCV abre um vídeo por vez no programa inteiro: uma câmera desligada prenderia todas
    as outras janelas (ao vivo, reprodução, IA) até o tempo limite de abertura.
    """
    if not isinstance(source, str) or "://" not in source:
        return True  # arquivo ou webcam
    parts = urlsplit(source)
    default = {"rtsp": 554, "http": 80, "https": 443}.get(parts.scheme.lower())
    try:
        port = parts.port or default
    except ValueError:
        port = default
    if not parts.hostname or not port:
        return True
    try:
        with socket.create_connection((parts.hostname, port), timeout=timeout):
            return True
    except OSError:
        return False


def open_capture(source, timeout_ms: int = 6000) -> cv2.VideoCapture | None:
    """Abre câmera, arquivo ou webcam; None se a câmera nem responde na rede."""
    if isinstance(source, int):
        return cv2.VideoCapture(source, cv2.CAP_DSHOW)
    if not reachable(source):
        return None
    return cv2.VideoCapture(source, cv2.CAP_FFMPEG, [
        cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, timeout_ms, cv2.CAP_PROP_READ_TIMEOUT_MSEC, timeout_ms])


# Leitores que receberam ordem de parar mas cuja thread ainda não terminou
# (uma leitura RTSP pode demorar alguns segundos para desistir).
_retired: set["StreamReader"] = set()


class StreamReader(QThread):
    frame_ready = Signal()        # há um quadro novo: pegue com take_frame()
    status_changed = Signal(str)  # "" quando o vídeo está rodando normalmente

    def __init__(self, source: str | int):
        super().__init__()
        self.source = source
        self.target_width = 640
        self.display_fps = DISPLAY_FPS
        self._display = True
        self._hidden_at = 0.0
        self._stop = False
        self._last_frame: np.ndarray | None = None
        self._lock = threading.Lock()
        self._image: QImage | None = None
        self._taken = True     # a interface já pegou o último quadro (não acumula avisos)
        self.status = "Conectando…"
        self._viewers: dict[int, tuple[bool, int, int]] = {}  # janela -> (na tela, largura, q/s)
        self._users = 0

    @property
    def display(self) -> bool:
        """False: janela escondida (outra aba). Não prepara imagem e, depois de um tempo, fecha."""
        return self._display

    @display.setter
    def display(self, on: bool) -> None:
        if self._display and not on:
            self._hidden_at = time.monotonic()
        self._display = on

    def _paused(self) -> bool:
        return (HIDDEN_PAUSE_S is not None and not self._display
                and time.monotonic() - self._hidden_at > HIDDEN_PAUSE_S)

    def take_frame(self) -> QImage | None:
        """O último quadro pronto. Várias janelas com a mesma câmera recebem o mesmo quadro."""
        with self._lock:
            self._taken = True
            return self._image

    def set_viewer(self, key: int, display: bool, width: int, fps: int) -> None:
        """Cada janela que mostra este vídeo diz como o quer; vale o que a mais exigente pedir."""
        self._viewers[key] = (display, width, fps)
        self._apply_viewers()

    def _apply_viewers(self) -> None:
        if not self._viewers:
            return
        views = self._viewers.values()
        self.display = any(v[0] for v in views)
        shown = [v for v in views if v[0]] or list(views)
        self.target_width = max(v[1] for v in shown)
        self.display_fps = max(v[2] for v in shown)

    def _set_status(self, text: str) -> None:
        self.status = text
        self.status_changed.emit(text)

    @property
    def last_frame(self) -> np.ndarray | None:
        """Último quadro em resolução original (BGR), para capturas e IA."""
        return self._last_frame

    def retire(self) -> None:
        """Pede para parar sem travar a interface; o objeto é liberado ao terminar."""
        self._stop = True
        _retired.add(self)
        self.finished.connect(self._release)
        if not self.isRunning():
            self._release()

    def _release(self) -> None:
        _retired.discard(self)
        self.deleteLater()

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while not self._stop and time.monotonic() < end:
            self.msleep(100)

    def _open(self) -> cv2.VideoCapture | None:
        return open_capture(self.source, OPEN_TIMEOUT_MS)

    def run(self) -> None:
        is_file = isinstance(self.source, str) and os.path.isfile(self.source)
        while not self._stop:
            if self._paused():  # aba escondida há tempo: câmera fechada até aparecer de novo
                self.msleep(200)
                continue
            self._set_status("Conectando…")
            cap = self._open()
            if cap is None or not cap.isOpened():
                if cap is not None:
                    cap.release()
                self._set_status("Sem sinal — tentando novamente")
                self._sleep(RECONNECT_DELAY_S)
                continue

            fps = cap.get(cv2.CAP_PROP_FPS) or 25
            frame_interval = 1.0 / fps if is_file and 1 <= fps <= 120 else 0
            first = True
            fails = 0
            shown_at = kept_at = 0.0
            paused = False
            while not self._stop:
                if self._paused():
                    paused = True
                    break
                started = time.monotonic()
                ok = cap.grab()  # decodifica; a conversão de cor (cara) só quando for usar
                if not ok:
                    fails += 1
                    if is_file and fails < 3:  # arquivo de teste: volta ao início e segue em loop
                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        continue
                    break  # o laço externo reabre (também cobre arquivos que não aceitam voltar)
                fails = 0
                # Na tela no máximo display_fps quadros/s; escondida, guarda 1 quadro/s (foto,
                # modo teste). O resto é só decodificado (o vídeo da câmera depende dele).
                show = self._display and started - shown_at >= 1.0 / max(1, self.display_fps)
                if show or started - kept_at >= 1.0 or first:
                    ok, frame = cap.retrieve()
                    if ok:
                        if first:
                            self._set_status("")
                            first = False
                        self._last_frame = frame
                        kept_at = started
                        if show:
                            shown_at = started
                            image = self._to_qimage(frame)
                            with self._lock:
                                notify = self._taken
                                self._image, self._taken = image, False
                            if notify:  # a interface não pegou o anterior: só troca
                                self.frame_ready.emit()
                if frame_interval:
                    remaining = frame_interval - (time.monotonic() - started)
                    if remaining > 0:
                        time.sleep(remaining)
            cap.release()
            if not self._stop and not paused:
                self._set_status("Conexão perdida — reconectando")
                self._sleep(RECONNECT_DELAY_S)

    def _to_qimage(self, frame: np.ndarray) -> QImage:
        h, w = frame.shape[:2]
        # Reduz o quadro ao tamanho da janela para não sobrecarregar a interface.
        if self.target_width and w > self.target_width * 1.25:
            scale = self.target_width / w
            frame = cv2.resize(frame, (self.target_width, int(h * scale)),
                               interpolation=cv2.INTER_AREA)
            h, w = frame.shape[:2]
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


# Um leitor por endereço: abas e mosaicos com a mesma câmera dividem o mesmo vídeo (antes cada
# janela decodificava o seu, e as abas escondidas continuam recebendo).
_shared: dict[str | int, StreamReader] = {}


def acquire(source: str | int) -> StreamReader:
    """O leitor desta câmera, aberto agora ou já em uso por outra janela."""
    reader = _shared.get(source)
    if reader is None or reader._stop:
        reader = _shared[source] = StreamReader(source)
        reader.start()
    reader._users += 1
    return reader


def release(reader: StreamReader, key: int) -> None:
    """A janela key largou o leitor; o último a largar fecha o vídeo."""
    reader._viewers.pop(key, None)
    reader._users -= 1
    if reader._users > 0:
        reader._apply_viewers()
        return
    if _shared.get(reader.source) is reader:
        del _shared[reader.source]
    reader.retire()


def wait_all_retired(timeout_ms: int = 8000) -> None:
    """Chamado ao fechar o programa, para nenhuma thread ficar rodando."""
    for reader in list(_retired):
        reader.wait(timeout_ms)


def save_snapshot(frame: np.ndarray, path) -> None:
    # cv2.imwrite falha com caminhos acentuados no Windows; imencode evita isso.
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise OSError("Não foi possível gerar a imagem.")
    path.write_bytes(buf.tobytes())
