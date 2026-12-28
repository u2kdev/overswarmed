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
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # без дисплея

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QCheckBox
from gui import theme
from gui.main_window import MainWindow, square_route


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

    # правило Graphite: ни одного QCheckBox в дереве виджетов
    boxes = win.findChildren(QCheckBox)
    assert not boxes, f"найден QCheckBox: {boxes}"
    print("QCheckBox отсутствует: OK")

    win.close()
    print("\n=== GUI конструируется корректно ===")


if __name__ == "__main__":
    main()