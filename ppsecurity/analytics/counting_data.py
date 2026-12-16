"""Contagem de pessoas no banco: perfis "Quem não contar", configuração dos contadores e
relatório por hora (com exportação CSV/XLSX). Só na thread da interface (usa o banco)."""
from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select

from ..ai import appearance, counting
from ..core.db import (
    COUNT_IN, COUNT_OUT, CountRecord, ExclusionProfile, ExclusionSample, PeopleCounter,
    UniformSample, get_setting, session, set_setting,
)


# --- perfis -------------------------------------------------------------------
def profile_model(p: ExclusionProfile) -> counting.Profile:
    samples = [d for d in (appearance.from_bytes(s.descriptor) for s in p.samples) if d]
    return counting.Profile(p.id, p.name, float(p.strictness or 0.5),
                            counting.REQUIRE.get(p.require, "both"), samples, p.color or "",
                            counting.COLOR_REGIONS.get(p.color_region, "upper"),
                            p.cord_color or "")


def load_profiles(only_enabled: bool = True) -> list[counting.Profile]:
    q = select(ExclusionProfile).order_by(ExclusionProfile.name)
    if only_enabled:
        q = q.where(ExclusionProfile.enabled.is_(True))
    return [m for m in (profile_model(p) for p in session().scalars(q)) if m.has_clothes or m.cord]


def cord_in_use() -> bool:
    """Algum perfil ativo usa o cordão? (precisa da imagem principal: no secundário ele some)"""
    return any(p.cord for p in load_profiles())


def migrate_legacy_uniforms() -> int:
    """Fotos de fardamento da versão anterior viram o perfil "Fardamento" (uma vez só)."""
    if get_setting("uniforms_migrated", "0") == "1":
        return 0
    from ..ui.crop import read_image  # leitura de arquivo com acento no caminho
    olds = list(session().scalars(select(UniformSample)))
    added = 0
    if olds:
        prof = ExclusionProfile(name="Fardamento", require="Só a roupa de cima")
        session().add(prof)
        for u in olds:
            img = read_image(u.image_path) if u.image_path and Path(u.image_path).is_file() else None
            if img is None:
                continue
            h, w = img.shape[:2]
            part = "" if h > 1.4 * w else "upper"  # foto em pé = pessoa; senão, só a peça
            desc = appearance.describe(img, None, part or None)
            prof.samples.append(ExclusionSample(image_path=u.image_path, part=part,
                                                descriptor=appearance.to_bytes(desc)))
            added += 1
    set_setting("uniforms_migrated", "1")
    session().commit()
    return added


def redescribe_overhead_samples() -> int:
    """Refaz (uma vez) a descrição das fotos de perfil guardadas com a versão anterior.

    v1: fotos da câmera de teto tinham a "roupa de cima" lida no meio (cabelo), não nos ombros.
    v2 (13/11/2026): o fundo (chão) passou a ser descontado e a nota mudou de escala.
    """
    if get_setting("samples_bg_v2", "0") == "1":
        return 0
    from ..ui.crop import read_image  # leitura de arquivo com acento no caminho
    done = 0
    for smp in session().scalars(select(ExclusionSample)):
        if not smp.image_path or not Path(smp.image_path).is_file():
            continue
        img = read_image(smp.image_path)
        if img is None:
            continue
        smp.descriptor = appearance.to_bytes(appearance.describe(img, None, smp.part or None))
        done += 1
    set_setting("samples_overhead_v1", "1")
    set_setting("samples_bg_v2", "1")
    session().commit()
    return done


# --- contadores -----------------------------------------------------------------
def parse_ids(text: str) -> list[int]:
    return [int(x) for x in (text or "").split(",") if x.strip().isdigit()]


def load_json(text: str, default):
    try:
        v = json.loads(text or "")
    except ValueError:
        return default
    return v if isinstance(v, type(default)) else default


