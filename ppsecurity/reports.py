"""Relatórios: consultas agregadas no banco, gráfico de barras e exportação em CSV e PDF."""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

from PySide6.QtCore import QMarginsF, QRectF, Qt, QUrl
from PySide6.QtGui import (
    QColor, QFont, QImage, QLinearGradient, QPageLayout, QPageSize, QPainter, QPainterPath,
    QPdfWriter, QTextDocument,
)
from sqlalchemy import distinct, func, select

from .ai.plates import display as plate_display
from .config import APP_NAME
from .core import auth
from .core.db import (
    EV_OFFLINE, EVENT_CLAIMED, EVENT_DONE, EVENT_PENDING, AuditLog, Channel, CountRecord, Device,
    Event, FaceCapture, FaceGroup, Person, PeopleCounter, PlateRead, Vehicle, VehicleGroup,
    COUNT_IN, COUNT_OUT, session,
)

# --- catálogo ------------------------------------------------------------------
R_EVENTS = "events"
R_PLATES = "plates"
R_FACES = "faces"
R_COUNTING = "counting"
R_DEVICES = "devices"
R_AUDIT = "audit"


@dataclass(frozen=True)
class ReportKind:
    key: str
    title: str
    text: str
    channel_filter: bool  # filtra por canal (e, portanto, por dispositivo)
    device_filter: bool
    admin_only: bool = False


REPORTS = [
    ReportKind(R_EVENTS, "Eventos e alarmes", "Quantidades, situação e tempo de atendimento.",
               True, True),
    ReportKind(R_PLATES, "Placas", "Leituras, placas mais vistas e alertas.", True, True),
    ReportKind(R_FACES, "Reconhecimento facial", "Reconhecimentos por pessoa e grupo.", True, True),
    ReportKind(R_COUNTING, "Contagem de pessoas", "Entradas e saídas por contador.", True, True),
    ReportKind(R_DEVICES, "Disponibilidade dos dispositivos", "Quedas no período e quem está "
               "offline agora.", False, True),
    ReportKind(R_AUDIT, "Registro de operações", "Quem fez o quê no programa.", False, False,
               admin_only=True),
]
BY_KEY = {r.key: r for r in REPORTS}


def available_reports() -> list[ReportKind]:
    """O registro de operações é só para quem pode abrir a tela de usuários (administrador)."""
    return [r for r in REPORTS if not r.admin_only or auth.can_open("users")]


# --- período -------------------------------------------------------------------
PERIODS = ["Hoje", "Ontem", "Últimos 7 dias", "Últimos 30 dias", "Este mês", "Personalizado"]
MAX_DAYS = 366


def period_range(name: str, first: date | None = None, last: date | None = None,
                 today: date | None = None) -> tuple[datetime, datetime]:
    """(início, fim) do período; o fim é exclusivo (meia-noite do dia seguinte)."""
    today = today or date.today()
    if name == "Hoje":
        a, b = today, today
    elif name == "Ontem":
        a = b = today - timedelta(days=1)
    elif name == "Últimos 7 dias":
        a, b = today - timedelta(days=6), today
    elif name == "Últimos 30 dias":
        a, b = today - timedelta(days=29), today
    elif name == "Este mês":
        a, b = today.replace(day=1), today
    else:
        a, b = first or today, last or today
        if b < a:
            a, b = b, a
        a = max(a, b - timedelta(days=MAX_DAYS - 1))
    return datetime.combine(a, time()), datetime.combine(b + timedelta(days=1), time())


def period_text(start: datetime, end: datetime) -> str:
    last = (end - timedelta(seconds=1)).date()
    if start.date() == last:
        return f"{start:%d/%m/%Y}"
    return f"{start:%d/%m/%Y} a {last:%d/%m/%Y}"


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    m = s // 60
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} d {h} h" if h else f"{d} d"


def _n(value: int, one: str, many: str) -> str:
    return f"{value:,} {one if value == 1 else many}".replace(",", ".")


