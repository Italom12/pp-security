"""Arquivos de gravação: índice por canal e dia, limpeza por prazo e espaço, exportação.

Organização no disco: <pasta>/<id do canal>/AAAAMMDD_HHMMSS.mkv (início do trecho).
"""
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from ..config import SEGMENT_SECONDS
from .ffmpeg import NO_WINDOW, ffmpeg_exe

EXT = ".mkv"
NAME_FORMAT = "%Y%m%d_%H%M%S"


@dataclass
class Segment:
    path: Path
    start: datetime
    end: datetime

    @property
    def seconds(self) -> float:
        return (self.end - self.start).total_seconds()


def channel_dir(root: Path, channel_id: int) -> Path:
    return Path(root) / str(channel_id)


def parse_start(path: Path) -> datetime | None:
    try:
        return datetime.strptime(path.stem, NAME_FORMAT)
    except ValueError:
        return None


def _all_segments(root: Path, channel_id: int) -> list[Segment]:
    folder = channel_dir(root, channel_id)
    if not folder.is_dir():
        return []
    files = sorted((p, s) for p in folder.glob(f"*{EXT}") if (s := parse_start(p)) is not None)
    segments = []
    for i, (path, start) in enumerate(files):
        try:
            end = datetime.fromtimestamp(path.stat().st_mtime)
        except OSError:
            continue
        # O trecho que está sendo gravado agora pode não ter a data de modificação atualizada
        # (Windows), então vale até o momento atual.
        if i + 1 == len(files) and datetime.now() - start < timedelta(seconds=SEGMENT_SECONDS * 2):
            end = max(end, datetime.now())
        # O fim é a última escrita do arquivo, limitado ao início do próximo e a 2x o tamanho padrão.
        end = min(end, start + timedelta(seconds=SEGMENT_SECONDS * 2))
        if i + 1 < len(files):
            end = min(end, files[i + 1][1])
        if end > start:
            segments.append(Segment(path, start, end))
    return segments


def list_segments(root: Path, channel_id: int, day: date | None = None) -> list[Segment]:
    segments = _all_segments(root, channel_id)
    if day is None:
        return segments
    day_start = datetime.combine(day, time.min)
    day_end = day_start + timedelta(days=1)
    return [s for s in segments if s.end > day_start and s.start < day_end]


def days_with_recordings(root: Path, channel_id: int) -> set[date]:
    folder = channel_dir(root, channel_id)
    if not folder.is_dir():
        return set()
    return {s.date() for p in folder.glob(f"*{EXT}") if (s := parse_start(p)) is not None}


def locate(segments: list[Segment], when: datetime) -> tuple[int, float] | None:
    """Trecho e deslocamento (s) para começar em `when`; se cair num buraco, vai ao próximo trecho."""
    for i, s in enumerate(segments):
        if s.start <= when < s.end:
            return i, (when - s.start).total_seconds()
        if s.start > when:
            return i, 0.0
    return None


def cleanup(root: Path, retention_days: int, min_free_gb: float,
            channel_days: dict[int, int] | None = None) -> int:
    """Apaga gravações vencidas e, se faltar espaço, as mais antigas. Devolve quantas apagou.

    `channel_days` dá um prazo próprio por canal (id -> dias), por exemplo o prazo do NVR;
    os demais canais usam `retention_days`."""
    root = Path(root)
    if not root.is_dir():
        return 0
    files = sorted(
        ((s, p) for p in root.glob(f"*/*{EXT}") if (s := parse_start(p)) is not None),
        key=lambda item: item[0],
    )
    deleted = 0
    now = datetime.now()
    limits: dict[str, datetime] = {}
    for channel_id, days in (channel_days or {}).items():
        limits[str(channel_id)] = now - timedelta(days=days)
    default_limit = now - timedelta(days=retention_days)
    # Trecho vencido nunca está sendo gravado, então o prazo vale mesmo para o último do canal.
    keep = []
    for start, path in files:
        if start < limits.get(path.parent.name, default_limit) and _remove(path):
            deleted += 1
        else:
            keep.append((start, path))
    # Por espaço, nunca apaga o trecho mais recente de cada canal (pode estar sendo gravado).
    newest = {}
    for start, path in keep:
        newest[path.parent] = path
    for start, path in keep:
        if shutil.disk_usage(root).free / 1024 ** 3 >= min_free_gb:
            break
        if newest.get(path.parent) != path and _remove(path):
            deleted += 1
    return deleted


