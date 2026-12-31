"""
ops_page.py — вкладка «Центр»: оперативный пульт.

Левая панель: карточки дронов, сводка флота, «Подключить» / «Переподключить».
Правая панель: телеметрия выбранного дрона (авиагоризонт, метрики),
быстрые команды, блок «Поведение» и журнал уведомлений.
"""

from __future__ import annotations

import html
import time
from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QScrollArea,
    QTextEdit, QSizePolicy, QFrame,
)

from gui import theme as T
from gui.panels import Card
from gui.widgets import (
    clear_layout, make_spin, make_combo, make_button, SectionHeader, SectionLabel,
    StatusPill, Metric, DroneCard, AttitudeIndicator, BatteryBar, SelectChip, FlowLayout,
)
from core.behaviors import (
    Orbit, Scatter, Patrol, Column, Boids, Coverage, Perimeter, BehaviorRunner,
)
from core.swarm_controller import SwarmController
from core.mission import square_route

_LEVEL_COLOR = {
    "info": T.TEXT_2, "ok": T.OK, "warn": T.WARN, "error": T.DANGER,
    "accent": T.ACCENT,
}

BEHAVIOR_CHOICES = [
    "— нет —", "Орбита", "Рассеивание", "Патруль (клин)",
    "Колонна (follow-me)", "Стаи (boids)", "Покрытие территории",
    "Периметр (квадрат)", "Формация: клин", "Формация: круг",
    "Формация: линия",
]


def _scroll_content() -> tuple[QScrollArea, QWidget, QVBoxLayout]:
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    content = QWidget()
    content.setObjectName("Transparent")
    lay = QVBoxLayout(content)
    lay.setContentsMargins(0, 0, 4, 0)
    lay.setSpacing(8)
    scroll.setWidget(content)
    return scroll, content, lay