# --- resultado -----------------------------------------------------------------
@dataclass
class Report:
    key: str
    title: str
    start: datetime
    end: datetime
    summary: str = ""
    metrics: list[tuple[str, str]] = field(default_factory=list)  # (rótulo, valor)
    chart_title: str = ""
    chart: list[tuple[str, float]] = field(default_factory=list)  # (rótulo, valor)
    columns: list[str] = field(default_factory=list)
    rows: list[list] = field(default_factory=list)
    filters: str = ""  # texto dos filtros usados, para o cabeçalho do PDF

    @property
    def period(self) -> str:
        return period_text(self.start, self.end)


def _hourly(start: datetime, end: datetime) -> bool:
    return end - start <= timedelta(days=1)


def _bucket(col, hourly: bool):
    return func.strftime("%H", col) if hourly else func.date(col)


def _series(start: datetime, end: datetime, counts: dict) -> list[tuple[str, float]]:
    """Preenche com zero as horas ou os dias sem registro."""
    if _hourly(start, end):
        return [(f"{h:02d}h", counts.get(f"{h:02d}", 0)) for h in range(24)]
    out, d, last = [], start.date(), (end - timedelta(seconds=1)).date()
    while d <= last:
        out.append((f"{d:%d/%m}", counts.get(d.isoformat(), 0)))
        d += timedelta(days=1)
    return out


def _per_bucket(model, start, end, *where) -> list[tuple[str, float]]:
    b = _bucket(model.created_at, _hourly(start, end))
    q = (select(b, func.count(model.id))
         .where(model.created_at >= start, model.created_at < end, *where).group_by(b))
    return _series(start, end, dict(session().execute(q).all()))


def _channel_where(col, channel_id: int | None, device_id: int | None) -> list:
    if channel_id:
        return [col == channel_id]
    if device_id:
        return [col.in_(select(Channel.id).where(Channel.device_id == device_id))]
    return []


def _chart_label(start, end, what: str) -> str:
    return f"{what} por hora" if _hourly(start, end) else f"{what} por dia"


# --- relatórios ----------------------------------------------------------------
def _events(r: Report, channel_id, device_id) -> None:
    where = [Event.created_at >= r.start, Event.created_at < r.end,
             *_channel_where(Event.channel_id, channel_id, device_id)]
    s = session()

    def grouped(col):
        q = select(col, func.count(Event.id)).where(*where).group_by(col).order_by(
            func.count(Event.id).desc())
        return s.execute(q).all()

    by_kind, by_prio, by_status = grouped(Event.kind), grouped(Event.priority), grouped(Event.status)
    secs = (func.julianday(Event.handled_at) - func.julianday(Event.created_at)) * 86400
    avg_all = s.scalar(select(func.avg(secs)).where(*where, Event.handled_at.is_not(None)))
    by_user = s.execute(
        select(Event.handled_by, func.count(Event.id), func.avg(secs))
        .where(*where, Event.handled_by != "").group_by(Event.handled_by)
        .order_by(func.count(Event.id).desc())).all()

    total = sum(n for _, n in by_status)
    status = dict(by_status)
    pending, claimed, done = (status.get(EVENT_PENDING, 0), status.get(EVENT_CLAIMED, 0),
                              status.get(EVENT_DONE, 0))
    r.metrics = [("Eventos", f"{total}"), ("Pendentes", f"{pending}"),
                 ("Tratados", f"{done}"), ("Tempo médio de atendimento", fmt_duration(avg_all))]
    if total == 0:
        r.summary = "Nenhum evento no período."
    else:
        parts = [f"No período houve {_n(total, 'evento', 'eventos')}."]
        if pending or claimed:
            parts.append(f"{_n(pending, 'continua pendente', 'continuam pendentes')} e "
                         f"{_n(claimed, 'está em atendimento', 'estão em atendimento')}.")
        else:
            parts.append("Todos foram tratados.")
        if avg_all is not None:
            parts.append(f"O tempo médio até o tratamento foi de {fmt_duration(avg_all)}.")
        parts.append(f"O tipo mais comum foi {by_kind[0][0].lower()} ({by_kind[0][1]}).")
        r.summary = " ".join(parts)
    r.chart_title = _chart_label(r.start, r.end, "Eventos")
    r.chart = _per_bucket(Event, r.start, r.end, *where[2:])
    r.columns = ["Agrupamento", "Item", "Eventos", "Tempo médio de atendimento"]
    r.rows = ([["Tipo", k, n, ""] for k, n in by_kind]
              + [["Prioridade", k, n, ""] for k, n in by_prio]
              + [["Situação", k, n, ""] for k, n in by_status]
              + [["Atendido por", u, n, fmt_duration(a)] for u, n, a in by_user])


