from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean, DateTime, Float, ForeignKey, Integer, LargeBinary, String, create_engine, select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship

from ..config import DB_PATH, ensure_dirs
from .secrets import protect, unprotect

# Protocolos de acesso aos dispositivos.
PROTO_INTELBRAS = "Intelbras/Dahua"
PROTO_ONVIF = "ONVIF"
PROTO_RTSP = "RTSP (URL)"
PROTO_FILE = "Arquivo de vídeo (teste)"
PROTO_WEBCAM = "Webcam (teste)"
PROTOCOLS = [PROTO_INTELBRAS, PROTO_ONVIF, PROTO_RTSP, PROTO_FILE, PROTO_WEBCAM]

KINDS = ["NVR", "DVR", "Câmera IP"]

# Modos de gravação por canal.
RECORD_OFF = "Desligada"
RECORD_CONTINUOUS = "Contínua"
RECORD_SCHEDULE = "Por agenda"
RECORD_EVENT = "Por evento"
RECORD_MODES = [RECORD_OFF, RECORD_CONTINUOUS, RECORD_SCHEDULE, RECORD_EVENT]
# Agenda semanal: 168 caracteres (7 dias x 24 horas, começando na segunda 0h), '1' = grava.
BUSINESS_HOURS = "".join("1" if d < 6 and 7 <= h < 19 else "0" for d in range(7) for h in range(24))

PRIORITIES = ["Alta", "Média", "Baixa"]

# Tipos de evento
EV_FACE = "Face reconhecida"
EV_PLATE = "Placa em alerta"
EV_LINE = "Travessia de linha"
EV_ZONE = "Intrusão em área"
EV_OFFLINE = "Dispositivo offline"
EV_PARKING = "Estacionamento lotado"
EVENT_KINDS = [EV_FACE, EV_PLATE, EV_LINE, EV_ZONE, EV_OFFLINE, EV_PARKING]

EVENT_PENDING = "Pendente"
EVENT_CLAIMED = "Em atendimento"
EVENT_DONE = "Tratado"
EVENT_STATUSES = [EVENT_PENDING, EVENT_CLAIMED, EVENT_DONE]


class Base(DeclarativeBase):
    pass


class Organization(Base):
    __tablename__ = "organizations"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"))

    parent: Mapped[Organization | None] = relationship(
        remote_side="Organization.id", back_populates="children"
    )
    children: Mapped[list[Organization]] = relationship(
        back_populates="parent", order_by="Organization.name"
    )
    devices: Mapped[list[Device]] = relationship(
        back_populates="organization", order_by="Device.name"
    )

    def path(self) -> str:
        parts, node = [], self
        while node is not None:
            parts.append(node.name)
            node = node.parent
        return " / ".join(reversed(parts))


class Device(Base):
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(30), default="Câmera IP")
    protocol: Mapped[str] = mapped_column(String(40), default=PROTO_INTELBRAS)
    host: Mapped[str] = mapped_column(String(500))  # IP, domínio, URL ou caminho do arquivo
    port: Mapped[int] = mapped_column(Integer, default=37777)  # porta do dispositivo (Intelbras/ONVIF)
    rtsp_port: Mapped[int] = mapped_column(Integer, default=554)
    onvif_port: Mapped[int] = mapped_column(Integer, default=80)  # usado no PTZ de aparelhos Intelbras
    username: Mapped[str] = mapped_column(String(80), default="")
    password_enc: Mapped[str] = mapped_column(String(2048), default="")
    organization_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"))
    online: Mapped[bool] = mapped_column(Boolean, default=False)
    offline_reason: Mapped[str] = mapped_column(String(200), default="")
    retention_days: Mapped[int] = mapped_column(Integer, default=0)  # 0 = usa o padrão geral
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    organization: Mapped[Organization | None] = relationship(back_populates="devices")
    channels: Mapped[list[Channel]] = relationship(
        back_populates="device", cascade="all, delete-orphan", order_by="Channel.number"
    )

    @property
    def password(self) -> str:
        return unprotect(self.password_enc)

    @password.setter
    def password(self, value: str) -> None:
        self.password_enc = protect(value)

    @property
    def is_test_source(self) -> bool:
        return self.protocol in (PROTO_FILE, PROTO_WEBCAM)

    def set_channel_count(self, count: int) -> None:
        count = max(1, count)
        current = {c.number: c for c in self.channels}
        for n in range(1, count + 1):
            if n not in current:
                self.channels.append(Channel(number=n, name=f"{self.name} - Canal {n}"))
        for n, ch in current.items():
            if n > count:
                self.channels.remove(ch)


