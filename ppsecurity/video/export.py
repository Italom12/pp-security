"""Exportação de vídeo: junta os trechos gravados de um período num MP4.

Dois modos:
- cópia direta (sem recodificar): rápida e sem perda, mas o começo cai no quadro-chave anterior
  ao horário pedido (em câmeras costuma ser 1 a 4 s antes);
- corte exato: recodifica em H.264, com início e fim no quadro certo. É o único modo possível
  quando o codec gravado não cabe num MP4 tocável em qualquer lugar.
"""
import os
import re
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..recording.ffmpeg import NO_WINDOW, ffmpeg_exe
from ..recording.storage import Segment

# Codecs que vão para o MP4 sem recodificar.
MP4_COPY_CODECS = {"h264", "hevc"}
# Abaixo disso o corte exato é o padrão: recodificar é rápido e um quadro-chave de diferença pesa.
PRECISE_BELOW_S = 120


class ExportCancelled(Exception):
    pass


@dataclass
class Part:
    segment: Segment
    start: datetime   # dentro do trecho
    end: datetime

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()

    @property
    def offset(self) -> float:
        """Início dentro do arquivo, em segundos."""
        return (self.start - self.segment.start).total_seconds()


@dataclass
class ExportPlan:
    start: datetime
    end: datetime
    parts: list[Part] = field(default_factory=list)
    gaps: list[tuple[datetime, datetime]] = field(default_factory=list)

    @property
    def total_seconds(self) -> float:
        return max(0.0, (self.end - self.start).total_seconds())

    @property
    def recorded_seconds(self) -> float:
        return sum(p.seconds for p in self.parts)

    @property
    def has_recording(self) -> bool:
        return self.recorded_seconds > 0

    @property
    def complete(self) -> bool:
        return self.has_recording and not self.gaps


def plan_export(segments: list[Segment], start: datetime, end: datetime,
                min_gap_s: float = 1.0) -> ExportPlan:
    """Trechos que cobrem [start, end] e os buracos (sem gravação) dentro do período."""
    plan = ExportPlan(start, end)
    if end <= start:
        return plan
    cursor = start
    for s in sorted(segments, key=lambda s: s.start):
        if s.end <= start or s.start >= end:
            continue
        a, b = max(s.start, start), min(s.end, end)
        if (a - cursor).total_seconds() >= min_gap_s:
            plan.gaps.append((cursor, a))
        if b > a:
            plan.parts.append(Part(s, a, b))
        cursor = max(cursor, b)
    if (end - cursor).total_seconds() >= min_gap_s:
        plan.gaps.append((cursor, end))
    return plan