def _plates(r: Report, channel_id, device_id) -> None:
    where = [PlateRead.created_at >= r.start, PlateRead.created_at < r.end,
             *_channel_where(PlateRead.channel_id, channel_id, device_id)]
    s = session()
    total = s.scalar(select(func.count(PlateRead.id)).where(*where)) or 0
    distinct_plates = s.scalar(select(func.count(distinct(PlateRead.plate))).where(*where)) or 0
    alerts = s.execute(
        select(VehicleGroup.name, func.count(PlateRead.id))
        .join(Vehicle, Vehicle.plate == PlateRead.plate)
        .join(VehicleGroup, VehicleGroup.id == Vehicle.group_id)
        .where(*where, VehicleGroup.alarm.is_(True))
        .group_by(VehicleGroup.name).order_by(func.count(PlateRead.id).desc())).all()
    n_alerts = sum(n for _, n in alerts)
    top = s.execute(
        select(PlateRead.plate, func.count(PlateRead.id), func.min(PlateRead.created_at),
               func.max(PlateRead.created_at))
        .where(*where).group_by(PlateRead.plate)
        .order_by(func.count(PlateRead.id).desc(), PlateRead.plate).limit(100)).all()
    vehicles = {v.plate: v for v in s.scalars(
        select(Vehicle).where(Vehicle.plate.in_([t[0] for t in top])))} if top else {}

    r.metrics = [("Leituras", f"{total}"), ("Placas diferentes", f"{distinct_plates}"),
                 ("Leituras em listas de alerta", f"{n_alerts}")]
    if total == 0:
        r.summary = "Nenhuma placa lida no período."
    else:
        parts = [f"Foram {_n(total, 'leitura', 'leituras')} de "
                 f"{_n(distinct_plates, 'placa diferente', 'placas diferentes')}."]
        if alerts:
            groups = ", ".join(f"{g} ({n})" for g, n in alerts)
            parts.append(f"{_n(n_alerts, 'leitura foi', 'leituras foram')} de veículos em "
                         f"listas de alerta: {groups}.")
        else:
            parts.append("Nenhum veículo das listas de alerta passou.")
        parts.append(f"A placa mais vista foi {plate_display(top[0][0])} ({top[0][1]}).")
        r.summary = " ".join(parts)
    r.chart_title = _chart_label(r.start, r.end, "Leituras")
    r.chart = _per_bucket(PlateRead, r.start, r.end, *where[2:])
    r.columns = ["Placa", "Leituras", "Primeira", "Última", "Grupo", "Proprietário"]
    r.rows = []
    for plate, n, first, last in top:
        v = vehicles.get(plate)
        r.rows.append([plate_display(plate), n, _dt(first), _dt(last),
                       v.group.name if v and v.group else "", v.owner if v else ""])


