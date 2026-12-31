"""
mission_page.py — вкладка «Миссия»: список точек, инспектор, выполнение.

Левая панель: список точек (номер в цвете типа, название, тип, высота,
привязанные дроны), кнопки «Точка» / «Квадрат» / «Распределить по дронам» /
удалить всё, сводка (точки, дистанция, время), «Открыть…» / «Сохранить…»
(missions/*.json).

Правая панель: инспектор выбранной точки (название, тип, координаты, высота,
время зависания, чипы привязки к дронам, порядок вверх/вниз, дублировать,
удалить) и блок выполнения: режим GUIDED/AUTO, цель операций с полётником
«Все / конкретный дрон», «В полётник» (upload + verify), «Из полётника»
(download + замена задания после подтверждения), «Выполнить», «Стоп»,
прогресс, статус, журнал.

Карта общая (управляется MainWindow): клик по пустому месту добавляет точку,
клик по пину выбирает её; выбранная точка подсвечивает привязанных дронов.
"""

from __future__ import annotations

import html
import sys
import time
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QScrollArea, QFrame,
    QLineEdit, QProgressBar, QTextEdit, QFileDialog, QSizePolicy,
)

from gui import theme as T
from gui import icons
from gui import dialogs
from gui.panels import Card, Divider, Field
from gui.widgets import (
    clear_layout, make_spin, make_combo, make_button, SectionHeader, SectionLabel,
    Segmented, SelectChip, FlowLayout, Metric,
)
from core.mission import (
    Mission, RouteRunner, Waypoint, WAYPOINT_TYPES, square_route,
    haversine_m, offset_latlon,
)
from core.mav_mission import (
    upload_mission, download_mission, verify_mission, waypoints_for_drone,
    MavMissionError,
)
from core.task_allocator import TaskAllocator

MISSIONS_DIR = ROOT / "missions"

_TYPE_ORDER = ("TAKEOFF", "WAYPOINT", "LOITER", "LAND", "RTL")

_LEVEL_COLOR = {
    "info": T.TEXT_2, "ok": T.OK, "warn": T.WARN, "error": T.DANGER,
    "accent": T.ACCENT,
}

_STATUS_COLOR = {
    "running": T.ACCENT, "done": T.OK, "error": T.DANGER,
    "stopped": T.WARN, "aborted": T.WARN,
}

_ROW_QSS = (
    "QFrame#WpRow { background: transparent; border: 1px solid transparent; border-radius: 8px; }"
    "QFrame#WpRow:hover { background: #1F1F22; }"
    "QFrame#WpRow[selected=\"true\"] { background: #232326; border: 1px solid #3D3D41; }"
)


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


def _fmt_duration(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


# ---------- строка списка точек ----------

class WaypointRow(QFrame):
    clicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("WpRow")
        self.setProperty("selected", False)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedHeight(46)
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 5, 8, 5)
        lay.setSpacing(8)

        self.badge = QLabel("")
        self.badge.setFixedSize(20, 20)
        self.badge.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.badge, 0, Qt.AlignVCenter)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.title_lbl = QLabel("")
        self.title_lbl.setStyleSheet(
            f"color: {T.TEXT_1}; font-size: 12px; font-weight: 500;"
            " background: transparent; border: none;")
        col.addWidget(self.title_lbl)
        self.sub_lbl = QLabel("")
        self.sub_lbl.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px;"
            " background: transparent; border: none;")
        col.addWidget(self.sub_lbl)
        lay.addLayout(col, 1)

    def set_wp(self, index: int, wp: Waypoint):
        meta = WAYPOINT_TYPES.get(wp.type, WAYPOINT_TYPES["WAYPOINT"])
        self.badge.setText(str(index + 1))
        self.badge.setStyleSheet(
            f"background: {meta['color']}; color: #111113; border-radius: 10px;"
            " font-weight: 700; font-size: 10px; border: none;")
        title = wp.name or meta["label"]
        self.title_lbl.setText(title)
        parts = [meta["label"]]
        if meta.get("uses_alt", True) and wp.type in ("WAYPOINT", "LOITER", "TAKEOFF"):
            parts.append(f"{wp.alt:.0f} м")
        if wp.type == "LOITER" and wp.param > 0:
            parts.append(f"{wp.param:.0f} с")
        if wp.drones:
            parts.append("→ " + ", ".join(wp.drones))
        else:
            parts.append("весь флот")
        self.sub_lbl.setText(" · ".join(parts))

    def set_selected(self, sel: bool):
        if bool(self.property("selected")) != bool(sel):
            self.setProperty("selected", bool(sel))
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            wp_id = self.property("wp_id")
            if wp_id:
                self.clicked.emit(str(wp_id))
        super().mouseReleaseEvent(event)


# ---------- страница ----------

