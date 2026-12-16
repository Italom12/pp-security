"""Ocorrências: juntar leituras, rostos, aparições, eventos e notas num caso e exportar o relatório.

Usado pela Investigação e por qualquer tela que queira um botão "Adicionar à ocorrência".
"""
import html
import shutil
from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import QInputDialog, QMessageBox, QWidget
from sqlalchemy import select

from ..ai.plates import display
from ..core import auth
from ..core.db import (
    Case, CaseItem, Channel, Event, FaceCapture, Person, PlateRead, Sighting, Vehicle, session,
)

CASE_OPEN = "Aberta"
CASE_CLOSED = "Encerrada"
CASE_STATUSES = [CASE_OPEN, CASE_CLOSED]

# Tipo do item -> (modelo de origem, nome para a tela)
KIND_PLATE, KIND_FACE, KIND_SIGHTING, KIND_EVENT, KIND_NOTE = (
    "placa", "rosto", "aparição", "evento", "nota")
KIND_LABEL = {KIND_PLATE: "Leitura de placa", KIND_FACE: "Rosto", KIND_SIGHTING: "Aparição",
              KIND_EVENT: "Evento", KIND_NOTE: "Anotação", "vídeo": "Vídeo"}
_MODELS = {KIND_PLATE: PlateRead, KIND_FACE: FaceCapture, KIND_SIGHTING: Sighting,
           KIND_EVENT: Event}


def sighting_text(s: Sighting) -> str:
    if s.kind == "pessoa":
        parts = [f"parte de cima {s.color_top}" if s.color_top else "",
                 f"parte de baixo {s.color_bottom}" if s.color_bottom else ""]
        return "Pessoa, " + ", ".join(p for p in parts if p) if any(parts) else "Pessoa"
    return f"Veículo {s.color_top}".strip()


def describe(kind: str, obj) -> str:
    """Texto curto do item, guardado no momento em que entra na ocorrência."""
    if kind == KIND_PLATE:
        v = session().get(Vehicle, obj.vehicle_id) if obj.vehicle_id else None
        info = " ".join(x for x in (v.group.name if v.group else "", v.owner) if x) if v else ""
        return f"Placa {display(obj.plate)}" + (f" — {info}" if info else "")
    if kind == KIND_FACE:
        p = session().get(Person, obj.person_id) if obj.person_id else None
        return f"Rosto de {p.name}" if p else "Rosto não identificado"
    if kind == KIND_SIGHTING:
        return sighting_text(obj)
    if kind == KIND_EVENT:
        return f"{obj.kind}: {obj.title}"
    return ""


def add_ref(case: Case, kind: str, ref_id: int) -> CaseItem | None:
    """Adiciona à ocorrência uma leitura, rosto, aparição ou evento (sem repetir)."""
    obj = session().get(_MODELS[kind], ref_id)
    if obj is None:
        return None
    for it in case.items:
        if it.kind == kind and it.ref_id == ref_id:
            return it
    item = CaseItem(kind=kind, ref_id=ref_id, when=obj.created_at, channel_id=obj.channel_id,
                    note=describe(kind, obj), path=obj.image_path or "")
    case.items.append(item)
    session().commit()
    return item


def add_note(case: Case, text: str) -> CaseItem:
    item = CaseItem(kind=KIND_NOTE, when=datetime.now(), note=text.strip())
    case.items.append(item)
    session().commit()
    return item


def new_case(title: str, description: str = "") -> Case:
    case = Case(title=title.strip(), description=description, status=CASE_OPEN,
                created_by=auth.current_name())
    session().add(case)
    session().commit()
    return case


def pick_case(parent: QWidget) -> Case | None:
    """Pergunta em qual ocorrência aberta colocar os itens (ou cria uma nova)."""
    open_cases = list(session().scalars(
        select(Case).where(Case.status == CASE_OPEN).order_by(Case.created_at.desc())))
    new_label = "Nova ocorrência…"
    labels = [new_label] + [f"#{c.id} — {c.title}" for c in open_cases]
    choice, ok = QInputDialog.getItem(parent, "Adicionar à ocorrência",
                                      "Escolha a ocorrência:", labels, 1 if open_cases else 0, False)
    if not ok:
        return None
    if choice != new_label:
        return open_cases[labels.index(choice) - 1]
    title, ok = QInputDialog.getText(parent, "Nova ocorrência", "Título da ocorrência:")
    if not ok or not title.strip():
        return None
    return new_case(title)