def _faces(r: Report, channel_id, device_id) -> None:
    where = [FaceCapture.created_at >= r.start, FaceCapture.created_at < r.end,
             *_channel_where(FaceCapture.channel_id, channel_id, device_id)]
    s = session()
    by_person = s.execute(
        select(Person.name, FaceGroup.name, func.count(FaceCapture.id),
               func.max(FaceCapture.created_at))
        .join(Person, Person.id == FaceCapture.person_id)
        .outerjoin(FaceGroup, FaceGroup.id == Person.group_id)
        .where(*where).group_by(Person.id)
        .order_by(func.count(FaceCapture.id).desc()).limit(200)).all()
    by_group = s.execute(
        select(FaceGroup.name, func.count(FaceCapture.id))
        .join(Person, Person.id == FaceCapture.person_id)
        .outerjoin(FaceGroup, FaceGroup.id == Person.group_id)
        .where(*where).group_by(FaceGroup.name)
        .order_by(func.count(FaceCapture.id).desc())).all()
    unknown, last_unknown = s.execute(
        select(func.count(FaceCapture.id), func.max(FaceCapture.created_at))
        .where(*where, FaceCapture.person_id.is_(None))).one()
    known = sum(n for _, n in by_group)
    people = s.scalar(select(func.count(distinct(FaceCapture.person_id)))
                      .where(*where, FaceCapture.person_id.is_not(None))) or 0

    r.metrics = [("Reconhecimentos", f"{known}"), ("Pessoas diferentes", f"{people}")]
    if unknown:
        r.metrics.append(("Rostos desconhecidos guardados", f"{unknown}"))
    if known == 0 and not unknown:
        r.summary = "Nenhum rosto reconhecido no período."
    else:
        parts = [f"Foram {_n(known, 'reconhecimento', 'reconhecimentos')} de "
                 f"{_n(people, 'pessoa', 'pessoas')}."]
        if by_group:
            parts.append("Por grupo: " + ", ".join(f"{g or 'Sem grupo'} ({n})"
                                                   for g, n in by_group) + ".")
        if unknown:
            parts.append(f"Também ficaram guardados {_n(unknown, 'rosto desconhecido', 'rostos desconhecidos')}.")
        r.summary = " ".join(parts)
    r.chart_title = _chart_label(r.start, r.end, "Reconhecimentos")
    r.chart = _per_bucket(FaceCapture, r.start, r.end, FaceCapture.person_id.is_not(None),
                          *where[2:])
    r.columns = ["Pessoa", "Grupo", "Reconhecimentos", "Última vez"]
    r.rows = [[name, group or "Sem grupo", n, _dt(last)] for name, group, n, last in by_person]
    if unknown:
        r.rows.append(["Desconhecidos", "", unknown, _dt(last_unknown)])
    # LGPD: consulta a dados pessoais fica registrada
    auth.audit("Relatório facial", r.period + (f" ({r.filters})" if r.filters else ""))