class Channel(Base):
    __tablename__ = "channels"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"))
    number: Mapped[int] = mapped_column(Integer)  # começa em 1
    name: Mapped[str] = mapped_column(String(160))
    main_url: Mapped[str] = mapped_column(String(1000), default="")  # preenchido via ONVIF ou à mão
    sub_url: Mapped[str] = mapped_column(String(1000), default="")
    record_mode: Mapped[str] = mapped_column(String(20), default=RECORD_OFF)
    record_sub: Mapped[bool] = mapped_column(Boolean, default=False)  # gravar o fluxo secundário
    record_schedule: Mapped[str] = mapped_column(String(168), default="")  # ver BUSINESS_HOURS
    # Inteligências ligadas neste canal
    face_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    plate_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    perimeter_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    counting_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    heatmap_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    attributes_enabled: Mapped[bool] = mapped_column(Boolean, default=False)  # busca por cor
    face_threshold: Mapped[float] = mapped_column(Float, default=0.0)  # facial; 0 = padrão do modelo

    device: Mapped[Device] = relationship(back_populates="channels")
    counters: Mapped[list[PeopleCounter]] = relationship(
        back_populates="channel", cascade="all, delete-orphan")
    perimeter_rules: Mapped[list[PerimeterRule]] = relationship(
        back_populates="channel", cascade="all, delete-orphan")


# --- Reconhecimento facial ------------------------------------------------
class FaceGroup(Base):
    __tablename__ = "face_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    color: Mapped[str] = mapped_column(String(9), default="#f2a33a")
    alarm: Mapped[bool] = mapped_column(Boolean, default=True)  # gera alarme ao reconhecer
    priority: Mapped[str] = mapped_column(String(10), default="Média")

    persons: Mapped[list[Person]] = relationship(back_populates="group")


class Person(Base):
    __tablename__ = "persons"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), default="")
    name: Mapped[str] = mapped_column(String(160))
    notes: Mapped[str] = mapped_column(String(500), default="")
    group_id: Mapped[int | None] = mapped_column(ForeignKey("face_groups.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    group: Mapped[FaceGroup | None] = relationship(back_populates="persons")
    faces: Mapped[list[PersonFace]] = relationship(back_populates="person",
                                                   cascade="all, delete-orphan")


class PersonFace(Base):
    __tablename__ = "person_faces"

    id: Mapped[int] = mapped_column(primary_key=True)
    person_id: Mapped[int] = mapped_column(ForeignKey("persons.id"))
    model: Mapped[str] = mapped_column(String(40))        # modelo que gerou a assinatura
    embedding: Mapped[bytes] = mapped_column(LargeBinary)  # vetor float32 normalizado
    image_path: Mapped[str] = mapped_column(String(500), default="")

    person: Mapped[Person] = relationship(back_populates="faces")


class FaceCapture(Base):
    """Rosto visto por uma câmera (reconhecido ou, se permitido, desconhecido)."""
    __tablename__ = "face_captures"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("channels.id"))
    person_id: Mapped[int | None] = mapped_column(ForeignKey("persons.id"))
    similarity: Mapped[float] = mapped_column(Float, default=0.0)
    model: Mapped[str] = mapped_column(String(40), default="")
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary)
    image_path: Mapped[str] = mapped_column(String(500), default="")
    gender: Mapped[str] = mapped_column(String(12), default="")      # Homem / Mulher
    age_group: Mapped[str] = mapped_column(String(12), default="")   # Criança / Jovem / Adulto / Idoso


# --- Veículos e placas ----------------------------------------------------
class VehicleGroup(Base):
    __tablename__ = "vehicle_groups"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    color: Mapped[str] = mapped_column(String(9), default="#f2a33a")
    alarm: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[str] = mapped_column(String(10), default="Média")

    vehicles: Mapped[list[Vehicle]] = relationship(back_populates="group")


