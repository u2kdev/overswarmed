"""
app_menu.py — классическая строка меню (Файл / Вид / Карта / Полёт / Справка).

Строка меню — «узнаваемая» точка входа: все действия приложения собраны в
пять разделов с горячими клавишами. Пункты без галочек и чекбоксов:
состояния-переключатели показываются текстом («Скрыть легенду» /
«Показать легенду»), активный провайдер карты — точкой «•» в подменю.

Меню вызывает публичные методы MainWindow — логика остаётся в окне.
"""

from __future__ import annotations

from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QMenu, QMenuBar

from core.config_store import TILE_PROVIDERS


def _add(menu: QMenu, text: str, slot, shortcut: str | None = None) -> QAction:
    act = QAction(text, menu)
    if shortcut:
        act.setShortcut(QKeySequence(shortcut))
    act.triggered.connect(lambda _checked=False, s=slot: s())
    menu.addAction(act)
    return act


def _separator(menu: QMenu):
    menu.addSeparator()


def build_menu_bar(win) -> QMenuBar:
    bar = QMenuBar(win)
    bar.setNativeMenuBar(False)
    bar.setObjectName("MainMenuBar")

    # ---------- Файл ----------
    m_file = bar.addMenu("&Файл")
    _add(m_file, "Открыть миссию…", win.open_mission, "Ctrl+O")
    _add(m_file, "Сохранить миссию…", win.save_mission, "Ctrl+S")
    _separator(m_file)
    _add(m_file, "Открыть поток…", win.open_flow, "Ctrl+Shift+O")
    _add(m_file, "Сохранить поток…", win.save_flow, "Ctrl+Shift+S")
    _separator(m_file)
    _add(m_file, "Журналы сессий…", win.open_logs)
    _add(m_file, "Настройки приложения…", win.open_settings, "Ctrl+,")
    _separator(m_file)
    _add(m_file, "Выход", win.close, "Ctrl+Q")

    # ---------- Вид ----------
    m_view = bar.addMenu("&Вид")
    _add(m_view, "Центр", lambda: win.tabs.set_current(0), "Ctrl+1")
    _add(m_view, "Миссия", lambda: win.tabs.set_current(1), "Ctrl+2")
    _add(m_view, "Дроны", lambda: win.tabs.set_current(2), "Ctrl+3")
    _add(m_view, "Поток", lambda: win.tabs.set_current(3), "Ctrl+4")
    _separator(m_view)
    act_legend = _add(m_view, "Легенда карты", win.toggle_show_legend)
    act_trails = _add(m_view, "Трассы и маршрут", win.toggle_show_trails)
    act_hints = _add(m_view, "Подсказки", win.toggle_show_hints)
    _separator(m_view)
    _add(m_view, "Центрировать на рое  (F)", lambda: win.map.fit_to_drones())
    act_full = _add(m_view, "Полный экран", win.toggle_fullscreen, "F11")

    def _update_view_menu():
        m = win.map
        act_legend.setText("Скрыть легенду карты" if m.show_legend else "Показать легенду карты")
        act_trails.setText("Скрыть трассы и маршрут" if m.is_show_trails()
                           else "Показать трассы и маршрут")
        act_hints.setText("Скрыть подсказки" if m.show_hints else "Показать подсказки")
        act_full.setText("Выйти из полного экрана" if win.isFullScreen() else "Полный экран")

    m_view.aboutToShow.connect(_update_view_menu)

    # ---------- Карта ----------
    m_map = bar.addMenu("&Карта")
    _add(m_map, "Поставить точку", win.start_add_point, "Ctrl+M")
    _add(m_map, "Добавить квадрат 40×40 м", win.add_square_route)
    _separator(m_map)
    _add(m_map, "Указать HOME станции на карте", win.pick_station_home)
    _separator(m_map)
    _add(m_map, "Центрировать на рое  (F)", lambda: win.map.fit_to_drones())
    _add(m_map, "Приблизить", lambda: win.map.set_zoom(win.map.zoom + 1), "Ctrl+=")
    _add(m_map, "Отдалить", lambda: win.map.set_zoom(win.map.zoom - 1), "Ctrl+-")
    _separator(m_map)

    m_prov = m_map.addMenu("Провайдер карты")
    prov_actions: list[tuple[str, QAction]] = []
    for prov in TILE_PROVIDERS:
        a = _add(m_prov, prov, lambda p=prov: win.set_map_provider(p))
        prov_actions.append((prov, a))

    def _update_prov_menu():
        cur = win.map.provider_name
        for prov, a in prov_actions:
            a.setText(("• " if prov == cur else "   ") + prov)

    m_prov.aboutToShow.connect(_update_prov_menu)

    # ---------- Полёт ----------
    m_fly = bar.addMenu("&Полёт")
    _add(m_fly, "Подключить дронов", lambda: win.ops_page._connect(force=False), "Ctrl+L")
    _add(m_fly, "Переподключить", lambda: win.ops_page._connect(force=True))
    _separator(m_fly)
    _add(m_fly, "Arm выбранному", win.ops_page.cmd_arm)
    _add(m_fly, "Disarm выбранного", win.ops_page.cmd_disarm)
    _add(m_fly, "Взлёт", win.ops_page.cmd_takeoff)
    _add(m_fly, "LOITER", win.ops_page.cmd_loiter)
    _add(m_fly, "RTL", win.ops_page.cmd_rtl)
    _add(m_fly, "Посадка", win.ops_page.cmd_land)
    _separator(m_fly)
    _add(m_fly, "Остановить поведение", lambda: win.ops_page.stop_behavior())
    _add(m_fly, "Остановить миссию", lambda: win.mission_page._stop_runner())
    _add(m_fly, "Остановить поток", lambda: win.flow_page._stop())
    _separator(m_fly)
    _add(m_fly, "E-STOP…", win.on_estop)

    # ---------- Справка ----------
    m_help = bar.addMenu("С&правка")
    _add(m_help, "Как пользоваться станцией", win.open_help, "F1")
    _add(m_help, "Горячие клавиши", win.open_shortcuts)
    _separator(m_help)
    _add(m_help, "О программе", win.open_about)

    return bar