def _counting(r: Report, channel_id, device_id) -> None:
    counters = list(session().scalars(
        select(PeopleCounter).where(*_channel_where(PeopleCounter.channel_id, channel_id, device_id))
        .order_by(PeopleCounter.name)))
    ids = [c.id for c in counters]
    where = [CountRecord.created_at >= r.start, CountRecord.created_at < r.end,
             CountRecord.counter_id.in_(ids)]
    s = session()
    totals = s.execute(
        select(CountRecord.counter_id, CountRecord.direction, CountRecord.counted,
               func.count(CountRecord.id))
        .where(*where).group_by(CountRecord.counter_id, CountRecord.direction,
                                CountRecord.counted)).all() if ids else []
    hour = func.strftime("%H", CountRecord.created_at)
    peaks = s.execute(
        select(CountRecord.counter_id, hour, func.count(CountRecord.id))
        .where(*where, CountRecord.counted.is_(True), CountRecord.direction == COUNT_IN)
        .group_by(CountRecord.counter_id, hour)).all() if ids else []
    stats = {cid: {"in": 0, "out": 0, "skip": 0} for cid in ids}
    for cid, direction, counted, n in totals:
        if not counted:
            stats[cid]["skip"] += n
        elif direction == COUNT_IN:
            stats[cid]["in"] += n
        elif direction == COUNT_OUT:
            stats[cid]["out"] += n
    peak: dict[int, tuple[str, int]] = {}
    for cid, h, n in peaks:
        if n > peak.get(cid, ("", 0))[1]:
            peak[cid] = (h, n)

    total_in = sum(v["in"] for v in stats.values())
    total_out = sum(v["out"] for v in stats.values())
    skipped = sum(v["skip"] for v in stats.values())
    r.metrics = [("Entradas", f"{total_in}"), ("Saídas", f"{total_out}"),
                 ("Não contados", f"{skipped}")]
    if not counters:
        r.summary = "Nenhum contador configurado. Crie um na tela Contagem de pessoas."
    elif total_in == 0 and total_out == 0:
        r.summary = "Nenhuma entrada registrada no período."
    else:
        parts = [f"Entraram {_n(total_in, 'pessoa', 'pessoas')}"
                 + (f" e saíram {total_out}." if total_out else ".")]
        best = max(counters, key=lambda c: stats[c.id]["in"])
        parts.append(f"O contador com mais entradas foi {best.name} ({stats[best.id]['in']}).")
        if skipped:
            parts.append(f"{_n(skipped, 'passagem não foi contada', 'passagens não foram contadas')}"
                         " (fardamento ou criança de colo).")
        r.summary = " ".join(parts)
    r.chart_title = _chart_label(r.start, r.end, "Entradas")
    r.chart = _per_bucket(CountRecord, r.start, r.end, *where[2:], CountRecord.counted.is_(True),
                          CountRecord.direction == COUNT_IN) if ids else _series(r.start, r.end, {})
    r.columns = ["Contador", "Câmera", "Entradas", "Saídas", "Não contados", "Horário de pico"]
    r.rows = []
    for c in counters:
        st = stats[c.id]
        h = peak.get(c.id)
        r.rows.append([c.name, c.channel.name if c.channel else "", st["in"], st["out"],
                       st["skip"], f"{h[0]}h ({h[1]})" if h else ""])


_OFFLINE_SUFFIX = " ficou offline"


def _devices(r: Report, _channel_id, device_id) -> None:
    s = session()
    devices = list(s.scalars(select(Device).order_by(Device.name)))
    if device_id:
        devices = [d for d in devices if d.id == device_id]
    by_name = {d.name: d for d in devices}
    # O evento de queda guarda o nome do dispositivo no título (sem canal).
    rows = s.execute(
        select(Event.title, Channel.device_id, func.count(Event.id), func.max(Event.created_at))
        .outerjoin(Channel, Channel.id == Event.channel_id)
        .where(Event.kind == EV_OFFLINE, Event.created_at >= r.start, Event.created_at < r.end)
        .group_by(Event.title, Channel.device_id)).all()
    drops: dict[int, list] = {}
    for title, dev_id, n, last in rows:
        dev = next((d for d in devices if d.id == dev_id), None) if dev_id else \
            by_name.get(title[:-len(_OFFLINE_SUFFIX)] if title.endswith(_OFFLINE_SUFFIX) else title)
        if dev is None:
            continue
        cur = drops.setdefault(dev.id, [0, None])
        cur[0] += n
        cur[1] = max(cur[1], last) if cur[1] else last
    offline_now = [d for d in devices if not d.online]
    total = sum(v[0] for v in drops.values())
    r.metrics = [("Dispositivos", f"{len(devices)}"), ("Offline agora", f"{len(offline_now)}"),
                 ("Quedas no período", f"{total}")]
    parts = []
    if not devices:
        parts.append("Nenhum dispositivo cadastrado.")
    elif offline_now:
        parts.append(f"{_n(len(offline_now), 'dispositivo está', 'dispositivos estão')} offline "
                     f"agora: {', '.join(d.name for d in offline_now[:6])}"
                     + ("…" if len(offline_now) > 6 else "") + ".")
    else:
        parts.append("Todos os dispositivos estão online agora.")
    if devices:
        if total:
            worst = max(drops, key=lambda k: drops[k][0])
            parts.append(f"Houve {_n(total, 'queda', 'quedas')} no período; a maior parte em "
                         f"{next(d.name for d in devices if d.id == worst)} ({drops[worst][0]}).")
        else:
            parts.append("Nenhuma queda registrada no período.")
    r.summary = " ".join(parts)
    r.chart_title = _chart_label(r.start, r.end, "Quedas")
    dev_where = []
    if device_id and devices:
        dev_where = [Event.title == devices[0].name + _OFFLINE_SUFFIX]
    r.chart = _per_bucket(Event, r.start, r.end, Event.kind == EV_OFFLINE, *dev_where)
    r.columns = ["Dispositivo", "Endereço", "Situação agora", "Quedas no período", "Última queda",
                 "Motivo"]
    ordered = sorted(devices, key=lambda d: (d.online, -drops.get(d.id, [0])[0], d.name))
    r.rows = [[d.name, d.host if not d.is_test_source else "Arquivo de teste",
               "Online" if d.online else "Offline", drops.get(d.id, [0])[0],
               _dt(drops.get(d.id, [0, None])[1]), "" if d.online else d.offline_reason]
              for d in ordered]


