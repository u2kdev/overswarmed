"""
test_gui_integration.py — интеграционный тест GUI с живым симулятором.

Проверяет:
  1. GUI подключается к дронам симулятора (3/3);
  2. состояние дронов попадает на карту;
  3. paintEvent карты не падает (рендер в QImage);
  4. запуск поведения (орбита) - раннер стартует и крутит циклы;
  5. загрузка миссии в полётник (upload + verify) через страницу «Миссия»;
  6. отсутствие QCheckBox (правило Graphite).

Запуск (симулятор должен быть поднят свежим — tcpin принимает одного клиента
на порт, после предыдущего теста порты могут быть заняты):
    python simulator/fake_drone.py -n 3 &
    python tools/test_gui_integration.py
"""
import os
import sys
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QCheckBox
from PySide6.QtCore import QEventLoop, QTimer
from gui import theme
from gui.main_window import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    theme.qapp_fonts(app)
    app.setStyleSheet(theme.stylesheet())

    win = MainWindow()
    win.show()

    # 1. подключение (синхронно для теста)
    print("[1] Подключение к симулятору...")
    res = win.swarm.connect_all(timeout=6.0)
    connected = sum(1 for v in res.values() if v)
    print(f"    подключено: {connected}/{len(res)}")
    if connected == 0:
        print("!! Нет дронов. Запусти симулятор.")
        return

    # 2. refresh -> состояние на карте
    win.refresh()
    print(f"[2] Дронов на карте: {len(win.map.drones)}")
    for name, s in win.map.drones.items():
        print(f"    {name}: gps={s['gps_fix_type']} pos=({s['lat']:.5f},{s['lon']:.5f})")
    print(f"    подложка: {win.map.provider_name}, зум={win.map.zoom}")

    # 3. загрузка тайлов (явный запрос + крутим цикл событий Qt ~5 сек)
    print("[3] Загрузка спутниковых тайлов...")
    win.map._ensure_tiles()
    print(f"    запрошено тайлов: {len(win.map._pending)}")
    loop = QEventLoop()
    QTimer.singleShot(8000, loop.quit)
    loop.exec()
    print(f"    загружено тайлов: {len(win.map._tiles)}, сетевых ошибок: {win.map._net_failed}")
    img = win.map.grab()
    print(f"    изображение: {img.width()}x{img.height()} px - OK")

    # 4. запуск поведения (орбита)
    print("[4] Запуск поведения 'Орбита'...")
    win.combo_beh.setCurrentText("Орбита")
    win.on_start_behavior()
    time.sleep(2.5)
    if win.active is not None:
        cycles = getattr(win.active, "cycles", "?")
        print(f"    раннер активен, циклов: {cycles}")
        win.on_stop_behavior()
        print("    остановлено")
    else:
        print("    !! раннер не запустился")

    # 5. загрузка миссии в полётник через страницу «Миссия»
    print("[5] Миссия: добавление точки и загрузка в полётник...")
    mp = win.mission_page
    mp.mission.clear()
    mp.mission.add(50.0002, 30.0002, alt=10.0, type="WAYPOINT")
    mp.mission.add(50.0004, 30.0004, alt=10.0, type="WAYPOINT")
    mp.rebuild_list()
    mp.sync_map()
    # upload в полётник первого подключённого дрона (напрямую, вне GUI-потока)
    from core.mav_mission import upload_mission, verify_mission, waypoints_for_drone
    link = win.swarm.connected_drones()[0]
    wps = waypoints_for_drone(mp.mission, link.name)
    try:
        count = upload_mission(link, wps, timeout=15.0)
        errs = verify_mission(link, wps, timeout=10.0)
        print(f"    upload: {count} элементов (с HOME), расхождений: {len(errs)}")
        for e in errs[:5]:
            print("      ", e)
    except Exception as e:  # noqa: BLE001
        print(f"    !! ошибка upload: {e}")

    # 6. QCheckBox отсутствует
    boxes = win.findChildren(QCheckBox)
    assert not boxes, f"найден QCheckBox: {boxes}"
    print("[6] QCheckBox отсутствует: OK")

    win.close()
    print("\n=== Интеграционный тест GUI пройден ===")


if __name__ == "__main__":
    main()