def counter_config(c: PeopleCounter) -> dict:
    """Foto da configuração de um contador para a thread da câmera (sem objetos do banco)."""
    return {"id": c.id, "points": load_json(c.points, []),
            "entry_direction": c.entry_direction, "mode": c.mode,
            "exclude_uniform": bool(c.exclude_uniform),
            "uniform_sensitivity": c.uniform_sensitivity,
            "schedule_start": c.schedule_start or "00:00",
            "schedule_end": c.schedule_end or "23:59",
            "schedule_days": c.schedule_days or "1111111",
            "ignore_zones": load_json(c.ignore_zones, []),
            "dedupe_minutes": int(c.dedupe_minutes or 0),
            "min_height": float(c.min_height or 0),
            "min_seconds": float(c.min_seconds or 0),
            "profile_ids": parse_ids(c.profile_ids)}


# --- relatório por hora ---------------------------------------------------------
COMPARE_DAY = "Período anterior"
COMPARE_WEEK = "Mesmo período da semana anterior"
COMPARES = [COMPARE_DAY, COMPARE_WEEK]


@dataclass
class HourlyReport:
    counters: str
    start: date
    end: date                       # inclusive
    compare: str
    prev_start: date
    prev_end: date
    hours: list[int] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)   # hour, entries, exits, excluded, prev_*
    totals: dict = field(default_factory=dict)
    prev_totals: dict = field(default_factory=dict)
    reasons: dict = field(default_factory=dict)      # motivo -> quantos não contados

    @property
    def period(self) -> str:
        if self.start == self.end:
            return f"{self.start:%d/%m/%Y}"
        return f"{self.start:%d/%m/%Y} a {self.end:%d/%m/%Y}"

    @property
    def prev_period(self) -> str:
        if self.prev_start == self.prev_end:
            return f"{self.prev_start:%d/%m/%Y}"
        return f"{self.prev_start:%d/%m/%Y} a {self.prev_end:%d/%m/%Y}"


def _by_hour(ids: list[int], start: date, end: date) -> dict:
    s = datetime.combine(start, datetime.min.time())
    e = datetime.combine(end + timedelta(days=1), datetime.min.time())
    hour = func.strftime("%H", CountRecord.created_at)
    q = (select(hour, CountRecord.direction, CountRecord.counted, func.count(CountRecord.id))
         .where(CountRecord.created_at >= s, CountRecord.created_at < e))
    if ids:
        q = q.where(CountRecord.counter_id.in_(ids))
    out: dict[int, dict] = {}
    for h, direction, counted, n in session().execute(q.group_by(hour, CountRecord.direction,
                                                                 CountRecord.counted)):
        row = out.setdefault(int(h), {"entries": 0, "exits": 0, "excluded": 0})
        if not counted:
            row["excluded"] += n
        elif direction == COUNT_IN:
            row["entries"] += n
        elif direction == COUNT_OUT:
            row["exits"] += n
    return out


def hourly_report(counter_ids: list[int] | None, start: date, end: date | None = None,
                  compare: str = COMPARE_DAY) -> HourlyReport:
    """Entradas/saídas por hora no período, só nas horas dentro do horário dos contadores."""
    end = end or start
    if end < start:
        start, end = end, start
    counters = list(session().scalars(select(PeopleCounter).order_by(PeopleCounter.name)))
    chosen = [c for c in counters if not counter_ids or c.id in counter_ids]
    ids = [c.id for c in chosen] if counter_ids else []
    days = (end - start).days + 1
    shift = timedelta(days=7) if compare == COMPARE_WEEK else timedelta(days=days)
    rep = HourlyReport(", ".join(c.name for c in chosen) if counter_ids else "Todos os contadores",
                       start, end, compare, start - shift, end - shift)
    hours: set[int] = set()
    for c in chosen or counters:
        hours |= set(counting.schedule_hours(c.schedule_start or "00:00", c.schedule_end or "23:59"))
    if not chosen and not counters:
        hours = set(range(24))
    rep.hours = sorted(hours)
    cur = _by_hour(ids, start, end)
    prev = _by_hour(ids, rep.prev_start, rep.prev_end)
    zero = {"entries": 0, "exits": 0, "excluded": 0}
    for h in rep.hours:
        c, p = cur.get(h, zero), prev.get(h, zero)
        rep.rows.append({"hour": h, **c, "prev_entries": p["entries"], "prev_exits": p["exits"]})
    for key in ("entries", "exits", "excluded"):
        rep.totals[key] = sum(r[key] for r in rep.rows)
        rep.prev_totals[key] = sum(prev.get(h, zero)[key] for h in rep.hours)
    s = datetime.combine(start, datetime.min.time())
    e = datetime.combine(end + timedelta(days=1), datetime.min.time())
    q = (select(CountRecord.reason, func.count(CountRecord.id))
         .where(CountRecord.created_at >= s, CountRecord.created_at < e,
                CountRecord.counted.is_(False)))
    if ids:
        q = q.where(CountRecord.counter_id.in_(ids))
    rep.reasons = {(r or "Outro"): n for r, n in session().execute(q.group_by(CountRecord.reason))}
    return rep


