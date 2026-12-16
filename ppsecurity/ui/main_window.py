from datetime import datetime

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from .. import __version__
from ..config import APP_NAME
from ..core import auth
from ..core.db import Device, all_devices, session
from ..devices.health import HealthMonitor, target_for
from .devices_page import DevicesPage
from .home import HomePage
from ..analytics.manager import AnalyticsManager
from ..core.db import EV_OFFLINE, RECORD_EVENT, Event
from ..recording.recorder import RecorderManager
from ..analytics import rules as alarm_rules
from ..core.backup import BackupScheduler
from .alarm_bus import TILE_KINDS, alarm_bus, kind_of_event, kind_page
from .alarm_popup import AlarmCenter
from .alarm_rules_page import AlarmRulesPage
from .backup_page import BackupPage
from .catalog import BY_KEY, FEATURES, HOME, INNER
from .heatmap_page import HeatmapPage
from .license_page import LicensePage
from .maps_page import MapsPage
from .parking_page import ParkingPage
from .reports_page import ReportsPage
from .events_page import EventsPage
from .faces_page import FacesPage
from .investigation_page import InvestigationPage
from .live import LivePage
from .login import ask_login, confirm_logout
from .plates_page import PlatesPage
from .rules_pages import CountingPage, PerimeterPage
from .playback_page import PlaybackPage
from .recording_page import RecordingPage
from .settings_page import SettingsPage, lock_settings, open_settings
from . import theme
from .theme import Icon
from .users_page import UsersPage
from .widgets import AppState
from .workspace import FloatingWindow, PulseGlow, Workspace, page_meta, set_page_meta


class CommandPalette(QDialog):
    """Busca rápida (Ctrl+K): telas e canais."""

    def __init__(self, entries: list[tuple[str, object]], parent=None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Popup)
        self.setObjectName("Palette")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.resize(560, 380)
        self.entries = entries
        self.choice = None
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Ir para tela ou abrir câmera…")
        self.list = QListWidget()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.addWidget(self.edit)
        lay.addWidget(self.list, 1)
        self.edit.textChanged.connect(self._filter)
        self.edit.returnPressed.connect(self._accept_current)
        self.list.itemActivated.connect(lambda *_: self._accept_current())
        self._filter("")

    def _filter(self, text: str) -> None:
        words = text.lower().split()
        self.list.clear()
        for label, payload in self.entries:
            if all(w in label.lower() for w in words):
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, payload)
                self.list.addItem(item)
            if self.list.count() >= 200:
                break
        if self.list.count():
            self.list.setCurrentRow(0)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            self.list.keyPressEvent(event)
            return
        super().keyPressEvent(event)

    def _accept_current(self) -> None:
        item = self.list.currentItem()
        if item is not None:
            self.choice = item.data(Qt.ItemDataRole.UserRole)
            self.accept()


