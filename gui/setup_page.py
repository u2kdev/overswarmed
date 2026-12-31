"""
setup_page.py — вкладка «Дроны»: станция, безопасность, профили дронов, параметры.

Слева — список «Станция» + дроны и кнопка «Добавить дрон».
Справа — подвкладки выбранного объекта:
  Станция:  «Станция» (HOME, провайдер тайлов, параметры по умолчанию)
            «Безопасность» (подтверждения, пороги, failsafe/E-STOP, геозона, журнал);
  Дрон:     «Профиль» (имя, sysid, тип подключения, роль, базовая локация,
                        «Записать HOME в полётник»)
            «Параметры» (таблица, фильтр, скачать/загрузить/сохранить/применить).
Внизу — «Сохранить и применить» / «Сбросить».

Формы редактируют рабочую копию self.draft; в win.cfg изменения попадают только
после валидации и сохранения в YAML (config_store.save_config + win.apply_config).
Без чекбоксов: выбор — Segmented / SelectChip.
"""

from __future__ import annotations

import copy
import html
import time
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QDoubleValidator
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QScrollArea, QFrame,
    QLineEdit, QStackedWidget, QTableWidget, QTableWidgetItem, QHeaderView,
    QAbstractItemView, QFileDialog, QSizePolicy, QTextEdit,
)

from gui import theme as T
from gui import icons
from gui.panels import Card, Field
from gui.widgets import (
    clear_layout, make_spin, make_int_spin, make_combo, make_button,
    SectionHeader, Segmented,
)
from core.config_store import (
    validate_config, save_config, parse_endpoint, format_endpoint, ConfigError,
    TILE_PROVIDERS, FORMATIONS,
)
from core.mav_params import (
    download_params, set_param, save_param_file, load_param_file, diff_params,
    MavParamError,
)

ROOT = Path(__file__).resolve().parent.parent
PARAMS_DIR = ROOT / "params"

_FORMATION_LABELS = [
    ("wedge", "Клин (wedge)"),
    ("circle", "Круг (circle)"),
    ("line", "Линия (line)"),
    ("column", "Колонна (column)"),
    ("grid", "Сетка (grid)"),
]
_BAUDS = [57600, 115200, 230400, 460800, 921600]
_LEVEL_COLOR = {
    "critical": T.DANGER, "alarm": T.DANGER, "error": T.DANGER,
    "warn": T.WARN, "warning": T.WARN, "info": T.TEXT_2, "ok": T.OK,
}


# ---------- помощники ----------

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


