"""Reprodução sincronizada das gravações.

Um relógio mestre (MasterClock) diz em que horário da gravação estamos: horário escolhido +
tempo real decorrido x velocidade. Cada janela tem um leitor (SyncedReader) numa thread própria
que só segue esse relógio: lê o próximo quadro quando chega a hora, pula quadros se ficar para
trás e salta direto para o ponto certo se a diferença for grande. Assim todas as janelas mostram
o mesmo momento, sem depender umas das outras.
"""
import bisect
import threading
import time
from datetime import datetime, timedelta

import cv2
import numpy as np
from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage

from ..recording.storage import Segment

SPEEDS = [0.125, 0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0]
DRIFT_S = 0.3        # atraso tolerado antes de pular quadros
JUMP_S = 2.0         # acima disso, salta direto para o horário em vez de pular quadro a quadro
STATUS_GAP = "Sem gravação neste horário"
STATUS_BROKEN = "Não foi possível abrir este trecho da gravação."


def _to_qimage(frame: np.ndarray, target_width: int) -> QImage:
    h, w = frame.shape[:2]
    if target_width and w > target_width * 1.25:
        frame = cv2.resize(frame, (target_width, int(h * target_width / w)),
                           interpolation=cv2.INTER_AREA)
        h, w = frame.shape[:2]
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


def segment_at(segments: list[Segment], when: datetime) -> int | None:
    """Índice do trecho que contém `when` (sem pular buracos, ao contrário de storage.locate)."""
    i = bisect.bisect_right([s.start for s in segments], when) - 1
    if i >= 0 and when < segments[i].end:
        return i
    return None


class MasterClock:
    """Relógio comum a todas as janelas de uma tela de reprodução. Pode ser lido de qualquer thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._base: datetime | None = None
        self._wall = time.monotonic()
        self.speed = 1.0
        self.paused = True
        self.generation = 0  # muda a cada salto: os leitores reposicionam o arquivo

    def _now(self) -> datetime | None:
        if self._base is None or self.paused:
            return self._base
        return self._base + timedelta(seconds=(time.monotonic() - self._wall) * self.speed)

    def _rebase(self) -> None:
        self._base = self._now()
        self._wall = time.monotonic()

    def now(self) -> datetime | None:
        with self._lock:
            return self._now()

    def seek(self, when: datetime) -> None:
        with self._lock:
            self._base = when
            self._wall = time.monotonic()
            self.generation += 1

    def set_speed(self, speed: float) -> None:
        with self._lock:
            self._rebase()
            self.speed = speed

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._rebase()
            self.paused = paused

    def advance(self, seconds: float) -> None:
        """Avança sem saltar (quadro a quadro): os leitores só leem o próximo quadro."""
        with self._lock:
            self._rebase()
            if self._base is not None:
                self._base += timedelta(seconds=seconds)


class SyncedReader(QThread):
    frame_ready = Signal()          # pegue com take_frame() -> (QImage, datetime)
    status_changed = Signal(str)    # "" quando há vídeo; senão o motivo

    def __init__(self, segments: list[Segment], clock: MasterClock):
        super().__init__()
        self.clock = clock
        self.target_width = 1280
        self.fps = 25.0
        self.position: datetime | None = None   # horário do último quadro mostrado
        self.last_frame: np.ndarray | None = None
        self.status = ""
        self._segments = segments
        self._stop = False
        self._lock = threading.Lock()
        self._pending: tuple[QImage, datetime] | None = None

    # --- comandos (chamados pela interface) --------------------------------
    def take_frame(self):
        with self._lock:
            item, self._pending = self._pending, None
        return item

    def set_segments(self, segments: list[Segment]) -> None:
        with self._lock:
            self._segments = segments

    def request_stop(self) -> None:
        self._stop = True

    def stop(self) -> None:
        self._stop = True
        self.wait(5000)

    # --- laço de leitura --------------------------------------------------
    def run(self) -> None:
        cap = None
        index = -1
        seg: Segment | None = None
        gen = -1
        eof = False
        last_seek = 0.0
        while not self._stop:
            when = self.clock.now()
            if when is None:
                time.sleep(0.05)
                continue
            with self._lock:
                segments = self._segments
            i = segment_at(segments, when)
            if i is None:
                if cap is not None:
                    cap.release()
                    cap = None
                index = -1
                self.position = None
                self._set_status(STATUS_GAP)
                time.sleep(0.05)
                continue

            g = self.clock.generation
            must_seek = g != gen
            gen = g
            if cap is None or i != index or segments[i] is not seg:
                if cap is not None:
                    cap.release()
                index, seg, eof = i, segments[i], False
                cap = cv2.VideoCapture(str(seg.path), cv2.CAP_FFMPEG)
                if not cap.isOpened():
                    cap.release()
                    cap = None
                    self._set_status(STATUS_BROKEN)
                    # Espera o relógio sair deste trecho.
                    while not self._stop and self.clock.generation == gen and \
                            segment_at(segments, self.clock.now() or when) == i:
                        time.sleep(0.1)
                    continue
                fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
                self.fps = fps if 1 <= fps <= 120 else 25.0
                must_seek = True

            if must_seek:
                eof = self._seek_and_read(cap, seg, when) is None
                last_seek = time.monotonic()
                continue
            if eof or self.position is None:
                # Fim do arquivo antes do fim previsto do trecho: segura o último quadro.
                time.sleep(0.03)
                continue

            behind = (when - self.position).total_seconds() - 1.0 / self.fps
            if behind < 0:
                # Adiantado em relação ao relógio: espera a hora do próximo quadro.
                if self.clock.paused:
                    time.sleep(0.03)
                else:
                    time.sleep(min(0.05, max(0.002, -behind / max(self.clock.speed, 0.01))))
                continue
            if behind > JUMP_S and time.monotonic() - last_seek > 1.0:
                eof = self._seek_and_read(cap, seg, when) is None
                last_seek = time.monotonic()
                continue
            if behind > DRIFT_S:
                # Atrasado: descarta quadros sem converter para alcançar o relógio.
                for _ in range(min(int(behind * self.fps), int(self.fps * 2))):
                    if not cap.grab():
                        break
            eof = self._read(cap, seg) is None
        if cap is not None:
            cap.release()

    def _seek_and_read(self, cap, seg: Segment, when: datetime):
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, (when - seg.start).total_seconds() * 1000))
        return self._read(cap, seg)

    def _read(self, cap, seg: Segment) -> datetime | None:
        """Lê e envia um quadro; devolve o horário dele ou None no fim do arquivo."""
        ok, frame = cap.read()
        if not ok:
            return None
        when = seg.start + timedelta(milliseconds=cap.get(cv2.CAP_PROP_POS_MSEC))
        self.position = when
        self.last_frame = frame
        image = _to_qimage(frame, self.target_width)
        with self._lock:
            notify = self._pending is None
            self._pending = (image, when)
        self._set_status("")
        if notify:
            self.frame_ready.emit()
        return when

    def _set_status(self, text: str) -> None:
        if text != self.status:
            self.status = text
            self.status_changed.emit(text)
