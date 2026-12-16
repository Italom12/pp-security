"""Gravação: um processo ffmpeg por canal, salvando trechos no disco.

Modos: contínua (trechos de 5 min), por agenda (só nas horas marcadas da semana) e por
evento. No modo por evento o canal grava em trechos curtos o tempo todo e só ficam guardados
os trechos de alguns segundos antes até alguns segundos depois de cada alarme; o resto é apagado.
O ffmpeg só copia o vídeo da câmera para o disco (sem recodificar), então gasta pouca CPU.
"""
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from sqlalchemy import delete, select

from ..config import (
    DATA_DIR, DEFAULT_RECORDINGS_DIR, DEFAULT_RETENTION_DAYS, MIN_FREE_DISK_GB, SEGMENT_SECONDS,
)
from ..core.db import (
    BUSINESS_HOURS, PROTO_WEBCAM, RECORD_CONTINUOUS, RECORD_EVENT, RECORD_SCHEDULE, Channel,
    RecordKeep, all_devices, get_setting, session,
)
from ..devices.urls import safe_display, stream_source
from . import storage
from .ffmpeg import NO_WINDOW, ffmpeg_exe

LOG_DIR = DATA_DIR / "logs"
RESTART_DELAY_S = 10
# Se nenhum arquivo for atualizado nesse tempo, o ffmpeg travou e é reiniciado.
STALL_TIMEOUT_S = 90

STATUS_RECORDING = "Gravando"
STATUS_STOPPED = "Parado"
STATUS_WAITING = "Aguardando o horário da agenda"
EVENT_SEGMENT_S = 10  # trechos curtos no modo por evento: o corte fica perto do alarme


def recordings_root() -> Path:
    return Path(get_setting("recordings_dir", str(DEFAULT_RECORDINGS_DIR)))


def retention_days() -> int:
    try:
        return int(float(get_setting("retention_days", "") or DEFAULT_RETENTION_DAYS))
    except ValueError:
        return DEFAULT_RETENTION_DAYS


def device_retention(device) -> int:
    """Dias que o dispositivo guarda: o prazo próprio dele ou, se for 0, o padrão geral."""
    return int(device.retention_days or 0) or retention_days()


def retention_map() -> tuple[dict[int, int], dict[int, int]]:
    """(dias por dispositivo, dias por canal) considerando o prazo próprio de cada aparelho."""
    by_device: dict[int, int] = {}
    by_channel: dict[int, int] = {}
    for dev in all_devices():
        days = device_retention(dev)
        by_device[dev.id] = days
        for ch in dev.channels:
            by_channel[ch.id] = days
    return by_device, by_channel


def _setting_int(key: str, default: int) -> int:
    try:
        return int(float(get_setting(key, "") or default))
    except ValueError:
        return default


def event_pre_s() -> int:
    return _setting_int("event_pre_s", 10)


def event_post_s() -> int:
    return _setting_int("event_post_s", 30)


def schedule_active(schedule: str, when: datetime | None = None) -> bool:
    """A agenda semanal (168 caracteres) manda gravar neste momento?"""
    when = when or datetime.now()
    grid = schedule if len(schedule or "") == 168 else BUSINESS_HOURS
    return grid[when.weekday() * 24 + when.hour] == "1"


def min_free_gb() -> float:
    try:
        return float(get_setting("min_free_gb", "") or MIN_FREE_DISK_GB)
    except ValueError:
        return MIN_FREE_DISK_GB


@dataclass
class _Job:
    channel_id: int
    source: str
    segment_s: int = SEGMENT_SECONDS
    proc: subprocess.Popen | None = None
    started_at: float = 0.0
    retry_at: float = 0.0
    log_path: Path | None = None
    log_file: object = field(default=None, repr=False)
    last_size: int = -1
    last_growth: float = 0.0