def probe_codec(path: Path) -> str:
    """Nome do codec de vídeo do arquivo (ex.: 'h264'); '' se não deu para ler."""
    try:
        result = subprocess.run([ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", str(path)],
                                stdin=subprocess.DEVNULL, capture_output=True,
                                creationflags=NO_WINDOW, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"Stream #\S+.*?Video: (\w+)", result.stderr.decode("utf-8", errors="ignore"))
    return m.group(1).lower() if m else ""


def needs_reencode(codec: str) -> bool:
    return codec not in MP4_COPY_CODECS


def default_precise(plan: ExportPlan, codec: str) -> bool:
    return needs_reencode(codec) or plan.recorded_seconds < PRECISE_BELOW_S


def _quote(path: Path) -> str:
    return path.as_posix().replace("'", "'\\''")


def _copy_cmd(plan: ExportPlan, list_file: str, codec: str, out: Path) -> list[str]:
    lines = []
    for p in plan.parts:
        lines.append(f"file '{_quote(p.segment.path)}'")
        if p.start > p.segment.start:
            lines.append(f"inpoint {p.offset:.3f}")
        if p.end < p.segment.end:
            lines.append(f"outpoint {(p.end - p.segment.start).total_seconds():.3f}")
    with open(list_file, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    cmd = ["-f", "concat", "-safe", "0", "-i", list_file, "-map", "0:v:0", "-c:v", "copy"]
    if codec == "hevc":
        cmd += ["-tag:v", "hvc1"]  # sem isso alguns tocadores não abrem H.265 em MP4
    return cmd + ["-an", "-movflags", "+faststart", str(out)]


def _precise_cmd(plan: ExportPlan, out: Path) -> list[str]:
    # Cada parte entra com -ss/-t próprios (busca exata ao recodificar); o filtro concat junta.
    cmd = []
    for p in plan.parts:
        cmd += ["-ss", f"{p.offset:.3f}", "-t", f"{p.seconds:.3f}", "-i", str(p.segment.path)]
    n = len(plan.parts)
    # setsar/format igualam as partes; concat exige o mesmo formato em todas.
    chains = "".join(f"[{i}:v:0]setsar=1,format=yuv420p[v{i}];" for i in range(n))
    joined = "".join(f"[v{i}]" for i in range(n))
    graph = f"{chains}{joined}concat=n={n}:v=1:a=0[out]"
    return cmd + ["-filter_complex", graph, "-map", "[out]",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                  "-an", "-movflags", "+faststart", str(out)]


def export_video(segments: list[Segment], start: datetime, end: datetime, out_path: Path,
                 precise: bool | None = None,
                 progress: Callable[[float], None] | None = None,
                 cancel: threading.Event | None = None) -> Path:
    """Exporta [start, end] para `out_path` (MP4). Os buracos sem gravação são pulados.

    precise=None decide sozinho (veja default_precise). progress recebe de 0 a 1. Se `cancel`
    for marcado, o ffmpeg é parado, o arquivo parcial é apagado e sai ExportCancelled.
    """
    plan = plan_export(segments, start, end)
    if not plan.has_recording:
        raise ValueError("Não há gravação no período escolhido.")
    codec = probe_codec(plan.parts[0].segment.path)
    if precise is None:
        precise = default_precise(plan, codec)
    elif not precise and needs_reencode(codec):
        precise = True  # o codec não vai para MP4 sem recodificar
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    fd, list_file = tempfile.mkstemp(suffix=".txt", prefix="ppsec_concat_")
    os.close(fd)
    err_fd, err_file = tempfile.mkstemp(suffix=".log", prefix="ppsec_export_")
    total = plan.recorded_seconds
    try:
        body = _precise_cmd(plan, out) if precise else _copy_cmd(plan, list_file, codec, out)
        cmd = [ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
               "-progress", "pipe:1", "-nostats"] + body
        with os.fdopen(err_fd, "wb") as err:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=err, creationflags=NO_WINDOW)
            cancelled = False
            for raw in proc.stdout:
                if cancel is not None and cancel.is_set():
                    cancelled = True
                    proc.kill()
                    break
                line = raw.decode("ascii", errors="ignore").strip()
                if progress is not None and line.startswith("out_time_us=") and total > 0:
                    try:
                        progress(min(1.0, int(line.split("=", 1)[1]) / 1e6 / total))
                    except ValueError:
                        pass  # "N/A" no começo
            proc.stdout.close()
            code = proc.wait()
        if cancelled or (cancel is not None and cancel.is_set()):
            _unlink(out)
            raise ExportCancelled()
        if code != 0:
            _unlink(out)
            msg = Path(err_file).read_text("utf-8", errors="ignore").strip().splitlines()
            raise RuntimeError(f"O ffmpeg não conseguiu exportar: {msg[-1]}" if msg
                               else "O ffmpeg não conseguiu exportar o vídeo.")
        if progress is not None:
            progress(1.0)
        return out
    finally:
        _unlink(Path(list_file))
        _unlink(Path(err_file))


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def suggested_name(camera: str, start: datetime) -> str:
    """'<câmera>_<data>_<hora>.mp4' sem caracteres que o Windows recusa em nomes de arquivo."""
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", camera).strip(" ._") or "camera"
    return f"{clean}_{start:%Y-%m-%d}_{start:%H-%M-%S}.mp4"


def fmt_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}h{m:02d}min{s:02d}s" if h else (f"{m}min{s:02d}s" if m else f"{s}s")