def _remove(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except OSError:
        return False


def disk_info(root: Path) -> tuple[float, float]:
    """(GB livres, GB totais) do disco onde ficam as gravações."""
    target = Path(root)
    while not target.exists() and target.parent != target:
        target = target.parent
    usage = shutil.disk_usage(target)
    return usage.free / 1024 ** 3, usage.total / 1024 ** 3


def folder_size(root: Path) -> int:
    """Bytes ocupados por todas as gravações."""
    total = 0
    root = Path(root)
    if not root.is_dir():
        return 0
    for p in root.glob(f"*/*{EXT}"):
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return total


def usage_rate(root: Path, channel_ids, hours: float = 24) -> tuple[float, float]:
    """Quanto esses canais gravam: (bytes por hora, horas medidas), pelos trechos recentes.

    Mede do trecho mais antigo dentro da janela até agora, então uma agenda que grava só
    de dia já entra na conta. Se a gravação começou há pouco, projeta pelo ritmo atual."""
    now = datetime.now()
    since = now - timedelta(hours=hours)
    total = 0
    first: datetime | None = None
    for channel_id in channel_ids:
        folder = channel_dir(root, channel_id)
        if not folder.is_dir():
            continue
        for p in folder.glob(f"*{EXT}"):
            start = parse_start(p)
            if start is None or start < since:
                continue
            try:
                total += p.stat().st_size
            except OSError:
                continue
            if first is None or start < first:
                first = start
    if not total or first is None:
        return 0.0, 0.0
    span_h = max((now - first).total_seconds(), SEGMENT_SECONDS) / 3600
    return total / span_h, span_h


def estimate_days(rate_bph: float, usable_bytes: float,
                  others: list[tuple[float, int]] = ()) -> float | None:
    """Quantos dias deste dispositivo cabem no espaço, descontando o que os outros vão ocupar.

    `others`: (bytes por hora, dias guardados) dos demais dispositivos. Se eles sozinhos
    já enchem o disco, vale a parte proporcional (o disco apaga o mais antigo de todos).
    None quando não há medição."""
    if rate_bph <= 0:
        return None
    others_need = sum(r * 24 * d for r, d in others)
    total_rate = rate_bph + sum(r for r, _ in others)
    by_leftover = (usable_bytes - others_need) / (rate_bph * 24)
    by_share = usable_bytes / (total_rate * 24)
    return max(0.0, by_leftover, by_share)


def estimate_all(rates: dict[int, float], days: dict[int, int],
                 usable_bytes: float) -> dict[int, float | None]:
    """Dias que cabem para cada dispositivo (id -> dias ou None), dado o ritmo e o prazo de cada um."""
    out: dict[int, float | None] = {}
    for dev_id, rate in rates.items():
        others = [(r, days.get(other, 0)) for other, r in rates.items() if other != dev_id and r > 0]
        out[dev_id] = estimate_days(rate, usable_bytes, others)
    return out


def export_clip(segments: list[Segment], start: datetime, end: datetime, out_path: Path) -> Path:
    """Junta o trecho [start, end] num MP4 (só vídeo, sem recodificar)."""
    parts = [s for s in segments if s.end > start and s.start < end]
    if not parts:
        raise ValueError("Não há gravação no período escolhido.")
    lines = []
    for s in parts:
        quoted = s.path.as_posix().replace("'", "'\\''")
        lines.append(f"file '{quoted}'")
        if start > s.start:
            lines.append(f"inpoint {(start - s.start).total_seconds():.3f}")
        if end < s.end:
            lines.append(f"outpoint {(end - s.start).total_seconds():.3f}")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, list_file = tempfile.mkstemp(suffix=".txt", prefix="ppsec_concat_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        cmd = [ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
               "-f", "concat", "-safe", "0", "-i", list_file,
               "-map", "0:v:0", "-c:v", "copy", "-an", "-movflags", "+faststart", str(out_path)]
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                                creationflags=NO_WINDOW, timeout=900)
        if result.returncode != 0:
            msg = result.stderr.decode("utf-8", errors="ignore").strip().splitlines()
            raise RuntimeError(msg[-1] if msg else "Falha ao exportar o vídeo.")
    finally:
        os.unlink(list_file)
    return out_path