def add_refs_interactive(parent: QWidget, kind: str, ref_ids: list[int]) -> Case | None:
    if not ref_ids:
        QMessageBox.information(parent, "Adicionar à ocorrência",
                                "Selecione um ou mais resultados na lista e tente de novo.")
        return None
    case = pick_case(parent)
    if case is None:
        return None
    for rid in ref_ids:
        add_ref(case, kind, rid)
    return case


# --- exportação ---------------------------------------------------------------
_CSS = """
body{font-family:Segoe UI,Arial,sans-serif;color:#1d2433;margin:32px;max-width:1000px}
h1{margin:0 0 4px;font-size:24px} .meta{color:#5b6475;margin-bottom:18px}
.status{display:inline-block;padding:2px 10px;border-radius:10px;background:#fdf0d5;color:#8a5a00}
.desc{white-space:pre-wrap;background:#f5f6f8;border-radius:8px;padding:12px 14px;margin:12px 0 24px}
table{border-collapse:collapse;width:100%} th,td{border-bottom:1px solid #e3e6eb;padding:8px;
text-align:left;vertical-align:top;font-size:13px} th{background:#f5f6f8}
img{max-width:220px;max-height:160px;border-radius:6px}
.foot{color:#8a92a3;font-size:12px;margin-top:24px}
"""


def export_case(case: Case, dest: Path) -> Path:
    """Cria a pasta da ocorrência com relatorio.html e as imagens. Devolve a pasta criada."""
    folder = Path(dest) / f"ocorrencia_{case.id}_{datetime.now():%Y%m%d_%H%M%S}"
    images = folder / "imagens"
    images.mkdir(parents=True, exist_ok=True)
    rows = []
    items = sorted(case.items, key=lambda i: (i.when or i.created_at))
    for n, it in enumerate(items, start=1):
        img_html = ""
        if it.path and Path(it.path).is_file():
            name = f"{n:03d}{Path(it.path).suffix.lower() or '.jpg'}"
            shutil.copy2(it.path, images / name)
            img_html = f'<img src="imagens/{name}" alt="Imagem {n}">'
        ch = session().get(Channel, it.channel_id) if it.channel_id else None
        when = f"{it.when:%d/%m/%Y %H:%M:%S}" if it.when else ""
        rows.append(
            f"<tr><td>{n}</td><td>{img_html}</td><td>{html.escape(KIND_LABEL.get(it.kind, it.kind))}"
            f"</td><td>{when}</td><td>{html.escape(ch.name if ch else '')}</td>"
            f"<td>{html.escape(it.note)}</td></tr>")
    body = "\n".join(rows) or '<tr><td colspan="6">Nenhum item nesta ocorrência.</td></tr>'
    page = f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<title>Ocorrência #{case.id} — {html.escape(case.title)}</title><style>{_CSS}</style></head>
<body>
<h1>Ocorrência #{case.id}: {html.escape(case.title)}</h1>
<div class="meta">Aberta em {case.created_at:%d/%m/%Y %H:%M} por {html.escape(case.created_by or '—')}
&nbsp; <span class="status">{html.escape(case.status)}</span></div>
<div class="desc">{html.escape(case.description) or 'Sem descrição.'}</div>
<table><thead><tr><th>Nº</th><th>Imagem</th><th>Tipo</th><th>Quando</th><th>Câmera</th>
<th>Descrição</th></tr></thead><tbody>
{body}
</tbody></table>
<div class="foot">Relatório gerado pelo PP Security em {datetime.now():%d/%m/%Y %H:%M}
por {html.escape(auth.current_name())}.</div>
</body></html>
"""
    (folder / "relatorio.html").write_text(page, encoding="utf-8")
    auth.audit("Exportação de ocorrência", f"#{case.id} {case.title} -> {folder}")  # LGPD
    return folder
