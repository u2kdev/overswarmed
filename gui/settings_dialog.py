"""
settings_dialog.py — «Настройки приложения» (личные предпочтения оператора).

Модальная карточка Graphite: группы «Интерфейс», «Карта», «Связь и запись».
Без чекбоксов — только Segmented (Вкл/Выкл, вкладки). Настройки хранятся в
config/app.yaml (core/app_settings.py) и не влияют на безопасность полётов —
параметры безопасности живут на вкладке «Дроны».
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QScrollArea, QFrame,
)

from gui import theme as T
from gui.dialogs import _BaseDialog
from gui.panels import Card
from gui.widgets import Segmented, make_button, SectionHeader
from core.app_settings import app_defaults, normalize_app_settings


_ON = [("1", "Вкл"), ("0", "Выкл")]


def _row(title: str, subtitle: str, widget: QWidget, parent: QWidget | None = None) -> QWidget:
    w = QWidget(parent)
    w.setObjectName("Transparent")
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(12)
    col = QVBoxLayout()
    col.setContentsMargins(0, 0, 0, 0)
    col.setSpacing(1)
    t = QLabel(title)
    t.setStyleSheet(f"color: {T.TEXT_1}; font-size: 12px; font-weight: 500; background: transparent;")
    col.addWidget(t)
    if subtitle:
        s = QLabel(subtitle)
        s.setWordWrap(True)
        s.setStyleSheet(f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        col.addWidget(s)
    h.addLayout(col, 1)
    h.addWidget(widget, 0, Qt.AlignVCenter)
    return w


class AppSettingsDialog(_BaseDialog):
    """Диалог настроек приложения. Результат — values() после Accepted."""

    def __init__(self, parent, settings: dict | None = None):
        super().__init__(parent, "Настройки приложения", width=560, accent=T.ACCENT)
        self.set_text(
            "Личные предпочтения интерфейса, карты и запуска. "
            "Конфигурация дронов и безопасность — на вкладке «Дроны».")
        self._seg: dict[str, Segmented] = {}

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFixedHeight(440)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        content = QWidget()
        content.setObjectName("Transparent")
        lay = QVBoxLayout(content)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(10)
        scroll.setWidget(content)
        self.extra.addWidget(scroll)

        # --- Интерфейс ---
        ui = Card(margins=(12, 10, 12, 10), spacing=8)
        ui.add(SectionHeader("Интерфейс", "при запуске"))
        self._add_seg(ui, "ui.start_tab", "Стартовая вкладка",
                      "Что открывается при запуске станции",
                      [("map", "Центр"), ("mission", "Миссия"),
                       ("drone", "Дроны"), ("flow", "Поток")], row=True)
        self._add_bool(ui, "ui.show_hints", "Подсказки",
                       "Обучающие плашки на карте и в пустом списке дронов")
        self._add_bool(ui, "ui.toasts", "Всплывающие уведомления",
                       "Короткие сообщения в правом верхнем углу (журнал не отключается)")
        self._add_bool(ui, "ui.confirm_exit", "Подтверждать выход",
                       "Спрашивать, если при закрытии выполняется сценарий")
        lay.addWidget(ui)

        # --- Карта ---
        mp = Card(margins=(12, 10, 12, 10), spacing=8)
        mp.add(SectionHeader("Карта", "спутниковая подложка"))
        self._add_bool(mp, "map.show_legend", "Легенда карты",
                       "Плашка с расшифровкой значков в правом нижнем углу")
        self._add_bool(mp, "map.show_trails", "Трассы и маршрут",
                       "Следы дронов, линия маршрута и пины точек")
        self._add_bool(mp, "map.auto_fit", "Авто-центрирование",
                       "Подгонять масштаб под рой при первом появлении на карте")
        lay.addWidget(mp)

        # --- Связь и запись ---
        cn = Card(margins=(12, 10, 12, 10), spacing=8)
        cn.add(SectionHeader("Связь и запись", "при запуске"))
        self._add_bool(cn, "connection.autoconnect", "Автоподключение",
                       "Подключаться ко всем дронам из конфигурации сразу после запуска")
        self._add_bool(cn, "connection.auto_record", "Автозапись телеметрии",
                       "Начинать запись сессии в logs/ при запуске станции")
        lay.addWidget(cn)
        lay.addStretch(1)

        # --- нижняя строка ---
        reset = make_button("Сбросить", icon="refresh", kind="ghost", small=True,
                            tooltip="Вернуть значения по умолчанию (сохранятся после «Сохранить»)")
        reset.clicked.connect(self._reset)
        cancel = make_button("Отмена", kind="secondary")
        save = make_button("Сохранить", icon="check", kind="primary")
        cancel.clicked.connect(self.reject)
        save.clicked.connect(self.accept)
        save.setDefault(True)
        self.footer.addWidget(reset)
        self.footer.addStretch(1)
        self.footer.addWidget(cancel)
        self.footer.addWidget(save)

        self._load(normalize_app_settings(settings if isinstance(settings, dict) else {}))
        self.adjustSize()

    # ---------- построение строк ----------

    def _add_bool(self, card: Card, key: str, title: str, subtitle: str):
        seg = Segmented(_ON)
        self._seg[key] = seg
        card.add(_row(title, subtitle, seg))

    def _add_seg(self, card: Card, key: str, title: str, subtitle: str,
                 items, row: bool = True):
        seg = Segmented(items)
        self._seg[key] = seg
        card.add(_row(title, subtitle, seg))

    # ---------- значения ----------

    def _load(self, settings: dict):
        for key, seg in self._seg.items():
            section, name = key.split(".", 1)
            val = settings.get(section, {}).get(name)
            if key == "ui.start_tab":
                seg.set_value(str(val or "map"))
            else:
                seg.set_value("1" if val else "0")

    def _reset(self):
        self._load(app_defaults())

    def values(self) -> dict:
        out = app_defaults()
        for key, seg in self._seg.items():
            section, name = key.split(".", 1)
            raw = seg.value()
            if isinstance(out[section][name], bool):
                out[section][name] = raw == "1"
            else:
                out[section][name] = raw
        return normalize_app_settings(out)
