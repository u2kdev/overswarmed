"""
main_window.py — оболочка наземной станции роя (стиль Graphite).

Схема:
  ┌ TOP BAR (46 px): знак + «SWARM · НАЗЕМНАЯ СТАНЦИЯ» | вкладки |
  │   пилюля связи | запись | часы | E-STOP ┐
  ├ ЦЕНТРАЛЬНОЕ ТЕЛО (QStackedWidget) ─────────────────────────────────┤
  │  • «Центр», «Миссия», «Дроны» — общая спутниковая карта (TileMapWidget)
  │    с левым (~300 px) и правым (~340 px) доками; на «Центре» поверх карты
  │    плавающий док быстрых действий;
  │  • «Поток» — всё тело занимает холст графа (flow_page).                                              ┘

Состояние обновляется таймером 10 Гц из кэшированных снимков DroneState;
карта перерисовывается 5 Гц. Все блокирующие MAVLink-операции уходят в фон
(gui.async_ops.run_async); события фоновых потоков приходят в GUI-поток
через post_event (Qt-сигнал _EventRelay).
"""

from __future__ import annotations

import sys
import time
import traceback
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, QTimer, QObject, Signal, QEvent
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QStackedWidget, QLabel, QFrame,
    QMenu, QApplication, QDialog,
)

from gui import theme as T
from gui import icons
from gui import dialogs
from gui import async_ops
from gui import help_dialog
from gui import logs_dialog
from gui.app_menu import build_menu_bar
from gui.settings_dialog import AppSettingsDialog
from gui.panels import Background, Panel, Bar
from gui.widgets import make_button, SegmentedTabs, StatusPill, ToastStack
from gui.tile_map import TileMapWidget
from gui.ops_page import OpsPage
from gui.mission_page import MissionPage
from gui.setup_page import SetupPage
from gui.flow_page import FlowPage

from core.automation import AutomationArbiter
from core.swarm_manager import SwarmManager
from core.failsafe import FailsafeSupervisor
from core.blackbox import TelemetryLogger
from core.config_store import (
    load_config, save_config, normalize_config, validate_config, ConfigError,
    TILE_PROVIDERS, DEFAULT_CONFIG_PATH,
)
from core.app_settings import (
    load_app_settings, save_app_settings, normalize_app_settings,
    DEFAULT_APP_SETTINGS_PATH,
)
from core.mission import Mission, RouteRunner, square_route  # noqa: F401 (ре-экспорт)
from version import APP_TITLE, APP_VERSION


class _EventRelay(QObject):
    """Доставка событий фоновых потоков в GUI-поток."""

    posted = Signal(str, object)