def hour_label(h: int) -> str:
    return f"{h:02d}:00–{(h + 1) % 24:02d}:00"


def _diff(cur: int, prev: int) -> str:
    if prev == 0:
        return "—" if cur == 0 else "novo"
    pct = (cur - prev) / prev * 100
    return f"{pct:+.0f}%"


def table_rows(rep: HourlyReport) -> tuple[list[str], list[list]]:
    head = ["Hora", "Entradas", "Saídas", "Não contados", "Entradas (comparação)",
            "Saídas (comparação)", "Variação das entradas"]
    rows = [[hour_label(r["hour"]), r["entries"], r["exits"], r["excluded"], r["prev_entries"],
             r["prev_exits"], _diff(r["entries"], r["prev_entries"])] for r in rep.rows]
    t, p = rep.totals, rep.prev_totals
    rows.append(["Total", t.get("entries", 0), t.get("exits", 0), t.get("excluded", 0),
                 p.get("entries", 0), p.get("exits", 0), _diff(t.get("entries", 0),
                                                               p.get("entries", 0))])
    return head, rows


def export_csv(rep: HourlyReport, path) -> Path:
    path = Path(path)
    head, rows = table_rows(rep)
    with path.open("w", newline="", encoding="utf-8-sig") as f:  # BOM: o Excel abre com acento
        w = csv.writer(f, delimiter=";")
        w.writerow(["Contagem de pessoas por hora"])
        w.writerow(["Contador", rep.counters])
        w.writerow(["Período", rep.period])
        w.writerow(["Comparação", f"{rep.compare} ({rep.prev_period})"])
        w.writerow([])
        w.writerow(head)
        w.writerows(rows)
    return path


def export_xlsx(rep: HourlyReport, path) -> Path:
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Alignment, Font, PatternFill

    path = Path(path)
    head, rows = table_rows(rep)
    wb = Workbook()
    ws = wb.active
    ws.title = "Contagem por hora"
    ws["A1"] = "Contagem de pessoas por hora"
    ws["A1"].font = Font(bold=True, size=14)
    info = [("Contador", rep.counters), ("Período", rep.period),
            ("Comparação", f"{rep.compare} ({rep.prev_period})"),
            ("Gerado em", f"{datetime.now():%d/%m/%Y %H:%M}")]
    for i, (k, v) in enumerate(info, start=2):
        ws.cell(i, 1, k).font = Font(bold=True)
        ws.cell(i, 2, v)
    top = len(info) + 3
    fill = PatternFill("solid", fgColor="F2A33A")
    for j, h in enumerate(head, start=1):
        c = ws.cell(top, j, h)
        c.font = Font(bold=True)
        c.fill = fill
        c.alignment = Alignment(horizontal="center", wrap_text=True)
    for i, row in enumerate(rows, start=top + 1):
        for j, v in enumerate(row, start=1):
            c = ws.cell(i, j, v)
            if row[0] == "Total":
                c.font = Font(bold=True)
    for j, width in enumerate((16, 11, 11, 14, 14, 14, 14), start=1):
        ws.column_dimensions[chr(64 + j)].width = width
    if len(rows) > 1:
        chart = BarChart()
        chart.title = "Entradas e saídas por hora"
        chart.y_axis.title = "Pessoas"
        last = top + len(rows) - 1  # sem a linha de total
        data = Reference(ws, min_col=2, max_col=3, min_row=top, max_row=last)
        cats = Reference(ws, min_col=1, min_row=top + 1, max_row=last)
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.height, chart.width = 8, 18
        ws.add_chart(chart, f"I{top}")
    wb.save(path)
    return path
