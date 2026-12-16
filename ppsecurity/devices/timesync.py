"""Acerto de data e hora das câmeras e NVRs pelo relógio deste computador (ONVIF).

Cada aparelho recebe a hora UTC e o fuso deste PC por SetSystemDateAndTime. Se o usuário
informar um servidor NTP, o aparelho passa a acertar sozinho por ele (SetNTP). Os NVRs costumam
acertar as câmeras ligadas a eles, então basta acertar o NVR. Nada aqui roda na thread da
interface: as chamadas vão para um pool de threads e os resultados voltam por sinais Qt.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone

from PySide6.QtCore import QObject, QTimer, Signal

from ..core.db import PROTO_INTELBRAS, PROTO_ONVIF, all_devices, get_setting, set_setting
from .onvif_client import TIMEOUT_S

AUTO_INTERVAL_H = 24
FIRST_RUN_DELAY_MS = 20_000  # depois de abrir o programa, espera um pouco antes do 1º acerto
SETTING_AUTO = "timesync_auto"
SETTING_NTP = "timesync_ntp"
SETTING_LAST = "timesync_last_"  # + id do dispositivo: "<iso>|<1 ou 0>|<mensagem>"

NO_ONVIF_MSG = "Este dispositivo não usa ONVIF (URL RTSP ou fonte de teste); acerte a hora nele."


@dataclass(frozen=True)
class SyncTarget:
    device_id: int
    name: str
    host: str
    port: int
    username: str
    password: str


@dataclass
class SyncResult:
    device_id: int
    ok: bool
    message: str
    when: datetime


def target_for(device) -> SyncTarget | None:
    """Alvo ONVIF do dispositivo, ou None se ele não fala ONVIF (URL RTSP, teste)."""
    if device.protocol == PROTO_ONVIF:
        port = device.port
    elif device.protocol == PROTO_INTELBRAS:
        port = device.onvif_port or 80
    else:
        return None
    return SyncTarget(device.id, device.name, device.host, port, device.username, device.password)


def posix_timezone(now: datetime | None = None) -> str:
    """Fuso deste PC no formato POSIX do ONVIF: "UTC3" = 3 h a oeste de Greenwich (Brasília)."""
    if now is None or now.utcoffset() is None:
        now = (now or datetime.now()).astimezone()
    minutes = -int(now.utcoffset().total_seconds() // 60)  # o POSIX inverte o sinal
    sign = "-" if minutes < 0 else ""
    h, m = divmod(abs(minutes), 60)
    return f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def ntp_address(server: str) -> dict:
    server = server.strip()
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", server):
        return {"Type": "IPv4", "IPv4Address": server}
    return {"Type": "DNS", "DNSname": server}


def datetime_request(now_utc: datetime, ntp_server: str = "") -> dict:
    """Corpo do SetSystemDateAndTime (também usado nos testes)."""
    return {
        "DateTimeType": "NTP" if ntp_server else "Manual",
        "DaylightSavings": False,
        "TimeZone": {"TZ": posix_timezone()},
        "UTCDateTime": {
            "Date": {"Year": now_utc.year, "Month": now_utc.month, "Day": now_utc.day},
            "Time": {"Hour": now_utc.hour, "Minute": now_utc.minute, "Second": now_utc.second},
        },
    }


def _connect(host: str, port: int, username: str, password: str):
    from onvif import ONVIFCamera
    from zeep.transports import Transport
    try:
        return ONVIFCamera(host, port, username, password,
                           transport=Transport(timeout=TIMEOUT_S, operation_timeout=TIMEOUT_S))
    except TypeError:  # versão do onvif-zeep sem o parâmetro transport
        return ONVIFCamera(host, port, username, password)


def _friendly(e: Exception, port: int) -> str:
    text = str(e)
    low = text.lower()
    if "authoriz" in low or "unauthoriz" in low or "401" in low:
        return "O dispositivo recusou o usuário e a senha."
    if "timed out" in low or "timeout" in low or "connection" in low or "refused" in low:
        return f"Sem resposta na porta ONVIF {port}. Confira o endereço e a porta."
    return (text.strip().splitlines() or ["Falha desconhecida"])[-1][:140]


def sync_target(t: SyncTarget, ntp_server: str = "", connect=None) -> tuple[bool, str]:
    """Acerta a hora de um aparelho. Devolve (ok, mensagem). `connect` troca o cliente nos testes."""
    connect = connect or _connect
    ntp_server = (ntp_server or "").strip()
    try:
        cam = connect(t.host, t.port, t.username, t.password)
        dm = cam.create_devicemgmt_service()
        now_utc = datetime.now(timezone.utc)
        if ntp_server:
            dm.SetNTP({"FromDHCP": False, "NTPManual": [ntp_address(ntp_server)]})
        req = dm.create_type("SetSystemDateAndTime")
        for key, value in datetime_request(now_utc, ntp_server).items():
            setattr(req, key, value)
        dm.SetSystemDateAndTime(req)
    except Exception as e:  # noqa: BLE001 — qualquer falha vira uma mensagem na tela
        return False, _friendly(e, t.port)
    local = now_utc.astimezone()
    if ntp_server:
        return True, f"Acertado para {local:%d/%m/%Y %H:%M:%S}; passa a usar o NTP {ntp_server}"
    return True, f"Acertado para {local:%d/%m/%Y %H:%M:%S}"


def sync_device(device, ntp_server: str = "", connect=None) -> tuple[bool, str]:
    t = target_for(device)
    if t is None:
        return False, NO_ONVIF_MSG
    return sync_target(t, ntp_server, connect)


class TimeSyncManager(QObject):
    """Acerta todos os aparelhos em segundo plano: a cada 24 h, quando um dispositivo é
    cadastrado e quando o usuário pede. Os resultados chegam por sinais, na thread da interface."""

    started = Signal(int)                 # quantos aparelhos vão ser acertados
    device_synced = Signal(int, bool, str)  # id do dispositivo, ok, mensagem
    finished = Signal(int, int, int)      # acertados, com falha, ignorados (sem ONVIF)
    _result = Signal(int, bool, str)      # interno: vem das threads do pool

    def __init__(self, state=None, parent=None, *, connect=None, auto_start: bool = True):
        super().__init__(parent)
        self._connect = connect
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="timesync")
        self._pending = 0
        self._ok = 0
        self._fail = 0
        self._skipped = 0
        self._known: set[int] = set()
        self.results: dict[int, SyncResult] = {}
        self._result.connect(self._on_result)
        self._timer = QTimer(self, interval=AUTO_INTERVAL_H * 3600 * 1000)
        self._timer.timeout.connect(self._auto)
        if state is not None:
            self._known = {d.id for d in all_devices()}
            state.devices_changed.connect(self._on_devices_changed)
        if auto_start:
            self._timer.start()
            QTimer.singleShot(FIRST_RUN_DELAY_MS, self._auto)

    # --- preferências ---------------------------------------------------------
    @staticmethod
    def auto_enabled() -> bool:
        return get_setting(SETTING_AUTO, "1") == "1"

    @staticmethod
    def set_auto_enabled(on: bool) -> None:
        set_setting(SETTING_AUTO, "1" if on else "0")

    @staticmethod
    def ntp_server() -> str:
        return get_setting(SETTING_NTP, "").strip()

    @staticmethod
    def set_ntp_server(server: str) -> None:
        set_setting(SETTING_NTP, server.strip())

    def last_result(self, device_id: int) -> SyncResult | None:
        r = self.results.get(device_id)
        if r is None:
            raw = get_setting(SETTING_LAST + str(device_id), "")
            if raw:
                try:
                    when, ok, msg = raw.split("|", 2)
                    r = SyncResult(device_id, ok == "1", msg, datetime.fromisoformat(when))
                    self.results[device_id] = r
                except ValueError:
                    r = None
        return r

    # --- execução --------------------------------------------------------------
    def running(self) -> bool:
        return self._pending > 0

    def sync_all(self) -> int:
        return self.sync_devices(all_devices())

    def sync_devices(self, devices) -> int:
        """Agenda o acerto dos dispositivos dados. Devolve quantos foram agendados."""
        if self.running():
            return 0
        targets = []
        self._skipped = 0
        for dev in devices:
            t = target_for(dev)
            if t is None:
                self._skipped += 1
                self.results[dev.id] = SyncResult(dev.id, False, NO_ONVIF_MSG, datetime.now())
                continue
            targets.append(t)
        self._ok = self._fail = 0
        self._pending = len(targets)
        if not targets:
            self.finished.emit(0, 0, self._skipped)
            return 0
        ntp = self.ntp_server()
        self.started.emit(len(targets))
        for t in targets:
            self._pool.submit(self._run, t, ntp)
        return len(targets)

    def _run(self, t: SyncTarget, ntp: str) -> None:
        ok, msg = sync_target(t, ntp, self._connect)
        try:
            self._result.emit(t.device_id, ok, msg)
        except RuntimeError:
            pass  # o programa fechou enquanto a thread rodava

    def _on_result(self, device_id: int, ok: bool, msg: str) -> None:
        when = datetime.now()
        self.results[device_id] = SyncResult(device_id, ok, msg, when)
        set_setting(SETTING_LAST + str(device_id), f"{when.isoformat()}|{1 if ok else 0}|{msg}")
        if ok:
            self._ok += 1
        else:
            self._fail += 1
        self.device_synced.emit(device_id, ok, msg)
        self._pending = max(0, self._pending - 1)
        if self._pending == 0:
            self.finished.emit(self._ok, self._fail, self._skipped)

    def _auto(self) -> None:
        if self.auto_enabled():
            self.sync_all()

    def _on_devices_changed(self) -> None:
        devices = all_devices()
        ids = {d.id for d in devices}
        new = ids - self._known
        self._known = ids
        if new and self.auto_enabled():
            self.sync_devices([d for d in devices if d.id in new])

    def shutdown(self) -> None:
        self._timer.stop()
        self._pool.shutdown(wait=False, cancel_futures=True)