class MainWindow(QMainWindow):
    def __init__(self, config_path: Optional[str] = None):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1440, 900)
        self.setMinimumSize(1180, 720)

        # пользовательские настройки приложения (config/app.yaml)
        self.settings_path = DEFAULT_APP_SETTINGS_PATH
        self.app_settings = load_app_settings(self.settings_path)

        self._closing = False
        self._busy: set[str] = set()
        self._tick_n = 0
        self._pick_cb: Optional[Callable[[float, float], None]] = None
        self._active_wp_id: Optional[str] = None
        self._conn_state = ("", "")
        self._rec_state: Optional[bool] = None

        # ---------- конфигурация ----------
        self.config_path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
        self._cfg_error = ""
        try:
            self.cfg = load_config(self.config_path)
        except ConfigError as e:
            self._cfg_error = str(e)
            self.cfg = normalize_config({"drones": []})
        self.config = self.cfg

        # ---------- ядро ----------
        self._relay = _EventRelay(self)
        self._relay.posted.connect(self._dispatch_event)

        self.arbiter = AutomationArbiter(on_event=self._on_core_event)
        self.swarm = SwarmManager(self.cfg, arbiter=self.arbiter,
                                  on_event=self._on_core_event)
        self.supervisor = FailsafeSupervisor(self.swarm, self.cfg.get("safety", {}),
                                             self._on_failsafe_event, self.arbiter)
        self.failsafe = self.supervisor  # alias для страниц
        self.logger = TelemetryLogger(self.swarm, root=ROOT / "logs")

        # ---------- общее состояние ----------
        self.active = None            # активный BehaviorRunner / SwarmController
        self.selected_drone: Optional[str] = None
        self.selected_id: Optional[str] = None

        self._build_ui()
        self._build_pages()
        self._wire_signals()

        # классическая строка меню (Файл / Вид / Карта / Полёт / Справка)
        self.menu_bar = build_menu_bar(self)
        self.setMenuBar(self.menu_bar)

        self.failsafe.start()
        if self.app_settings.get("connection", {}).get("auto_record", True):
            try:
                self.logger.start()
            except Exception:  # noqa: BLE001
                traceback.print_exc()

        # применяем настройки и открываем стартовую вкладку
        self._apply_app_settings(initial=True)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(100)
        self.refresh()

        if self._cfg_error:
            self.add_log("Конфигурация не загружена: " + self._cfg_error, "error")
            self.toast("Файл конфигурации некорректен — проверьте вкладку «Дроны»",
                       "error", title="Конфигурация")
        self.ops_page.log("Станция готова. Нажмите «Подключить». Справка — F1.", "info")

        # автоподключение (настройка приложения)
        if (self.app_settings.get("connection", {}).get("autoconnect", False)
                and self.cfg.get("drones")):
            QTimer.singleShot(350, lambda: self.ops_page._connect(force=False))
        try:
            self.logger.log_event("station_start", text="Станция запущена")
        except Exception:  # noqa: BLE001
            pass

    # ================= построение UI =================

    def _build_ui(self):
        central = Background()
        central.setObjectName("Root")
        self.setCentralWidget(central)
        self.central_widget = central

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_top_bar())

        self.body = QWidget()
        self.body.setObjectName("Transparent")
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(10, 10, 10, 10)
        bl.setSpacing(0)
        root.addWidget(self.body, 1)

        self._stack = QStackedWidget()
        self._stack.setObjectName("Transparent")
        bl.addWidget(self._stack)

        # --- тело для «Центр / Миссия / Дроны» (общая карта) ---
        self._ops_body = QWidget()
        self._ops_body.setObjectName("Transparent")
        ob = QHBoxLayout(self._ops_body)
        ob.setContentsMargins(0, 0, 0, 0)
        ob.setSpacing(8)

        self.left_stack = QStackedWidget()
        self.left_stack.setObjectName("Transparent")
        self.left_stack.setFixedWidth(300)

        self.map = TileMapWidget()
        self.map.setMinimumWidth(380)

        self.right_stack = QStackedWidget()
        self.right_stack.setObjectName("Transparent")
        self.right_stack.setFixedWidth(340)

        ob.addWidget(self.left_stack)
        ob.addWidget(self.map, 1)
        ob.addWidget(self.right_stack)

        # --- тело для «Поток» ---
        self._flow_holder = QWidget()
        self._flow_holder.setObjectName("Transparent")
        fh = QVBoxLayout(self._flow_holder)
        fh.setContentsMargins(0, 0, 0, 0)
        fh.setSpacing(0)

        self._stack.addWidget(self._ops_body)
        self._stack.addWidget(self._flow_holder)

        # всплывающие уведомления поверх окна
        self.toasts = ToastStack(central)
        self.toasts.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def _build_top_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("TopBar")
        bar.setFixedHeight(46)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(10)

        logo = QLabel()
        logo.setFixedSize(24, 24)
        logo.setPixmap(icons.get_pixmap("drone", T.PRIMARY_FG, 15))
        logo.setAlignment(Qt.AlignCenter)
        logo.setStyleSheet(f"background: {T.PRIMARY_BG}; border-radius: 6px;")
        lay.addWidget(logo)

        title = QLabel("SWARM")
        title.setObjectName("AppTitle")
        lay.addWidget(title)
        sub = QLabel("· НАЗЕМНАЯ СТАНЦИЯ")
        sub.setObjectName("AppSubtitle")
        lay.addWidget(sub)

        lay.addStretch(1)

        self.tabs = SegmentedTabs([("map", "Центр"), ("mission", "Миссия"),
                                   ("drone", "Дроны"), ("flow", "Поток")])
        lay.addWidget(self.tabs)

        lay.addStretch(1)

        self.pill_conn = StatusPill("link", "нет дронов", T.TEXT_3)
        self.pill_conn.setToolTip("Состояние связи с дронами из конфигурации")
        lay.addWidget(self.pill_conn)

        self.pill_rec = StatusPill("record", "ЗАПИСЬ", T.TEXT_3)
        self.pill_rec.setToolTip("Запись телеметрии и событий в logs/ — нажмите, чтобы остановить")
        self.pill_rec.setCursor(Qt.PointingHandCursor)
        self.pill_rec.installEventFilter(self)
        lay.addWidget(self.pill_rec)

        self.clock = QLabel("00:00:00")
        self.clock.setObjectName("ClockLabel")
        lay.addWidget(self.clock)

        self.btn_help = make_button(
            "", icon="help", kind="icon",
            tooltip="Справка: как пользоваться станцией (F1)")
        self.btn_help.clicked.connect(self.open_help)
        lay.addWidget(self.btn_help)

        self.btn_settings = make_button(
            "", icon="settings", kind="icon",
            tooltip="Настройки приложения (Ctrl+,)")
        self.btn_settings.clicked.connect(self.open_settings)
        lay.addWidget(self.btn_settings)

        self.btn_estop = make_button("E-STOP", kind="estop")
        self.btn_estop.setToolTip(
            "Аварийный стоп: отмена активного сценария и действие "
            "(LOITER / RTL / LAND) всем подключённым дронам")
        self.btn_estop.clicked.connect(self.on_estop)
        lay.addWidget(self.btn_estop)
        return bar

    def _build_map_dock(self):
        """Плавающий док быстрых действий на карте (только вкладка «Центр»)."""
        self.map_dock = Bar(self.map)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.dock_connect = make_button("Подключить", icon="link", kind="primary",
                                        small=True,
                                        tooltip="Подключить дронов из конфигурации")
        self.dock_connect.clicked.connect(self._dock_connect)
        self.dock_arm = make_button("Arm", icon="arm", kind="success", small=True,
                                    tooltip="Вооружить выбранный дрон")
        self.dock_arm.clicked.connect(self.ops_page.cmd_arm)
        self.dock_takeoff = make_button("Взлёт", icon="takeoff", kind="secondary",
                                        small=True,
                                        tooltip="Взлёт выбранного дрона на высоту из панели")
        self.dock_takeoff.clicked.connect(self.ops_page.cmd_takeoff)
        self.dock_rtl = make_button("RTL", icon="rtl", kind="dangerghost", small=True,
                                    tooltip="Возврат домой выбранного дрона")
        self.dock_rtl.clicked.connect(self.ops_page.cmd_rtl)
        self.dock_stop = make_button("Стоп", icon="stop", kind="secondary", small=True,
                                     tooltip="Остановить активность: LOITER выбранному дрону")
        self.dock_stop.clicked.connect(self.ops_page.cmd_loiter)
        for b in (self.dock_connect, self.dock_arm, self.dock_takeoff,
                  self.dock_rtl, self.dock_stop):
            row.addWidget(b)
        self.map_dock.add_layout(row)
        self.map_dock.hide()

    @staticmethod
    def _wrap_page(stack: QStackedWidget, widget: QWidget) -> Panel:
        p = Panel(margins=(0, 0, 0, 0), radius=10, spacing=0)
        p.body().addWidget(widget)
        stack.addWidget(p)
        return p

    def _build_pages(self):
        self.ops_page = OpsPage(self)
        self.mission_page = MissionPage(self)
        self.mission = self.mission_page.mission
        self.setup_page = SetupPage(self)
        self.flow_page = FlowPage(self)

        self._wrap_page(self.left_stack, self.ops_page.left)
        self._wrap_page(self.left_stack, self.mission_page.left)
        self._wrap_page(self.left_stack, self.setup_page.left)

        self._wrap_page(self.right_stack, self.ops_page.right)
        self._wrap_page(self.right_stack, self.mission_page.right)
        self._wrap_page(self.right_stack, self.setup_page.right)

        self._flow_holder.layout().addWidget(self.flow_page.widget)

        self._build_map_dock()

        # legacy-алиасы (старые тесты)
        self.combo_beh = self.ops_page.combo_beh
        self.spin_alt = self.ops_page.spin_alt
        self.cards = self.ops_page.cards

    def _wire_signals(self):
        self.tabs.changed.connect(self._on_tab_changed)
        self.map.mapClicked.connect(self._on_map_clicked)
        self.map.waypointClicked.connect(self._on_map_waypoint)
        self.map.droneClicked.connect(self._on_map_drone)
        self.map.pickCancelled.connect(self._cancel_pick)
        self.map.mouseMoved.connect(self._on_map_mouse_moved)
        self.map.addPointRequested.connect(self.start_add_point)
        self.map.contextRequested.connect(self._on_map_context_menu)

    def _on_map_mouse_moved(self, lat: float, lon: float):
        self.map.setToolTip(
            f"{abs(lat):.6f}° {'N' if lat >= 0 else 'S'}  "
            f"{abs(lon):.6f}° {'E' if lon >= 0 else 'W'}")

    # ================= вкладки =================

    def _on_tab_changed(self, index):
        idx = int(index)
        self.map.set_hint_mode("mission" if idx == 1 else "default")
        if idx == 3:
            self._stack.setCurrentIndex(1)
            self.map_dock.hide()
            self.flow_page.on_tab_shown()
        else:
            self._stack.setCurrentIndex(0)
            self.left_stack.setCurrentIndex(idx)
            self.right_stack.setCurrentIndex(idx)
            self.map_dock.setVisible(idx == 0)
            self._reposition_map_dock()
            if idx == 1:
                self.mission_page.on_tab_shown()
            elif idx == 2:
                self.setup_page.refresh_history()

    def _reposition_map_dock(self):
        dock = getattr(self, "map_dock", None)
        if dock is None or not self.map.isVisible():
            return
        dock.adjustSize()
        w = max(dock.width(), dock.sizeHint().width())
        h = dock.height()
        x = max(8, (self.map.width() - w) // 2)
        y = max(8, self.map.height() - h - 18)
        dock.move(x, y)
        dock.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        try:
            self.toasts.reposition()
        except Exception:  # noqa: BLE001
            pass
        self._reposition_map_dock()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._reposition_map_dock)
        try:
            self.toasts.reposition()
        except Exception:  # noqa: BLE001
            pass

    # ================= выбор на карте =================

    def start_pick(self, hint: str, callback: Callable[[float, float], None]):
        """Pick-режим карты: один клик задаёт координаты, Esc отменяет."""
        if self.tabs.current() == 3:
            self.tabs.set_current(0)   # карта скрыта на «Потоке» — показать
        self._pick_cb = callback
        self.map.set_pick_mode(True, hint)
        self.map.setFocus()

    def _cancel_pick(self):
        if self._pick_cb is not None:
            self._pick_cb = None
            self.map.set_pick_mode(False)
            self.add_log("Выбор координат на карте отменён", "info")

    def _on_map_clicked(self, lat: float, lon: float):
        if self._pick_cb is not None:
            cb, self._pick_cb = self._pick_cb, None
            self.map.set_pick_mode(False)
            try:
                cb(float(lat), float(lon))
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            return
        if self.tabs.current() == 1:
            self.mission_page.add_point_at(lat, lon)

    # ---------- постановка точки на карте (из любой вкладки) ----------

    def start_add_point(self):
        """Включает режим постановки точки (кнопка на карте, меню, Ctrl+M)."""
        if self._pick_cb is not None:
            self._cancel_pick()
            return
        self.start_pick("Кликните по карте — новая точка; Esc — отмена",
                        self._add_point_picked)

    def _add_point_picked(self, lat: float, lon: float):
        self.add_point_from_map(lat, lon)

    def add_point_from_map(self, lat: float, lon: float):
        """Добавляет точку в общее задание и открывает её в инспекторе."""
        if self.tabs.current() != 1:
            self.tabs.set_current(1)
        wp = self.mission_page.add_point_at(float(lat), float(lon))
        if wp is not None:
            self.mission_page.select(wp.id)
        return wp

    def add_square_route(self):
        self.tabs.set_current(1)
        self.mission_page._add_square()

    def pick_station_home(self):
        self.tabs.set_current(2)
        self.setup_page.select_entity("station", None)
        self.setup_page._pick_station()

    def _on_map_context_menu(self, global_pos, lat: float, lon: float):
        """Контекстное меню карты (правая кнопка)."""
        menu = QMenu(self)
        act_point = menu.addAction("Поставить точку здесь")
        act_point.triggered.connect(
            lambda _c=False: self.add_point_from_map(lat, lon))
        act_fit = menu.addAction("Центрировать на рое")
        act_fit.triggered.connect(self.map.fit_to_drones)
        act_copy = menu.addAction("Копировать координаты")
        act_copy.triggered.connect(lambda _c=False: self._copy_coords(lat, lon))
        menu.addSeparator()
        act_cfg = menu.addAction("Настройки приложения…")
        act_cfg.triggered.connect(lambda _c=False: self.open_settings())
        menu.exec(global_pos)

    def _copy_coords(self, lat: float, lon: float):
        text = f"{float(lat):.6f}, {float(lon):.6f}"
        try:
            QApplication.clipboard().setText(text)
            self.toast(text, "info", title="Координаты скопированы")
        except Exception:  # noqa: BLE001
            pass

    def _on_map_waypoint(self, wp_id: str):
        if self.tabs.current() != 1:
            self.tabs.set_current(1)
        self.mission_page.select(wp_id)

    def _on_map_drone(self, name: str):
        self.select_drone(name)

    def select_drone(self, name: Optional[str]):
        if not name:
            return
        self.selected_drone = str(name)
        self.mission_page._sync_map_selection()
        try:
            self.ops_page.refresh(self.swarm.all_states(), self.swarm.leader_name())
        except Exception:  # noqa: BLE001
            pass

    def set_active_waypoint(self, wp_id: Optional[str]):
        self._active_wp_id = wp_id
        self.mission_page.sync_map()

    # ================= события ядра → GUI-поток =================

    def post_event(self, key: str, payload):
        """Потокобезопасная доставка события в GUI-поток."""
        try:
            self._relay.posted.emit(str(key), payload)
        except RuntimeError:
            pass

    def _on_core_event(self, kind: str, payload: dict):
        # вызывается из потоков SwarmManager / AutomationArbiter
        self.post_event("core:" + str(kind), dict(payload or {}))

    def _on_failsafe_event(self, ev: dict):
        # вызывается из потока FailsafeSupervisor (один dict-аргумент)
        self.post_event("failsafe", dict(ev or {}))

    def _dispatch_event(self, key: str, payload):
        try:
            if key.startswith("core:"):
                self._handle_core_event(key[5:], payload if isinstance(payload, dict) else {})
            elif key == "failsafe":
                self._handle_failsafe_event(payload if isinstance(payload, dict) else {})
            elif key.startswith("behavior:"):
                self._handle_behavior_event(key[len("behavior:"):],
                                            payload if isinstance(payload, dict) else {})
            elif key.startswith("mission:"):
                self.mission_page.on_runner_event(key[len("mission:"):], payload)
            elif key.startswith("flow:"):
                self.flow_page.on_runner_event(key[len("flow:"):], payload)
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    def _handle_core_event(self, kind: str, payload: dict):
        drone = str(payload.get("drone", "") or "")
        if kind == "connected":
            self.add_log(f"{drone}: подключён", "ok")
            self.logger.log_event("connected", text=drone)
        elif kind == "disconnected":
            reason = str(payload.get("reason", "") or "")
            self.add_log(f"{drone}: связь потеряна" + (f" ({reason})" if reason else ""),
                         "warn")
            self.logger.log_event("disconnected", text=drone)
        elif kind == "statustext":
            sev = int(payload.get("severity", 6) or 6)
            text = str(payload.get("text", "") or "")
            level = "error" if sev <= 3 else ("warn" if sev == 4 else "info")
            self.add_log(f"{drone}: {text}" if drone else text, level)
        elif kind == "leader_changed":
            text = str(payload.get("text", "") or "Лидер изменён")
            self.add_log(text, "accent")
            self.logger.log_event("leader_changed",
                                  text=f"{payload.get('previous')} -> {payload.get('leader')}")
        elif kind == "estop":
            results = payload.get("results") or {}
            ok = sum(1 for v in results.values() if v)
            self.add_log(f"E-STOP выполнен: команда {str(payload.get('action', '')).upper()} "
                         f"для {ok}/{len(results)} дронов", "warn")
            self.logger.log_event("estop_done", text=f"{ok}/{len(results)}")
        elif kind == "start":  # arbiter
            self.logger.log_event("scenario_start", text=str(payload.get("kind", "")))
        elif kind == "abort":  # arbiter
            self.logger.log_event("scenario_abort",
                                  text=f"{payload.get('kind', '')} ({payload.get('reason', '')})")

    def _handle_failsafe_event(self, ev: dict):
        rule = str(ev.get("rule", ""))
        level = str(ev.get("level", ""))
        text = str(ev.get("text", "") or rule or "failsafe")
        log_level = ("error" if level in ("critical", "alarm", "error")
                     else ("warn" if level == "warn" else "info"))
        self.add_log(text, log_level)
        self.logger.log_event("failsafe:" + rule, text=text)
        if log_level == "error":
            self.toast(text, "error", title=f"Failsafe · {rule}")
        if self.tabs.current() == 2:
            self.setup_page.refresh_history()

    def _handle_behavior_event(self, kind: str, payload: dict):
        if kind == "log":
            text = str(payload.get("text", ""))
            level = str(payload.get("level", "info"))
            self.ops_page.log(text, level)
            self.logger.log_event("behavior", text=text)

    # ================= журнал / уведомления / операции =================

    def add_log(self, text: str, level: str = "info"):
        self.ops_page.log(text, level)

    def toast(self, text: str, level: str = "info", title: Optional[str] = None):
        if not self.app_settings.get("ui", {}).get("toasts", True):
            return
        self.toasts.push(text, level, 6000, title)
        self.toasts.raise_()

    def confirm_action(self, label: str, text: str, ok_text: Optional[str] = None,
                       danger: bool = False, detail: str = "") -> bool:
        """Подтверждение опасного действия (учитывает safety.require_confirm)."""
        if not self.cfg.get("safety", {}).get("require_confirm", True):
            return True
        return dialogs.confirm(self, label, text,
                               ok_text=ok_text or "Подтвердить",
                               danger=danger, detail=detail)

    def _guard(self, cb):
        if cb is None:
            return None

        def wrapped(value):
            if self._closing:
                return
            try:
                cb(value)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        return wrapped

    def run_async(self, fn: Callable, on_done=None, on_error=None):
        """Блокирующая операция в фоне; колбэки — в GUI-потоке."""
        async_ops.run_async(fn, self._guard(on_done), self._guard(on_error))

    def run_task(self, label: str, fn: Callable, on_done=None, on_error=None) -> bool:
        """run_async с защитой от повторного запуска той же операции."""
        if label in self._busy:
            self.toast(f"Операция «{label}» уже выполняется", "warn", title="Операции")
            return False
        self._busy.add(label)

        def done(value):
            if on_done is not None:
                on_done(value)

        def error(msg):
            if on_error is not None:
                on_error(msg)
            else:
                self.add_log(f"{label}: ошибка — {msg}", "error")
                self.toast(str(msg), "error", title=label)
            try:
                self.logger.log_event("error", text=f"{label}: {msg}")
            except Exception:  # noqa: BLE001
                pass

        def fin():
            self._busy.discard(label)

        async_ops.run_async(fn, self._guard(done), self._guard(error), on_finally=fin)
        return True

    # ================= E-STOP / запись =================

    def eventFilter(self, obj, event):
        if obj is getattr(self, "pill_rec", None) and event.type() == QEvent.MouseButtonRelease:
            self._toggle_recording()
            return True
        return super().eventFilter(obj, event)

    def _toggle_recording(self):
        try:
            active = self.logger.toggle()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            return
        self._update_rec_pill(active)
        self.add_log("Запись телеметрии: включена" if active
                     else "Запись телеметрии: остановлена",
                     "info" if active else "warn")
        try:
            self.logger.log_event("recording",
                                  text="запись включена" if active else "запись остановлена")
        except Exception:  # noqa: BLE001
            pass

    def _update_rec_pill(self, active: bool):
        if self._rec_state == active:
            return
        self._rec_state = active
        self.pill_rec.set_status("ЗАПИСЬ", T.DANGER if active else T.TEXT_3)

    def on_estop(self):
        default = str(self.cfg.get("safety", {}).get("emergency_action", "loiter"))
        action = dialogs.choose_estop(self, default)
        if not action:
            return
        label = str(action).upper()
        self.add_log(f"E-STOP: команда {label} всем подключённым дронам", "error")
        self.toast(f"E-STOP: {label}", "error", title="Аварийный стоп")
        try:
            self.logger.log_event("estop", text=str(action))
        except Exception:  # noqa: BLE001
            pass

        def work():
            return self.supervisor.emergency_stop(action)

        # итог придёт событием "estop" от SwarmManager — здесь только запуск
        self.run_task("E-STOP", work, None,
                      lambda msg: (self.add_log(f"E-STOP: ошибка — {msg}", "error"),
                                   self.toast(msg, "error", title="E-STOP")))

    # ================= конфиг =================

    def apply_config(self, cfg: dict):
        """Применяет новый конфиг (после валидации на странице «Дроны»)."""
        cfg = normalize_config(cfg if isinstance(cfg, dict) else {})
        errs = validate_config(cfg)
        if errs:
            raise ConfigError("; ".join(errs))
        self.cfg = cfg
        self.config = cfg
        kept = self.swarm.apply_config(cfg)
        try:
            self.supervisor.safety_cfg = dict(cfg.get("safety", {}))
        except Exception:  # noqa: BLE001
            pass
        self._apply_station_visuals()
        self.mission_page.refresh_drones()
        self.flow_page.refresh_drones()
        self.refresh()
        if kept:
            self.add_log("Конфигурация применена: соединения сохранены", "ok")
        else:
            self.add_log("Конфигурация применена: состав/подключения изменились — "
                         "нажмите «Подключить»", "warn")
            self.toast("Изменился состав дронов — нажмите «Подключить»", "warn",
                       title="Конфигурация")
        try:
            self.logger.log_event("config_apply", text="ok" if kept else "reconnect")
        except Exception:  # noqa: BLE001
            pass

    def _apply_station_visuals(self):
        st = self.cfg.get("station", {})
        try:
            self.map.set_home(float(st.get("home_lat", 50.0)),
                              float(st.get("home_lon", 30.0)))
        except (TypeError, ValueError):
            pass
        prov = str(st.get("tile_provider") or TILE_PROVIDERS[0])
        self.map.set_provider(prov)
        self._update_base_pins()

    def _update_base_pins(self):
        pins = {}
        for d in self.cfg.get("drones", []):
            if not isinstance(d, dict):
                continue
            name = str(d.get("name", "") or "")
            home = d.get("home")
            if name and isinstance(home, (list, tuple)) and len(home) >= 2:
                try:
                    pins[name] = (float(home[0]), float(home[1]), f"{name} · база")
                except (TypeError, ValueError):
                    continue
        self.map.set_base_pins(pins)

    # ================= настройки приложения / справка / файлы =================

    def open_settings(self):
        dlg = AppSettingsDialog(self, self.app_settings)
        if dlg.exec() == QDialog.Accepted:
            self.apply_app_settings(dlg.values())

    def apply_app_settings(self, settings: dict, save: bool = True):
        """Применяет настройки приложения и (по умолчанию) сохраняет в app.yaml."""
        cfg = normalize_app_settings(settings)
        if save:
            try:
                save_app_settings(cfg, self.settings_path)
            except Exception as e:  # noqa: BLE001
                self.add_log(f"Настройки не сохранены: {e}", "error")
                self.toast(f"Не удалось сохранить настройки: {e}", "error",
                           title="Настройки")
            else:
                self.add_log("Настройки приложения сохранены", "ok")
        self.app_settings = cfg
        self._apply_app_settings(initial=False)
        if save:
            self.toast("Настройки применены", "ok", title="Настройки приложения")

    def _apply_app_settings(self, initial: bool = False):
        ui = self.app_settings.get("ui", {})
        mp = self.app_settings.get("map", {})
        self.map.set_show_legend(bool(mp.get("show_legend", True)))
        self.map.set_show_trails(bool(mp.get("show_trails", True)))
        self.map.set_auto_fit(bool(mp.get("auto_fit", True)))
        self.map.set_show_hints(bool(ui.get("show_hints", True)))
        if initial:
            tab = str(ui.get("start_tab", "map"))
            idx = {"map": 0, "mission": 1, "drone": 2, "flow": 3}.get(tab, 0)
            self.tabs.set_current(idx)
            self._on_tab_changed(idx)
        else:
            try:
                self.refresh(force_map=True)
            except Exception:  # noqa: BLE001
                pass

    def toggle_show_legend(self):
        cfg = normalize_app_settings(self.app_settings)
        cfg["map"]["show_legend"] = not self.map.show_legend
        self.apply_app_settings(cfg)

    def toggle_show_trails(self):
        cfg = normalize_app_settings(self.app_settings)
        cfg["map"]["show_trails"] = not self.map.is_show_trails()
        self.apply_app_settings(cfg)

    def toggle_show_hints(self):
        cfg = normalize_app_settings(self.app_settings)
        cfg["ui"]["show_hints"] = not self.map.show_hints
        self.apply_app_settings(cfg)

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def set_map_provider(self, name: str):
        if name not in TILE_PROVIDERS:
            return
        self.cfg.setdefault("station", {})["tile_provider"] = name
        self.map.set_provider(name)
        try:
            self.setup_page.sync_provider(name)
        except Exception:  # noqa: BLE001
            pass
        try:
            save_config(self.config_path, self.cfg)
        except Exception as e:  # noqa: BLE001
            self.add_log(f"Провайдер карты не сохранён: {e}", "error")
        self.add_log(f"Провайдер карты: {name}", "info")

    # ---------- справка ----------

    def open_help(self):
        help_dialog.show_quick_start(self)

    def open_shortcuts(self):
        help_dialog.show_shortcuts(self)

    def open_about(self):
        help_dialog.show_about(self)

    def open_logs(self):
        return logs_dialog.show_logs(self, ROOT / "logs")

    # ---------- файлы миссии / потока (пункты меню «Файл») ----------

    def open_mission(self):
        self.tabs.set_current(1)
        self.mission_page._open_dialog()

    def save_mission(self):
        self.tabs.set_current(1)
        self.mission_page._save_dialog()

    def open_flow(self):
        self.tabs.set_current(3)
        self.flow_page._open_dialog()

    def save_flow(self):
        self.tabs.set_current(3)
        self.flow_page._save_dialog()

    # ================= dock на карте =================

    def _dock_connect(self):
        self.ops_page._connect(force=False)

    # ================= поведение (legacy-совместимость) =================

    def on_start_behavior(self):
        self.ops_page.start_behavior()

    def on_stop_behavior(self):
        self.ops_page.stop_behavior()

    # ================= цикл обновления =================

    def _tick(self):
        self.refresh(force_map=False)

    def refresh(self, force_map: bool = True):
        """Обновление интерфейса из кэшированных снимков DroneState."""
        if self._closing:
            return
        self._tick_n += 1
        states = self.swarm.all_states()
        leader = self.swarm.leader_name()

        # выбранный дрон: лидер → первый подключённый → первый из списка
        if self.selected_drone not in states:
            conn = [n for n, s in states.items() if s.get("connected")]
            if leader in states and (states[leader].get("connected") or not conn):
                self.selected_drone = leader
            elif conn:
                self.selected_drone = conn[0]
            elif states:
                self.selected_drone = next(iter(states))
            else:
                self.selected_drone = None
            self.mission_page._sync_map_selection()

        # пилюля связи
        total = len(states)
        conn_n = sum(1 for s in states.values() if s.get("connected"))
        if total == 0:
            text, color = "нет дронов", T.TEXT_3
        elif conn_n == total:
            text, color = f"{conn_n}/{total} онлайн", T.OK
        elif conn_n > 0:
            text, color = f"{conn_n}/{total} онлайн", T.WARN
        else:
            text, color = f"0/{total} онлайн", T.DANGER
        if (text, color) != self._conn_state:
            self._conn_state = (text, color)
            self.pill_conn.set_status(text, color, icon="link")

        self._update_rec_pill(bool(self.logger.active))
        self.clock.setText(time.strftime("%H:%M:%S"))

        self.ops_page.refresh(states, leader)
        self.mission_page.refresh_state(states)

        if force_map or self._tick_n % 2 == 0:
            self.map.set_drones(states, leader_name=leader or "")

    # ================= закрытие =================

    def _has_active_scenario(self) -> bool:
        try:
            if self.arbiter.active:
                return True
        except Exception:  # noqa: BLE001
            pass
        active = self.active
        if active is not None and bool(getattr(active, "running", True)):
            return True
        return False

    def closeEvent(self, event):
        if self._closing:
            super().closeEvent(event)
            return
        if (self.app_settings.get("ui", {}).get("confirm_exit", True)
                and self._has_active_scenario()):
            if not dialogs.confirm(
                    self, "Выход из станции",
                    "Сейчас выполняется сценарий. Выйти и остановить его?",
                    ok_text="Выйти", cancel_text="Остаться", danger=True):
                event.ignore()
                return
        self._closing = True
        try:
            self.timer.stop()
        except Exception:  # noqa: BLE001
            pass

        # останавливаем активный сценарий без удержания (быстрое закрытие)
        active = self.active
        if active is not None:
            try:
                active.stop()
            except TypeError:
                try:
                    active.stop(hold=False)
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
            self.active = None

        for stopper in (getattr(self, "mission_page", None),
                        getattr(self, "flow_page", None)):
            if stopper is not None:
                try:
                    stopper.shutdown()
                except Exception:  # noqa: BLE001
                    pass

        try:
            self.arbiter.abort(reason="close", wait=0.2)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.failsafe.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.logger.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.swarm.close_all()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)