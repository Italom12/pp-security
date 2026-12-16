"""Coordena a IA: liga as câmeras configuradas e grava os resultados (fotos, registros, alarmes)."""
import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, QTimer, Signal
from sqlalchemy import select

from ..config import EVENTS_DIR
from ..core.db import (
    EV_FACE, EV_LINE, EV_PLATE, EV_ZONE, Channel, CountRecord, Event, FaceCapture, Person,
    PersonFace, PlateRead, Sighting, UniformSample, Vehicle, get_setting, session,
)
from ..devices.urls import stream_source
from ..ai import plates as plate_rules
from .alarm import play_alarm
from .analyzer import ChannelAnalyzer, ChannelJob, SharedContext


UNKNOWN_FACES_DAYS = 7  # prazo padrão dos rostos sem cadastro (ajustável na tela do facial)


def unknown_faces_days() -> int:
    try:
        return max(1, int(get_setting("unknown_faces_days", str(UNKNOWN_FACES_DAYS))))
    except ValueError:
        return UNKNOWN_FACES_DAYS


def save_image(data: bytes, prefix: str, when: datetime) -> str:
    if not data:
        return ""
    folder = EVENTS_DIR / f"{when:%Y%m%d}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{prefix}_{when:%H%M%S_%f}.jpg"
    path.write_bytes(data)
    return str(path)