class OpsPage:
    """Логика и виджеты вкладки «Центр» (левая и правая панели)."""

    def __init__(self, win):
        self.win = win
        self.cards: dict[str, DroneCard] = {}
        self._card_order: list[str] = []
        self._sync_alt = False
        self._beh_selected: set[str] = set()
        self._beh_chip_names: list[str] = []

        defaults = win.cfg.get("defaults", {})
        self.left = self._build_left(defaults)
        self.right = self._build_right(defaults)

    # ================= левая панель =================

    def _build_left(self, defaults: dict) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 10, 12)
        lay.setSpacing(10)

        self.fleet_head = SectionHeader("Флот", "0/0 онлайн")
        lay.addWidget(self.fleet_head)

        scroll, content, cl = _scroll_content()
        self.cards_box = QVBoxLayout()
        self.cards_box.setSpacing(8)
        cl.addLayout(self.cards_box)
        self.empty_lbl = QLabel("")
        self.empty_lbl.setTextFormat(Qt.RichText)
        self.empty_lbl.setWordWrap(True)
        self.empty_lbl.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.empty_lbl.setStyleSheet(
            f"color: {T.TEXT_2}; font-size: 11px; background: transparent; padding: 2px;")
        cl.addWidget(self.empty_lbl)
        self.btn_help = make_button(
            "Как пользоваться", icon="help", kind="ghost", small=True,
            tooltip="Краткое руководство и горячие клавиши (F1)")
        self.btn_help.clicked.connect(lambda: self.win.open_help())
        cl.addWidget(self.btn_help, 0, Qt.AlignLeft)
        cl.addStretch(1)
        lay.addWidget(scroll, 1)

        # сводка флота
        card = Card(margins=(10, 9, 10, 9), spacing=6)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        self.m_armed = Metric("В воздухе", value_size=12)
        self.m_bat = Metric("Ср. заряд", value_size=12)
        self.m_leader = Metric("Лидер", value_size=12)
        grid.addWidget(self.m_armed, 0, 0)
        grid.addWidget(self.m_bat, 0, 1)
        grid.addWidget(self.m_leader, 0, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 2)
        card.add_layout(grid)
        lay.addWidget(card)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_connect = make_button("Подключить", icon="link", kind="primary")
        self.btn_connect.setToolTip("Подключиться ко всем дронам из конфигурации")
        self.btn_connect.clicked.connect(self._on_connect)
        self.btn_reconnect = make_button("Переподключить", icon="refresh", kind="secondary")
        self.btn_reconnect.setToolTip("Закрыть соединения и подключиться заново")
        self.btn_reconnect.clicked.connect(self._on_reconnect)
        row.addWidget(self.btn_connect, 1)
        row.addWidget(self.btn_reconnect, 1)
        lay.addLayout(row)
        return w

    def _on_connect(self):
        self._connect(force=False)

    def _on_reconnect(self):
        self._connect(force=True)

    def _connect(self, force: bool):
        win = self.win
        if force:
            def work():
                win.swarm.close_all()
                return win.swarm.connect_all(timeout=6.0)
        else:
            def work():
                return win.swarm.connect_all(timeout=6.0)
        self.btn_connect.setEnabled(False)
        self.btn_reconnect.setEnabled(False)
        win.add_log("Подключение к дронам…", "info")

        def done(res):
            ok = sum(1 for v in (res or {}).values() if v)
            total = len(res or {})
            self.btn_connect.setEnabled(True)
            self.btn_reconnect.setEnabled(True)
            level = "ok" if ok == total and total else ("warn" if ok else "error")
            win.add_log(f"Подключено дронов: {ok}/{total}", level)
            win.logger.log_event("connect_all", text=f"подключено {ok}/{total}")
            if total and ok < total:
                win.toast(f"Подключено {ok} из {total} дронов. Остальные — в фоне (переподключение).",
                          "warn", title="Связь")

        def err(msg):
            self.btn_connect.setEnabled(True)
            self.btn_reconnect.setEnabled(True)
            win.add_log(f"Ошибка подключения: {msg}", "error")
            win.toast(msg, "error", title="Ошибка подключения")

        win.run_async(work, done, err)

    # ================= правая панель =================

    def _build_right(self, defaults: dict) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 10, 12)
        lay.setSpacing(8)

        self.tel_head = SectionHeader("Телеметрия", "—")
        lay.addWidget(self.tel_head)

        scroll, content, cl = _scroll_content()
        lay.addWidget(scroll, 1)

        # --- авиагоризонт + статус ---
        top = Card(margins=(10, 10, 10, 10), spacing=8)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.att = AttitudeIndicator(116)
        row.addWidget(self.att, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        self.pill_arm = StatusPill("arm", "ОФЛАЙН", T.TEXT_3)
        col.addWidget(self.pill_arm, 0, Qt.AlignLeft)
        self.pill_mode = StatusPill("mission", "—", T.TEXT_3)
        col.addWidget(self.pill_mode, 0, Qt.AlignLeft)
        self.lbl_pos = QLabel("—")
        self.lbl_pos.setFont(T.mono_font(10, 500))
        self.lbl_pos.setStyleSheet(f"color: {T.TEXT_2}; background: transparent;")
        self.lbl_pos.setWordWrap(True)
        col.addWidget(self.lbl_pos)
        self.lbl_home = QLabel("")
        self.lbl_home.setFont(T.mono_font(9, 400))
        self.lbl_home.setStyleSheet(f"color: {T.TEXT_3}; background: transparent;")
        self.lbl_home.setWordWrap(True)
        col.addWidget(self.lbl_home)
        col.addStretch(1)
        row.addLayout(col, 1)
        top.add_layout(row)
        cl.addWidget(top)

        # --- сетка метрик ---
        mc = Card(margins=(10, 10, 10, 10), spacing=6)
        g = QGridLayout()
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(8)
        specs = [
            ("alt", "Высота, м"), ("spd", "Скорость"), ("hdg", "Курс"),
            ("bat", "Заряд"), ("volt", "Напряж."), ("curr", "Ток, А"),
            ("gps", "GPS"), ("sats", "Спутн."), ("hdop", "HDOP"),
            ("rssi", "RSSI"), ("ekf", "EKF"), ("att", "Крен/танк"),
        ]
        self.met: dict[str, Metric] = {}
        for i, (key, cap) in enumerate(specs):
            m = Metric(cap, value_size=12)
            self.met[key] = m
            g.addWidget(m, i // 3, i % 3)
        for c in range(3):
            g.setColumnStretch(c, 1)
        mc.add_layout(g)
        cl.addWidget(mc)

        # --- быстрые команды ---
        self.cmd_head = SectionHeader("Быстрые команды", "—")
        cl.addWidget(self.cmd_head)
        qc = Card(margins=(10, 10, 10, 10), spacing=6)
        r1 = QHBoxLayout()
        r1.setSpacing(6)
        self.btn_arm = make_button("Arm", icon="arm", kind="success")
        self.btn_arm.clicked.connect(self.cmd_arm)
        self.btn_disarm = make_button("Disarm", icon="disarm", kind="warn")
        self.btn_disarm.clicked.connect(self.cmd_disarm)
        r1.addWidget(self.btn_arm, 1)
        r1.addWidget(self.btn_disarm, 1)
        qc.add_layout(r1)

        r2 = QHBoxLayout()
        r2.setSpacing(6)
        self.spin_alt = make_spin(float(defaults.get("takeoff_altitude_m", 10.0)),
                                  3.0, 200.0, 1.0, 0, " м", 72)
        self.spin_alt.setToolTip("Высота взлёта, м")
        self.btn_takeoff = make_button("Взлёт", icon="takeoff", kind="primary")
        self.btn_takeoff.clicked.connect(self.cmd_takeoff)
        r2.addWidget(self.spin_alt, 0)
        r2.addWidget(self.btn_takeoff, 1)
        qc.add_layout(r2)

        r3 = QHBoxLayout()
        r3.setSpacing(6)
        self.btn_loiter = make_button("LOITER", icon="position", kind="secondary")
        self.btn_loiter.clicked.connect(self.cmd_loiter)
        self.btn_rtl = make_button("RTL", icon="rtl", kind="dangerghost")
        self.btn_rtl.clicked.connect(self.cmd_rtl)
        self.btn_land = make_button("Посадка", icon="land", kind="secondary")
        self.btn_land.clicked.connect(self.cmd_land)
        for b in (self.btn_loiter, self.btn_rtl, self.btn_land):
            r3.addWidget(b, 1)
        qc.add_layout(r3)
        cl.addWidget(qc)

        # --- поведение ---
        cl.addWidget(SectionHeader("Поведение", "один активный сценарий"))
        bc = Card(margins=(10, 10, 10, 10), spacing=6)
        self.combo_beh = make_combo(BEHAVIOR_CHOICES)
        self.combo_beh.setToolTip("Алгоритм поведения роя (или удержание формации)")
        bc.add(self.combo_beh)
        pg = QGridLayout()
        pg.setContentsMargins(0, 0, 0, 0)
        pg.setHorizontalSpacing(6)
        pg.setVerticalSpacing(6)
        self.spin_beh_radius = make_spin(8.0, 2.0, 80.0, 1.0, 1, " м", 74)
        self.spin_beh_radius.setToolTip("Радиус орбиты / рассеивания, масштаб маршрута")
        self.spin_beh_speed = make_spin(2.0, 0.3, 15.0, 0.1, 1, "", 74)
        self.spin_beh_speed.setToolTip("Скорость движения, м/с")
        self.spin_beh_alt = make_spin(float(defaults.get("takeoff_altitude_m", 10.0)),
                                      3.0, 200.0, 1.0, 0, " м", 74)
        self.spin_beh_alt.setToolTip("Высота полёта (общая с быстрым взлётом)")
        for col_i, (cap, sp) in enumerate((("Радиус", self.spin_beh_radius),
                                            ("Скорость, м/с", self.spin_beh_speed),
                                            ("Высота, м", self.spin_beh_alt))):
            lbl = QLabel(cap.upper())
            lbl.setObjectName("SectionLabel")
            pg.addWidget(lbl, 0, col_i)
            pg.addWidget(sp, 1, col_i)
            pg.setColumnStretch(col_i, 1)
        self.spin_alt_step = make_spin(
            float(defaults.get("alt_step_m", 0.0) or 0.0), 0.0, 20.0, 0.5, 1, " м", 74)
        self.spin_alt_step.setToolTip(
            "Эшелонирование по высоте для формации: каждый следующий ведомый выше "
            "на шаг (0 — без эшелона)")
        lbl_step = QLabel("ШАГ ЭШЕЛОНА")
        lbl_step.setObjectName("SectionLabel")
        pg.addWidget(lbl_step, 2, 0)
        pg.addWidget(self.spin_alt_step, 3, 0)
        bc.add_layout(pg)
        self.spin_alt.valueChanged.connect(self._on_alt_changed)
        self.spin_beh_alt.valueChanged.connect(self._on_beh_alt_changed)

        lbl_drones = QLabel("ДРОНЫ")
        lbl_drones.setObjectName("SectionLabel")
        bc.add(lbl_drones)
        self.beh_chips_holder = QWidget()
        self.beh_chips_holder.setObjectName("Transparent")
        self.beh_chips_flow = FlowLayout(self.beh_chips_holder, spacing=5)
        bc.add(self.beh_chips_holder)
        self.beh_chips_hint = QLabel("Пусто — все подключённые дроны")
        self.beh_chips_hint.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        bc.add(self.beh_chips_hint)

        rb = QHBoxLayout()
        rb.setSpacing(6)
        self.btn_beh_start = make_button("Запустить", icon="play", kind="primary")
        self.btn_beh_start.clicked.connect(self.start_behavior)
        self.btn_beh_stop = make_button("Остановить", icon="stop", kind="secondary")
        self.btn_beh_stop.clicked.connect(lambda: self.stop_behavior())
        rb.addWidget(self.btn_beh_start, 1)
        rb.addWidget(self.btn_beh_stop, 1)
        bc.add_layout(rb)
        self.beh_status = QLabel("Не запущено")
        self.beh_status.setObjectName("Muted")
        self.beh_status.setStyleSheet(f"color: {T.TEXT_3}; font-size: 11px; background: transparent;")
        bc.add(self.beh_status)
        cl.addWidget(bc)

        # --- журнал уведомлений ---
        cl.addWidget(SectionHeader("Журнал уведомлений", ""))
        self.logbox = QTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setFixedHeight(150)
        self.logbox.setFont(T.mono_font(10, 400))
        self.logbox.setStyleSheet(
            f"QTextEdit {{ background: #141416; border: 1px solid {T.BORDER};"
            f" border-radius: 8px; padding: 6px; font-family: '{T.FONT_MONO}'; font-size: 10px; }}")
        self.logbox.document().setMaximumBlockCount(400)
        cl.addWidget(self.logbox)
        cl.addStretch(0)
        return w

    def _on_alt_changed(self, v):
        if self._sync_alt:
            return
        self._sync_alt = True
        self.spin_beh_alt.setValue(v)
        self._sync_alt = False

    def _on_beh_alt_changed(self, v):
        if self._sync_alt:
            return
        self._sync_alt = True
        self.spin_alt.setValue(v)
        self._sync_alt = False

    # ================= журнал =================

    def log(self, text: str, level: str = "info"):
        col = _LEVEL_COLOR.get(level, T.TEXT_2)
        ts = time.strftime("%H:%M:%S")
        safe = html.escape(str(text))
        self.logbox.append(
            f"<span style='color:{T.TEXT_4}'>{ts}</span> "
            f"<span style='color:{col}'>{safe}</span>")
        sb = self.logbox.verticalScrollBar()
        sb.setValue(sb.maximum())

    # ================= обновление =================

    def _rebuild_beh_chips(self, names: list[str]):
        clear_layout(self.beh_chips_flow)
        self._beh_chip_names = list(names)
        # убрать имена, которых больше нет в конфиге
        self._beh_selected &= set(names)
        for n in names:
            chip = SelectChip(n, n, accent=True)
            chip.setChecked(n in self._beh_selected)
            chip.toggled.connect(
                lambda checked, name=n: self._on_beh_chip(name, checked))
            self.beh_chips_flow.addWidget(chip)

    def _on_beh_chip(self, name: str, checked: bool):
        if checked:
            self._beh_selected.add(name)
        else:
            self._beh_selected.discard(name)
        self.beh_chips_hint.setText(
            "Выбрано: " + ", ".join(sorted(self._beh_selected))
            if self._beh_selected else "Пусто — все подключённые дроны")

    def refresh(self, states: dict, leader: Optional[str]):
        names = list(states.keys())
        if names != self._card_order:
            self._rebuild_cards(names)
        if names != self._beh_chip_names:
            self._rebuild_beh_chips(names)
        for name in names:
            card = self.cards[name]
            s = states[name]
            card.set_state(s)
            card.set_selected(name == self.win.selected_drone)
            card.set_leader(bool(name == leader and s.get("connected", False)))

        total = len(states)
        conn = sum(1 for s in states.values() if s.get("connected"))
        armed = sum(1 for s in states.values() if s.get("connected") and s.get("armed"))
        bats = [s.get("battery_remaining", -1) for s in states.values()
                if s.get("connected") and isinstance(s.get("battery_remaining"), (int, float))
                and s.get("battery_remaining", -1) >= 0]
        self.fleet_head.set_hint(f"{conn}/{total} онлайн" if total else "нет дронов")
        self._update_empty_state(total, conn)
        self.m_armed.set_value(str(armed), T.OK if armed else T.TEXT_1)
        if bats:
            avg = sum(bats) / len(bats)
            self.m_bat.set_value(f"{avg:.0f}%", BatteryBar.color_for(avg))
        else:
            self.m_bat.set_value("--")
        if leader:
            self.m_leader.set_value(str(leader), T.ACCENT if conn else T.TEXT_1)
        else:
            self.m_leader.set_value("—")

        # ---- выбранный дрон ----
        name = self.win.selected_drone
        if name not in states:
            conn_names = [n for n, s in states.items() if s.get("connected")]
            name = conn_names[0] if conn_names else (names[0] if names else None)
        s = states.get(name) or {}
        c = bool(s.get("connected", False))
        armed_now = bool(s.get("armed", False))
        self.tel_head.set_hint(name or "—")
        self.cmd_head.set_hint(name or "—")

        if not c:
            self.pill_arm.set_status("ОФЛАЙН", T.TEXT_3, icon="disconnect" if False else "link")
            self.pill_mode.set_status("—", T.TEXT_3)
            self.att.set_attitude(0.0, 0.0, 0.0)
            self.lbl_pos.setText("нет связи" if name else "выберите дрона")
            self.lbl_home.setText("")
        else:
            if armed_now:
                self.pill_arm.set_status("ARMED", T.OK, icon="arm")
            else:
                self.pill_arm.set_status("DISARM", T.WARN, icon="disarm")
            mode = str(s.get("flight_mode") or "—")
            mcol = T.TEXT_2
            if mode in ("GUIDED", "AUTO", "LOITER", "POSHOLD"):
                mcol = T.ACCENT
            elif mode in ("RTL", "LAND"):
                mcol = T.WARN
            self.pill_mode.set_status(mode, mcol, icon="mission")
            self.att.set_attitude(s.get("roll_deg", 0.0), s.get("pitch_deg", 0.0),
                                  s.get("heading_deg", 0.0))
            if s.get("gps_fix_type", 0) >= 3:
                lat, lon = s.get("lat", 0.0), s.get("lon", 0.0)
                self.lbl_pos.setText(
                    f"{abs(lat):.6f}° {'N' if lat >= 0 else 'S'}\n"
                    f"{abs(lon):.6f}° {'E' if lon >= 0 else 'W'}  ·  AMSL {s.get('altitude_amsl_m', 0):.0f} м")
            else:
                self.lbl_pos.setText("нет GPS-фикса")
            if s.get("home_valid"):
                hl, ho = s.get("home_lat", 0.0), s.get("home_lon", 0.0)
                self.lbl_home.setText(
                    f"HOME {abs(hl):.5f}°{'N' if hl >= 0 else 'S'} "
                    f"{abs(ho):.5f}°{'E' if ho >= 0 else 'W'} · {s.get('home_alt_m', 0):.0f} м")
            else:
                self.lbl_home.setText("HOME не задан")

        # метрики
        def put(key, text, color=None):
            self.met[key].set_value(text, color if c else None)

        if c:
            put("alt", f"{s.get('alt_m', 0.0):.1f}")
            put("spd", f"{s.get('groundspeed_mps', 0.0):.1f}")
            put("hdg", f"{s.get('heading_deg', 0.0):.0f}°")
            bat = s.get("battery_remaining", -1)
            if isinstance(bat, (int, float)) and bat >= 0:
                put("bat", f"{bat:.0f}%", BatteryBar.color_for(bat))
            else:
                put("bat", "--")
            v = s.get("battery_v", 0.0)
            put("volt", f"{v:.1f} В" if v else "--")
            cur = s.get("battery_current_a", -1)
            put("curr", f"{cur:.1f}" if isinstance(cur, (int, float)) and cur >= 0 else "--")
            fix = int(s.get("gps_fix_type", 0) or 0)
            fix_txt = {0: "нет", 1: "нет", 2: "2D", 3: "3D", 4: "RTK", 5: "RTK"}.get(fix, str(fix))
            put("gps", fix_txt, T.OK if fix >= 3 else T.WARN)
            put("sats", str(s.get("satellites", 0)), T.OK if s.get("satellites", 0) >= 6 else T.WARN)
            hdop = s.get("gps_hdop", 99.9)
            put("hdop", f"{hdop:.1f}" if hdop < 90 else "--",
                T.OK if hdop < 1.5 else (T.WARN if hdop < 2.5 else T.DANGER))
            rssi = s.get("radio_rssi", 0) or s.get("rc_rssi", 0)
            put("rssi", str(rssi) if rssi else "--",
                T.OK if rssi >= 150 else (T.WARN if rssi >= 80 else T.TEXT_2))
            ekf = bool(s.get("ekf_ok", False))
            put("ekf", "OK" if ekf else "НЕТ", T.OK if ekf else T.WARN)
            put("att", f"{s.get('roll_deg', 0.0):+.0f}° / {s.get('pitch_deg', 0.0):+.0f}°")
        else:
            for key in self.met:
                self.met[key].set_value("--")

        # доступность команд
        for b in (self.btn_arm, self.btn_disarm, self.btn_takeoff, self.btn_loiter,
                  self.btn_rtl, self.btn_land):
            b.setEnabled(c)
        self.btn_takeoff.setEnabled(c and not (armed_now and False))

        # поведение
        active = self.win.active
        running = active is not None and bool(getattr(active, "running", True))
        if active is not None and running:
            title = self.combo_beh.currentText()
            if isinstance(active, SwarmController):
                title = title if title != "— нет —" else "Формация"
            cycles = getattr(active, "cycles", None)
            if cycles is None:
                try:
                    cycles = active.get_status().get("cycles")
                except Exception:  # noqa: BLE001
                    cycles = None
            txt = f"Выполняется: {title}"
            if cycles is not None:
                txt += f" · циклов {cycles}"
            self.beh_status.setText(txt)
            self.beh_status.setStyleSheet(f"color: {T.OK}; font-size: 11px; background: transparent;")
        else:
            self.beh_status.setText("Не запущено")
            self.beh_status.setStyleSheet(f"color: {T.TEXT_3}; font-size: 11px; background: transparent;")
        self.btn_beh_start.setEnabled(not (active is not None and running))
        self.btn_beh_stop.setEnabled(active is not None and running)

    def _hints_enabled(self) -> bool:
        try:
            return bool(self.win.app_settings.get("ui", {}).get("show_hints", True))
        except Exception:  # noqa: BLE001
            return True

    def _update_empty_state(self, total: int, conn: int):
        """Обучающая подсказка, когда рой пуст или не на связи."""
        show = conn == 0
        self.empty_lbl.setVisible(show)
        self.btn_help.setVisible(show and self._hints_enabled())
        if not show:
            return
        if not self._hints_enabled():
            self.empty_lbl.setText(
                "Дроны не настроены — добавьте их на вкладке «Дроны»." if total == 0
                else "Нет связи с дронами — нажмите «Подключить».")
            return
        head = f"color:{T.TEXT_1}; font-size:12px; font-weight:600;"
        body = f"color:{T.TEXT_3}; font-size:11px;"
        if total == 0:
            self.empty_lbl.setText(
                f"<div style='{head}'>С чего начать</div>"
                f"<div style='{body}'>"
                "1. Вкладка «Дроны» — проверьте подключения дронов.<br>"
                "2. Нажмите «Подключить» — дроны появятся на карте.<br>"
                "3. Выберите дрон на карте или в списке слева.<br>"
                "4. Кнопка «Поставить точку» на карте (или ПКМ по карте) — метка на маршруте."
                "</div>")
        else:
            self.empty_lbl.setText(
                f"<div style='{head}'>Дроны не на связи</div>"
                f"<div style='{body}'>"
                "Нажмите «Подключить». Для симулятора запустите в терминале:<br>"
                "<span style='font-family:\"JetBrains Mono\";'>"
                "python simulator/fake_drone.py -n 3</span><br>"
                "Переподключение идёт в фоне (пауза 1 → 2 → 4 → 8 с)."
                "</div>")

    def _rebuild_cards(self, names: list[str]):
        clear_layout(self.cards_box)
        self.cards.clear()
        self._card_order = list(names)
        for name in names:
            card = DroneCard(name)
            card.clicked.connect(self.win.select_drone)
            self.cards_box.addWidget(card)
            self.cards[name] = card

    # ================= быстрые команды =================

    def _link(self):
        name = self.win.selected_drone
        return self.win.swarm.get(name) if name else None

    def _preflight(self, link, purpose: str) -> bool:
        """Предполётная проверка; при блокирующих ошибках показывает диалог."""
        from core.failsafe import preflight_check, preflight_blocking
        checks = preflight_check(link.state.snapshot(), purpose, self.win.cfg.get("safety", {}))
        blocking = [c for c in checks if c.get("level") == "error"]
        if blocking:
            from gui import dialogs
            dialogs.show_error(
                self.win, f"Проверка перед действием: {link.name}",
                "Действие заблокировано предполётной проверкой:",
                "\n".join("• " + c["text"] for c in blocking))
            return False
        return True

    def _run_cmd(self, label: str, fn: Callable, confirm_text: Optional[str] = None,
                 danger: bool = False, ok_msg: str = ""):
        win = self.win
        if confirm_text and not win.confirm_action(label, confirm_text, ok_text=label, danger=danger):
            return
        win.run_task(
            label, fn,
            on_done=lambda res: self._cmd_done(label, res, ok_msg),
            on_error=lambda msg: win.add_log(f"{label}: ошибка — {msg}", "error"),
        )

    def _cmd_done(self, label: str, res, ok_msg: str = ""):
        win = self.win
        if isinstance(res, tuple) and len(res) == 2:
            ok, text = bool(res[0]), str(res[1] or "")
        else:
            ok, text = bool(res), ""
        if ok:
            win.add_log(f"{label}: {ok_msg or 'выполнено'}" + (f" ({text})" if text else ""), "ok")
        else:
            win.add_log(f"{label}: не выполнено" + (f" — {text}" if text else ""), "error")
            win.toast(f"{label}: {text or 'команда не подтверждена'}", "error", title="Команда")

    def _manual(self, fn):
        """Отменяет активный сценарий и выполняет fn(); вызывается в фоне."""
        self.win.arbiter.abort(reason="manual", wait=0.25)
        return fn()

    def cmd_arm(self):
        link = self._link()
        if not link or not link.state.connected:
            self.win.add_log("Arm: дрон не на связи", "warn")
            return
        if not self._preflight(link, "arm"):
            return
        self._run_cmd(
            "Arm",
            lambda: self._manual(lambda: (link.arm(), link.last_ack_text)),
            confirm_text=f"Вооружить {link.name}?",
            ok_msg=f"{link.name} вооружён")

    def cmd_disarm(self):
        link = self._link()
        if not link or not link.state.connected:
            self.win.add_log("Disarm: дрон не на связи", "warn")
            return
        self._run_cmd(
            "Disarm",
            lambda: self._manual(lambda: (link.disarm(), link.last_ack_text)),
            confirm_text=f"Снять вооружение с {link.name}?",
            danger=False, ok_msg=f"{link.name} снят с вооружения")

    def cmd_takeoff(self):
        link = self._link()
        if not link or not link.state.connected:
            self.win.add_log("Взлёт: дрон не на связи", "warn")
            return
        alt = float(self.spin_alt.value())
        if not self._preflight(link, "launch"):
            return

        def work():
            self.win.arbiter.abort(reason="manual", wait=0.25)
            link.set_mode("GUIDED")
            if not link.state.armed:
                ok = link.arm()
                if not ok:
                    return (False, link.last_ack_text)
            ok = link.takeoff(alt)
            return (ok, link.last_ack_text)
        self._run_cmd("Взлёт", work,
                      confirm_text=f"Взлёт {link.name} на высоту {alt:.0f} м (GUIDED → Arm → Takeoff)?",
                      ok_msg=f"{link.name}: взлёт на {alt:.0f} м")

    def cmd_loiter(self):
        link = self._link()
        if not link or not link.state.connected:
            self.win.add_log("LOITER: дрон не на связи", "warn")
            return
        self._run_cmd("LOITER", lambda: self._manual(lambda: (link.set_mode("LOITER"), link.last_ack_text)),
                      confirm_text=f"Перевести {link.name} в LOITER (отменить активный сценарий)?",
                      ok_msg=f"{link.name} удерживает позицию")

    def cmd_rtl(self):
        link = self._link()
        if not link or not link.state.connected:
            self.win.add_log("RTL: дрон не на связи", "warn")
            return
        self._run_cmd("RTL", lambda: self._manual(lambda: (link.rtl(), link.last_ack_text)),
                      confirm_text=f"Возврат {link.name} на HOME и посадка (RTL)? Активный сценарий будет отменён.",
                      danger=True, ok_msg=f"{link.name} возвращается на HOME")

    def cmd_land(self):
        link = self._link()
        if not link or not link.state.connected:
            self.win.add_log("Посадка: дрон не на связи", "warn")
            return
        self._run_cmd("Посадка", lambda: self._manual(lambda: (link.land(), link.last_ack_text)),
                      confirm_text=f"Посадка {link.name} на месте? Активный сценарий будет отменён.",
                      ok_msg=f"{link.name} садится")

    # ================= поведение =================

    def _on_behavior_event(self, kind: str, payload: dict):
        self.win.post_event("behavior:" + kind, payload)

    def start_behavior(self):
        win = self.win
        choice = self.combo_beh.currentText()
        if not choice or choice == "— нет —":
            self.log("Выберите поведение", "warn")
            return
        if win.active is not None:
            self.stop_behavior(silent=True)
            # повторно проверяем, что старый сценарий точно остановлен
        selected = [l.name for l in win.swarm.connected_drones()
                    if l.name in self._beh_selected]
        names = selected or [l.name for l in win.swarm.connected_drones()]
        if not names:
            self.log("Нет подключённых дронов", "warn")
            win.toast("Нет подключённых дронов — нажмите «Подключить»", "warn", title="Поведение")
            return
        leader = win.swarm.active_leader or names[0]
        if leader not in names:
            leader = names[0]
        alt = float(self.spin_beh_alt.value())
        radius = float(self.spin_beh_radius.value())
        speed = float(self.spin_beh_speed.value())
        alt_step = float(self.spin_alt_step.value())
        defaults = win.swarm.defaults_cfg()
        spacing = float(defaults.get("spacing_m", 3.0) or 3.0)
        formation = str(defaults.get("formation", "wedge") or "wedge")
        subset = selected or None

        states = win.swarm.all_states()
        gps = [s for s in states.values() if s.get("connected") and s.get("gps_fix_type", 0) >= 3]
        if gps:
            clat = sum(s["lat"] for s in gps) / len(gps)
            clon = sum(s["lon"] for s in gps) / len(gps)
        else:
            st = win.cfg.get("station", {})
            clat, clon = float(st.get("home_lat", 50.0)), float(st.get("home_lon", 30.0))
        route = square_route(clat, clon, half_m=max(radius * 2.0, 12.0))

        try:
            if choice.startswith("Формация"):
                form = {"клин": "wedge", "круг": "circle", "линия": "line"}.get(
                    choice.split(":")[1].strip(), "wedge")
                win.arbiter.abort(reason="manual", wait=0.25)
                runner = SwarmController(win.swarm, leader, formation=form,
                                         spacing_m=spacing, cruise_alt=alt,
                                         alt_step_m=alt_step,
                                         drone_names=subset)
            elif choice == "Орбита":
                beh = Orbit(radius_m=radius, omega=max(0.15, speed / max(radius, 1.0)))
                runner = BehaviorRunner(win.swarm, beh, cruise_alt=alt, arbiter=win.arbiter,
                                        on_event=self._on_behavior_event, drone_names=subset)
            elif choice == "Рассеивание":
                beh = Scatter(max_radius_m=max(radius * 1.8, 6.0), speed=speed)
                runner = BehaviorRunner(win.swarm, beh, cruise_alt=alt, arbiter=win.arbiter,
                                        on_event=self._on_behavior_event, drone_names=subset)
            elif choice == "Патруль (клин)":
                beh = Patrol(route, leader_name=leader, speed=speed,
                             formation=formation, spacing_m=spacing)
                runner = BehaviorRunner(win.swarm, beh, cruise_alt=alt, arbiter=win.arbiter,
                                        on_event=self._on_behavior_event, drone_names=subset)
            elif choice == "Колонна (follow-me)":
                beh = Column(route, leader_name=leader, spacing_m=spacing, speed=speed)
                runner = BehaviorRunner(win.swarm, beh, cruise_alt=alt, arbiter=win.arbiter,
                                        on_event=self._on_behavior_event, drone_names=subset)
            elif choice == "Стаи (boids)":
                beh = Boids()
                runner = BehaviorRunner(win.swarm, beh, cruise_alt=alt, arbiter=win.arbiter,
                                        on_event=self._on_behavior_event, drone_names=subset)
            elif choice == "Покрытие территории":
                side = max(radius * 5.0, 20.0)
                beh = Coverage(width_m=side, height_m=side)
                runner = BehaviorRunner(win.swarm, beh, cruise_alt=alt, arbiter=win.arbiter,
                                        on_event=self._on_behavior_event, drone_names=subset)
            elif choice == "Периметр (квадрат)":
                beh = Perimeter(route, speed=speed)
                runner = BehaviorRunner(win.swarm, beh, cruise_alt=alt, arbiter=win.arbiter,
                                        on_event=self._on_behavior_event, drone_names=subset)
            else:
                self.log(f"Неизвестное поведение: {choice}", "warn")
                return
            runner.start()
            win.active = runner
            self.log(f"Запущено: {choice}", "accent")
            win.logger.log_event("behavior_start", text=choice)
        except Exception as e:  # noqa: BLE001
            self.log(f"Ошибка запуска: {e}", "error")
            win.toast(str(e), "error", title="Ошибка запуска поведения")

    def stop_behavior(self, silent: bool = False):
        win = self.win
        active = win.active
        if active is None:
            return
        try:
            try:
                active.stop(hold=True)
            except TypeError:
                active.stop()
        except Exception:  # noqa: BLE001
            pass
        if win.arbiter.is_owner(active):
            win.arbiter.release(active)
        win.active = None
        if not silent:
            self.log("Поведение остановлено — дроны удерживают позицию (LOITER)", "warn")
        win.logger.log_event("behavior_stop", text="оператор" if not silent else "переключение")