class Vehicle(Base):
    __tablename__ = "vehicles"

    id: Mapped[int] = mapped_column(primary_key=True)
    plate: Mapped[str] = mapped_column(String(10), unique=True, index=True)  # sem traço: ABC1D23
    owner: Mapped[str] = mapped_column(String(160), default="")
    brand: Mapped[str] = mapped_column(String(80), default="")
    color: Mapped[str] = mapped_column(String(40), default="")
    notes: Mapped[str] = mapped_column(String(500), default="")
    photo_path: Mapped[str] = mapped_column(String(500), default="")
    group_id: Mapped[int | None] = mapped_column(ForeignKey("vehicle_groups.id"))

    group: Mapped[VehicleGroup | None] = relationship(back_populates="vehicles")


class PlateRead(Base):
    __tablename__ = "plate_reads"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("channels.id"))
    plate: Mapped[str] = mapped_column(String(10), index=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"))
    image_path: Mapped[str] = mapped_column(String(500), default="")
    # recorte justo da placa (o que o OCR leu), usado para montar os dados de treino
    crop_path: Mapped[str] = mapped_column(String(500), default="")


class PlateLabel(Base):
    """Leitura conferida pelo operador (confirmada ou corrigida): vira exemplo de treino do OCR."""
    __tablename__ = "plate_labels"

    id: Mapped[int] = mapped_column(primary_key=True)
    read_id: Mapped[int | None] = mapped_column(ForeignKey("plate_reads.id"), index=True)
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("channels.id"))
    read_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)      # hora da leitura
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)   # hora da conferência
    original: Mapped[str] = mapped_column(String(10), default="")    # o que o OCR leu
    text: Mapped[str] = mapped_column(String(10), default="")        # texto certo
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)  # True = a leitura estava certa
    crop_path: Mapped[str] = mapped_column(String(500), default="")  # imagem em treino_placas
    user: Mapped[str] = mapped_column(String(60), default="")


# --- Perímetro ------------------------------------------------------------
class PerimeterRule(Base):
    __tablename__ = "perimeter_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"))
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(10), default="Linha")    # Linha | Área
    points: Mapped[str] = mapped_column(String(2000), default="[]")   # JSON, coordenadas 0–1
    direction: Mapped[str] = mapped_column(String(10), default="Ambos")  # A→B | B→A | Ambos
    targets: Mapped[str] = mapped_column(String(30), default="Pessoas")
    dwell_s: Mapped[int] = mapped_column(Integer, default=0)  # área: tempo mínimo dentro
    priority: Mapped[str] = mapped_column(String(10), default="Alta")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    channel: Mapped[Channel] = relationship(back_populates="perimeter_rules")


# --- Contagem de pessoas --------------------------------------------------
COUNT_IN = "Entrada"
COUNT_OUT = "Saída"
COUNT_MODES = ["Só entradas", "Entradas e saídas"]


class PeopleCounter(Base):
    __tablename__ = "people_counters"

    id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[int] = mapped_column(ForeignKey("channels.id"))
    name: Mapped[str] = mapped_column(String(120))
    points: Mapped[str] = mapped_column(String(500), default="[]")   # linha: 2 pontos, coordenadas 0–1
    entry_direction: Mapped[str] = mapped_column(String(10), default="A→B")  # sentido que é "entrar"
    mode: Mapped[str] = mapped_column(String(30), default="Só entradas")
    exclude_uniform: Mapped[bool] = mapped_column(Boolean, default=True)
    uniform_sensitivity: Mapped[float] = mapped_column(Float, default=0.6)  # 0–1, maior = mais rigoroso
    ignore_carried: Mapped[bool] = mapped_column(Boolean, default=True)    # criança de colo
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    schedule_start: Mapped[str] = mapped_column(String(5), default="00:00")  # conta só neste horário
    schedule_end: Mapped[str] = mapped_column(String(5), default="23:59")
    schedule_days: Mapped[str] = mapped_column(String(7), default="1111111")  # seg..dom
    # Exclusões extras (contagem robusta)
    ignore_zones: Mapped[str] = mapped_column(String(4000), default="[]")  # JSON: áreas (0–1)
    dedupe_minutes: Mapped[int] = mapped_column(Integer, default=0)  # não conta de novo em N min
    min_height: Mapped[float] = mapped_column(Float, default=0.0)    # fração da altura da imagem
    min_seconds: Mapped[float] = mapped_column(Float, default=0.0)   # tempo mínimo na cena
    profile_ids: Mapped[str] = mapped_column(String(500), default="")  # "" = todos os perfis

    channel: Mapped[Channel] = relationship(back_populates="counters")