class MainWindow(QMainWindow):
    """Janela principal: abas de trabalho (como no navegador) que podem virar janelas soltas."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 860)
        self.state = AppState(self)

        self.recorder = RecorderManager(self)

        self.analytics = AnalyticsManager(self)

        # Telas únicas: criadas uma vez; fechar a aba só tira a tela de vista.
        self.home = HomePage(self.state)
        self.events = EventsPage(self.state, self.analytics)
        self.faces = FacesPage(self.state, self.analytics)
        self.plates = PlatesPage(self.state, self.analytics)
        self.perimeter = PerimeterPage(self.state, self.analytics)
        self.counting = CountingPage(self.state, self.analytics)
        self.investigation = InvestigationPage(self.state, self.analytics)
        self.recording = RecordingPage(self.state, self.recorder)
        self.devices = DevicesPage(self.state)
        self.users = UsersPage(self.state)
        self.alarm_rules = AlarmRulesPage(self.state)
        self.maps = MapsPage(self.state)
        self.parking = ParkingPage(self.state, self.analytics)  # o alarme de lotado roda sempre
        self.heatmap = HeatmapPage(self.state, self.analytics)
        self.reports = ReportsPage(self.state)
        self.backup_scheduler = BackupScheduler(self)
        self.backup = BackupPage(self.state, self.backup_scheduler)
        self.license = LicensePage(self.state)
        # Gestão: tudo dentro da Configuração, que sempre pede a senha da supervisão
        inner = {"devices": self.devices, "recording": self.recording,
                 "alarm_rules": self.alarm_rules, "users": self.users,
                 "backup": self.backup, "license": self.license}
        for key, page in inner.items():
            f = BY_KEY[key]
            set_page_meta(page, key, f.title, f.glyph, f.color)
        self.settings = SettingsPage(self.state, {
            f.key: (f.title, f.glyph, inner[f.key]) for f in INNER})
        self.settings.ai_section.changed.connect(self.analytics.sync)
        self.singletons: dict[str, QWidget] = {
            "home": self.home, "events": self.events, "maps": self.maps, "faces": self.faces,
            "plates": self.plates, "perimeter": self.perimeter, "counting": self.counting,
            "search": self.investigation, "parking": self.parking, "heatmap": self.heatmap,
            "reports": self.reports, "settings": self.settings,
        }
        self.alarms = AlarmCenter(self)
        # Cada alarme pisca só no mosaico da função dele (facial no facial, placa nas placas…).
        # Ao vivo, contagem e as demais não piscam.
        for kind in TILE_KINDS:
            mosaic = getattr(self.singletons.get(kind_page(kind)), "mosaic", None)
            if mosaic is not None:
                mosaic.set_alarm_kinds({kind})
        self._pulsing: set[str] = set()   # funções cuja aba pulsa (alarme ainda não visto)
        self._home_glows: dict[str, PulseGlow] = {}
        for key, page in self.singletons.items():
            f = BY_KEY[key]
            set_page_meta(page, key, f.title, f.glyph, f.color, closable=key != "home")
        # Telas que abrem em várias abas (ao vivo, reprodução)
        self.instances: list[QWidget] = []
        self._last_used: dict[str, QWidget] = {}

        brand = QLabel("PP")
        brand.setObjectName("Brand")
        brand.setFixedSize(32, 32)
        brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand.setToolTip(f"{APP_NAME} {__version__}")
        new_tab = QToolButton()
        new_tab.setObjectName("NewTab")
        new_tab.setText(Icon.ADD)
        new_tab.setFixedSize(30, 30)
        new_tab.setCursor(Qt.CursorShape.PointingHandCursor)
        new_tab.setToolTip("Abrir outra função (Ctrl+T)")
        new_tab.clicked.connect(lambda: self.focus_page(self.home))
        self.avatar = QToolButton()
        self.avatar.setObjectName("Avatar")
        self.avatar.setFixedSize(32, 32)
        self.avatar.setCursor(Qt.CursorShape.PointingHandCursor)
        self.avatar.clicked.connect(lambda: self.switch_user())
        # Som de alarme: o botão só aparece enquanto o som está tocando
        self.silence_button = QPushButton("Desligar alarme sonoro")
        self.silence_button.setObjectName("AlarmOff")
        self.silence_button.setProperty("noIcon", True)
        self.silence_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.silence_button.setToolTip("Para o som do alarme. As câmeras continuam piscando até "
                                       "você clicar nelas.")
        self.silence_button.setStyleSheet(
            f"#AlarmOff {{ background: {theme.DANGER}; color: #1a0808; font-weight: 700;"
            " border: 1px solid rgba(255, 255, 255, 60); border-radius: 10px; padding: 5px 14px; }"
            "#AlarmOff:hover { background: #ff8585; }")
        self.silence_button.hide()
        self.silence_button.clicked.connect(lambda: alarm_bus().silence())
        alarm_bus().sound_changed.connect(self.silence_button.setVisible)
        self.workspace = Workspace(leading=brand, trailing=[self.silence_button, self.avatar],
                                   new_tab=new_tab)
        self._wire(self.workspace)
        self.floating: list[FloatingWindow] = []

        central = theme.Backdrop()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.workspace)
        self.setCentralWidget(central)

        self.clock = QLabel()
        self.user_label = QLabel()
        self.statusBar().addPermanentWidget(self.user_label)
        self.statusBar().addPermanentWidget(QLabel("Busca rápida: Ctrl+K"))
        self.statusBar().addPermanentWidget(self.clock)
        timer = QTimer(self)
        timer.timeout.connect(lambda: self.clock.setText(f"{datetime.now():%d/%m/%Y %H:%M:%S}  "))
        timer.start(1000)

        # Ligações entre telas
        self.state.message.connect(lambda m: self.statusBar().showMessage(m, 8000))
        self.state.open_channels.connect(self._open_channels)
        self.home.open_requested.connect(self.open_page)
        self.home.import_requested.connect(lambda: self._with_devices(self.devices._import))
        self.home.add_requested.connect(lambda: self._with_devices(self.devices._add_device))
        self.home.test_camera_requested.connect(
            lambda: self._with_devices(self.devices.add_test_camera))
        app_wide = Qt.ShortcutContext.ApplicationShortcut  # valem também nas janelas soltas
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self.open_palette, context=app_wide)
        QShortcut(QKeySequence("Ctrl+T"), self, activated=lambda: self.focus_page(self.home),
                  context=app_wide)
        QShortcut(QKeySequence("Ctrl+W"), self, activated=self._close_current, context=app_wide)
        QShortcut(QKeySequence("Ctrl+Tab"), self, activated=lambda: self._cycle(1), context=app_wide)
        QShortcut(QKeySequence("Ctrl+Shift+Tab"), self, activated=lambda: self._cycle(-1),
                  context=app_wide)

        # Online/offline dos dispositivos
        self.health = HealthMonitor(self)
        self.health.result.connect(self._on_health)
        self.state.devices_changed.connect(self._update_health_targets)
        self._status_dirty = False
        self._status_timer = QTimer(self, singleShot=True, interval=800)
        self._status_timer.timeout.connect(self._flush_status)
        self._update_health_targets()
        self.health.start()

        # Gravação contínua dos canais configurados
        self.state.devices_changed.connect(self.recorder.sync)
        self.recorder.sync()
        self.recorder.cleanup_now()

        # IA: liga as câmeras configuradas; eventos levam às telas de ao vivo e reprodução
        self.state.devices_changed.connect(self.analytics.sync)
        self.analytics.sync()
        self.analytics.event_created.connect(self._on_new_event)
        self.events.open_live.connect(lambda ch: self._open_channels([ch]))
        self.events.open_playback.connect(self._open_playback)
        self.investigation.open_playback.connect(self._open_playback)
        self.maps.open_live.connect(lambda ch: self._open_channels([ch]))
        self.maps.open_playback.connect(self._open_playback)
        self.alarms.open_requested.connect(self.open_alarm_target)
        alarm_bus().cleared.connect(self._on_alarm_cleared)
        self.backup_scheduler.failed.connect(
            lambda m: self.state.message.emit(f"O backup automático falhou: {m}"))
        self.workspace.add_page(self.home)
        self._update_event_badge()
        self.apply_permissions()
        badge_timer = QTimer(self, interval=5000)  # reflete atendimentos feitos na tela de eventos
        badge_timer.timeout.connect(self._update_event_badge)
        badge_timer.start()

    # --- abas e janelas ---------------------------------------------------------
    def _wire(self, ws: Workspace) -> None:
        ws.close_requested.connect(self.close_page)
        ws.detach_requested.connect(self.detach_page)
        ws.attach_requested.connect(self.attach_page)
        ws.current_changed.connect(self._on_current)

    def workspaces(self) -> list[Workspace]:
        return [self.workspace] + [w.workspace for w in self.floating]

    def workspace_of(self, page: QWidget) -> Workspace | None:
        return next((ws for ws in self.workspaces() if ws.index_of(page) >= 0), None)

    def open_pages(self) -> list[QWidget]:
        return [p for ws in self.workspaces() for p in ws.pages()]

    def focus_page(self, page: QWidget) -> None:
        ws = self.workspace_of(page)
        if ws is None:
            self.workspace.add_page(page)
            ws = self.workspace
        ws.set_current(page)
        win = ws.window()
        if win.isMinimized():
            win.showNormal()
        win.raise_()
        win.activateWindow()

    def open_page(self, key: str) -> QWidget | None:
        """Abre a função numa aba. Ao vivo e reprodução abrem sempre uma aba nova."""
        if not auth.can_open(key):
            self.state.message.emit("Seu usuário não tem acesso a esta tela.")
            return None
        if key in auth.SETTINGS_PAGES:
            if self.workspace_of(self.settings) is None and not open_settings(self):
                return None
            self.focus_page(self.settings)
            if key != "settings":
                self.settings.select(key)
            return self.settings
        page = self.singletons.get(key) or self._new_instance(key)
        self.focus_page(page)
        return page

    def go(self, key: str) -> QWidget | None:
        """Leva à função, reaproveitando a última aba aberta dela, se houver."""
        last = self._last_used.get(key)
        if last is not None and last in self.instances and auth.can_open(key):
            self.focus_page(last)
            return last
        existing = [p for p in self.instances if page_meta(p)["key"] == key]
        if existing and auth.can_open(key):
            self.focus_page(existing[-1])
            return existing[-1]
        return self.open_page(key)

    def _new_instance(self, key: str) -> QWidget:
        f = BY_KEY[key]
        page = LivePage(self.state) if key == "live" else PlaybackPage(self.state)
        used = {getattr(p, "_pp_number", 1) for p in self.instances if page_meta(p)["key"] == key}
        n = next(i for i in range(1, len(used) + 2) if i not in used)
        page._pp_number = n
        set_page_meta(page, key, f.title if n == 1 else f"{f.title} {n}", f.glyph, f.color)
        self.instances.append(page)
        return page

    def close_page(self, page: QWidget) -> None:
        if not page_meta(page).get("closable", True):
            return
        if page is self.settings:
            lock_settings()  # na próxima vez pede a senha de novo
        ws = self.workspace_of(page)
        if ws is not None:
            ws.remove_page(page)
        if hasattr(page, "release_video"):
            page.release_video()  # fecha os vídeos do mosaico da função; reabrir a aba reabre
        self._update_pulse()  # aba de alarme fechada: quem pulsa é o Início
        if page in self.instances:
            self.instances.remove(page)
            for k, p in list(self._last_used.items()):
                if p is page:
                    del self._last_used[k]
            page.shutdown()
            page.deleteLater()

    def detach_page(self, page: QWidget, pos: QPoint) -> None:
        """Tira a aba da janela onde está e abre numa janela solta, onde o mouse soltou."""
        src = self.workspace_of(page)
        if src is None or not page_meta(page).get("closable", True):
            return
        size = src.stack.size()
        src.remove_page(page)
        win = FloatingWindow(APP_NAME)
        self._wire(win.workspace)
        win.workspace.emptied.connect(lambda w=win: QTimer.singleShot(0, w.close))
        win.closing.connect(self._floating_closed)
        win.workspace.add_page(page)
        win.resize(max(820, size.width()), max(560, size.height() + 48))
        win.move(pos - QPoint(90, 20))
        self.floating.append(win)
        win.show()
        win.raise_()
        win.activateWindow()

    def attach_page(self, page: QWidget) -> None:
        src = self.workspace_of(page)
        if src is None or src is self.workspace:
            return
        src.remove_page(page)
        self.workspace.add_page(page)
        self.focus_page(page)

    def _floating_closed(self, win: FloatingWindow) -> None:
        for page in win.workspace.pages():
            self.close_page(page)  # como no navegador: fechar a janela fecha as abas dela
        if win in self.floating:
            self.floating.remove(win)
        win.deleteLater()

    def _on_current(self, page) -> None:
        if page is not None and page in self.instances:
            self._last_used[page_meta(page)["key"]] = page
        key = page_meta(page).get("key") if page is not None else None
        if key in self._pulsing and self.singletons.get(key) is page:
            self._pulsing.discard(key)  # o operador abriu a aba do alarme
        self._update_pulse()

    # --- alarme: aba que pulsa e aviso na tela --------------------------------------
    def _pulse(self, kind: str) -> None:
        """Faz pulsar a aba da função dona do alarme (ou o Início, se a aba não estiver aberta)."""
        key = kind_page(kind) if kind in TILE_KINDS else None
        page = self.singletons.get(key) if key else None
        if page is None:
            return
        ws = self.workspace_of(page)
        if ws is not None and ws.current() is page and ws.window().isActiveWindow():
            return  # o operador já está olhando a função
        self._pulsing.add(key)
        self._update_pulse()

    def _update_pulse(self) -> None:
        home_needed = False
        for kind in TILE_KINDS:
            key = kind_page(kind)
            page = self.singletons.get(key)
            if page is None:
                continue
            on = key in self._pulsing
            ws = self.workspace_of(page)
            for other in self.workspaces():
                if other is not ws:
                    other.set_alert(page, False)
            if ws is not None:
                ws.set_alert(page, on)
            closed = on and ws is None
            home_needed |= closed
            glow = self._home_glow(key)
            if glow is not None:
                glow.set_active(closed)
        home_ws = self.workspace_of(self.home)
        if home_ws is not None:
            home_ws.set_alert(self.home, home_needed)

    def _focus_window(self) -> QWidget:
        """Janela em uso (a principal ou uma solta): é nela que o aviso aparece."""
        active = QApplication.activeWindow()
        wins = [self] + list(getattr(self, "floating", []))
        return active if active in wins else self

    def _home_glow(self, key: str) -> PulseGlow | None:
        glow = self._home_glows.get(key)
        tile = self.home.tiles.get(key)
        if glow is None and tile is not None:
            glow = self._home_glows[key] = PulseGlow(tile, radius=16)
        return glow

    def _on_alarm_cleared(self, _channel_id: int, kind: str) -> None:
        """Clicou na câmera que piscava: sem mais câmeras desse tipo em alarme, a aba para."""
        if kind in TILE_KINDS and not alarm_bus().active_channels({kind}):
            self._pulsing.discard(kind_page(kind))
            self._update_pulse()

    def open_alarm_target(self, key: str, channel_id: int = 0) -> None:
        """Clique no aviso: abre a função do alarme com a câmera dele selecionada no mosaico."""
        if key not in self.singletons:
            if channel_id:
                self._open_channels([channel_id])
            return
        page = self.open_page(key)
        mosaic = getattr(page, "mosaic", None)
        if mosaic is None or not channel_id:
            return
        grid = mosaic.grid
        tile = next((t for t in grid.tiles[:grid.count] if t.channel_id == channel_id), None)
        if tile is None:
            mosaic.open_channels([channel_id])
            tile = next((t for t in grid.tiles[:grid.count] if t.channel_id == channel_id), None)
        if tile is not None:
            grid.select(tile)

    def _active_workspace(self) -> Workspace:
        active = QApplication.activeWindow()
        return next((ws for ws in self.workspaces() if ws.window() is active), self.workspace)

    def _close_current(self) -> None:
        page = self._active_workspace().current()
        if page is not None:
            self.close_page(page)

    def _cycle(self, step: int) -> None:
        bar = self._active_workspace().bar
        if bar.count():
            bar.setCurrentIndex((bar.currentIndex() + step) % bar.count())

    @property
    def live(self) -> LivePage | None:
        """A aba de ao vivo usada por último (ou None se não houver nenhuma aberta)."""
        page = self._last_used.get("live")
        if page is None:
            page = next((p for p in reversed(self.instances) if isinstance(p, LivePage)), None)
        return page

    @property
    def playback(self) -> PlaybackPage | None:
        page = self._last_used.get("playback")
        if page is None:
            page = next((p for p in reversed(self.instances) if isinstance(p, PlaybackPage)), None)
        return page

    # --- ligações entre telas ------------------------------------------------------
    def _with_devices(self, action) -> None:
        if self.open_page("devices") is not None:
            action()

    def _open_channels(self, ids: list[int]) -> None:
        page = self.go("live")
        if page is not None:
            page.grid.open_channels(ids)

    def _open_playback(self, channel_id: int, when) -> None:
        page = self.go("playback")
        if page is not None:
            page.open_at(channel_id, when)

    def _on_new_event(self, event_id: int) -> None:
        ev = session().get(Event, event_id)
        if ev is not None and ev.channel is not None and ev.channel.record_mode == RECORD_EVENT:
            # canais "por evento" guardam o vídeo de antes e depois do alarme
            self.recorder.mark_event(ev.channel_id, ev.created_at)
        if ev is not None:
            kind = kind_of_event(ev.kind)
            # som + câmera piscando só no mosaico da função dona do alarme
            alarm_bus().raise_alarm(ev.channel_id if kind in TILE_KINDS else None, ev.priority, kind)
            self._pulse(kind)
            self.alarms.show(ev, self._focus_window())
            if ev.channel_id is not None:
                self.maps.flash_channel(ev.channel_id, ev.priority)
            self._run_event_rules(ev)
        self._update_event_badge()

    def _run_event_rules(self, ev: Event) -> None:
        """Ações vinculadas: gravar outras câmeras, abrir no ao vivo, avisar na tela, PTZ."""
        win = self

        class Hooks:
            def record(self, channel_id, when, seconds):
                win.recorder.mark_event(channel_id, when, post_s=seconds)

            def open_live(self, channel_id):
                win._open_channels([channel_id])

            def popup(self, ev):
                win.alarms.show(ev, win._focus_window())

            def ptz_goto(self, channel_id, token):
                alarm_rules.goto_preset_async(channel_id, token)

        done = alarm_rules.run_actions(ev, Hooks())
        if done:
            self.state.message.emit("Regra de alarme: " + "; ".join(done))

    def _update_event_badge(self) -> None:
        n = self.events.pending_count()
        title = f"{BY_KEY['events'].title} ({n})" if n else BY_KEY["events"].title
        self.events._pp_meta["title"] = title
        ws = self.workspace_of(self.events)
        if ws is not None:
            ws.set_title(self.events, title)
        self.home.set_pending_events(n)

    def apply_permissions(self) -> None:
        """Mostra só as funções que a função do usuário logado pode abrir."""
        user = auth.current()
        self.user_label.setText(
            f"{user.full_name or user.username} ({auth.normalize_role(user.role)})" if user else "")
        name = (user.full_name or user.username) if user else "?"
        self.avatar.setText("".join(p[0] for p in name.split()[:2]).upper())
        role = f" ({auth.normalize_role(user.role)})" if user else ""
        self.avatar.setToolTip(f"{name}{role}\nClique para trocar de usuário")
        self.home.apply_permissions(auth.can_open)
        for page in self.open_pages():
            if not auth.can_open(page_meta(page)["key"]):
                self.close_page(page)
        if auth.can_open("users"):
            self.users.reload()

    def switch_user(self) -> None:
        if not confirm_logout(self):
            return
        auth.audit("Saída", "")
        auth.set_current(None)
        lock_settings()
        if self.workspace_of(self.settings) is not None:
            self.close_page(self.settings)
        alarm_bus().silence()
        self.alarms.dismiss_all()
        self.centralWidget().hide()  # nada fica à vista enquanto ninguém está logado
        for win in self.floating:
            win.hide()
        app = QApplication.instance()
        app.setQuitOnLastWindowClosed(False)  # a janela de login é a única visível agora
        try:
            ok = ask_login()
        finally:
            app.setQuitOnLastWindowClosed(True)
        if not ok:
            self.close()
            return
        self.centralWidget().show()
        self.apply_permissions()
        for win in list(self.floating):
            win.show()
        self.focus_page(self.home)

    # --- dispositivos -----------------------------------------------------------
    def _update_health_targets(self) -> None:
        self.health.set_targets([target_for(d) for d in all_devices()])

    def _on_health(self, device_id: int, online: bool, reason: str) -> None:
        dev = session().get(Device, device_id)
        if dev is None or (dev.online == online and dev.offline_reason == reason):
            return
        went_offline = dev.online and not online
        dev.online = online
        dev.offline_reason = reason
        session().commit()
        if went_offline:  # só na transição online → offline (não na abertura do programa)
            ev = Event(kind=EV_OFFLINE, priority="Média", title=f"{dev.name} ficou offline",
                       detail=f"{dev.host} — {reason}")
            session().add(ev)
            session().commit()
            alarm_bus().raise_alarm(None, ev.priority)  # só o som: não há câmera para piscar
            self.alarms.show(ev, self._focus_window())
            self.events.reload()
            self._run_event_rules(ev)
            self._update_event_badge()
        self.devices.update_status(device_id)
        self._status_dirty = True
        self._status_timer.start()  # agrupa várias mudanças numa única atualização

    def _flush_status(self) -> None:
        if self._status_dirty:
            self._status_dirty = False
            self.home.refresh()
            self.maps.refresh_status()
            for page in self.instances:
                if isinstance(page, LivePage):
                    page.refresh_status()
            for page in self.singletons.values():
                mosaic = getattr(page, "mosaic", None)
                if mosaic is not None:
                    mosaic.refresh_status()  # telas de função com mosaico

    def open_palette(self) -> None:
        entries: list[tuple[str, object]] = [(f"Ir para: {HOME.title}", ("page", "home"))]
        for f in FEATURES:
            if auth.can_open(f.key):
                entries.append((f"Ir para: {f.title}", ("page", f.key)))
                if f.multi:
                    entries.append((f"Nova aba: {f.title}", ("new", f.key)))
        for d in all_devices():
            for ch in d.channels:
                entries.append((f"Abrir ao vivo: {ch.name} ({d.host})", ("channel", ch.id)))
        dlg = CommandPalette(entries, self)
        geo = self._active_workspace().window().geometry()
        dlg.move(geo.center().x() - dlg.width() // 2, geo.top() + 90)
        dlg.edit.setFocus()
        accepted = dlg.exec()
        choice = dlg.choice
        dlg.deleteLater()
        if accepted and choice:
            kind, value = choice
            if kind == "page":
                self.go(value) if value in ("live", "playback") else self.open_page(value)
            elif kind == "new":
                self.open_page(value)
            else:
                self._open_channels([value])

    def closeEvent(self, event) -> None:
        for win in list(self.floating):
            win.close()
        try:
            from .playback_window import close_playback_windows
            close_playback_windows()  # janelas soltas de reprodução abertas pelo ao vivo
        except ImportError:
            pass
        self.health.stop()
        self.backup_scheduler.stop()
        alarm_bus().silence()
        self.alarms.dismiss_all()
        for page in list(self.instances):
            page.shutdown()
        for page in self.singletons.values():
            if page is not self.settings and hasattr(page, "mosaic") and hasattr(page, "shutdown"):
                page.shutdown()  # telas de função com mosaico (placas, facial, contagem…)
        self.analytics.stop_all()
        self.recorder.stop_all()
        self.settings.shutdown()
        super().closeEvent(event)