AUDIT_LIMIT = 5000


def _audit(r: Report, _channel_id, _device_id) -> None:
    if not auth.can_open("users"):
        raise PermissionError("Só administradores podem ver o registro de operações.")
    where = [AuditLog.created_at >= r.start, AuditLog.created_at < r.end]
    s = session()
    total = s.scalar(select(func.count(AuditLog.id)).where(*where)) or 0
    users = s.scalar(select(func.count(distinct(AuditLog.username))).where(*where)) or 0
    top = s.execute(select(AuditLog.action, func.count(AuditLog.id)).where(*where)
                    .group_by(AuditLog.action).order_by(func.count(AuditLog.id).desc())
                    .limit(3)).all()
    refused = s.scalar(select(func.count(AuditLog.id))
                       .where(*where, AuditLog.action == "Login recusado")) or 0
    r.metrics = [("Operações", f"{total}"), ("Usuários", f"{users}"),
                 ("Logins recusados", f"{refused}")]
    if total == 0:
        r.summary = "Nenhuma operação registrada no período."
    else:
        r.summary = (f"Foram {_n(total, 'operação registrada', 'operações registradas')} por "
                     f"{_n(users, 'usuário', 'usuários')}. Mais frequentes: "
                     + ", ".join(f"{a.lower()} ({n})" for a, n in top) + ".")
        if total > AUDIT_LIMIT:
            r.summary += f" A tabela mostra as {AUDIT_LIMIT:,} mais recentes.".replace(",", ".")
    r.chart_title = _chart_label(r.start, r.end, "Operações")
    r.chart = _per_bucket(AuditLog, r.start, r.end)
    r.columns = ["Data e hora", "Usuário", "Ação", "Detalhe"]
    r.rows = [[_dt(a.created_at, seconds=True), a.username, a.action, a.detail]
              for a in s.scalars(select(AuditLog).where(*where)
                                 .order_by(AuditLog.created_at.desc()).limit(AUDIT_LIMIT))]


def _dt(value, seconds: bool = False) -> str:
    if value is None:
        return ""
    if isinstance(value, str):  # agregados do SQLite voltam como texto
        value = datetime.fromisoformat(value)
    return f"{value:%d/%m/%Y %H:%M:%S}" if seconds else f"{value:%d/%m/%Y %H:%M}"


_BUILDERS = {R_EVENTS: _events, R_PLATES: _plates, R_FACES: _faces, R_COUNTING: _counting,
             R_DEVICES: _devices, R_AUDIT: _audit}


def build(key: str, start: datetime, end: datetime, channel_id: int | None = None,
          device_id: int | None = None, filters: str = "") -> Report:
    r = Report(key=key, title=BY_KEY[key].title, start=start, end=end, filters=filters)
    _BUILDERS[key](r, channel_id, device_id)
    return r


# --- gráfico -------------------------------------------------------------------
DARK = {"text": "#a0abbd", "grid": QColor(255, 255, 255, 18), "axis": QColor(255, 255, 255, 40),
        "top": QColor("#ffbd4a"), "bottom": QColor("#f5a524"), "value": "#edf1f7",
        "dim_top": QColor(245, 165, 36, 120), "dim_bottom": QColor(245, 165, 36, 60)}
