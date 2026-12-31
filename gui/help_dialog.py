"""
help_dialog.py — «Справка»: быстрый старт, горячие клавиши, о программе.

Модальные карточки Graphite на основе dialogs._BaseDialog (без системных
QMessageBox). Текст — Rich Text в прокручиваемой области.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QLabel, QScrollArea, QWidget, QVBoxLayout, QFrame,
)

from gui import theme as T
from gui.dialogs import _BaseDialog
from gui.widgets import make_button
from version import APP_VERSION, APP_REPO, APP_TITLE

MONO = "'JetBrains Mono'"


def _content(html_blocks: list[tuple[str, str]]) -> QScrollArea:
    """Прокручиваемая область: [(заголовок, html), ...]."""
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
    content = QWidget()
    content.setObjectName("Transparent")
    lay = QVBoxLayout(content)
    lay.setContentsMargins(0, 0, 6, 0)
    lay.setSpacing(4)
    for title, html in html_blocks:
        if title:
            t = QLabel(title)
            t.setStyleSheet(
                f"color: {T.TEXT_1}; font-size: 13px; font-weight: 600;"
                f" background: transparent; padding-top: 8px;")
            lay.addWidget(t)
        b = QLabel(html)
        b.setTextFormat(Qt.RichText)
        b.setWordWrap(True)
        b.setTextInteractionFlags(Qt.TextSelectableByMouse)
        b.setStyleSheet(
            f"color: {T.TEXT_2}; font-size: 12px; background: transparent;")
        lay.addWidget(b)
    lay.addStretch(1)
    scroll.setWidget(content)
    return scroll


def _bullets(items: list[str]) -> str:
    return "<ul style='margin:0; padding-left:18px;'>" + "".join(
        f"<li style='margin-bottom:3px;'>{it}</li>" for it in items) + "</ul>"


def _keys(rows: list[tuple[str, str]]) -> str:
    cells = "".join(
        f"<tr><td style='padding:2px 14px 2px 0; font-family:{MONO};"
        f" font-size:11px; color:{T.TEXT_1}; white-space:nowrap;'>{k}</td>"
        f"<td style='padding:2px 0; color:{T.TEXT_2};'>{v}</td></tr>"
        for k, v in rows)
    return f"<table cellspacing='0' cellpadding='0'>{cells}</table>"


def _keycap(text: str) -> str:
    return (f"<span style='font-family:{MONO}; font-size:11px; color:{T.TEXT_1};'>"
            f"{text}</span>")


_QUICK_START: list[tuple[str, str]] = [
    ("С чего начать", _bullets([
        "Вкладка <b>«Дроны»</b> → выберите станцию или дрон, проверьте подключения "
        "и нажмите «Сохранить и применить».",
        "Вкладка <b>«Центр»</b> → нажмите <b>«Подключить»</b>. Дроны появятся на карте "
        "и в списке слева (подключение можно включить автоматически в настройках).",
        "Кликните дрон на карте или в списке — справа откроется его телеметрия "
        "и быстрые команды.",
        "Дальше: <b>Arm</b> → <b>«Взлёт»</b> → миссия, поток или поведение.",
    ])),
    ("Как поставить точку на карте", _bullets([
        f"Кнопка {_keycap('Поставить точку')} в левом верхнем углу карты — затем клик "
        "по нужному месту. Работает с любой вкладки; горячая клавиша "
        f"{_keycap('Ctrl+M')}.",
        f"<b>Правая кнопка мыши</b> по карте → «Поставить точку здесь».",
        "На вкладке <b>«Миссия»</b> достаточно клика по пустому месту карты. "
        f"Клик по существующему пину выбирает точку; {_keycap('Esc')} отменяет режим.",
        "Точка сразу появляется в списке слева, её параметры (название, тип, высота, "
        "привязка к дронам) редактируются в инспекторе справа.",
    ])),
    ("Управление картой", _bullets([
        "Колесо мыши — масштаб к курсору; перетаскивание — сдвиг карты.",
        f"{_keycap('F')} или кнопка «Показать весь рой» справа — центрировать на дронах.",
        "Кнопки справа: приблизить, отдалить, центрировать, слои (трассы и маршрут).",
        "Правая кнопка мыши по карте — меню: поставить точку, центрировать, "
        "скопировать координаты, настройки.",
        "Координаты курсора и масштаб — в плашке слева внизу; правый клик копирует "
        "координаты в буфер.",
    ])),
    ("Сценарии и безопасность", _bullets([
        "Одновременно выполняется <b>один</b> сценарий: миссия (GUIDED/AUTO), поток "
        "или поведение. Запуск нового останавливает предыдущий.",
        "Дроны на земле автоматически вооружаются и взлетают перед миссией, потоком "
        "или поведением.",
        "<b>Failsafe</b> (заряд, связь, GPS, геозона) и <b>E-STOP</b> отменяют "
        "активный сценарий; автоматика сама не возобновляется — перезапуск вручную.",
        "<b>E-STOP</b> (красная кнопка справа вверху) — выбор действия LOITER / RTL / "
        "LAND и подтверждение для всех подключённых дронов.",
    ])),
    ("Что где лежит", _bullets([
        "<b>Центр</b> — карта, карточки дронов, телеметрия, быстрые команды, поведение.",
        "<b>Миссия</b> — точки маршрута, инспектор, «В полётник» / «Из полётника», "
        "выполнение GUIDED/AUTO, распределение точек по дронам.",
        "<b>Дроны</b> — станция (HOME, тайлы, значения по умолчанию), безопасность, "
        "профили дронов, параметры полётника.",
        "<b>Поток</b> — визуальный граф: флот → взлёт → полёт к точке → поведение → RTL.",
    ])),
]


_SHORTCUTS: list[tuple[str, str]] = [
    ("Ctrl+1 … Ctrl+4", "Вкладки: Центр, Миссия, Дроны, Поток"),
    ("Ctrl+M", "Поставить точку на карте"),
    ("Ctrl+L", "Подключить дронов"),
    ("Ctrl+O / Ctrl+S", "Открыть / сохранить миссию"),
    ("Ctrl+,", "Настройки приложения"),
    ("F1", "Эта справка"),
    ("F11", "Полноэкранный режим"),
    ("Esc", "Отменить выбор на карте"),
    ("F", "Центрировать карту на рое (когда карта в фокусе)"),
    ("Delete", "Удалить выбранный узел потока"),
]


def make_quick_start(parent) -> _BaseDialog:
    dlg = _BaseDialog(parent, "Как пользоваться станцией", width=600, accent=T.ACCENT)
    dlg.set_text("Краткое руководство: карта, миссии, поток, безопасность.")
    sc = _content(_QUICK_START)
    sc.setFixedHeight(500)
    dlg.extra.addWidget(sc)
    ok = make_button("Понятно", icon="check", kind="primary")
    ok.clicked.connect(dlg.accept)
    ok.setDefault(True)
    dlg.footer.addWidget(ok)
    dlg.adjustSize()
    return dlg


def make_shortcuts(parent) -> _BaseDialog:
    dlg = _BaseDialog(parent, "Горячие клавиши", width=520, accent=T.ACCENT)
    dlg.set_text("Управление с клавиатуры работает из любого места окна.")
    many = _content([("", _keys(_SHORTCUTS))])
    many.setFixedHeight(320)
    dlg.extra.addWidget(many)
    ok = make_button("Закрыть", kind="primary")
    ok.clicked.connect(dlg.accept)
    ok.setDefault(True)
    dlg.footer.addWidget(ok)
    dlg.adjustSize()
    return dlg


def make_about(parent) -> _BaseDialog:
    dlg = _BaseDialog(parent, "О программе", width=500, accent=T.ACCENT)
    dlg.set_text(f"<b>SWARM · Наземная станция</b> — версия <b>{APP_VERSION}</b>")
    blocks = [
        ("", f"<div style='color:{T.TEXT_2};'>"
             "Наземная станция для роя из 2–5 дронов ArduPilot "
             "(SpeedyBee F405 v3 + u-blox M10, ручной канал SIYI MK32, "
             "координация SiK 915 МГц).</div>"),
        ("", f"<div style='color:{T.TEXT_3}; font-size:11px; margin-top:6px;'>"
             "Проверяется в симуляторе MAVLink (<span style=\"font-family:"
             f"{MONO};\">simulator/fake_drone.py</span>). Интерфейс Graphite: "
             "PySide6, Inter + JetBrains Mono.</div>"),
        ("", f"<div style='color:{T.TEXT_2}; margin-top:8px;'>"
             f"Репозиторий: <span style=\"font-family:{MONO}; font-size:11px; "
             f"color:{T.ACCENT};\">{APP_REPO}</span><br>"
             "Лицензия: MIT</div>"),
    ]
    sc = _content(blocks)
    sc.setFixedHeight(190)
    dlg.extra.addWidget(sc)
    ok = make_button("Закрыть", kind="primary")
    ok.clicked.connect(dlg.accept)
    ok.setDefault(True)
    dlg.footer.addWidget(ok)
    dlg.adjustSize()
    return dlg


def show_quick_start(parent):
    make_quick_start(parent).exec()


def show_shortcuts(parent):
    make_shortcuts(parent).exec()


def show_about(parent):
    make_about(parent).exec()