class RecorderManager(QObject):
    status_changed = Signal(int, str)  # id do canal, situação

    def __init__(self, parent=None):
        super().__init__(parent)
        self._jobs: dict[int, _Job] = {}
        self.status: dict[int, str] = {}
        self._timer = QTimer(self, interval=5000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._cleanup_timer = QTimer(self, interval=10 * 60 * 1000)
        self._cleanup_timer.timeout.connect(self.cleanup_now)
        self._cleanup_timer.start()
        self._cleanup_thread: threading.Thread | None = None
        self._temp_until: dict[int, float] = {}  # gravação temporária pedida por um alarme
        self._minute = QTimer(self, interval=60 * 1000)
        self._minute.timeout.connect(self._each_minute)
        self._minute.start()

    def cleanup_now(self) -> None:
        """Apaga gravações vencidas em segundo plano (pode demorar com muitos arquivos)."""
        if self._cleanup_thread is not None and self._cleanup_thread.is_alive():
            return
        by_device, by_channel = retention_map()  # prazo próprio de cada NVR
        args = (recordings_root(), retention_days(), min_free_gb(), by_channel)
        longest = max([retention_days(), *by_device.values()])
        old = datetime.now() - timedelta(days=longest)
        session().execute(delete(RecordKeep).where(RecordKeep.end < old))
        session().commit()
        self._cleanup_thread = threading.Thread(target=storage.cleanup, args=args, daemon=True)
        self._cleanup_thread.start()

    # --- controle ---------------------------------------------------------
    def sync(self) -> None:
        """Liga/desliga processos conforme o modo de gravação de cada canal."""
        wanted: dict[int, tuple[str, int]] = {}
        now = time.monotonic()
        for ch in session().scalars(select(Channel)):
            mode = ch.record_mode
            temp = self._temp_until.get(ch.id, 0) > now
            if mode == RECORD_SCHEDULE and not schedule_active(ch.record_schedule) and not temp:
                if ch.id not in self._jobs:
                    self._set_status(ch.id, STATUS_WAITING)
                continue
            if mode not in (RECORD_CONTINUOUS, RECORD_SCHEDULE, RECORD_EVENT) and not temp:
                continue
            if ch.device.protocol == PROTO_WEBCAM:
                self._set_status(ch.id, "Webcam de teste não é gravada")
                continue
            long_segments = mode in (RECORD_CONTINUOUS, RECORD_SCHEDULE)
            try:
                wanted[ch.id] = (str(stream_source(ch, sub=ch.record_sub)),
                                 SEGMENT_SECONDS if long_segments else EVENT_SEGMENT_S)
            except ValueError as e:
                self._set_status(ch.id, f"Erro: {e}")
        for ch_id in list(self._jobs):
            job = self._jobs[ch_id]
            if wanted.get(ch_id) != (job.source, job.segment_s):
                self._stop_job(job)
                del self._jobs[ch_id]
                self._set_status(ch_id, STATUS_STOPPED)
        for ch_id, (source, segment_s) in wanted.items():
            if ch_id not in self._jobs:
                self._jobs[ch_id] = _Job(ch_id, source, segment_s)
                self._start_job(self._jobs[ch_id])
        for ch_id in list(self.status):
            if ch_id not in wanted and ch_id not in self._jobs \
                    and self.status[ch_id] == STATUS_RECORDING:
                self._set_status(ch_id, STATUS_STOPPED)

    # --- gravação por evento ----------------------------------------------------
    def mark_event(self, channel_id: int | None, when: datetime | None = None,
                   post_s: int | None = None) -> None:
        """Guarda o vídeo do canal em volta do alarme. Se o canal não estiver gravando,
        grava a partir de agora pelo tempo pedido (gravação vinculada ao alarme)."""
        if channel_id is None:
            return
        when = when or datetime.now()
        post = event_post_s() if post_s is None else post_s
        session().add(RecordKeep(channel_id=channel_id,
                                 start=when - timedelta(seconds=event_pre_s()),
                                 end=when + timedelta(seconds=post)))
        session().commit()
        if channel_id not in self._jobs:
            self._temp_until[channel_id] = time.monotonic() + post
            self.sync()

    def _each_minute(self) -> None:
        now = time.monotonic()
        for ch_id, until in list(self._temp_until.items()):
            if until <= now:
                del self._temp_until[ch_id]
        self.sync()  # entra/sai do horário da agenda e encerra gravações temporárias
        self.prune_event_buffers()

    def prune_event_buffers(self) -> int:
        """Apaga, nos canais por evento, os trechos que não estão perto de nenhum alarme."""
        root = recordings_root()
        horizon = datetime.now() - timedelta(seconds=event_pre_s() + EVENT_SEGMENT_S + 60)
        removed = 0
        for ch in session().scalars(select(Channel).where(Channel.record_mode == RECORD_EVENT)):
            windows = [(k.start, k.end) for k in session().scalars(
                select(RecordKeep).where(RecordKeep.channel_id == ch.id))]
            folder = storage.channel_dir(root, ch.id)
            files = sorted((s, p) for p in folder.glob(f"*{storage.EXT}")
                           if (s := storage.parse_start(p)) is not None)
            for i, (start, path) in enumerate(files):
                if i + 1 < len(files):
                    end = files[i + 1][0]
                else:
                    end = start + timedelta(seconds=EVENT_SEGMENT_S)
                if end > horizon:
                    break  # ainda pode ser o "antes" de um alarme que vai acontecer
                if not any(start < w_end and end > w_start for w_start, w_end in windows):
                    try:
                        path.unlink()
                        removed += 1
                    except OSError:
                        pass
        return removed

    def restart_all(self) -> None:
        for job in self._jobs.values():
            self._stop_job(job)
        self._jobs.clear()
        self.sync()

    def stop_all(self) -> None:
        self._timer.stop()
        self._cleanup_timer.stop()
        self._minute.stop()
        jobs = list(self._jobs.values())
        for job in jobs:  # pede para todos pararem de uma vez e depois espera
            self._ask_quit(job)
        deadline = time.monotonic() + 6
        for job in jobs:
            self._finish(job, max(0.1, deadline - time.monotonic()))
        self._jobs.clear()

    # --- processos --------------------------------------------------------
    def _command(self, job: _Job) -> list[str]:
        out_dir = storage.channel_dir(recordings_root(), job.channel_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        pattern = str(out_dir / f"%Y%m%d_%H%M%S{storage.EXT}")
        cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "warning"]
        if job.source.lower().startswith("rtsp://"):
            cmd += ["-rtsp_transport", "tcp", "-timeout", "10000000"]
        elif Path(job.source).is_file():
            cmd += ["-re", "-stream_loop", "-1"]  # câmera de teste: arquivo em loop, no tempo real
        cmd += ["-i", job.source,
                "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                "-f", "segment", "-segment_time", str(job.segment_s),
                "-segment_format", "matroska", "-reset_timestamps", "1", "-strftime", "1",
                pattern]
        return cmd

    def _start_job(self, job: _Job) -> None:
        try:
            cmd = self._command(job)
        except (OSError, FileNotFoundError) as e:
            self._set_status(job.channel_id, f"Erro: {e}")
            job.retry_at = time.monotonic() + RESTART_DELAY_S * 6
            return
        job.log_path = LOG_DIR / f"gravacao_canal_{job.channel_id}.log"
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            job.log_file = open(job.log_path, "ab")
            job.log_file.write(f"\n--- início {time.strftime('%d/%m/%Y %H:%M:%S')} "
                               f"{safe_display(job.source)}\n".encode("utf-8"))
            job.log_file.flush()
            job.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                        stderr=job.log_file, creationflags=NO_WINDOW)
        except OSError as e:
            if job.log_file is not None:
                job.log_file.close()
                job.log_file = None
            self._set_status(job.channel_id, f"Erro: {e}")
            job.retry_at = time.monotonic() + RESTART_DELAY_S
            return
        job.started_at = time.monotonic()
        job.last_size = -1
        job.last_growth = job.started_at
        self._set_status(job.channel_id, STATUS_RECORDING)

    def _ask_quit(self, job: _Job) -> None:
        if job.proc is not None and job.proc.poll() is None:
            try:  # 'q' faz o ffmpeg fechar o arquivo atual corretamente
                job.proc.stdin.write(b"q")
                job.proc.stdin.flush()
            except OSError:
                pass

    def _finish(self, job: _Job, timeout: float) -> None:
        if job.proc is not None:
            try:
                job.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                job.proc.kill()
                job.proc.wait(timeout=3)
            try:
                if job.proc.stdin:
                    job.proc.stdin.close()
            except OSError:
                pass
            job.proc = None
        if job.log_file is not None:
            job.log_file.close()
            job.log_file = None

    def _stop_job(self, job: _Job) -> None:
        self._ask_quit(job)
        self._finish(job, 5)

    def _tick(self) -> None:
        now = time.monotonic()
        for job in self._jobs.values():
            if job.proc is None:
                if now >= job.retry_at:
                    self._start_job(job)
                continue
            if job.proc.poll() is not None:
                self._finish(job, 0.1)
                self._set_status(job.channel_id, "Falha na conexão — tentando de novo "
                                 f"(detalhes em {job.log_path.name})")
                job.retry_at = now + RESTART_DELAY_S
            elif self._stalled(job):
                self._stop_job(job)
                self._set_status(job.channel_id, "Sem dados da câmera — reiniciando")
                job.retry_at = now + RESTART_DELAY_S

    def _stalled(self, job: _Job) -> bool:
        # Mede pelo crescimento do arquivo: no Windows a data de modificação de um arquivo
        # aberto para escrita nem sempre é atualizada.
        folder = storage.channel_dir(recordings_root(), job.channel_id)
        files = sorted(folder.glob(f"*{storage.EXT}"))
        try:
            size = files[-1].stat().st_size if files else 0
        except OSError:
            size = 0
        now = time.monotonic()
        if size != job.last_size:
            job.last_size, job.last_growth = size, now
            return False
        return now - job.last_growth > STALL_TIMEOUT_S

    def _set_status(self, channel_id: int, text: str) -> None:
        if self.status.get(channel_id) != text:
            self.status[channel_id] = text
            self.status_changed.emit(channel_id, text)
