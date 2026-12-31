"""
_screenshot.py — рендер GUI в PNG для визуальной проверки (платформа windows).

ВАЖНО: не используем offscreen — там нет системных шрифтов и кириллица
превращается в «тофу». Рендерим реальной платформой (windows), 1440×900.

Снимает все вкладки и ключевые состояния в screenshots/:
  01_center_empty      — «Центр», до подключения
  02_center_connected  — «Центр», 3 дрона на карте + док
  03_mission           — «Миссия», квадратный маршрут + инспектор
  04_setup_station     — «Дроны», Станция (HOME, безопасность)
  05_setup_drone       — «Дроны», профиль дрона
  06_flow              — «Поток», демо-граф
  07_estop_dialog      — диалог E-STOP
  08_confirm_dialog    — диалог подтверждения
  09_settings_dialog   — «Настройки приложения»
  10_help_dialog       — «Как пользоваться станцией»
  11_map_add_point     — режим постановки точки на карте
  12_logs_dialog       — «Журналы сессий» (сводка и экспорт событий)

Запуск (симулятор приветствуется, но не обязателен):
    python simulator/fake_drone.py -n 3 &
    python tools/_screenshot.py
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

# НЕ ставим QT_QPA_PLATFORM=offscreen — нужен реальный рендер с системными шрифтами.
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QLabel
from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtGui import QColor

from gui import theme
from gui import dialogs
from gui.main_window import MainWindow
from gui.widgets import Segmented, make_button

SHOT_DIR = ROOT / "screenshots"
SHOT_DIR.mkdir(parents=True, exist_ok=True)

app = QApplication(sys.argv)
app.setStyle("Fusion")
theme.qapp_fonts(app)
app.setStyleSheet(theme.stylesheet())

win = MainWindow()
win.resize(1440, 900)
win.show()


def pump(ms: int):
    """Прокрутить цикл событий Qt в течение ms мс (даём тайлам/потокам отработать)."""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def shot(name: str, widget: QWidget | None = None):
    w = widget if widget is not None else win
    # даём кадру устояться
    pump(120)
    pix = w.grab()
    path = SHOT_DIR / f"{name}.png"
    pix.save(str(path))
    print(f"  saved {path.name}  ({pix.width()}x{pix.height()})", flush=True)


def activate(index: int):
    win.tabs.set_current(index)
    pump(200)


print("platform:", app.platformName(), flush=True)

# ---------- 01: Центр, до подключения ----------
print("[01] Центр (пустой рой)...", flush=True)
activate(0)
pump(600)
shot("01_center_empty")

# ---------- подключение к симулятору ----------
print("подключаюсь к симулятору...", flush=True)
try:
    res = win.swarm.connect_all(timeout=6.0)
    print("  подключено:", sum(1 for v in res.values() if v), "/", len(res), flush=True)
except Exception as e:  # noqa: BLE001
    print("  симулятор недоступен:", e, flush=True)

# даём загрузить тайлы и телеметрии
pump(6000)
win.refresh()

# ---------- 02: Центр, подключено ----------
print("[02] Центр (подключено)...", flush=True)
activate(0)
pump(800)
shot("02_center_connected")

# ---------- 03: Миссия ----------
print("[03] Миссия (квадрат)...", flush=True)
mp = win.mission_page
mp.mission.clear()
# квадрат вокруг HOME станции
st = win.cfg.get("station", {})
mp.mission.add_square(float(st.get("home_lat", 50.0)), float(st.get("home_lon", 30.0)),
                      half_m=25.0, alt=12.0)
mp.rebuild_list()
mp.sync_map()
mp.select(mp.mission.waypoints[1].id if len(mp.mission.waypoints) > 1 else None)
activate(1)
win.map.fit_to_waypoints()
pump(400)
shot("03_mission")

# ---------- 04: Дроны — Станция ----------
print("[04] Дроны (Станция)...", flush=True)
sp = win.setup_page
sp.select_entity("station", None)
activate(2)
pump(300)
shot("04_setup_station")

# ---------- 05: Дроны — профиль ----------
print("[05] Дроны (профиль)...", flush=True)
if sp.draft.get("drones"):
    sp.select_entity("drone", 0)
    pump(300)
shot("05_setup_drone")

# ---------- 06: Поток ----------
print("[06] Поток (демо-граф)...", flush=True)
activate(3)
pump(500)
win.flow_page._fit_once()
pump(300)
shot("06_flow")

# ---------- 07: диалог E-STOP ----------
print("[07] Диалог E-STOP...", flush=True)
try:
    dlg = dialogs._BaseDialog(win, "Аварийный стоп — E-STOP", width=460,
                              accent=theme.DANGER)
    dlg.set_text(
        "Будет отменён активный сценарий (миссия, поток или поведение).<br>"
        "Выберите действие для <b>всех подключённых дронов</b>:", "")
    seg = Segmented([("loiter", "LOITER"), ("rtl", "RTL"), ("land", "LAND")],
                    value="loiter")
    dlg.extra.addWidget(seg)
    cancel = make_button("Отмена", kind="secondary")
    ok = make_button("Далее", kind="danger", icon="alert")
    cancel.clicked.connect(dlg.reject)
    ok.clicked.connect(dlg.accept)
    dlg.footer.addWidget(cancel)
    dlg.footer.addWidget(ok)
    dlg.adjustSize()
    dlg.show()
    pump(300)
    shot("07_estop_dialog", dlg)
    dlg.close()
    dlg.deleteLater()
except Exception as e:  # noqa: BLE001
    print("  диалог E-STOP не снят:", e, flush=True)

# ---------- 08: диалог подтверждения ----------
print("[08] Диалог подтверждения...", flush=True)
try:
    dlg = dialogs._BaseDialog(win, "Выполнение миссии", width=440, accent=theme.ACCENT)
    dlg.set_text("Запустить задание <b>Квадрат 50 м</b> в режиме <b>GUIDED</b>?",
                 "Дроны на земле будут автоматически вооружены и взлетены.")
    cancel = make_button("Отмена", kind="secondary")
    ok = make_button("Выполнить", kind="primary", icon="play")
    cancel.clicked.connect(dlg.reject)
    ok.clicked.connect(dlg.accept)
    dlg.footer.addWidget(cancel)
    dlg.footer.addWidget(ok)
    dlg.adjustSize()
    dlg.show()
    pump(300)
    shot("08_confirm_dialog", dlg)
    dlg.close()
    dlg.deleteLater()
except Exception as e:  # noqa: BLE001
    print("  диалог подтверждения не снят:", e, flush=True)

# ---------- 09: настройки приложения ----------
print("[09] Настройки приложения...", flush=True)
try:
    from gui.settings_dialog import AppSettingsDialog
    dlg = AppSettingsDialog(win, win.app_settings)
    dlg.show()
    pump(300)
    shot("09_settings_dialog", dlg)
    dlg.close()
    dlg.deleteLater()
except Exception as e:  # noqa: BLE001
    print("  диалог настроек не снят:", e, flush=True)

# ---------- 10: справка «Как пользоваться» ----------
print("[10] Справка...", flush=True)
try:
    from gui import help_dialog
    dlg = help_dialog.make_quick_start(win)
    dlg.show()
    pump(300)
    shot("10_help_dialog", dlg)
    dlg.close()
    dlg.deleteLater()
except Exception as e:  # noqa: BLE001
    print("  диалог справки не снят:", e, flush=True)

# ---------- 11: постановка точки на карте ----------
print("[11] Режим постановки точки...", flush=True)
activate(0)
try:
    win.start_add_point()
    pump(300)
    shot("11_map_add_point")
    win._cancel_pick()
except Exception as e:  # noqa: BLE001
    print("  режим точки не снят:", e, flush=True)

# ---------- 12: журналы сессий ----------
print("[12] Журналы сессий...", flush=True)
try:
    from gui.logs_dialog import LogsDialog
    dlg = LogsDialog(win, ROOT / "logs")
    dlg.show()
    pump(300)
    shot("12_logs_dialog", dlg)
    dlg.close()
    dlg.deleteLater()
except Exception as e:  # noqa: BLE001
    print("  диалог журналов не снят:", e, flush=True)

win.close()
print("\n=== Скриншоты сохранены в", SHOT_DIR, "===", flush=True)