class AnalyticsManager(QObject):
    result = Signal(object)            # usado pelas threads; chega aqui na thread da interface
    event_created = Signal(int)        # id do Event (alarme)
    face_seen = Signal(int)            # id do FaceCapture
    face_boxes = Signal(int, object)   # id do canal, [(x1, y1, x2, y2 de 0 a 1, id da pessoa|None)]
    plate_read = Signal(int)           # id do PlateRead
    count_recorded = Signal(int)       # id do PeopleCounter
    sighting_added = Signal(int)       # id do Sighting (busca por cor)
    status_changed = Signal(int, str)  # id do canal, situação da IA

    def __init__(self, parent=None):
        super().__init__(parent)
        self.ctx = SharedContext()
        self._running: dict[int, tuple[str, ChannelAnalyzer]] = {}
        self.status: dict[int, str] = {}
        self.result.connect(self._handle)
        from .face_reenroll import FaceReenroller, load_face_model
        load_face_model()  # modelo facial da configuração, antes da galeria e das câmeras
        from ..ai.objects import load_object_model
        load_object_model()  # detector de pessoas/veículos da configuração (object_model)
        self.face_reenroll = FaceReenroller(self, self)
        self.reload_gallery()
        # Cadastro feito com outro modelo: refaz as assinaturas pelas fotos, em segundo plano.
        self._reenroll_timer = QTimer(self, singleShot=True, interval=3000)
        self._reenroll_timer.timeout.connect(self.face_reenroll.start)
        self._reenroll_timer.start()
        self.reload_uniforms()
        self._face_tracks: dict[str, int] = {}  # rastro do analisador -> FaceCapture
        # Rostos sem cadastro têm prazo curto (LGPD): limpa ao abrir e a cada hora.
        self._purge_timer = QTimer(self, interval=3600 * 1000)
        self._purge_timer.timeout.connect(self.purge_unknown_faces)
        self._purge_timer.start()
        QTimer.singleShot(5000, self.purge_unknown_faces)

    # --- configuração -----------------------------------------------------
    def _job_for(self, ch: Channel) -> ChannelJob | None:
        rules = [{"id": r.id, "name": r.name, "kind": r.kind, "points": json.loads(r.points or "[]"),
                  "direction": r.direction, "targets": r.targets, "dwell_s": r.dwell_s,
                  "priority": r.priority}
                 for r in ch.perimeter_rules if r.enabled] if ch.perimeter_enabled else []
        from .counting_data import counter_config
        counters = [counter_config(c)
                    for c in ch.counters if c.enabled] if ch.counting_enabled else []
        attributes, heatmap = bool(ch.attributes_enabled), bool(ch.heatmap_enabled)
        if not (ch.face_enabled or ch.plate_enabled or rules or counters or attributes or heatmap):
            return None
        # Placas, rostos e cordão do crachá precisam de detalhe: fluxo principal. Só
        # perímetro/contagem: secundário.
        from .counting_data import cord_in_use
        cord = any(c.get("exclude_uniform") for c in counters) and cord_in_use()
        use_sub = not (ch.face_enabled or ch.plate_enabled or cord)
        source = stream_source(ch, sub=use_sub)
        job = ChannelJob(ch.id, ch.name, source, ch.face_enabled, ch.plate_enabled, rules, counters,
                         attributes, heatmap)
        job.face_threshold = float(ch.face_threshold or 0.0) if ch.face_enabled else 0.0
        if job.needs_objects:  # trocar o detector muda o job e reinicia a análise da câmera
            from ..ai.objects import active_model as active_object_model
            job.object_model = active_object_model()
        if ch.face_enabled:  # trocar o modelo muda o job e reinicia a análise da câmera
            from ..ai.face import active_model
            job.face_model = active_model()
        return job

    def sync(self) -> None:
        wanted: dict[int, ChannelJob] = {}
        for ch in session().scalars(select(Channel)):
            try:
                job = self._job_for(ch)
            except ValueError as e:
                self._set_status(ch.id, f"Erro: {e}")
                continue
            if job is not None:
                wanted[ch.id] = job
        # O automático escolhe o detector pela carga do PC inteiro (rosto pesa como uma câmera).
        from ..ai import objects
        objects.set_auto_cameras(sum(j.needs_objects + j.face for j in wanted.values()))
        for ch_id in list(self._running):
            sig, analyzer = self._running[ch_id]
            if ch_id not in wanted or repr(wanted[ch_id]) != sig:
                analyzer.stop()
                del self._running[ch_id]
                self._set_status(ch_id, "Desligada")
        for ch_id, job in wanted.items():
            if ch_id not in self._running:
                analyzer = ChannelAnalyzer(job, self.ctx, self.result.emit)
                # cada resultado leva a análise de origem (ver _handle)
                analyzer.emit = lambda r, a=analyzer: self.result.emit({**r, "_src": a})
                self._running[ch_id] = (repr(job), analyzer)
                analyzer.start()
                self._set_status(ch_id, "Iniciando")

    def reload_gallery(self) -> None:
        """Monta a lista de rostos cadastrados com o modelo de reconhecimento em uso."""
        from ..ai.face import Gallery, from_bytes, model_name
        try:
            model = model_name()
        except FileNotFoundError:
            self.ctx.gallery = Gallery.empty()
            return
        ids, vecs = [], []
        for pf in session().scalars(select(PersonFace).where(PersonFace.model == model)):
            ids.append(pf.person_id)
            vecs.append(from_bytes(pf.embedding))
        self.ctx.gallery = Gallery(ids, np.stack(vecs), model) if vecs else Gallery.empty()
        # Desconhecidos sempre vão para a faixa e o histórico; o prazo curto é que protege (LGPD).
        self.ctx.keep_unknown_faces = True

    def purge_unknown_faces(self, now: datetime | None = None) -> int:
        """Apaga os rostos que passaram nas câmeras (reconhecidos ou não) mais velhos que o prazo.

        As fotos do cadastro das pessoas (PersonFace) ficam até alguém excluir a pessoa.
        """
        from ..core.db import CaseItem
        days = unknown_faces_days()
        limit = (now or datetime.now()) - timedelta(days=days)
        in_cases = select(CaseItem.ref_id).where(CaseItem.kind == "rosto", CaseItem.ref_id.is_not(None))
        old = list(session().scalars(select(FaceCapture).where(
            FaceCapture.created_at < limit,
            FaceCapture.id.not_in(in_cases))))  # o que entrou numa ocorrência fica guardado
        for cap in old:
            if cap.image_path:
                Path(cap.image_path).unlink(missing_ok=True)
            session().delete(cap)
        if old:
            session().commit()
        return len(old)

    def reload_uniforms(self) -> None:
        """Recarrega os perfis "Quem não contar" (e as fotos de fardamento antigas)."""
        from .counting_data import (load_profiles, migrate_legacy_uniforms,
                                    redescribe_overhead_samples)
        self.ctx.uniforms = [np.frombuffer(u.signature, dtype=np.float32)
                             for u in session().scalars(select(UniformSample))]
        try:
            migrate_legacy_uniforms()
            redescribe_overhead_samples()
        except Exception:  # noqa: BLE001 — foto antiga ilegível não impede o resto
            pass
        self.ctx.profiles = load_profiles()
        cord = any(p.cord for p in self.ctx.profiles)
        if cord != getattr(self, "_cord", cord) and hasattr(self, "_running"):
            self._cord = cord
            self.sync()  # ligou/desligou o cordão: a contagem troca de imagem (principal/secundária)
        self._cord = cord

    reload_profiles = reload_uniforms

    def stop_all(self) -> None:
        for _sig, analyzer in self._running.values():
            analyzer.stop()
        for _sig, analyzer in self._running.values():
            analyzer.join(timeout=3)
        self._running.clear()

    def _set_status(self, channel_id: int, text: str) -> None:
        if self.status.get(channel_id) != text:
            self.status[channel_id] = text
            self.status_changed.emit(channel_id, text)

    # --- resultados (thread da interface) ---------------------------------
    def _handle(self, r: dict) -> None:
        src = r.pop("_src", None)
        if src is not None and self._running.get(r.get("channel_id"), (None, None))[1] is not src:
            # Resultado de uma análise já parada (função desligada na câmera): o quadro que
            # estava em processamento e o que ainda estava na fila não viram foto nem alarme.
            return
        kind = r["type"]
        if kind == "status":
            self._set_status(r["channel_id"], r["text"])
        elif kind == "face":
            self._on_face(r)
        elif kind == "face_attrs":
            self._on_face_attrs(r)
        elif kind == "face_boxes":
            self.face_boxes.emit(r["channel_id"], r["boxes"])
        elif kind == "plate":
            self._on_plate(r)
        elif kind == "perimeter":
            self._on_perimeter(r)
        elif kind == "sighting":
            self._on_sighting(r)
        elif kind == "count":
            rec = CountRecord(counter_id=r["counter_id"], created_at=r["time"],
                              direction=r["direction"], counted=r["counted"], reason=r["reason"],
                              detail=(r.get("detail") or "")[:120], profile_id=r.get("profile_id"),
                              score=r.get("score"))
            session().add(rec)
            session().commit()
            self.count_recorded.emit(r["counter_id"])

    def _new_event(self, **fields) -> int:
        ev = Event(**fields)
        session().add(ev)
        session().commit()
        play_alarm(ev.priority)
        self.event_created.emit(ev.id)
        return ev.id

    def create_event(self, **fields) -> int:
        """Evento gerado fora das câmeras (ex.: estacionamento lotado), com o mesmo alarme."""
        return self._new_event(**fields)

    def _on_sighting(self, r: dict) -> None:
        when = r["time"]
        path = save_image(r["image"], f"aparicao_c{r['channel_id']}", when)
        s = Sighting(created_at=when, channel_id=r["channel_id"], kind=r["kind"],
                     color_top=r["color_top"], color_bottom=r["color_bottom"], image_path=path)
        session().add(s)
        session().commit()
        self.sighting_added.emit(s.id)

    def _on_face(self, r: dict) -> None:
        when = r["time"]
        track = r.get("track")
        cap = session().get(FaceCapture, self._face_tracks[track]) if track in self._face_tracks else None
        if cap is not None:
            # Mesmo rosto que já apareceu como desconhecido e agora foi reconhecido.
            if r["person_id"] is None or cap.person_id is not None:
                return
            cap.person_id, cap.similarity = r["person_id"], r["similarity"]
            if r.get("embedding") is not None:
                cap.embedding = r["embedding"]
            path = cap.image_path
        else:
            path = save_image(r["image"], f"face_c{r['channel_id']}", when)
            cap = FaceCapture(created_at=when, channel_id=r["channel_id"], person_id=r["person_id"],
                              similarity=r["similarity"], model=r["model"], embedding=r["embedding"],
                              image_path=path)
            session().add(cap)
        if r.get("gender"):
            cap.gender, cap.age_group = r["gender"], r.get("age_group", "")
        session().commit()
        if track:
            self._face_tracks[track] = cap.id
            while len(self._face_tracks) > 500:  # só os rastros recentes interessam
                self._face_tracks.pop(next(iter(self._face_tracks)))
        self.face_seen.emit(cap.id)
        person = session().get(Person, r["person_id"]) if r["person_id"] else None
        if person is not None and person.group is not None and person.group.alarm:
            self._new_event(kind=EV_FACE, priority=person.group.priority, channel_id=r["channel_id"],
                            created_at=when, title=f"{person.name} — {person.group.name}",
                            detail=f"Similaridade {r['similarity']:.0%}", image_path=path)

    def _on_face_attrs(self, r: dict) -> None:
        """Gênero e faixa etária finais do rastro (média de todos os quadros)."""
        cap_id = self._face_tracks.get(r.get("track"))
        cap = session().get(FaceCapture, cap_id) if cap_id else None
        if cap is None or not r.get("gender"):
            return
        if (cap.gender, cap.age_group) != (r["gender"], r["age_group"]):
            cap.gender, cap.age_group = r["gender"], r["age_group"]
            session().commit()
            self.face_seen.emit(cap.id)

    def _on_plate(self, r: dict) -> None:
        when = r["time"]
        path = save_image(r["image"], f"placa_c{r['channel_id']}", when)
        crop_path = save_image(r.get("crop", b""), f"placa_recorte_c{r['channel_id']}", when)
        vehicle = session().scalars(select(Vehicle).where(Vehicle.plate == r["plate"])).first()
        read = PlateRead(created_at=when, channel_id=r["channel_id"], plate=r["plate"],
                         confidence=r["confidence"], vehicle_id=vehicle.id if vehicle else None,
                         image_path=path, crop_path=crop_path)
        session().add(read)
        session().commit()
        self.plate_read.emit(read.id)
        if vehicle is not None and vehicle.group is not None and vehicle.group.alarm:
            owner = f" — {vehicle.owner}" if vehicle.owner else ""
            self._new_event(kind=EV_PLATE, priority=vehicle.group.priority, channel_id=r["channel_id"],
                            created_at=when,
                            title=f"{plate_rules.display(r['plate'])} — {vehicle.group.name}",
                            detail=f"{vehicle.brand} {vehicle.color}{owner}".strip(), image_path=path)

    def _on_perimeter(self, r: dict) -> None:
        when = r["time"]
        path = save_image(r["image"], f"perimetro_c{r['channel_id']}", when)
        sentido = f", sentido {r['direction']}" if r["direction"] else ""
        self._new_event(kind=EV_LINE if r["kind"] == "Linha" else EV_ZONE, priority=r["priority"],
                        channel_id=r["channel_id"], created_at=when,
                        title=f"{r['rule_name']}: {r['target']}",
                        detail=f"{r['kind']} '{r['rule_name']}'{sentido}", image_path=path)


def image_exists(path: str) -> bool:
    return bool(path) and Path(path).is_file()