LIGHT = {"text": "#5b6474", "grid": QColor(0, 0, 0, 20), "axis": QColor(0, 0, 0, 60),
         "top": QColor("#f7b23b"), "bottom": QColor("#e0920f"), "value": "#1d2330",
         "dim_top": QColor("#f7b23b"), "dim_bottom": QColor("#e0920f")}


def _nice_max(v: float) -> float:
    if v <= 4:
        return 4
    mag = 10 ** (len(str(int(v))) - 1)
    for step in (1, 2, 2.5, 5, 10):
        if step * mag >= v:
            return step * mag
    return 10 * mag


def paint_bars(p: QPainter, rect: QRectF, data: list[tuple[str, float]], colors: dict,
               font_px: int = 11, empty_text: str = "Nada no período.") -> None:
    """Gráfico de barras simples: grade leve, barras âmbar arredondadas, rótulos espaçados."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    font = QFont(p.font())
    font.setPixelSize(font_px)
    p.setFont(font)
    fm = p.fontMetrics()
    peak = max((v for _, v in data), default=0)
    if not data or peak <= 0:
        p.setPen(QColor(colors["text"]))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, empty_text)
        p.restore()
        return
    top = _nice_max(peak)
    left_w = fm.horizontalAdvance(f"{int(top):n}") + 10
    area = QRectF(rect.left() + left_w, rect.top() + fm.height() + 4,
                  rect.width() - left_w, rect.height() - 2 * fm.height() - 12)
    # grade
    for i in range(5):
        y = area.bottom() - area.height() * i / 4
        p.setPen(colors["axis"] if i == 0 else colors["grid"])
        p.drawLine(area.left(), y, area.right(), y)
        p.setPen(QColor(colors["text"]))
        label = top * i / 4
        txt = f"{label:.0f}" if label == int(label) else f"{label:.1f}"
        p.drawText(QRectF(rect.left(), y - fm.height() / 2, left_w - 8, fm.height()),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, txt)
    n = len(data)
    slot = area.width() / n
    bar_w = max(2.0, min(slot * 0.62, 46.0))
    label_w = max(fm.horizontalAdvance(lbl) for lbl, _ in data) + 8
    every = max(1, int(label_w / slot + 0.999))
    radius = min(5.0, bar_w / 2.5)
    peak_index = max(range(n), key=lambda i: data[i][1])
    for i, (label, value) in enumerate(data):
        cx = area.left() + slot * (i + 0.5)
        if value > 0:
            h = max(2.0, area.height() * value / top)
            bar = QRectF(cx - bar_w / 2, area.bottom() - h, bar_w, h)
            grad = QLinearGradient(bar.topLeft(), bar.bottomLeft())
            strong = i == peak_index or colors is LIGHT
            grad.setColorAt(0, colors["top"] if strong else colors["dim_top"])
            grad.setColorAt(1, colors["bottom"] if strong else colors["dim_bottom"])
            path = QPainterPath()
            path.addRoundedRect(bar, radius, radius)
            flat = QPainterPath()  # base reta: só o topo é arredondado
            flat.addRect(QRectF(bar.left(), bar.bottom() - min(radius, h), bar.width(),
                                min(radius, h)))
            p.fillPath(path.united(flat), grad)
            if i == peak_index or (n <= 16 and slot > fm.horizontalAdvance(f"{value:.0f}") + 4):
                p.setPen(QColor(colors["value"]))
                p.drawText(QRectF(cx - slot / 2 - 10, bar.top() - fm.height() - 2, slot + 20,
                                  fm.height()), Qt.AlignmentFlag.AlignCenter, f"{value:.0f}")
        if i % every == 0:
            p.setPen(QColor(colors["text"]))
            p.drawText(QRectF(cx - label_w / 2, area.bottom() + 6, label_w, fm.height()),
                       Qt.AlignmentFlag.AlignCenter, label)
    p.restore()


def chart_image(report: Report, width: int = 1600, height: int = 520) -> QImage:
    img = QImage(width, height, QImage.Format.Format_ARGB32)
    img.fill(QColor("white"))
    p = QPainter(img)
    paint_bars(p, QRectF(16, 12, width - 32, height - 24), report.chart, LIGHT, font_px=22)
    p.end()
    return img


# --- exportação ----------------------------------------------------------------
def _cell(v) -> str:
    return "" if v is None else str(v)


def export_csv(report: Report, path) -> Path:
    """CSV para o Excel em português: separador ';' e BOM UTF-8."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(report.columns)
        for row in report.rows:
            w.writerow([_cell(v) for v in row])
    return path