class ExclusionProfile(Base):
    """Perfil "Quem não contar": fardamento, segurança, colete laranja…"""
    __tablename__ = "exclusion_profiles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    strictness: Mapped[float] = mapped_column(Float, default=0.5)  # rigor 0–1
    require: Mapped[str] = mapped_column(String(30), default="Cima e baixo")  # o que precisa bater
    color: Mapped[str] = mapped_column(String(20), default="")  # regra de cor sem foto
    color_region: Mapped[str] = mapped_column(String(20), default="Roupa de cima")
    cord_color: Mapped[str] = mapped_column(String(20), default="")  # cordão do crachá
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    samples: Mapped[list["ExclusionSample"]] = relationship(
        back_populates="profile", cascade="all, delete-orphan", order_by="ExclusionSample.id")


class ExclusionSample(Base):
    """Foto de exemplo de um perfil, com a descrição da roupa (JSON em bytes)."""
    __tablename__ = "exclusion_samples"

    id: Mapped[int] = mapped_column(primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("exclusion_profiles.id"), index=True)
    image_path: Mapped[str] = mapped_column(String(500), default="")
    descriptor: Mapped[bytes] = mapped_column(LargeBinary)
    part: Mapped[str] = mapped_column(String(10), default="")  # "" pessoa inteira | upper | lower
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    profile: Mapped[ExclusionProfile] = relationship(back_populates="samples")


class UniformSample(Base):
    """Foto do fardamento da empresa: quem estiver vestido assim não é contado."""
    __tablename__ = "uniform_samples"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="Fardamento")
    image_path: Mapped[str] = mapped_column(String(500))
    signature: Mapped[bytes] = mapped_column(LargeBinary)  # histograma de cor do tronco


class CountRecord(Base):
    __tablename__ = "count_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    counter_id: Mapped[int] = mapped_column(ForeignKey("people_counters.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    direction: Mapped[str] = mapped_column(String(10))              # Entrada | Saída
    counted: Mapped[bool] = mapped_column(Boolean, default=True)
    reason: Mapped[str] = mapped_column(String(40), default="")    # motivo de não contar
    detail: Mapped[str] = mapped_column(String(120), default="")   # ex.: nome do perfil
    profile_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)


# --- Eventos e alarmes ----------------------------------------------------
class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    priority: Mapped[str] = mapped_column(String(10), default="Média")
    channel_id: Mapped[int | None] = mapped_column(ForeignKey("channels.id"))
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(String(500), default="")
    image_path: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(20), default="Pendente", index=True)
    handled_by: Mapped[str] = mapped_column(String(80), default="")
    comment: Mapped[str] = mapped_column(String(1000), default="")
    handled_at: Mapped[datetime | None] = mapped_column(DateTime)

    channel: Mapped[Channel | None] = relationship()


class RecordKeep(Base):
    """Janela de vídeo que a gravação por evento deve guardar (antes e depois do alarme)."""
    __tablename__ = "record_keep"

    id: Mapped[int] = mapped_column(primary_key=True)
    channel_id: Mapped[int] = mapped_column(Integer, index=True)
    start: Mapped[datetime] = mapped_column(DateTime, index=True)
    end: Mapped[datetime] = mapped_column(DateTime)


# --- Regras de alarme (ações vinculadas) ------------------------------------
class EventRule(Base):
    """Quando um evento combina com a regra, executa as ações marcadas."""
    __tablename__ = "event_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    kind: Mapped[str] = mapped_column(String(40), default="")          # "" = qualquer tipo
    channel_id: Mapped[int | None] = mapped_column(Integer)            # None = qualquer canal
    min_priority: Mapped[str] = mapped_column(String(10), default="Baixa")
    record_channels: Mapped[str] = mapped_column(String(500), default="")  # ids "1,5,7"
    record_seconds: Mapped[int] = mapped_column(Integer, default=60)
    open_live: Mapped[bool] = mapped_column(Boolean, default=False)
    popup: Mapped[bool] = mapped_column(Boolean, default=True)
    ptz_channel_id: Mapped[int | None] = mapped_column(Integer)
    ptz_preset: Mapped[str] = mapped_column(String(60), default="")    # token da posição
    ptz_preset_name: Mapped[str] = mapped_column(String(120), default="")


# --- Ao vivo: visualizações salvas e ronda ----------------------------------
class SavedView(Base):
    __tablename__ = "saved_views"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    layout: Mapped[int] = mapped_column(Integer, default=4)            # nº de janelas
    channel_ids: Mapped[str] = mapped_column(String(2000), default="")  # "3,0,7" (0 = vazia)