class MissionPage:
    """Логика и виджеты вкладки «Миссия» (левая и правая панели)."""

    def __init__(self, win):
        self.win = win
        self.mission = Mission("Задание роя")
        self.selected_id: Optional[str] = None
        self._active_id: Optional[str] = None
        self.runner: Optional[RouteRunner] = None
        self._target = "__all__"
        self._drones: list[str] = []
        self._updating_inspector = False
        self._upload_busy = False
        self._rows: dict[str, WaypointRow] = {}

        self.left = self._build_left()
        self.right = self._build_right()

        self._refresh_drones()
        self.rebuild_list()
        self.update_summary()
        self._fill_inspector()
        self._update_run_buttons()

    # ================= левая панель =================

    def _build_left(self) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 10, 12)
        lay.setSpacing(8)

        self.head = SectionHeader("Точки маршрута", "0 точек")
        lay.addWidget(self.head)

        scroll, content, cl = _scroll_content()
        content.setStyleSheet(_ROW_QSS)
        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(4)
        cl.addLayout(self.rows_box)
        self.empty_lbl = QLabel(
            "Точек нет.\n\n• Кликните по карте — точка добавится в это место;\n"
            "• «Точка» — добавить в конец маршрута;\n"
            "• «Квадрат» — типовой квадрат 40×40 м вокруг выбранной точки.")
        self.empty_lbl.setWordWrap(True)
        self.empty_lbl.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 11px; background: transparent; padding: 4px 2px;")
        cl.addWidget(self.empty_lbl)
        cl.addStretch(1)
        lay.addWidget(scroll, 1)

        # сводка
        card = Card(margins=(10, 9, 10, 9), spacing=6)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        self.m_points = Metric("Точек", value_size=12)
        self.m_dist = Metric("Дистанция", value_size=12)
        self.m_time = Metric("Время", value_size=12)
        grid.addWidget(self.m_points, 0, 0)
        grid.addWidget(self.m_dist, 0, 1)
        grid.addWidget(self.m_time, 0, 2)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        card.add_layout(grid)
        lay.addWidget(card)

        # кнопки управления точками
        r1 = QHBoxLayout()
        r1.setSpacing(6)
        self.btn_point = make_button("Точка", icon="plus", kind="primary")
        self.btn_point.setToolTip("Добавить точку маршрута в конец задания")
        self.btn_point.clicked.connect(self._add_default_point)
        self.btn_square = make_button("Квадрат", icon="grid", kind="secondary")
        self.btn_square.setToolTip(
            "Добавить квадратный маршрут (взлёт → 4 точки → RTL) вокруг выбранной точки")
        self.btn_square.clicked.connect(self._add_square)
        r1.addWidget(self.btn_point, 1)
        r1.addWidget(self.btn_square, 1)
        lay.addLayout(r1)

        self.btn_allocate = make_button("Распределить по дронам", icon="target",
                                        kind="secondary")
        self.btn_allocate.setToolTip(
            "Назначить точки маршрута подключённым дронам с учётом заряда и позиции")
        self.btn_allocate.clicked.connect(self._allocate_points)
        lay.addWidget(self.btn_allocate)

        r2 = QHBoxLayout()
        r2.setSpacing(6)
        self.btn_open = make_button("Открыть…", icon="folder", kind="secondary")
        self.btn_open.setToolTip("Открыть задание из missions/*.json")
        self.btn_open.clicked.connect(self._open_dialog)
        self.btn_save = make_button("Сохранить…", icon="save", kind="secondary")
        self.btn_save.setToolTip("Сохранить задание в missions/*.json")
        self.btn_save.clicked.connect(self._save_dialog)
        r2.addWidget(self.btn_open, 1)
        r2.addWidget(self.btn_save, 1)
        lay.addLayout(r2)

        self.btn_clear = make_button("Удалить все точки", icon="trash",
                                     kind="dangerghost", small=True)
        self.btn_clear.clicked.connect(self._clear_all)
        lay.addWidget(self.btn_clear)
        return w

    # ================= правая панель =================

    def _build_right(self) -> QWidget:
        outer = QWidget()
        outer.setObjectName("Transparent")
        olay = QVBoxLayout(outer)
        olay.setContentsMargins(0, 0, 0, 0)
        olay.setSpacing(0)
        scroll, _content, cl = _scroll_content()
        olay.addWidget(scroll)

        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 6, 12)
        lay.setSpacing(8)

        self.insp_head = SectionHeader("Инспектор", "точка не выбрана")
        lay.addWidget(self.insp_head)

        self.hint_lbl = QLabel(
            "Кликните по точке в списке или по пину на карте, чтобы выбрать её.\n\n"
            "Клик по пустому месту карты добавляет новую точку маршрута.")
        self.hint_lbl.setWordWrap(True)
        self.hint_lbl.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 11px; background: transparent; padding: 2px;")
        lay.addWidget(self.hint_lbl)

        # --- инспектор ---
        self.insp = Card(margins=(10, 10, 10, 10), spacing=8)
        self.insp.add(SectionLabel("Точка"))
        self.edit_name = QLineEdit()
        self.edit_name.setPlaceholderText("Название точки")
        self.edit_name.editingFinished.connect(self._commit_inspector)
        self.insp.add(Field("Название", self.edit_name))

        self.combo_type = make_combo(
            [(t, WAYPOINT_TYPES[t]["label"]) for t in _TYPE_ORDER])
        self.combo_type.setToolTip("Тип точки определяет команду MAVLink при загрузке")
        self.combo_type.currentIndexChanged.connect(lambda _i: self._commit_inspector())
        self.insp.add(Field("Тип", self.combo_type))

        g = QGridLayout()
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        self.spin_lat = make_spin(50.0, -90.0, 90.0, 0.0001, 6)
        self.spin_lon = make_spin(30.0, -180.0, 180.0, 0.0001, 6)
        self.spin_alt = make_spin(10.0, 0.0, 500.0, 1.0, 0, " м")
        self.spin_param = make_spin(0.0, 0.0, 3600.0, 1.0, 0, " с")
        self.spin_priority = make_spin(1.0, 1.0, 10.0, 1.0, 0)
        self.spin_priority.setToolTip(
            "Приоритет точки для «Распределить по дронам»: более приоритетные "
            "точки назначаются первыми и получают ближайшего дрона с запасом заряда")
        for sp in (self.spin_lat, self.spin_lon, self.spin_alt, self.spin_param,
                   self.spin_priority):
            sp.valueChanged.connect(lambda _v: self._commit_inspector())
        g.addWidget(Field("Широта, °", self.spin_lat), 0, 0)
        g.addWidget(Field("Долгота, °", self.spin_lon), 0, 1)
        g.addWidget(Field("Высота, м", self.spin_alt), 1, 0)
        g.addWidget(Field("Время зависания, с", self.spin_param), 1, 1)
        g.addWidget(Field("Приоритет (1–10)", self.spin_priority), 2, 0)
        g.setColumnStretch(0, 1)
        g.setColumnStretch(1, 1)
        self.insp.add_layout(g)

        self.insp.add(SectionLabel("Привязка к дронам"))
        self.chips_flow = FlowLayout(spacing=5)
        self.insp.add_layout(self.chips_flow)
        self.bind_hint = QLabel("Пусто — точка выполняется всем флотом")
        self.bind_hint.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        self.bind_hint.setWordWrap(True)
        self.insp.add(self.bind_hint)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_up = make_button("", icon="arrow-up", kind="secondary", small=True,
                                  tooltip="Переместить выше")
        self.btn_up.clicked.connect(lambda: self._move_selected(-1))
        self.btn_down = make_button("", icon="arrow-down", kind="secondary", small=True,
                                    tooltip="Переместить ниже")
        self.btn_down.clicked.connect(lambda: self._move_selected(+1))
        self.btn_dup = make_button("", icon="copy", kind="secondary", small=True,
                                   tooltip="Дублировать точку")
        self.btn_dup.clicked.connect(self._duplicate_selected)
        self.btn_del = make_button("", icon="trash", kind="dangerghost", small=True,
                                   tooltip="Удалить точку")
        self.btn_del.clicked.connect(self._delete_selected)
        row.addWidget(self.btn_up)
        row.addWidget(self.btn_down)
        row.addWidget(self.btn_dup)
        row.addWidget(self.btn_del)
        row.addStretch(1)
        self.insp.add_layout(row)
        self.insp.hide()
        lay.addWidget(self.insp)

        lay.addWidget(Divider())

        # --- выполнение ---
        self.run_head = SectionHeader("Выполнение", "GUIDED")
        lay.addWidget(self.run_head)

        ec = Card(margins=(10, 10, 10, 10), spacing=8)
        self.seg_exec = Segmented([("guided", "GUIDED"), ("auto", "AUTO")],
                                  value="guided")
        self.seg_exec.setToolTip(
            "GUIDED — точки шлются командой goto с ПК; AUTO — загрузка в полётник "
            "и выполнение на борту")
        self.seg_exec.changed.connect(lambda _v: self._update_run_buttons())
        ec.add(Field("Режим выполнения", self.seg_exec))

        self.target_holder = QHBoxLayout()
        self.target_holder.setContentsMargins(0, 0, 0, 0)
        self.target_holder.setSpacing(0)
        ec.add(Field("Цель операций с полётником", self._target_wrap()))
        self.target_lbl = QLabel("")
        self.target_lbl.setWordWrap(True)
        self.target_lbl.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        ec.add(self.target_lbl)

        r_up = QHBoxLayout()
        r_up.setSpacing(6)
        self.btn_upload = make_button("В полётник", icon="upload", kind="primary")
        self.btn_upload.setToolTip(
            "Загрузить миссию в полётник(и) с проверкой после загрузки")
        self.btn_upload.clicked.connect(self._upload_to_fc)
        self.btn_download = make_button("Из полётника", icon="download", kind="secondary")
        self.btn_download.setToolTip(
            "Скачать миссию из полётника конкретного дрона и заменить задание")
        self.btn_download.clicked.connect(self._download_from_fc)
        r_up.addWidget(self.btn_upload, 1)
        r_up.addWidget(self.btn_download, 1)
        ec.add_layout(r_up)

        r_run = QHBoxLayout()
        r_run.setSpacing(6)
        self.btn_run = make_button("Выполнить", icon="play", kind="primary")
        self.btn_run.clicked.connect(self._run)
        self.btn_stop = make_button("Стоп", icon="stop", kind="secondary")
        self.btn_stop.setToolTip("Остановить выполнение: дроны перейдут в LOITER")
        self.btn_stop.clicked.connect(self._stop_runner)
        r_run.addWidget(self.btn_run, 1)
        r_run.addWidget(self.btn_stop, 1)
        ec.add_layout(r_run)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(5)
        ec.add(self.bar)

        self.run_status = QLabel("Готово к запуску")
        self.run_status.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 11px; background: transparent;")
        self.run_status.setWordWrap(True)
        ec.add(self.run_status)

        self.logbox = QTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setFixedHeight(120)
        self.logbox.setStyleSheet(
            f"QTextEdit {{ background: #141416; border: 1px solid {T.BORDER};"
            f" border-radius: 8px; padding: 6px; font-family: '{T.FONT_MONO}';"
            " font-size: 10px; }}")
        self.logbox.document().setMaximumBlockCount(400)
        ec.add(self.logbox)

        lay.addWidget(ec)
        lay.addStretch(1)
        cl.addWidget(w)
        cl.addStretch(1)
        return outer

    def _target_wrap(self) -> QWidget:
        holder = QWidget()
        holder.setObjectName("Transparent")
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.target_holder = lay
        return holder

    # ================= журнал =================

    def _log(self, text: str, level: str = "info"):
        col = _LEVEL_COLOR.get(level, T.TEXT_2)
        ts = time.strftime("%H:%M:%S")
        safe = html.escape(str(text))
        self.logbox.append(
            f"<span style='color:{T.TEXT_4}'>{ts}</span> "
            f"<span style='color:{col}'>{safe}</span>")
        sb = self.logbox.verticalScrollBar()
        sb.setValue(sb.maximum())

    # ================= список точек =================

    def rebuild_list(self):
        clear_layout(self.rows_box)
        self._rows = {}
        for i, wp in enumerate(self.mission.waypoints):
            row = WaypointRow()
            row.setProperty("wp_id", wp.id)
            row.set_wp(i, wp)
            row.set_selected(wp.id == self.selected_id)
            row.clicked.connect(self.select)
            self.rows_box.addWidget(row)
            self._rows[wp.id] = row
        self.empty_lbl.setVisible(not self.mission.waypoints)
        self.head.set_hint(f"{len(self.mission.waypoints)} точек")
        self._update_run_buttons()

    def update_row(self, wp_id: str):
        idx = self.mission.index_of(wp_id)
        row = self._rows.get(wp_id)
        if row is not None and idx >= 0:
            row.set_wp(idx, self.mission.waypoints[idx])

    def _apply_row_selection(self):
        for wid, row in self._rows.items():
            row.set_selected(wid == self.selected_id)

    def select(self, wp_id: Optional[str]):
        if wp_id == self.selected_id:
            return
        if wp_id is not None and self.mission.get(wp_id) is None:
            return
        self.selected_id = wp_id
        self.win.selected_id = wp_id
        self._apply_row_selection()
        self._fill_inspector()
        self.sync_map()

    def _selected_wp(self) -> Optional[Waypoint]:
        return self.mission.get(self.selected_id) if self.selected_id else None

    # ================= инспектор =================

    def _fill_inspector(self):
        wp = self._selected_wp()
        if wp is None:
            self.insp.hide()
            self.hint_lbl.show()
            self.insp_head.set_hint("точка не выбрана")
            return
        self.hint_lbl.hide()
        self.insp.show()
        meta = WAYPOINT_TYPES.get(wp.type, WAYPOINT_TYPES["WAYPOINT"])
        self.insp_head.set_hint(meta["label"])
        self._updating_inspector = True
        try:
            self.edit_name.setText(wp.name)
            idx = self.combo_type.findData(wp.type)
            self.combo_type.setCurrentIndex(max(0, idx))
            self.spin_lat.setValue(wp.lat)
            self.spin_lon.setValue(wp.lon)
            self.spin_alt.setValue(wp.alt)
            self.spin_param.setValue(wp.param)
            self.spin_priority.setValue(float(getattr(wp, "priority", 1.0) or 1.0))
            self.spin_alt.setEnabled(bool(meta.get("uses_alt", True)))
            self.spin_param.setEnabled(meta.get("param") is not None)
            self.spin_priority.setEnabled(wp.type == "WAYPOINT")
        finally:
            self._updating_inspector = False
        self._fill_chips(wp)
        self.update_bind_hint()

    def _fill_chips(self, wp: Waypoint):
        clear_layout(self.chips_flow)
        self._updating_inspector = True
        try:
            for n in self._drones:
                chip = SelectChip(n, n, accent=True)
                chip.setChecked(n in (wp.drones or []))
                chip.toggled.connect(lambda checked, name=n: self._on_chip_toggled(name, checked))
                self.chips_flow.addWidget(chip)
            if not self._drones:
                hint = QLabel("Дроны настраиваются на вкладке «Дроны»")
                hint.setStyleSheet(
                    f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
                self.chips_flow.addWidget(hint)
        finally:
            self._updating_inspector = False

    def update_bind_hint(self):
        wp = self._selected_wp()
        if wp is None:
            return
        if wp.drones:
            self.bind_hint.setText("Точка выполнена дронами: " + ", ".join(wp.drones))
        else:
            self.bind_hint.setText("Пусто — точка выполняется всем флотом")

    def _on_chip_toggled(self, name: str, checked: bool):
        if self._updating_inspector:
            return
        wp = self._selected_wp()
        if wp is None:
            return
        cur = list(wp.drones or [])
        if checked and name not in cur:
            cur.append(name)
        elif not checked and name in cur:
            cur.remove(name)
        wp.drones = cur
        self.update_row(wp.id)
        self.update_bind_hint()
        self.sync_map()

    def _commit_inspector(self):
        wp = self._selected_wp()
        if wp is None or self._updating_inspector:
            return
        name = self.edit_name.text().strip()
        if name:
            wp.name = name
        t = self.combo_type.currentData()
        if t and str(t) != wp.type:
            wp.type = str(t)
        wp.lat = round(float(self.spin_lat.value()), 7)
        wp.lon = round(float(self.spin_lon.value()), 6)
        wp.alt = float(self.spin_alt.value())
        wp.param = float(self.spin_param.value())
        wp.priority = max(1.0, float(self.spin_priority.value()))
        self.update_row(wp.id)
        self.update_summary()
        self.sync_map()

    # ================= кнопки списка =================

    def _add_default_point(self):
        wps = self.mission.waypoints
        if wps:
            last = wps[-1]
            lat, lon = offset_latlon(last.lat, last.lon, 15.0, 0.0)
        else:
            lat, lon = self.win.map.center_lat, self.win.map.center_lon
        self.add_point_at(lat, lon)

    def add_point_at(self, lat: float, lon: float):
        alt = float(self.win.swarm.defaults_cfg().get("takeoff_altitude_m", 10.0) or 10.0)
        wp = self.mission.add(lat, lon, alt=alt, type="WAYPOINT")
        self.rebuild_list()
        self.select(wp.id)
        self.win.add_log(f"Добавлена точка «{wp.name}» ({lat:.6f}, {lon:.6f})", "accent")
        try:
            self.win.logger.log_event("mission_add", text=wp.name)
        except Exception:  # noqa: BLE001
            pass
        return wp

    def _add_square(self):
        sel = self._selected_wp()
        wps = self.mission.waypoints
        if sel is not None and sel.type in ("WAYPOINT", "LOITER"):
            lat, lon = sel.lat, sel.lon
            drones = list(sel.drones) if sel.drones else None
        elif wps:
            lat, lon = wps[-1].lat, wps[-1].lon
            drones = None
        else:
            lat, lon = self.win.map.center_lat, self.win.map.center_lon
            drones = None
        alt = float(self.win.swarm.defaults_cfg().get("takeoff_altitude_m", 10.0) or 10.0)
        created = self.mission.add_square(lat, lon, half_m=20.0, alt=alt, drones=drones)
        self.rebuild_list()
        if created:
            self.select(created[0].id)
        self.update_summary()
        self.sync_map()
        self.win.map.fit_to_waypoints()
        self.win.add_log(f"Квадрат 40×40 м добавлен вокруг ({lat:.6f}, {lon:.6f}): "
                         f"{len(created)} точек", "accent")

    def _clear_all(self):
        if not self.mission.waypoints:
            return
        if not self.win.confirm_action(
                "Удаление точек",
                f"Удалить все точки задания (<b>{len(self.mission.waypoints)}</b>)?",
                ok_text="Удалить", danger=True):
            return
        self._stop_runner_quietly()
        self.mission.clear()
        self.selected_id = None
        self.win.selected_id = None
        self.rebuild_list()
        self._fill_inspector()
        self.update_summary()
        self.sync_map()
        self.win.add_log("Задание очищено", "warn")

    def _allocate_points(self):
        """Назначение точек маршрута подключённым дронам (заряд + позиция)."""
        win = self.win
        names = [l.name for l in win.swarm.connected_drones()]
        pts = [w for w in self.mission.waypoints if w.type == "WAYPOINT"]
        if len(names) < 2:
            win.toast("Нужно минимум два подключённых дрона", "warn", title="Распределение")
            return
        if not pts:
            win.toast("В задании нет точек маршрута (WAYPOINT)", "warn", title="Распределение")
            return
        # Аллокатор: позиция + заряд батареи + приоритет точки.
        targets = [(float(w.lat), float(w.lon),
                    float(getattr(w, "priority", 1.0) or 1.0)) for w in pts]
        by_obj = {id(t): w for t, w in zip(targets, pts)}
        assignments = TaskAllocator(win.swarm).assign(targets, strategy="balanced")
        load = {n: 0 for n in names}
        for n, ts in assignments.items():
            for t in ts:
                w = by_obj.get(id(t))
                if w is None:
                    continue
                w.drones = [n]
                load[n] = load.get(n, 0) + 1
        for w in pts:
            self.update_row(w.id)
        if self.selected_id in self._rows:
            self._fill_inspector()
        self.sync_map()
        summary = ", ".join(f"{n}:{c}" for n, c in sorted(load.items()))
        win.add_log(f"Точки распределены: {summary}", "ok")
        win.toast(f"Распределено точек: {len(pts)}", "ok", title="Распределение")
        try:
            win.logger.log_event("allocate", text=summary)
        except Exception:  # noqa: BLE001
            pass

    def _move_selected(self, delta: int):
        wp = self._selected_wp()
        if wp is None:
            return
        if self.mission.move(wp.id, delta):
            self.rebuild_list()
            self._fill_inspector()
            self.sync_map()

    def _duplicate_selected(self):
        wp = self._selected_wp()
        if wp is None:
            return
        copy = self.mission.duplicate(wp.id)
        self.rebuild_list()
        if copy is not None:
            self.select(copy.id)
        self.sync_map()

    def _delete_selected(self):
        wp = self._selected_wp()
        if wp is None:
            return
        self.mission.remove(wp.id)
        self.selected_id = None
        self.win.selected_id = None
        self.rebuild_list()
        self._fill_inspector()
        self.sync_map()
        self.win.add_log(f"Точка «{wp.name}» удалена", "info")

    # ================= сводка =================

    def update_summary(self):
        m = self.mission
        self.m_points.set_value(str(len(m.waypoints)))
        d = m.total_distance_m()
        self.m_dist.set_value(f"{d:.0f} м" if d < 1000 else f"{d / 1000:.2f} км")
        speed = float(self.win.swarm.defaults_cfg().get("cruise_speed_mps", 3.0) or 3.0)
        t = m.estimate_duration_s(speed_mps=speed)
        self.m_time.set_value(_fmt_duration(t) if m.waypoints else "—")

    # ================= файл задания =================

    def _open_dialog(self):
        MISSIONS_DIR.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getOpenFileName(
            self.right, "Открыть задание", str(MISSIONS_DIR),
            "Задание (*.json);;Все файлы (*)")
        if path:
            self.load_from_file(path)

    def load_from_file(self, path) -> bool:
        try:
            mission = Mission.load(path)
        except Exception as e:  # noqa: BLE001
            dialogs.show_error(self.win, "Открытие задания",
                               f"Не удалось загрузить файл: {e}", str(path))
            return False
        self._stop_runner_quietly()
        self.mission = mission
        self.win.mission = mission  # перепривязка alias в окне
        self.selected_id = None
        self.win.selected_id = None
        self.rebuild_list()
        self._fill_inspector()
        self.update_summary()
        self.sync_map()
        self.win.map.fit_to_waypoints()
        try:
            self.win.setup_page.refresh_bases_after_mission_change()
        except Exception:  # noqa: BLE001
            pass
        self.win.add_log(f"Задание загружено: {Path(path).name} "
                         f"({len(self.mission.waypoints)} точек)", "ok")
        self.win.toast(f"Загружено: {Path(path).name}", "ok", title="Миссия")
        try:
            self.win.logger.log_event("mission_open", text=str(path))
        except Exception:  # noqa: BLE001
            pass
        return True

    def _save_dialog(self):
        MISSIONS_DIR.mkdir(parents=True, exist_ok=True)
        name = "".join(c for c in (self.mission.name or "mission")
                       if c.isalnum() or c in " _-").strip() or "mission"
        path, _ = QFileDialog.getSaveFileName(
            self.right, "Сохранить задание", str(MISSIONS_DIR / f"{name}.json"),
            "Задание (*.json);;Все файлы (*)")
        if path:
            self.save_to_file(path)

    def save_to_file(self, path) -> bool:
        try:
            self.mission.save(path)
        except Exception as e:  # noqa: BLE001
            dialogs.show_error(self.win, "Сохранение задания",
                               f"Не удалось сохранить файл: {e}", str(path))
            return False
        self.win.add_log(f"Задание сохранено: {Path(path).name}", "ok")
        self.win.toast(f"Сохранено: {Path(path).name}", "ok", title="Миссия")
        try:
            self.win.logger.log_event("mission_save", text=str(path))
        except Exception:  # noqa: BLE01
            pass
        return True

    # ================= карта =================

    def _map_items(self) -> list[dict]:
        return [{"id": w.id, "lat": w.lat, "lon": w.lon, "alt": w.alt,
                 "type": w.type, "name": w.name, "param": w.param,
                 "drones": list(w.drones or [])}
                for w in self.mission.waypoints]

    def sync_map(self):
        self.win.map.set_waypoints(self._map_items(),
                                   selected_id=self.selected_id,
                                   active_id=self._active_id)
        self._sync_map_selection()

    def _sync_map_selection(self):
        """Выбранная точка подсвечивает привязанных дронов; иначе выбранного дрона."""
        wp = self._selected_wp()
        if wp is not None and wp.drones:
            self.win.map.set_selected_drones(list(wp.drones))
        elif self.win.selected_drone:
            self.win.map.set_selected_drones([self.win.selected_drone])
        else:
            self.win.map.set_selected_drones([])

    def on_tab_shown(self):
        self._fill_inspector()
        self.update_summary()
        self.sync_map()

    def refresh_state(self, states: dict):
        """Лёгкое обновление зависимостей от состояния (вызов из таймера окна)."""
        self._update_run_buttons()

    # ================= выполнение =================

    def _target_names(self) -> list[str]:
        if self._target == "__all__":
            return [l.name for l in self.win.swarm.connected_drones()]
        return [self._target]

    def _on_target_changed(self, value: str):
        self._target = value
        names = [str(d.get("name", "")) for d in self.win.cfg.get("drones", [])
                 if d.get("name")]
        if self._target == "__all__":
            self.target_lbl.setText("Операции выполнятся для всех подключённых дронов "
                                    "(офлайн-дроны пропускаются с предупреждением)")
        else:
            self.target_lbl.setText(f"Операции с полётником — только для {self._target}")
        self._update_run_buttons()

    def home_for_drone(self, name: str) -> Optional[dict]:
        """HOME для загрузки миссии: профиль дрона → станция → None."""
        cfg = self.win.cfg
        d = None
        for x in cfg.get("drones", []):
            if isinstance(x, dict) and x.get("name") == name:
                d = x
                break
        if d is not None:
            home = d.get("home")
            if isinstance(home, (list, tuple)) and len(home) >= 2:
                return {"lat": float(home[0]), "lon": float(home[1]),
                        "home_alt_m": d.get("home_alt_m")}
        st = cfg.get("station", {})
        hlat, hlon = st.get("home_lat"), st.get("home_lon")
        if hlat is not None and hlon is not None:
            return {"lat": float(hlat), "lon": float(hlon), "home_alt_m": None}
        return None

    def _set_busy(self, busy: bool, text: str = ""):
        self._upload_busy = busy
        if busy and text:
            self.run_status.setText(text)
            self.run_status.setStyleSheet(
                f"color: {T.TEXT_3}; font-size: 11px; background: transparent;")
        self._update_run_buttons()

    def _update_run_buttons(self):
        running = self.runner is not None and self.runner.running
        has_points = bool(self.mission.waypoints)
        self.btn_run.setEnabled(has_points and not running)
        self.btn_stop.setEnabled(running)
        self.btn_upload.setEnabled(has_points and not running and not self._upload_busy)
        self.btn_download.setEnabled(not running and not self._upload_busy
                                     and self._target != "__all__")
        self.seg_exec.setEnabled(not running)
        if getattr(self, "target_seg", None) is not None:
            for b in self.target_seg.buttons():
                b.setEnabled(not running)
        mode = "AUTO" if self.seg_exec.value() == "auto" else "GUIDED"
        self.run_head.set_hint(mode)

    def _upload_to_fc(self):
        win = self.win
        if self._upload_busy:
            return
        if not self.mission.waypoints:
            win.toast("Миссия пуста — нечего загружать", "warn", title="Полётник")
            return
        names = self._target_names()
        if self._target != "__all__":
            link = win.swarm.get(self._target)
            if link is None or not link.state.connected:
                win.toast(f"{self._target} не на связи", "error", title="Полётник")
                return
        if not names:
            win.toast("Нет подключённых дронов — нажмите «Подключить»", "warn",
                      title="Полётник")
            return
        # снимок плана в GUI-потоке
        plan = []
        skipped_empty = []
        for n in names:
            link = win.swarm.get(n)
            if link is None:
                continue
            wps = waypoints_for_drone(self.mission, n)
            if not wps:
                skipped_empty.append(n)
                continue
            plan.append((n, link, wps))
        if skipped_empty:
            win.add_log("Пропущены (нет назначенных точек): " + ", ".join(skipped_empty),
                        "warn")
        if not plan:
            win.toast("Ни одному дрону не назначено точек", "warn", title="Полётник")
            return
        self._set_busy(True, "Загрузка миссии…")
        win.add_log(f"Загрузка миссии в полётники: {', '.join(n for n, _, _ in plan)}",
                    "info")

        def work():
            results = []
            for n, link, wps in plan:
                try:
                    home = self.home_for_drone(n)
                    count = upload_mission(link, wps, home=home, timeout=15.0)
                    errs = verify_mission(link, wps, timeout=10.0)
                    results.append((n, True, count, errs, ""))
                except MavMissionError as e:
                    results.append((n, False, 0, [], str(e)))
                except Exception as e:  # noqa: BLE001
                    results.append((n, False, 0, [], str(e)))
            return results

        def done(results):
            self._set_busy(False)
            ok_n = 0
            for n, ok, count, errs, err in results:
                if ok:
                    ok_n += 1
                    if errs:
                        win.add_log(f"{n}: загружено {max(0, count - 1)} точек, "
                                    "но есть расхождения: " + "; ".join(errs[:3]), "warn")
                    else:
                        win.add_log(f"{n}: миссия загружена и проверена "
                                    f"({max(0, count - 1)} точек + HOME)", "ok")
                else:
                    win.add_log(f"{n}: ошибка загрузки — {err}", "error")
            total = len(results) + len(skipped_empty)
            if ok_n == total and total:
                win.toast(f"Миссия загружена: {ok_n} дронов", "ok", title="Полётник")
            elif ok_n:
                win.toast(f"Загружено {ok_n} из {total}", "warn", title="Полётник")
            else:
                win.toast("Миссия не загружена", "error", title="Полётник")
            try:
                win.logger.log_event("mission_upload", text=f"ok={ok_n}/{total}")
            except Exception:  # noqa: BLE001
                pass

        def err(msg):
            self._set_busy(False)
            win.add_log(f"Загрузка миссии: ошибка — {msg}", "error")
            win.toast(msg, "error", title="Полётник")

        win.run_async(work, done, err)

    def _download_from_fc(self):
        win = self.win
        name = self._target
        if name == "__all__":
            win.toast("«Из полётника» доступно только для конкретного дрона",
                      "warn", title="Полётник")
            return
        link = win.swarm.get(name)
        if link is None or not link.state.connected:
            win.toast(f"{name} не на связи", "error", title="Полётник")
            return
        self._set_busy(True, "Скачивание миссии…")
        win.add_log(f"Скачивание миссии из полётника {name}…", "info")

        def work():
            return download_mission(link, timeout=10.0)

        def done(dl):
            self._set_busy(False)
            n_wp = len(dl.waypoints)
            detail = f"Точек в полётнике: {n_wp}"
            if dl.home:
                detail += (f"\nHOME: {dl.home.get('lat', 0):.6f}, "
                           f"{dl.home.get('lon', 0):.6f}")
            if dl.skipped:
                cmds = ", ".join(f"#{s.get('seq')}={s.get('command')}"
                                 for s in dl.skipped[:8])
                more = f" и ещё {len(dl.skipped) - 8}" if len(dl.skipped) > 8 else ""
                detail += f"\nПропущено незнакомых команд: {cmds}{more}"
            if not win.confirm_action(
                    "Замена задания",
                    f"Заменить текущее задание миссией из полётника <b>{html.escape(name)}</b>?",
                    ok_text="Заменить", danger=True, detail=detail):
                win.add_log("Скачивание миссии отменено оператором", "info")
                return
            self._stop_runner_quietly()
            self.mission.replace_all(list(dl.waypoints))
            self.selected_id = None
            self.win.selected_id = None
            self.rebuild_list()
            self._fill_inspector()
            self.update_summary()
            self.sync_map()
            try:
                win.setup_page.refresh_bases_after_mission_change()
            except Exception:  # noqa: BLE001
                pass
            win.add_log(f"{name}: миссия заменена заданием ({n_wp} точек)", "ok")
            if dl.skipped:
                win.add_log(f"{name}: пропущено незнакомых команд: {len(dl.skipped)}",
                            "warn")
            win.toast(f"Задание заменено: {n_wp} точек", "ok", title="Полётник")
            try:
                win.logger.log_event("mission_download", text=f"{name}: {n_wp}")
            except Exception:  # noqa: BLE001
                pass

        def err(msg):
            self._set_busy(False)
            win.add_log(f"Скачивание миссии: ошибка — {msg}", "error")
            win.toast(msg, "error", title="Полётник")

        win.run_async(work, done, err)

    def _run(self):
        win = self.win
        if self.runner is not None and self.runner.running:
            win.toast("Задание уже выполняется", "warn", title="Миссия")
            return
        if not self.mission.waypoints:
            win.toast("Миссия пуста", "warn", title="Миссия")
            return
        if not win.swarm.connected_drones():
            win.toast("Нет подключённых дронов — нажмите «Подключить»", "warn",
                      title="Миссия")
            return
        mode = self.seg_exec.value()
        label = "AUTO" if mode == "auto" else "GUIDED"
        detail = ("Миссия будет загружена в полётники; дроны на земле — "
                  "автоматически вооружатся и взлетят."
                  if mode == "auto" else
                  "Дроны на земле будут автоматически вооружены и взлетены.")
        if not win.confirm_action(
                "Выполнение миссии",
                f"Запустить задание <b>{html.escape(self.mission.name)}</b> "
                f"в режиме <b>{label}</b>?",
                ok_text="Выполнить", detail=detail):
            return
        snap = Mission.from_dict(self.mission.to_dict())
        defaults = win.swarm.defaults_cfg()
        runner = RouteRunner(
            win.swarm, snap,
            on_event=lambda kind, payload: win.post_event("mission:" + kind, payload),
            execution=mode, arbiter=win.arbiter,
            home_provider=self.home_for_drone,
            default_takeoff_alt=float(defaults.get("takeoff_altitude_m", 10.0) or 10.0))
        self.runner = runner
        self.bar.setValue(0)
        runner.start()
        win.add_log(f"Задание «{self.mission.name}» запущено ({label})", "accent")
        try:
            win.logger.log_event("mission_start", text=f"{label}: {self.mission.name}")
        except Exception:  # noqa: BLE001
            pass
        self._update_run_buttons()

    def _stop_runner(self):
        r = self.runner
        if r is None:
            return
        r.stop()
        self.win.add_log("Остановка задания: дроны перейдут в LOITER", "warn")
        self._update_run_buttons()

    def _stop_runner_quietly(self):
        r = self.runner
        if r is not None and r.running:
            r.stop()
        self.runner = None
        self._update_run_buttons()

    # ================= события раннера (GUI-поток) =================

    def on_runner_event(self, kind: str, payload):
        payload = payload if isinstance(payload, dict) else {}
        if kind == "log":
            text = str(payload.get("text", ""))
            level = str(payload.get("level", "info"))
            self._log(text, level)
            if level == "error":
                self.win.add_log("Миссия: " + text, "error")
            elif level == "ok" and ("выполнено" in text or "завершено" in text):
                self.win.add_log("Миссия: " + text, "ok")
        elif kind == "progress":
            self._on_progress(payload)
        elif kind == "waypoint":
            self._active_id = payload.get("id")
            self.sync_map()

    def _on_progress(self, payload: dict):
        total = int(payload.get("total") or 0)
        idx = payload.get("index")
        try:
            idx = int(idx) if idx is not None else -1
        except (TypeError, ValueError):
            idx = -1
        status = str(payload.get("status", ""))
        text = str(payload.get("text", "") or status)
        if status == "done":
            pct = 100
        elif total > 0 and idx >= 0:
            pct = int(100 * min(total, idx) / total)
        else:
            pct = 0
        self.bar.setValue(pct)
        col = _STATUS_COLOR.get(status, T.TEXT_3)
        self.run_status.setText(text)
        self.run_status.setStyleSheet(
            f"color: {col}; font-size: 11px; background: transparent;")
        if status in ("done", "error", "stopped", "aborted"):
            self._active_id = None
            r = self.runner
            if r is not None and not r.running:
                self.win.set_active_waypoint(None)
                self._log(f"Статус: {text}", "info" if status == "done" else "warn")
        self._update_run_buttons()

    # ================= дроны (конфиг) =================

    def _refresh_drones(self):
        names = [str(d.get("name", "")) for d in self.win.cfg.get("drones", [])
                 if isinstance(d, dict) and d.get("name")]
        if names == self._drones:
            return
        self._drones = names
        self._rebuild_target_seg()
        wp = self._selected_wp()
        if wp is not None:
            self._fill_chips(wp)

    def _rebuild_target_seg(self):
        items = [("__all__", "Все")] + [(n, n) for n in self._drones]
        keep = self._target if self._target in ("__all__", *self._drones) else "__all__"
        clear_layout(self.target_holder)
        self.target_seg = Segmented(items, value=keep)
        self.target_seg.changed.connect(self._on_target_changed)
        self.target_seg.setStyleSheet("QPushButton#SegBtn { padding: 3px 6px; }")
        self.target_holder.addWidget(self.target_seg)
        self._target = keep
        self._on_target_changed(keep)

    def refresh_drones(self):
        """Обновить чипы/цель после применения новой конфигурации."""
        self._refresh_drones()
        self._update_run_buttons()

    def shutdown(self):
        self._stop_runner_quietly()