def _esc(text) -> str:
    return (_cell(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def report_html(report: Report, user: str, generated: datetime) -> str:
    metrics = "".join(
        f"<td style='padding:6px 18px 6px 0'><div style='font-size:15pt;font-weight:600;"
        f"color:#1d2330'>{_esc(v)}</div><div style='color:#6b7280;font-size:8pt'>{_esc(k)}</div></td>"
        for k, v in report.metrics)
    head = "".join(f"<th align='left' style='background:#f3f4f6;color:#374151;padding:5px 6px;"
                   f"border-bottom:1px solid #d1d5db'>{_esc(c)}</th>" for c in report.columns)
    body = []
    for i, row in enumerate(report.rows):
        bg = "#ffffff" if i % 2 == 0 else "#fafafa"
        body.append("<tr>" + "".join(
            f"<td style='padding:4px 6px;background:{bg};border-bottom:1px solid #eceef1'>"
            f"{_esc(v)}</td>" for v in row) + "</tr>")
    table = (f"<table width='100%' cellspacing='0' cellpadding='0' style='font-size:8.5pt'>"
             f"<thead><tr>{head}</tr></thead>{''.join(body)}</table>") if report.rows else \
        "<p style='color:#6b7280'>Nenhum registro no período.</p>"
    filters = f" &nbsp;|&nbsp; Filtro: {_esc(report.filters)}" if report.filters else ""
    return f"""
<html><body style="font-family:'Segoe UI'; color:#1d2330; font-size:9.5pt">
<table width="100%" cellspacing="0" cellpadding="0"><tr>
<td><span style="font-size:8.5pt;color:#b7791f;font-weight:600">{_esc(APP_NAME)}</span><br>
<span style="font-size:18pt;font-weight:600">{_esc(report.title)}</span></td>
<td align="right" style="color:#6b7280;font-size:8pt">Gerado em {generated:%d/%m/%Y %H:%M}<br>
por {_esc(user)}</td></tr></table>
<p style="color:#4b5563;margin-top:4px">Período: {_esc(report.period)}{filters}</p>
<hr style="color:#e5e7eb">
<table cellspacing="0" cellpadding="0"><tr>{metrics}</tr></table>
<p style="margin:8px 0 10px 0;line-height:140%">{_esc(report.summary)}</p>
<p style="font-weight:600;margin-bottom:4px">{_esc(report.chart_title)}</p>
<img src="chart.png" width="625">
<p></p>
{table}
</body></html>"""


def export_pdf(report: Report, path, user: str | None = None) -> Path:
    """PDF em papel claro (A4): cabeçalho, resumo, gráfico e tabela."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    generated = datetime.now()
    writer = QPdfWriter(str(path))
    writer.setTitle(f"{APP_NAME} - {report.title}")
    writer.setCreator(APP_NAME)
    writer.setResolution(300)
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.A4),
                                     QPageLayout.Orientation.Portrait,
                                     QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Millimeter))
    doc = QTextDocument()
    doc.setDocumentMargin(0)
    doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl("chart.png"),
                    chart_image(report))
    doc.setHtml(report_html(report, user or auth.current_name(), generated))
    doc.print_(writer)  # sem tamanho de página, o print_ põe margens de 2 cm e numera as páginas
    return path
