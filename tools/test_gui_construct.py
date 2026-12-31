"""
test_gui_construct.py — проверка, что GUI конструируется без падений
(offscreen-режим, без реального дисплея).

Проверяет:
  • конструктор MainWindow и все вкладки;
  • refresh на пустом рое;
  • ре-экспорт square_route;
  • комбобокс поведений (новые тексты);
  • отсутствие QCheckBox anywhere (правило Graphite: только сегменты/чипы).

Запуск:
    python tools/test_gui_construct.py
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # без дисплея

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QCheckBox
from gui import theme
from gui.main_window import MainWindow, square_route
from gui.settings_dialog import AppSettingsDialog
from core.app_settings import app_defaults, load_app_settings


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    theme.qapp_fonts(app)
    app.setStyleSheet(theme.stylesheet())

    win = MainWindow()
    win.show()

    # refresh на пустом рое (не подключены) - не должен падать
    win.refresh()
    print("refresh (пустой рой): OK")

    # square_route ре-экспортируется из gui.main_window
    route = square_route(50.0, 30.0, 20.0)
    assert len(route) == 4, route
    print("square_route:", [(round(a, 5), round(b, 5)) for a, b in route])

    # все вкладки переключаются без падений
    for i in range(4):
        win.tabs.set_current(i)
    print("переключение вкладок (4): OK")

    # выбор поведений в комбобоксе (новые тексты) - без запуска (дронов нет)
    for text in ["Орбита", "Стаи (boids)", "Формация: клин", "Периметр (квадрат)"]:
        win.combo_beh.setCurrentText(text)
    print("выбор поведений в комбобоксе: OK")

    # ---- меню, настройки приложения, карта ----
    titles = [a.text().replace("&", "") for a in win.menu_bar.actions()]
    assert titles == ["Файл", "Вид", "Карта", "Полёт", "Справка"], titles
    print("меню (5 разделов):", ", ".join(titles))

    shortcuts = set()
    for act in win.menu_bar.actions():
        m = act.menu()
        if m is None:
            continue
        for a in m.actions():
            if a.shortcut().toString():
                shortcuts.add(a.shortcut().toString())
            sub = a.menu()
            if sub is not None:
                for sa in sub.actions():
                    if sa.shortcut().toString():
                        shortcuts.add(sa.shortcut().toString())
    need = {"Ctrl+O", "Ctrl+S", "Ctrl+,", "Ctrl+Q", "Ctrl+1", "Ctrl+2", "Ctrl+3",
            "Ctrl+4", "Ctrl+M", "Ctrl+L", "F1", "F11"}
    missing = need - shortcuts
    assert not missing, f"нет горячих клавиш: {sorted(missing)} (есть {sorted(shortcuts)})"
    print("горячие клавиши меню:", len(shortcuts), "шт.")

    assert win.btn_settings is not None and win.btn_help is not None
    assert win.map.btn_add_point.text() == "Поставить точку"
    print("кнопки настроек/справки и «Поставить точку»: OK")

    # постановка точки с карты из любой вкладки (режим выбора места)
    win.tabs.set_current(0)
    n_before = len(win.mission.waypoints)
    win.start_add_point()
    assert win.map.pick_mode is True
    win._cancel_pick()
    assert win.map.pick_mode is False
    win.start_add_point()
    win._on_map_clicked(50.01, 30.02)
    assert win.tabs.current() == 1, win.tabs.current()
    assert len(win.mission.waypoints) == n_before + 1
    wp = win.mission.waypoints[-1]
    assert abs(wp.lat - 50.01) < 1e-6 and abs(wp.lon - 30.02) < 1e-6
    assert win.mission_page.selected_id == wp.id
    print("постановка точки на карте → вкладка «Миссия»: OK")

    # настройки приложения: сохранение в отдельный файл и применение
    with tempfile.TemporaryDirectory() as td:
        win.settings_path = Path(td) / "app.yaml"
        cfg = app_defaults()
        cfg["map"]["show_legend"] = False
        cfg["ui"]["start_tab"] = "mission"
        win.apply_app_settings(cfg)
        assert win.map.show_legend is False
        saved = load_app_settings(win.settings_path)
        assert saved["map"]["show_legend"] is False
        assert saved["ui"]["start_tab"] == "mission"
        win.toggle_show_legend()
        assert win.map.show_legend is True
        assert load_app_settings(win.settings_path)["map"]["show_legend"] is True

        dlg = AppSettingsDialog(win, win.app_settings)
        vals = dlg.values()
        assert vals["ui"]["start_tab"] == "mission"
        assert vals["map"]["show_legend"] is True
        assert not dlg.findChildren(QCheckBox)
        dlg.close()
        dlg.deleteLater()
    print("настройки приложения (диалог + сохранение): OK")

    # правило Graphite: ни одного QCheckBox в дереве виджетов
    boxes = win.findChildren(QCheckBox)
    assert not boxes, f"найден QCheckBox: {boxes}"
    print("QCheckBox отсутствует: OK")

    win.close()
    print("\n=== GUI конструируется корректно ===")


if __name__ == "__main__":
    main()