class Tour(Base):
    """Ronda: passa pelas visualizações salvas, uma de cada vez."""
    __tablename__ = "tours"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    view_ids: Mapped[str] = mapped_column(String(500), default="")     # "1,2,3"
    interval_s: Mapped[int] = mapped_column(Integer, default=20)


# --- Mapas ------------------------------------------------------------------
class MapPlan(Base):
    __tablename__ = "map_plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    image_path: Mapped[str] = mapped_column(String(500), default="")

    pins: Mapped[list[MapPin]] = relationship(back_populates="plan", cascade="all, delete-orphan")


class MapPin(Base):
    __tablename__ = "map_pins"

    id: Mapped[int] = mapped_column(primary_key=True)
    map_id: Mapped[int] = mapped_column(ForeignKey("map_plans.id"))
    channel_id: Mapped[int] = mapped_column(Integer)
    x: Mapped[float] = mapped_column(Float, default=0.5)   # posição relativa (0–1) na planta
    y: Mapped[float] = mapped_column(Float, default=0.5)
    angle: Mapped[float] = mapped_column(Float, default=0.0)  # para onde a câmera aponta (graus)

    plan: Mapped[MapPlan] = relationship(back_populates="pins")


# --- Investigação: ocorrências e aparições com cor ---------------------------
class Case(Base):
    """Ocorrência: reúne eventos, leituras, rostos, vídeos e anotações de um mesmo caso."""
    __tablename__ = "cases"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(4000), default="")
    status: Mapped[str] = mapped_column(String(20), default="Aberta")  # Aberta / Encerrada
    created_by: Mapped[str] = mapped_column(String(80), default="")

    items: Mapped[list[CaseItem]] = relationship(back_populates="case", cascade="all, delete-orphan")


class CaseItem(Base):
    __tablename__ = "case_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    kind: Mapped[str] = mapped_column(String(20))       # evento, placa, rosto, vídeo, aparição, nota
    ref_id: Mapped[int | None] = mapped_column(Integer)  # id na tabela do tipo, se houver
    when: Mapped[datetime | None] = mapped_column(DateTime)
    channel_id: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str] = mapped_column(String(2000), default="")
    path: Mapped[str] = mapped_column(String(500), default="")  # imagem ou vídeo exportado

    case: Mapped[Case] = relationship(back_populates="items")


class Sighting(Base):
    """Pessoa ou veículo visto por uma câmera com busca por cor ligada."""
    __tablename__ = "sightings"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    channel_id: Mapped[int] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)       # "pessoa" / "veículo"
    color_top: Mapped[str] = mapped_column(String(20), default="", index=True)  # roupa de cima / veículo
    color_bottom: Mapped[str] = mapped_column(String(20), default="")           # calça (pessoa)
    image_path: Mapped[str] = mapped_column(String(500), default="")


# --- Estacionamento -----------------------------------------------------------
class ParkingLot(Base):
    """Ocupação a partir das placas lidas nas câmeras de entrada e de saída."""
    __tablename__ = "parking_lots"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    capacity: Mapped[int] = mapped_column(Integer, default=50)
    entry_channels: Mapped[str] = mapped_column(String(500), default="")  # ids "1,2"
    exit_channels: Mapped[str] = mapped_column(String(500), default="")
    alarm_full: Mapped[bool] = mapped_column(Boolean, default=True)


# --- Pastas de câmeras (mosaicos montados pelo operador) ------------------------
class CameraFolder(Base):
    __tablename__ = "camera_folders"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(80), default="")

    items: Mapped[list[CameraFolderItem]] = relationship(
        back_populates="folder", cascade="all, delete-orphan", order_by="CameraFolderItem.position")


class CameraFolderItem(Base):
    __tablename__ = "camera_folder_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    folder_id: Mapped[int] = mapped_column(ForeignKey("camera_folders.id"))
    channel_id: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer, default=0)

    folder: Mapped[CameraFolder] = relationship(back_populates="items")


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(String(2000), default="")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(30), default="Operacional")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change: Mapped[bool] = mapped_column(Boolean, default=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)
    last_login: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class AuditLog(Base):
    """Registro de operações: quem fez o quê e quando."""
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    username: Mapped[str] = mapped_column(String(60), default="")
    action: Mapped[str] = mapped_column(String(80))
    detail: Mapped[str] = mapped_column(String(500), default="")