def _hint(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setStyleSheet(f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
    return lbl


def _exp(w: QWidget) -> QWidget:
    w.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    return w


def _fmt_num(v) -> str:
    if v is None:
        return ""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if abs(f - round(f)) < 1e-9:
        return str(int(round(f)))
    return f"{f:.6f}".rstrip("0").rstrip(".")


def _close(a: float, b: float) -> bool:
    try:
        return abs(float(a) - float(b)) <= 1e-6 * max(1.0, abs(float(a)), abs(float(b)))
    except (TypeError, ValueError):
        return False


class NavRow(QFrame):
    """Строка списка выбора (Станция / дрон): иконка, имя, подпись."""

    clicked = Signal()

    def __init__(self, icon_name: str, title: str, subtitle: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("NavRow")
        self.setProperty("selected", False)
        self.setFixedHeight(44)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_StyledBackground, True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 6, 8, 6)
        lay.setSpacing(9)
        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(16, 16)
        self.icon_lbl.setPixmap(icons.get_pixmap(icon_name, T.TEXT_2, 16))
        lay.addWidget(self.icon_lbl)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet(
            f"color: {T.TEXT_1}; font-size: 12px; font-weight: 500; background: transparent; border: none;")
        col.addWidget(self.title_lbl)
        self.sub_lbl = QLabel(subtitle)
        self.sub_lbl.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent; border: none;")
        col.addWidget(self.sub_lbl)
        lay.addLayout(col, 1)

    def set_selected(self, sel: bool):
        if bool(self.property("selected")) != bool(sel):
            self.setProperty("selected", bool(sel))
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def set_title(self, text: str):
        self.title_lbl.setText(text)

    def set_subtitle(self, text: str):
        self.sub_lbl.setText(text)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


_NAV_QSS = (
    "QFrame#NavRow { background: transparent; border: 1px solid transparent; border-radius: 8px; }"
    "QFrame#NavRow:hover { background: #1F1F22; }"
    "QFrame#NavRow[selected=\"true\"] { background: #232326; border: 1px solid #3D3D41; }"
)


class SetupPage:
    """Логика и виджеты вкладки «Дроны» (левая и правая панели)."""

    def __init__(self, win):
        self.win = win
        self.draft: dict = copy.deepcopy(win.cfg)
        self.selection: tuple[str, Optional[int]] = ("station", None)
        self.sub_seg: Optional[Segmented] = None
        self.nav_rows: list[tuple[tuple[str, Optional[int]], NavRow]] = []
        self._loading = False
        self._filling = False
        self._params_by_drone: dict[str, dict[str, float]] = {}
        self._params_current: dict[str, float] = {}
        self._params_target: dict[str, float] = {}
        self._params_drone: Optional[str] = None

        self.left = self._build_left()
        self.right = self._build_right()

        self._rebuild_list()
        self._load_selection()

    # ================= левая панель =================

    def _build_left(self) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        w.setStyleSheet(_NAV_QSS)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 10, 12)
        lay.setSpacing(8)

        self.left_head = SectionHeader("Конфигурация", "")
        lay.addWidget(self.left_head)

        scroll, content, cl = _scroll_content()
        self.nav_box = QVBoxLayout()
        self.nav_box.setSpacing(4)
        cl.addLayout(self.nav_box)
        cl.addStretch(1)
        lay.addWidget(scroll, 1)

        self.btn_add_drone = make_button("Добавить дрон", icon="plus", kind="secondary")
        self.btn_add_drone.clicked.connect(self._on_add_drone)
        lay.addWidget(self.btn_add_drone)
        lay.addWidget(_hint("Изменения применяются кнопкой «Сохранить и применить»."))
        return w

    def _rebuild_list(self):
        clear_layout(self.nav_box)
        self.nav_rows = []
        st = NavRow("satellite", "Станция", "HOME, тайлы, безопасность")
        st.clicked.connect(lambda: self.select_entity("station", None))
        self.nav_box.addWidget(st)
        self.nav_rows.append((("station", None), st))
        for i, d in enumerate(self.draft.get("drones", [])):
            role = "Лидер" if d.get("role") == "leader" else "Ведомый"
            row = NavRow("drone", str(d.get("name", f"drone{i + 1}")),
                         f"sysid {d.get('sysid', i + 1)} · {role}")
            row.clicked.connect(lambda idx=i: self.select_entity("drone", idx))
            self.nav_box.addWidget(row)
            self.nav_rows.append((("drone", i), row))
        self._sync_nav_selection()
        self.left_head.set_hint(f"дронов: {len(self.draft.get('drones', []))}")

    def _sync_nav_selection(self):
        for key, row in self.nav_rows:
            row.set_selected(key == self.selection)

    # ================= правая панель =================

    def _build_right(self) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 10, 12)
        lay.setSpacing(8)

        self.head = SectionHeader("Настройка", "—")
        lay.addWidget(self.head)

        self.sub_holder = QVBoxLayout()
        self.sub_holder.setContentsMargins(0, 0, 0, 0)
        self.sub_holder.setSpacing(6)
        lay.addLayout(self.sub_holder)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)

        self._pages = {
            "station": self._build_station_form(),
            "safety": self._build_safety_form(),
            "profile": self._build_profile_form(),
            "params": self._build_params_form(),
        }
        for key in ("station", "safety", "profile", "params"):
            self.stack.addWidget(self._wrap_scroll(self._pages[key]))

        self.err_lbl = QLabel("")
        self.err_lbl.setObjectName("ErrorText")
        self.err_lbl.setWordWrap(True)
        self.err_lbl.setTextFormat(Qt.PlainText)
        self.err_lbl.setStyleSheet(
            f"color: {T.DANGER}; font-size: 11px; background: rgba(229,72,77,0.08);"
            f" border: 1px solid rgba(229,72,77,0.35); border-radius: 6px; padding: 6px 8px;")
        self.err_lbl.hide()
        lay.addWidget(self.err_lbl)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_reset = make_button("Сбросить", icon="refresh", kind="secondary")
        self.btn_reset.setToolTip("Вернуть значения из сохранённого файла конфигурации")
        self.btn_reset.clicked.connect(self.reset)
        self.btn_save = make_button("Сохранить и применить", icon="save", kind="primary")
        self.btn_save.setToolTip("Проверить, сохранить в YAML и применить настройки")
        self.btn_save.clicked.connect(self.save_and_apply)
        row.addWidget(self.btn_reset, 1)
        row.addWidget(self.btn_save, 2)
        lay.addLayout(row)
        return w

    def _wrap_scroll(self, content: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        return scroll

    # ---------- форма «Станция» ----------

    def _build_station_form(self) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(8)

        lay.addWidget(SectionHeader("Базовая локация станции", "HOME"))
        card = Card(margins=(10, 10, 10, 10), spacing=8)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        self.spin_st_lat = _exp(make_spin(50.0, -90.0, 90.0, 0.0001, 6))
        self.spin_st_lon = _exp(make_spin(30.0, -180.0, 180.0, 0.0001, 6))
        grid.addWidget(Field("Широта, °", self.spin_st_lat), 0, 0)
        grid.addWidget(Field("Долгота, °", self.spin_st_lon), 0, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        card.add_layout(grid)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_station_pick = make_button("Указать на карте", icon="cursor",
                                            kind="secondary", small=True)
        self.btn_station_pick.setToolTip("Кликните по карте — координаты HOME станции")
        self.btn_station_pick.clicked.connect(self._pick_station)
        row.addWidget(self.btn_station_pick)
        row.addStretch(1)
        card.add_layout(row)
        card.add(_hint("HOME станции — центр геозоны, точка возврата для станции и "
                       "базовая локация по умолчанию для дронов."))
        lay.addWidget(card)

        lay.addWidget(SectionHeader("Карта", ""))
        c2 = Card(margins=(10, 10, 10, 10), spacing=6)
        self.combo_provider = make_combo(TILE_PROVIDERS)
        c2.add(Field("Провайдер тайлов", self.combo_provider))
        c2.add(_hint("Без интернета карта остаётся рабочей подложкой с сеткой и пинами."))
        lay.addWidget(c2)

        lay.addWidget(SectionHeader("Параметры по умолчанию", ""))
        c3 = Card(margins=(10, 10, 10, 10), spacing=8)
        g = QGridLayout()
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        self.spin_takeoff = _exp(make_spin(10.0, 1.0, 500.0, 1.0, 0, " м"))
        self.spin_cruise = _exp(make_spin(3.0, 0.5, 50.0, 0.1, 1, " м/с"))
        self.combo_formation = make_combo(_FORMATION_LABELS)
        self.spin_spacing = _exp(make_spin(3.0, 0.5, 100.0, 0.5, 1, " м"))
        self.spin_rtl_alt = _exp(make_spin(25.0, 1.0, 500.0, 1.0, 0, " м"))
        g.addWidget(Field("Высота взлёта", self.spin_takeoff), 0, 0)
        g.addWidget(Field("Крейсерская скорость", self.spin_cruise), 0, 1)
        g.addWidget(Field("Формация", self.combo_formation), 1, 0)
        g.addWidget(Field("Дистанция в строю", self.spin_spacing), 1, 1)
        g.addWidget(Field("Высота RTL", self.spin_rtl_alt), 2, 0)
        g.setColumnStretch(0, 1)
        g.setColumnStretch(1, 1)
        c3.add_layout(g)
        lay.addWidget(c3)
        lay.addStretch(1)
        return w

    # ---------- форма «Безопасность» ----------

    def _build_safety_form(self) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(8)

        lay.addWidget(SectionHeader("Подтверждения", ""))
        c0 = Card(margins=(10, 10, 10, 10), spacing=6)
        self.seg_confirm = Segmented([("on", "Спрашивать"), ("off", "Без подтверждений")],
                                     value="on")
        c0.add(Field("Опасные действия (Arm, взлёт, RTL, посадка, E-STOP, миссия)",
                     self.seg_confirm))
        c0.add(_hint("При «Спрашивать» каждое опасное действие открывает диалог подтверждения."))
        lay.addWidget(c0)

        lay.addWidget(SectionHeader("Пороги батареи", ""))
        c1 = Card(margins=(10, 10, 10, 10), spacing=8)
        g = QGridLayout()
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        self.spin_batt_warn = _exp(make_spin(30.0, 0.0, 100.0, 1.0, 0, " %"))
        self.spin_batt_crit = _exp(make_spin(20.0, 0.0, 100.0, 1.0, 0, " %"))
        g.addWidget(Field("Предупреждение", self.spin_batt_warn), 0, 0)
        g.addWidget(Field("Критический (failsafe)", self.spin_batt_crit), 0, 1)
        g.setColumnStretch(0, 1)
        g.setColumnStretch(1, 1)
        c1.add_layout(g)
        c1.add(_hint("Критический порог должен быть меньше предупреждающего. "
                     "Failsafe срабатывает один раз за полёт; после него автоматика не возобновляется."))
        lay.addWidget(c1)

        lay.addWidget(SectionHeader("Действия автоматики", ""))
        c2 = Card(margins=(10, 10, 10, 10), spacing=8)
        self.seg_failsafe = Segmented([("loiter", "LOITER"), ("rtl", "RTL"), ("land", "LAND")],
                                      value="rtl")
        self.seg_estop = Segmented([("loiter", "LOITER"), ("rtl", "RTL"), ("land", "LAND")],
                                   value="loiter")
        c2.add(Field("Failsafe (критический заряд / геозона)", self.seg_failsafe))
        c2.add(Field("E-STOP по умолчанию", self.seg_estop))
        lay.addWidget(c2)

        lay.addWidget(SectionHeader("Таймауты и GPS", ""))
        c3 = Card(margins=(10, 10, 10, 10), spacing=8)
        g3 = QGridLayout()
        g3.setContentsMargins(0, 0, 0, 0)
        g3.setHorizontalSpacing(8)
        g3.setVerticalSpacing(6)
        self.spin_link_grace = _exp(make_spin(2.0, 0.0, 120.0, 0.5, 1, " с"))
        self.spin_gps_grace = _exp(make_spin(3.0, 0.0, 120.0, 0.5, 1, " с"))
        self.spin_gps_sats = _exp(make_int_spin(6, 3, 50, 1))
        g3.addWidget(Field("Потеря связи: пауза", self.spin_link_grace), 0, 0)
        g3.addWidget(Field("Потеря GPS: пауза до LOITER", self.spin_gps_grace), 0, 1)
        g3.addWidget(Field("Минимум спутников", self.spin_gps_sats), 1, 0)
        g3.setColumnStretch(0, 1)
        g3.setColumnStretch(1, 1)
        c3.add_layout(g3)
        lay.addWidget(c3)

        lay.addWidget(SectionHeader("Геозона", ""))
        c4 = Card(margins=(10, 10, 10, 10), spacing=8)
        self.seg_geo = Segmented([("on", "Вкл"), ("off", "Выкл")], value="off")
        self.spin_geo_radius = _exp(make_spin(300.0, 10.0, 100000.0, 10.0, 0, " м"))
        c4.add(Field("Контроль геозоны (центр — HOME станции)", self.seg_geo))
        c4.add(Field("Радиус", self.spin_geo_radius))
        c4.add(_hint("Вооружённый дрон за пределами радиуса дольше 1 с получает действие failsafe."))
        lay.addWidget(c4)

        lay.addWidget(SectionHeader("Журнал событий", "failsafe"))
        self.hist_box = QTextEdit()
        self.hist_box.setReadOnly(True)
        self.hist_box.setFixedHeight(150)
        self.hist_box.setStyleSheet(
            f"QTextEdit {{ background: #141416; border: 1px solid {T.BORDER};"
            f" border-radius: 8px; padding: 6px; font-family: '{T.FONT_MONO}'; font-size: 10px; }}")
        lay.addWidget(self.hist_box)
        lay.addStretch(1)
        return w

    # ---------- форма «Профиль» дрона ----------

    def _build_profile_form(self) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(8)

        lay.addWidget(SectionHeader("Профиль дрона", ""))
        c0 = Card(margins=(10, 10, 10, 10), spacing=8)
        self.edit_name = QLineEdit()
        self.edit_name.setPlaceholderText("Имя дрона (например, drone1)")
        c0.add(Field("Имя", self.edit_name))
        g = QGridLayout()
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(6)
        self.spin_sysid = _exp(make_int_spin(1, 1, 255, 1))
        g.addWidget(Field("SysID (1…255)", self.spin_sysid), 0, 0)
        c0.add_layout(g)
        self.seg_role = Segmented([("leader", "Лидер"), ("follower", "Ведомый")],
                                  value="follower")
        c0.add(Field("Роль в рое", self.seg_role))
        lay.addWidget(c0)

        lay.addWidget(SectionHeader("Подключение", ""))
        c1 = Card(margins=(10, 10, 10, 10), spacing=8)
        self.seg_conn = Segmented([("tcp", "TCP"), ("udpin", "UDP-in"),
                                   ("udpout", "UDP-out"), ("serial", "Serial")],
                                  value="tcp")
        self.seg_conn.changed.connect(self._on_conn_type_changed)
        c1.add(Field("Тип подключения", self.seg_conn))

        self.net_box = QWidget()
        self.net_box.setObjectName("Transparent")
        gn = QGridLayout(self.net_box)
        gn.setContentsMargins(0, 0, 0, 0)
        gn.setHorizontalSpacing(8)
        gn.setVerticalSpacing(6)
        self.edit_host = QLineEdit()
        self.edit_host.setPlaceholderText("127.0.0.1")
        self.spin_port = _exp(make_int_spin(14551, 1, 65535, 1))
        gn.addWidget(Field("Адрес", self.edit_host), 0, 0)
        gn.addWidget(Field("Порт", self.spin_port), 0, 1)
        gn.setColumnStretch(0, 2)
        gn.setColumnStretch(1, 1)
        c1.add(self.net_box)

        self.serial_box = QWidget()
        self.serial_box.setObjectName("Transparent")
        gs = QGridLayout(self.serial_box)
        gs.setContentsMargins(0, 0, 0, 0)
        gs.setHorizontalSpacing(8)
        gs.setVerticalSpacing(6)
        self.edit_dev = QLineEdit()
        self.edit_dev.setPlaceholderText("COM3 или /dev/ttyUSB0")
        self.combo_baud = make_combo([(b, str(b)) for b in _BAUDS])
        gs.addWidget(Field("Порт устройства", self.edit_dev), 0, 0)
        gs.addWidget(Field("Скорость", self.combo_baud), 0, 1)
        gs.setColumnStretch(0, 2)
        gs.setColumnStretch(1, 1)
        c1.add(self.serial_box)

        c1.add(_hint("tcp:host:port — дрон-сервер (симулятор); udpin — станция слушает "
                     "(SiK-модем); udpout — станция шлёт на хост; serial — COM-порт / SiK. "
                     "Одинаковые serial-строки делят одну шину MAVLink."))
        lay.addWidget(c1)

        lay.addWidget(SectionHeader("Базовая локация", "HOME дрона"))
        c2 = Card(margins=(10, 10, 10, 10), spacing=8)
        self.combo_base = make_combo([])
        self.combo_base.currentIndexChanged.connect(self._on_base_combo_changed)
        c2.add(Field("Откуда взять координаты", self.combo_base))
        gb = QGridLayout()
        gb.setContentsMargins(0, 0, 0, 0)
        gb.setHorizontalSpacing(8)
        gb.setVerticalSpacing(6)
        self.spin_base_lat = _exp(make_spin(50.0, -90.0, 90.0, 0.0001, 6))
        self.spin_base_lon = _exp(make_spin(30.0, -180.0, 180.0, 0.0001, 6))
        self.spin_base_lat.valueChanged.connect(self._on_base_spin_changed)
        self.spin_base_lon.valueChanged.connect(self._on_base_spin_changed)
        gb.addWidget(Field("Широта, °", self.spin_base_lat), 0, 0)
        gb.addWidget(Field("Долгота, °", self.spin_base_lon), 0, 1)
        gb.setColumnStretch(0, 1)
        gb.setColumnStretch(1, 1)
        c2.add_layout(gb)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_base_pick = make_button("Указать на карте", icon="cursor",
                                         kind="secondary", small=True)
        self.btn_base_pick.clicked.connect(self._pick_base)
        row.addWidget(self.btn_base_pick)
        row.addStretch(1)
        c2.add_layout(row)
        self.edit_home_alt = QLineEdit()
        self.edit_home_alt.setPlaceholderText("не задано — используется текущая высота дрона")
        validator = QDoubleValidator(-500.0, 9000.0, 1)
        validator.setNotation(QDoubleValidator.StandardNotation)
        self.edit_home_alt.setValidator(validator)
        c2.add(Field("Высота базы AMSL, м (необязательно)", self.edit_home_alt))
        self.btn_write_home = make_button("Записать HOME в полётник", icon="upload",
                                          kind="secondary")
        self.btn_write_home.setToolTip("DO_SET_HOME: координаты профиля + высота AMSL базы "
                                       "или текущая абсолютная высота дрона")
        self.btn_write_home.clicked.connect(self._write_home_to_fc)
        c2.add(self.btn_write_home)
        c2.add(_hint("Пустая высота AMSL → DO_SET_HOME берёт текущую altitude_amsl_m дрона; "
                     "если она неизвестна, запись отклоняется."))
        lay.addWidget(c2)
        lay.addStretch(1)
        return w

    # ---------- форма «Параметры» ----------

    def _build_params_form(self) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(6)

        self.params_head = SectionHeader("Параметры полётника", "—")
        lay.addWidget(self.params_head)

        g = QGridLayout()
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(6)
        g.setVerticalSpacing(6)
        self.btn_params_dl = make_button("Скачать", icon="download", kind="primary", small=True)
        self.btn_params_dl.setToolTip("Скачать список параметров из полётника (PARAM_REQUEST_LIST)")
        self.btn_params_dl.clicked.connect(self._params_download)
        self.btn_params_load = make_button("Из файла…", icon="folder", kind="secondary", small=True)
        self.btn_params_load.setToolTip("Загрузить целевые значения из файла .param")
        self.btn_params_load.clicked.connect(self._params_load_dialog)
        self.btn_params_save = make_button("В файл…", icon="save", kind="secondary", small=True)
        self.btn_params_save.setToolTip("Сохранить параметры в файл .param (ИМЯ,ЗНАЧЕНИЕ)")
        self.btn_params_save.clicked.connect(self._params_save_dialog)
        self.btn_params_apply = make_button("Применить", icon="upload", kind="secondary", small=True)
        self.btn_params_apply.setToolTip("Записать изменённые значения в полётник (PARAM_SET)")
        self.btn_params_apply.clicked.connect(self._params_apply)
        g.addWidget(self.btn_params_dl, 0, 0)
        g.addWidget(self.btn_params_load, 0, 1)
        g.addWidget(self.btn_params_save, 1, 0)
        g.addWidget(self.btn_params_apply, 1, 1)
        g.setColumnStretch(0, 1)
        g.setColumnStretch(1, 1)
        lay.addLayout(g)

        self.edit_filter = QLineEdit()
        self.edit_filter.setPlaceholderText("Фильтр по имени параметра…")
        self.edit_filter.textChanged.connect(lambda _t: self._fill_params_table())
        lay.addWidget(self.edit_filter)

        self.params_table = QTableWidget(0, 3)
        self.params_table.setHorizontalHeaderLabels(["Параметр", "Сейчас", "Цель"])
        self.params_table.verticalHeader().setVisible(False)
        self.params_table.verticalHeader().setDefaultSectionSize(26)
        self.params_table.setShowGrid(False)
        self.params_table.setAlternatingRowColors(True)
        self.params_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.params_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.params_table.setEditTriggers(QAbstractItemView.DoubleClicked
                                          | QAbstractItemView.EditKeyPressed
                                          | QAbstractItemView.AnyKeyPressed)
        hh = self.params_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setMinimumSectionSize(74)
        self.params_table.itemChanged.connect(self._on_param_item_changed)
        lay.addWidget(self.params_table, 1)

        self.params_status = QLabel("Нет данных — нажмите «Скачать» или «Из файла…»")
        self.params_status.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        lay.addWidget(self.params_status)
        return w

    # ================= выбор объекта =================

    @property
    def selected_drone_index(self) -> Optional[int]:
        if self.selection[0] == "drone":
            idx = self.selection[1]
            if idx is not None and 0 <= idx < len(self.draft.get("drones", [])):
                return idx
        return None

    def select_entity(self, kind: str, index: Optional[int]):
        """Выбирает «Станцию» или дрона по индексу (с применением текущей формы)."""
        target = (kind, index)
        if target == self.selection:
            self._sync_nav_selection()
            return
        self._set_error("")
        if not self._apply_all_forms():
            self._sync_nav_selection()
            return
        self.selection = target
        self._sync_nav_selection()
        self._load_selection()

    def select_drone(self, name_or_index):
        idx = None
        if isinstance(name_or_index, int):
            idx = name_or_index
        else:
            for i, d in enumerate(self.draft.get("drones", [])):
                if d.get("name") == name_or_index:
                    idx = i
                    break
        if idx is not None and 0 <= idx < len(self.draft.get("drones", [])):
            self.select_entity("drone", idx)

    def show_params(self):
        if self.selected_drone_index is not None:
            self._set_subtab("params")

    def _set_subtab(self, key: str):
        if self.sub_seg is not None:
            self.sub_seg.set_value(key)
        self.stack.setCurrentIndex(self._page_index(key))

    @staticmethod
    def _page_index(key: str) -> int:
        return {"station": 0, "safety": 1, "profile": 2, "params": 3}.get(key, 0)

    def _load_selection(self):
        self._clear_subtabs()
        kind, idx = self.selection
        if kind == "station":
            self.head.set_hint("Станция")
            self._make_subtabs([("station", "Станция"), ("safety", "Безопасность")], "station")
            self._load_station_form()
            self.refresh_history()
        else:
            drones = self.draft.get("drones", [])
            if idx is None or not (0 <= idx < len(drones)):
                self.selection = ("station", None)
                self._sync_nav_selection()
                self._load_selection()
                return
            d = drones[idx]
            self.head.set_hint(str(d.get("name", "дрон")))
            self._make_subtabs([("profile", "Профиль"), ("params", "Параметры")], "profile")
            self._load_drone_form(d)

    def _clear_subtabs(self):
        if self.sub_seg is not None:
            self.sub_holder.removeWidget(self.sub_seg)
            self.sub_seg.deleteLater()
            self.sub_seg = None

    def _make_subtabs(self, items: list[tuple[str, str]], value: str):
        self._clear_subtabs()
        self.sub_seg = Segmented(items, value=value)
        self.sub_seg.changed.connect(self._on_subtab)
        self.sub_holder.addWidget(self.sub_seg)
        self.stack.setCurrentIndex(self._page_index(value))

    def _on_subtab(self, key: str):
        self.stack.setCurrentIndex(self._page_index(key))
        if key == "safety":
            self.refresh_history()

    # ---------- загрузка форм из draft ----------

    def _load_station_form(self):
        self._loading = True
        try:
            st = self.draft.get("station", {})
            self.spin_st_lat.setValue(float(st.get("home_lat", 50.0)))
            self.spin_st_lon.setValue(float(st.get("home_lon", 30.0)))
            prov = str(st.get("tile_provider", TILE_PROVIDERS[0]))
            idx = self.combo_provider.findText(prov)
            self.combo_provider.setCurrentIndex(idx if idx >= 0 else 0)

            df = self.draft.get("defaults", {})
            self.spin_takeoff.setValue(float(df.get("takeoff_altitude_m", 10.0)))
            self.spin_cruise.setValue(float(df.get("cruise_speed_mps", 3.0)))
            form = str(df.get("formation", "wedge"))
            idx = self.combo_formation.findData(form)
            self.combo_formation.setCurrentIndex(idx if idx >= 0 else 0)
            self.spin_spacing.setValue(float(df.get("spacing_m", 3.0)))
            self.spin_rtl_alt.setValue(float(df.get("rtl_altitude_m", 25.0)))

            sf = self.draft.get("safety", {})
            self.seg_confirm.set_value("on" if sf.get("require_confirm", True) else "off")
            self.spin_batt_warn.setValue(float(sf.get("battery_warn_pct", 30.0)))
            self.spin_batt_crit.setValue(float(sf.get("battery_critical_pct", 20.0)))
            self.seg_failsafe.set_value(str(sf.get("failsafe_action", "rtl")))
            self.seg_estop.set_value(str(sf.get("emergency_action", "loiter")))
            self.spin_link_grace.setValue(float(sf.get("link_lost_grace_s", 2.0)))
            self.spin_gps_grace.setValue(float(sf.get("gps_loss_grace_s", 3.0)))
            self.spin_gps_sats.setValue(int(sf.get("gps_min_sats", 6)))
            self.seg_geo.set_value("on" if sf.get("geofence_enabled", False) else "off")
            self.spin_geo_radius.setValue(float(sf.get("geofence_radius_m", 300.0)))
        finally:
            self._loading = False

    def sync_provider(self, name: str):
        """Синхронизирует провайдер тайлов, выбранный из меню «Карта»."""
        self.draft.setdefault("station", {})["tile_provider"] = str(name)
        idx = self.combo_provider.findText(str(name))
        if idx >= 0:
            self._loading = True
            try:
                self.combo_provider.setCurrentIndex(idx)
            finally:
                self._loading = False

    def _fill_base_combo(self, d: dict):
        combo = self.combo_base
        self._loading = True
        try:
            combo.clear()
            combo.addItem("Не задана", "none")
            combo.addItem("Станция (HOME)", "station")
            for wp in self.win.mission.waypoints:
                if wp.type in ("WAYPOINT", "LOITER"):
                    combo.addItem(f"Точка: {wp.name}", "wp:" + wp.id)
            combo.addItem("Свои координаты", "custom")
            home = d.get("home")
            label = str(d.get("home_label", "") or "")
            idx = combo.findData("none")
            if home is not None and len(home) >= 2:
                st = self.draft.get("station", {})
                slat, slon = float(st.get("home_lat", 50.0)), float(st.get("home_lon", 30.0))
                if label == "Станция":
                    idx = combo.findData("station")
                elif label.startswith("wp:") and combo.findData(label) >= 0:
                    idx = combo.findData(label)
                elif combo.findData("custom") >= 0:
                    if _close(home[0], slat) and _close(home[1], slon) and not label:
                        idx = combo.findData("station")
                    else:
                        idx = combo.findData("custom")
            combo.setCurrentIndex(max(0, idx))
        finally:
            self._loading = False

    def _set_baud(self, baud: int):
        idx = self.combo_baud.findData(int(baud))
        if idx < 0:
            self.combo_baud.addItem(str(int(baud)), int(baud))
            idx = self.combo_baud.findData(int(baud))
        self.combo_baud.setCurrentIndex(idx)

    def _baud(self) -> int:
        data = self.combo_baud.currentData()
        try:
            return int(data)
        except (TypeError, ValueError):
            try:
                return int(self.combo_baud.currentText())
            except (TypeError, ValueError):
                return 57600

    def _update_conn_visibility(self):
        serial = self.seg_conn.value() == "serial"
        self.net_box.setVisible(not serial)
        self.serial_box.setVisible(serial)

    def _on_conn_type_changed(self, _val: str):
        self._update_conn_visibility()

    def _load_drone_form(self, d: dict):
        self._loading = True
        try:
            name = str(d.get("name", ""))
            self.edit_name.setText(name)
            self.spin_sysid.setValue(int(d.get("sysid", 1)))
            role = str(d.get("role", "follower"))
            self.seg_role.set_value(role if role in ("leader", "follower") else "follower")

            conn = str(d.get("connection", ""))
            try:
                ep = parse_endpoint(conn)
            except ConfigError:
                ep = {"scheme": "tcp", "host": "127.0.0.1", "port": 14551, "baud": 57600}
            raw_scheme = ep.get("scheme", "tcp")
            scheme = "udpin" if raw_scheme in ("udp", "udpin") else raw_scheme
            if scheme not in ("tcp", "udpin", "udpout", "serial"):
                scheme = "tcp"
            self.seg_conn.set_value(scheme)
            self.edit_host.setText(str(ep.get("host") or ""))
            try:
                port = int(ep.get("port") or 14551)
            except (TypeError, ValueError):
                port = 14551
            self.spin_port.setValue(max(1, min(65535, port)))
            if raw_scheme == "serial":
                self.edit_dev.setText(str(ep.get("host") or ""))
                self._set_baud(int(ep.get("baud") or 57600))
            else:
                if not self.edit_dev.text().strip():
                    self.edit_dev.setText("COM3")
                self._set_baud(57600)
            self._update_conn_visibility()

            # базовая локация
            self._fill_base_combo(d)
            home = d.get("home")
            if home is not None and len(home) >= 2:
                self.spin_base_lat.setValue(float(home[0]))
                self.spin_base_lon.setValue(float(home[1]))
            else:
                st = self.draft.get("station", {})
                self.spin_base_lat.setValue(float(st.get("home_lat", 50.0)))
                self.spin_base_lon.setValue(float(st.get("home_lon", 30.0)))
            ha = d.get("home_alt_m")
            self.edit_home_alt.setText("" if ha is None else _fmt_num(ha))

            # параметры
            self._params_drone = name
            cached = self._params_by_drone.get(name)
            self._params_current = dict(cached) if cached else {}
            self._params_target = dict(self._params_current)
            self.edit_filter.blockSignals(True)
            self.edit_filter.clear()
            self.edit_filter.blockSignals(False)
            self.params_head.set_hint(name or "—")
            self._fill_params_table()
        finally:
            self._loading = False

    # ---------- обработчики форм ----------

    def _on_base_combo_changed(self, idx: int):
        if self._loading:
            return
        data = self.combo_base.itemData(idx)
        self._loading = True
        try:
            if data == "station":
                st = self.draft.get("station", {})
                self.spin_base_lat.setValue(float(st.get("home_lat", 50.0)))
                self.spin_base_lon.setValue(float(st.get("home_lon", 30.0)))
            elif isinstance(data, str) and data.startswith("wp:"):
                wp = self.win.mission.get(data[3:])
                if wp is not None:
                    self.spin_base_lat.setValue(float(wp.lat))
                    self.spin_base_lon.setValue(float(wp.lon))
        finally:
            self._loading = False

    def _on_base_spin_changed(self, _v: float):
        if self._loading:
            return
        data = self.combo_base.currentData()
        if data not in ("custom", None):
            idx = self.combo_base.findData("custom")
            if idx >= 0:
                self._loading = True
                self.combo_base.setCurrentIndex(idx)
                self._loading = False

    # ---------- применение форм к draft ----------

    def _apply_station_to_draft(self):
        st = self.draft.setdefault("station", {})
        st["home_lat"] = round(float(self.spin_st_lat.value()), 6)
        st["home_lon"] = round(float(self.spin_st_lon.value()), 6)
        st["tile_provider"] = self.combo_provider.currentText()
        df = self.draft.setdefault("defaults", {})
        df["takeoff_altitude_m"] = round(float(self.spin_takeoff.value()), 2)
        df["cruise_speed_mps"] = round(float(self.spin_cruise.value()), 2)
        df["formation"] = str(self.combo_formation.currentData() or "wedge")
        df["spacing_m"] = round(float(self.spin_spacing.value()), 2)
        df["rtl_altitude_m"] = round(float(self.spin_rtl_alt.value()), 1)

    def _apply_safety_to_draft(self):
        sf = self.draft.setdefault("safety", {})
        sf["require_confirm"] = self.seg_confirm.value() == "on"
        sf["battery_warn_pct"] = float(self.spin_batt_warn.value())
        sf["battery_critical_pct"] = float(self.spin_batt_crit.value())
        sf["failsafe_action"] = self.seg_failsafe.value()
        sf["emergency_action"] = self.seg_estop.value()
        sf["link_lost_grace_s"] = float(self.spin_link_grace.value())
        sf["gps_loss_grace_s"] = float(self.spin_gps_grace.value())
        sf["gps_min_sats"] = int(self.spin_gps_sats.value())
        sf["geofence_enabled"] = self.seg_geo.value() == "on"
        sf["geofence_radius_m"] = float(self.spin_geo_radius.value())

    def _apply_drone_form_to_draft(self) -> bool:
        idx = self.selected_drone_index
        if idx is None:
            return True
        d = self.draft["drones"][idx]
        name = self.edit_name.text().strip()
        d["name"] = name
        d["sysid"] = int(self.spin_sysid.value())
        d["role"] = self.seg_role.value()
        scheme = self.seg_conn.value()
        if scheme == "serial":
            host = self.edit_dev.text().strip()
            d["connection"] = format_endpoint("serial", host, None, self._baud())
        else:
            host = self.edit_host.text().strip()
            d["connection"] = format_endpoint(scheme, host, int(self.spin_port.value()), None)
        data = self.combo_base.currentData()
        if data in (None, "none"):
            d["home"] = None
            d["home_label"] = ""
        else:
            d["home"] = [round(float(self.spin_base_lat.value()), 6),
                         round(float(self.spin_base_lon.value()), 6)]
            if data == "station":
                d["home_label"] = "Станция"
            elif isinstance(data, str) and data.startswith("wp:"):
                d["home_label"] = data
            else:
                d["home_label"] = "custom"
        alt_txt = self.edit_home_alt.text().strip().replace(",", ".")
        if alt_txt == "":
            d["home_alt_m"] = None
        else:
            try:
                d["home_alt_m"] = float(alt_txt)
            except ValueError:
                self._set_error(f"Дрон «{name or idx + 1}»: высота базы AMSL «{alt_txt}» — не число")
                return False
        return True

    def _apply_all_forms(self) -> bool:
        self._apply_station_to_draft()
        self._apply_safety_to_draft()
        if self.selected_drone_index is not None:
            if not self._apply_drone_form_to_draft():
                return False
        return True

    # ---------- ошибки / уведомления ----------

    def _set_error(self, text: str):
        if text:
            self.err_lbl.setText(text)
            self.err_lbl.show()
        else:
            self.err_lbl.clear()
            self.err_lbl.hide()

    def _toast(self, text: str, level: str = "info", title: Optional[str] = None):
        self.win.toast(text, level, title=title)

    # ================= кнопки внизу =================

    def save_and_apply(self) -> bool:
        win = self.win
        self._set_error("")
        if not self._apply_all_forms():
            self._toast("Проверьте поля профиля", "error", title="Сохранение")
            return False
        errs = validate_config(self.draft)
        if errs:
            self._set_error("\n".join("• " + e for e in errs) if False else "\n".join(errs))
            self._toast("Настройки не сохранены: ошибки конфигурации", "error",
                        title="Сохранение")
            win.add_log("Настройки не сохранены: " + "; ".join(errs), "error")
            return False
        old_names = [str(d.get("name", "")) for d in (win.cfg.get("drones") or [])]
        new_names = [str(d.get("name", "")) for d in (self.draft.get("drones") or [])]
        for old, new in zip(old_names, new_names):
            if old and new and old != new:
                win.mission.rename_drone(old, new)
        try:
            save_config(win.config_path, self.draft)
        except Exception as e:  # noqa: BLE001
            self._set_error(f"Не удалось сохранить файл: {e}")
            self._toast(f"Не удалось сохранить: {e}", "error", title="Сохранение")
            return False
        win.apply_config(copy.deepcopy(self.draft))
        self.draft = copy.deepcopy(win.cfg)
        self._rebuild_list()
        self._load_selection()
        win.add_log(f"Конфигурация сохранена: {Path(win.config_path).name}", "ok")
        win.logger.log_event("config_save", text=str(Path(win.config_path).name))
        self._toast("Конфигурация сохранена и применена", "ok", title="Дроны")
        return True

    def reset(self):
        self.draft = copy.deepcopy(self.win.cfg)
        self._set_error("")
        self._params_current = {}
        self._params_target = {}
        self._rebuild_list()
        self._load_selection()
        self.win.add_log("Изменения настроек сброшены", "info")
        self._toast("Изменения сброшены", "info", title="Дроны")

    # ================= выбор на карте =================

    def _pick_station(self):
        self.win.start_pick("Кликните по карте — HOME станции; Esc отменит",
                            self._on_station_picked)

    def _on_station_picked(self, lat: float, lon: float):
        self._loading = True
        try:
            self.spin_st_lat.setValue(lat)
            self.spin_st_lon.setValue(lon)
        finally:
            self._loading = False
        st = self.draft.setdefault("station", {})
        st["home_lat"] = round(lat, 6)
        st["home_lon"] = round(lon, 6)
        self._set_error("")
        self.win.add_log(f"Станция: HOME на карте = {lat:.6f}, {lon:.6f}", "accent")

    def _pick_base(self):
        idx = self.selected_drone_index
        if idx is None:
            return
        self.win.start_pick("Кликните по карте — базовая локация дрона; Esc отменит",
                            lambda lat, lon: self._on_base_picked(idx, lat, lon))

    def _on_base_picked(self, idx: int, lat: float, lon: float):
        if self.selected_drone_index != idx:
            return
        self._loading = True
        try:
            self.spin_base_lat.setValue(lat)
            self.spin_base_lon.setValue(lon)
            ci = self.combo_base.findData("custom")
            if ci >= 0:
                self.combo_base.setCurrentIndex(ci)
        finally:
            self._loading = False
        self.win.add_log(f"Базовая локация дрона: {lat:.6f}, {lon:.6f}", "accent")

    # ================= добавить дрон =================

    def _on_add_drone(self):
        self._set_error("")
        if not self._apply_all_forms():
            return
        drones = self.draft.setdefault("drones", [])
        names = {str(d.get("name", "")) for d in drones}
        sysids = {int(d.get("sysid", 0) or 0) for d in drones}
        n = 1
        while f"drone{n}" in names:
            n += 1
        sysid = 1
        while sysid in sysids and sysid <= 255:
            sysid += 1
        if sysid > 255:
            self._set_error("Свободных SysID (1…255) не осталось")
            return
        has_leader = any(d.get("role") == "leader" for d in drones)
        new_drone = {
            "name": f"drone{n}", "sysid": sysid,
            "connection": f"tcp:127.0.0.1:{14550 + sysid}",
            "role": "follower" if has_leader else "leader",
            "home": None, "home_alt_m": None, "home_label": "",
        }
        drones.append(new_drone)
        self.selection = ("drone", len(drones) - 1)
        self._rebuild_list()
        self._load_selection()
        self.win.add_log(f"Добавлен дрон «{new_drone['name']}» (sysid {sysid}) — не забудьте сохранить", "info")

    def refresh_bases_after_mission_change(self):
        """Обновляет названия точек в выпадающем списке базовой локации."""
        idx = self.selected_drone_index
        if idx is None or self.selection[0] != "drone":
            return
        # сохраняем выбранный пункт и координаты, перечитываем список
        if not self._apply_drone_form_to_draft():
            return
        self._load_drone_form(self.draft["drones"][idx])

    # ================= запись HOME в полётник =================

    def _write_home_to_fc(self):
        win = self.win
        idx = self.selected_drone_index
        if idx is None:
            return
        self._set_error("")
        if not self._apply_drone_form_to_draft():
            return
        d = self.draft["drones"][idx]
        name = str(d.get("name", ""))
        home = d.get("home")
        if not home or len(home) < 2:
            self._set_error("Базовая локация не задана: выберите точку миссии, «Станцию» или укажите координаты на карте")
            return
        link = win.swarm.get(name)
        if link is None or not link.state.connected:
            self._set_error(f"Дрон «{name}» не на связи — запись HOME невозможна")
            self._toast(f"{name} не на связи", "warn", title="Запись HOME")
            return
        lat, lon = float(home[0]), float(home[1])
        alt = d.get("home_alt_m")
        if alt is None:
            cur = link.state.altitude_amsl_m
            try:
                cur_f = float(cur) if cur not in (None, "") else 0.0
            except (TypeError, ValueError):
                cur_f = 0.0
            if cur_f == 0.0:
                self._set_error("Неизвестна высота AMSL для HOME: укажите «Высота базы AMSL, м» в профиле дрона")
                return
            alt = cur_f
        alt_f = float(alt)
        if not win.confirm_action(
                "Запись HOME в полётник",
                f"Записать HOME в полётник <b>{html.escape(name)}</b>?",
                ok_text="Записать", detail=f"{lat:.6f}, {lon:.6f}\n{alg_amsl(alt_f)}"):
            return
        self.btn_write_home.setEnabled(False)

        def work():
            ok = link.do_set_home(lat, lon, alt_f)
            return ok, link.last_ack_text

        def done(res):
            self.btn_write_home.setEnabled(True)
            ok = bool(res[0]) if isinstance(res, (tuple, list)) else bool(res)
            text = str(res[1]) if isinstance(res, (tuple, list)) and len(res) > 1 else ""
            if ok:
                win.add_log(f"{name}: HOME записан ({lat:.6f}, {lon:.6f}, AMSL {alt_f:.0f} м)", "ok")
                win.logger.log_event("set_home", text=f"{name} {lat:.6f},{lon:.6f} AMSL {alt_f:.0f}")
                self._toast(f"HOME записан: {name}", "ok", title="Полётник")
                self._set_error("")
            else:
                msg = text or "команда не подтверждена"
                win.add_log(f"{name}: запись HOME не выполнена — {msg}", "error")
                self._set_error(f"Запись HOME не выполнена: {msg}")
                self._toast(msg, "error", title="Запись HOME")

        def err(msg):
            self.btn_write_home.setEnabled(True)
            self._set_error(f"Запись HOME: {msg}")
            win.add_log(f"{name}: ошибка записи HOME — {msg}", "error")

        win.run_async(work, done, err)

    # ================= параметры =================

    def _set_params_busy(self, busy: bool):
        for b in (self.btn_params_dl, self.btn_params_load, self.btn_params_save,
                  self.btn_params_apply):
            b.setEnabled(not busy)

    def _fill_params_table(self):
        table = self.params_table
        flt = self.edit_filter.text().strip().lower()
        names = sorted(set(self._params_current) | set(self._params_target))
        shown = [n for n in names if not flt or flt in n.lower()]
        self._filling = True
        try:
            table.setRowCount(len(shown))
            for r, name in enumerate(shown):
                cur = self._params_current.get(name)
                tgt = self._params_target.get(name, cur)
                it0 = QTableWidgetItem(name)
                it0.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                it0.setFont(T.mono_font(10, 500))
                it1 = QTableWidgetItem(_fmt_num(cur) if cur is not None else "—")
                it1.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                it1.setFont(T.mono_font(10, 500))
                it1.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                it2 = QTableWidgetItem(_fmt_num(tgt) if tgt is not None else "")
                it2.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsEditable)
                it2.setFont(T.mono_font(10, 600))
                it2.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                changed = cur is not None and tgt is not None and not _close(cur, tgt)
                it2.setForeground(QColor(T.WARN if changed else T.TEXT_1))
                table.setItem(r, 0, it0)
                table.setItem(r, 1, it1)
                table.setItem(r, 2, it2)
        finally:
            self._filling = False
        self._update_params_status()

    def _update_params_status(self):
        n = len(self._params_current)
        changed = len(diff_params(self._params_current, self._params_target)) \
            if self._params_target else 0
        if not self._params_current and not self._params_target:
            text = "Нет данных — нажмите «Скачать» или «Из файла…»"
        else:
            text = f"Параметров: {max(n, len(self._params_target))} · изменено: {changed}"
        self.params_status.setText(text)
        self.params_status.setStyleSheet(
            f"color: {T.WARN if changed else T.TEXT_3}; font-size: 10px; background: transparent;")

    def _on_param_item_changed(self, item: QTableWidgetItem):
        if self._filling or item.column() != 2:
            return
        row = item.row()
        name_item = self.params_table.item(row, 0)
        if name_item is None:
            return
        name = name_item.text()
        txt = item.text().strip().replace(",", ".")
        cur = self._params_current.get(name)
        if txt == "":
            if cur is not None:
                self._params_target[name] = cur
            else:
                self._params_target.pop(name, None)
            self._filling = True
            item.setText(_fmt_num(cur) if cur is not None else "")
            item.setForeground(QColor(T.TEXT_1))
            self._filling = False
            self._update_params_status()
            return
        try:
            val = float(txt)
        except ValueError:
            self._filling = True
            item.setText(_fmt_num(self._params_target.get(name, cur)))
            self._filling = False
            self.params_status.setText(f"«{txt}» — не число; значение не изменено")
            self.params_status.setStyleSheet(
                f"color: {T.DANGER}; font-size: 10px; background: transparent;")
            return
        self._params_target[name] = val
        changed = cur is not None and not _close(cur, val)
        self._filling = True
        item.setForeground(QColor(T.WARN if changed else T.TEXT_1))
        self._filling = False
        self._update_params_status()

    def _params_download(self):
        win = self.win
        name = self._params_drone
        if not name:
            return
        link = win.swarm.get(name)
        if link is None or not link.state.connected:
            msg = f"Дрон «{name}» не на связи — скачать параметры нельзя"
            self.params_status.setText(msg)
            self.params_status.setStyleSheet(
                f"color: {T.DANGER}; font-size: 10px; background: transparent;")
            win.add_log(msg, "warn")
            return
        self._set_error("")
        self._set_params_busy(True)
        self.params_status.setText("Скачивание параметров…")
        win.add_log(f"{name}: запрос списка параметров…", "info")

        def done(params):
            self._set_params_busy(False)
            params = dict(params or {})
            self._params_by_drone[name] = dict(params)
            if self._params_drone == name:
                self._params_current = dict(params)
                self._params_target = dict(params)
                self._fill_params_table()
                self.params_status.setText(
                    f"Скачано параметров: {len(params)} · изменено: 0")
                self.params_status.setStyleSheet(
                    f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
            win.add_log(f"{name}: параметры скачаны ({len(params)})", "ok")
            win.logger.log_event("params_download", text=f"{name}: {len(params)}")
            win.toast(f"Скачано параметров: {len(params)}", "ok", title="Полётник")

        def err(msg):
            self._set_params_busy(False)
            self._params_download_error(msg, name)

        win.run_async(lambda: download_params(link, timeout=20.0), done, err)

    def _params_download_error(self, msg: str, name: str):
        self.params_status.setText(f"Ошибка: {msg}")
        self.params_status.setStyleSheet(
            f"color: {T.DANGER}; font-size: 10px; background: transparent;")
        self._set_error(f"Параметры {name}: {msg}")
        self.win.add_log(f"{name}: не удалось скачать параметры — {msg}", "error")
        self.win.toast(msg, "error", title="Параметры")

    def load_from_param_file(self, path) -> bool:
        """Загружает целевые параметры из файла .param (без диалога)."""
        try:
            params = load_param_file(path)
        except MavParamError as e:
            self._set_error(str(e))
            self.win.toast(str(e), "error", title="Файл параметров")
            return False
        self._set_error("")
        self._params_target = dict(params)
        # если из полётника ещё ничего не скачано — показываем файл как базу
        if not self._params_current:
            self._params_current = {}
        self._fill_params_table()
        self.params_status.setText(
            f"Из файла {Path(path).name}: {len(params)} параметров · "
            f"к записи: {len(diff_params(self._params_current, self._params_target))}")
        self.params_status.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        self.win.add_log(f"Параметры загружены из файла {Path(path).name}: {len(params)}", "info")
        return True

    def save_to_param_file(self, path) -> bool:
        params = self._params_target or self._params_current
        if not params:
            msg = "Нет параметров для сохранения — сначала скачайте их из полётника"
            self._set_error(msg)
            self.win.toast(msg, "warn", title="Файл параметров")
            return False
        name = self._params_drone or "drone"
        try:
            save_param_file(path, params, header=f"Дрон: {name}",
                            )
        except Exception as e:  # noqa: BLE001
            self._set_error(f"Не удалось сохранить файл: {e}")
            return False
        self._set_error("")
        self.win.add_log(f"Параметры сохранены: {path}", "ok")
        self.win.toast(f"Сохранено: {Path(path).name}", "ok", title="Файл параметров")
        return True

    def _params_load_dialog(self):
        PARAMS_DIR.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getOpenFileName(
            self.right, "Загрузить параметры из файла", str(PARAMS_DIR),
            "Параметры (*.param *.txt);;Все файлы (*)")
        if path:
            self.load_from_param_file(path)

    def _params_save_dialog(self):
        PARAMS_DIR.mkdir(parents=True, exist_ok=True)
        name = self._params_drone or "drone"
        path, _ = QFileDialog.getSaveFileName(
            self.right, "Сохранить параметры в файл", str(PARAMS_DIR / f"{name}.param"),
            "Параметры (*.param);;Все файлы (*)")
        if path:
            self.save_to_param_file(path)

    def _params_apply(self):
        win = self.win
        name = self._params_drone
        if not name:
            return
        link = win.swarm.get(name)
        if link is None or not link.state.connected:
            msg = f"Дрон «{name}» не на связи — запись параметров невозможна"
            self._set_error(msg)
            win.add_log(msg, "warn")
            return
        diffs = diff_params(self._params_current, self._params_target)
        if not diffs:
            self.params_status.setText("Нет изменений для записи")
            self.params_status.setStyleSheet(
                f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
            win.add_log(f"{name}: параметры не изменены", "info")
            return
        listing = "\n".join(
            f"{d['name']}: {_fmt_num(d['current']) if d['current'] is not None else '—'} → {_fmt_num(d['target'])}"
            for d in diffs[:10])
        if len(diffs) > 10:
            listing += f"\n… и ещё {len(diffs) - 10}"
        if not win.confirm_action(
                "Запись параметров",
                f"Записать в полётник <b>{html.escape(name)}</b> изменённых параметров: "
                f"<b>{len(diffs)}</b>?",
                ok_text="Записать", detail=listing):
            return
        self._set_error("")
        self._set_params_busy(True)
        self.params_status.setText("Запись параметров…")
        win.add_log(f"{name}: запись {len(diffs)} параметров…", "info")

        def work():
            ok_vals: dict[str, float] = {}
            errors: list[tuple[str, str]] = []
            for d in diffs:
                try:
                    set_param(link, d["name"], float(d["target"]), timeout=2.0, retries=2)
                    ok_vals[d["name"]] = float(d["target"])
                except Exception as e:  # noqa: BLE001
                    errors.append((d["name"], str(e)))
            return ok_vals, errors

        def done(res):
            self._set_params_busy(False)
            ok_vals, errors = res
            if self._params_drone == name:
                for k, v in ok_vals.items():
                    self._params_current[k] = v
                    self._params_target[k] = v
                # не записанные — оставляем в цели как есть
                self._params_by_drone[name] = dict(self._params_current)
                self._fill_params_table()
            if ok_vals:
                win.add_log(f"{name}: записано параметров: {len(ok_vals)}", "ok")
                win.logger.log_event("params_apply",
                                     text=f"{name}: {', '.join(sorted(ok_vals))}")
            for pname, msg in errors:
                win.add_log(f"{name}: параметр {pname} — {msg}", "error")
            if errors:
                self._set_error("\n".join(f"{p}: {m}" for p, m in errors[:4]))
                self._toast(f"Не записано параметров: {len(errors)} из {len(diffs)}", "warn",
                            title="Параметры")
            else:
                self._set_error("")
                self._toast(f"Записано параметров: {len(ok_vals)}", "ok", title="Полётник")

        def err(msg):
            self._set_params_busy(False)
            self._set_error(f"Запись параметров: {msg}")
            win.add_log(f"{name}: ошибка записи параметров — {msg}", "error")

        win.run_async(work, done, err)

    # ================= журнал событий failsafe =================

    def refresh_history(self):
        try:
            events = list(self.win.failsafe.history)
        except Exception:  # noqa: BLE001
            events = []
        if not events:
            self.hist_box.setHtml(
                f"<span style='color:{T.TEXT_3}'>Событий пока нет — правила безопасности "
                "сработают автоматически (низкий заряд, потеря GPS/связи, геозона, EKF).</span>")
            return
        rows = []
        for ev in events[-60:]:
            t = time.strftime("%H:%M:%S", time.localtime(float(ev.get("t", 0))))
            col = _LEVEL_COLOR.get(str(ev.get("level", "info")), T.TEXT_2)
            rule = html.escape(str(ev.get("rule", "")))
            text = html.escape(str(ev.get("text", "")))
            rows.append(
                f"<span style='color:{T.TEXT_4}'>{t}</span> "
                f"<span style='color:{col}; font-weight:600'>{rule}</span> "
                f"<span style='color:{T.TEXT_2}'>{text}</span>")
        self.hist_box.setHtml("<br>".join(rows))
        sb = self.hist_box.verticalScrollBar()
        sb.setValue(sb.maximum())


def alg_amsl(alt: float) -> str:
    return f"AMSL {alt:.0f} м"