_session: Session | None = None


def get_setting(key: str, default: str = "") -> str:
    row = session().get(Setting, key)
    return row.value if row is not None else default


def set_setting(key: str, value) -> None:
    row = session().get(Setting, key)
    if row is None:
        session().add(Setting(key=key, value=str(value)))
    else:
        row.value = str(value)
    session().commit()


def _migrate(engine) -> None:
    """Adiciona ao SQLite as colunas novas do código (o create_all só cria tabelas novas)."""
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            existing = {row[1] for row in conn.exec_driver_sql(f'PRAGMA table_info("{table.name}")')}
            if not existing:
                continue
            for col in table.columns:
                if col.name in existing:
                    continue
                ddl_type = col.type.compile(engine.dialect)
                default = col.default.arg if col.default is not None and col.default.is_scalar else None
                sql = f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl_type}'
                if isinstance(default, bool):
                    sql += f" DEFAULT {int(default)}"
                elif isinstance(default, (int, float)):
                    sql += f" DEFAULT {default}"
                elif isinstance(default, str):
                    sql += " DEFAULT '" + default.replace("'", "''") + "'"
                conn.exec_driver_sql(sql)


def session() -> Session:
    """Sessão única do programa (a interface roda numa só thread)."""
    if _session is None:
        raise RuntimeError("Banco de dados não inicializado: chame init_db().")
    return _session


def init_db(path=None) -> Session:
    global _session
    ensure_dirs()
    engine = create_engine(f"sqlite:///{path or DB_PATH}")
    Base.metadata.create_all(engine)
    _migrate(engine)
    # A sessão nunca é fechada, então expirar no commit só faz recarregar os dados atualizados.
    _session = Session(engine)
    root_organization()
    _seed_groups()
    _drop_default_staff_group()
    return _session


def _seed_groups() -> None:
    """Grupos padrão na primeira execução (podem ser editados depois)."""
    s = session()
    if s.scalars(select(FaceGroup)).first() is None:
        s.add_all([
            FaceGroup(name="Lista de bloqueio", color="#f0605d", alarm=True, priority="Alta"),
            FaceGroup(name="VIP", color="#f2a33a", alarm=True, priority="Média"),
        ])
    if s.scalars(select(VehicleGroup)).first() is None:
        s.add_all([
            VehicleGroup(name="Visão geral", color="#8d95a0", alarm=False, priority="Baixa"),
            VehicleGroup(name="VIP", color="#f2a33a", alarm=True, priority="Baixa"),
            VehicleGroup(name="Lista negra", color="#f0605d", alarm=True, priority="Alta"),
            VehicleGroup(name="Alto risco", color="#c2410c", alarm=True, priority="Alta"),
        ])
    s.commit()


def _drop_default_staff_group() -> None:
    """Uma vez só: o grupo padrão "Colaboradores" saiu do facial. As pessoas dele ficam só como
    cadastradas (sem grupo, sem alarme) e o grupo é apagado."""
    s = session()
    if s.get(Setting, "migr_face_colaboradores") is not None:
        return
    for g in s.scalars(select(FaceGroup).where(FaceGroup.name == "Colaboradores")):
        for p in list(g.persons):
            p.group_id = None
        s.flush()
        s.delete(g)
    s.add(Setting(key="migr_face_colaboradores", value="1"))
    s.commit()


def root_organization() -> Organization:
    s = session()
    root = s.scalars(select(Organization).where(Organization.parent_id.is_(None))).first()
    if root is None:
        root = Organization(name="Raiz")
        s.add(root)
        s.commit()
    return root


def organization_by_path(path: str) -> Organization:
    """Encontra ou cria a organização a partir de um caminho como 'Raiz/Loja 1/Estoque'."""
    root = root_organization()
    parts = [p.strip() for p in path.replace(">", "/").replace("\\", "/").split("/") if p.strip()]
    if parts and parts[0].lower() == root.name.lower():
        parts = parts[1:]
    node = root
    for name in parts:
        child = next((c for c in node.children if c.name.lower() == name.lower()), None)
        if child is None:
            child = Organization(name=name, parent=node)
            session().add(child)
        node = child
    return node


def all_devices() -> list[Device]:
    return list(session().scalars(select(Device).order_by(Device.name)))
