"""
test_formation_flight.py — демо удержания формации и её смены на лету.

Фазы:
  A. "клин" + лидер летит по маршруту  -> стабильное ведение (малое отклонение)
  B. смена на "круг"                   -> перестроение роя вокруг лидера
  C. RTL                               -> возврат

Запуск (симулятор должен быть поднят):
    python simulator/fake_drone.py -n 3 &
    python tools/test_formation_flight.py
"""

from __future__ import annotations

import time
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import SwarmManager
from core.swarm_controller import SwarmController


def show(swarm, ctrl, label: str):
    """Печатает позиции дронов + качество формации (среднее отклонение)."""
    print(f"\n--- {label} ---")
    for name, s in swarm.all_states().items():
        role = "ЛИДЕР " if (ctrl and name == ctrl.leader_name) else "ведомый"
        print(f"  {name} [{role}]: alt={s['alt_m']:.1f}м "
              f"pos=({s['lat']:.6f},{s['lon']:.6f})")
    if ctrl:
        st = ctrl.get_status()
        devs = list(st["deviation_m"].values())
        avg = sum(devs) / len(devs) if devs else 0.0
        print(f"  формация='{st['formation']}' циклов={st['cycles']} "
              f"отклонения(м)={st['deviation_m']} средн={avg:.2f}м")


def observe(swarm, ctrl, seconds: int, label: str, step: int = 2):
    """Наблюдение N секунд с печатью состояния каждые step секунд."""
    for t in range(0, seconds, step):
        time.sleep(step)
        show(swarm, ctrl, f"{label}, t={t+step}с")


def main():
    config = yaml.safe_load(open(ROOT / "config" / "swarm.yaml", encoding="utf-8"))
    swarm = SwarmManager(config)

    print("Подключение...")
    results = swarm.connect_all(timeout=6.0)
    for name, ok in results.items():
        print(f"  {name}: {'OK' if ok else 'НЕТ СВЯЗИ'}")
    if not swarm.connected_drones():
        print("!! Нет дронов. Запусти: python simulator/fake_drone.py -n 3")
        return

    names = [l.name for l in swarm.connected_drones()]
    leader_name = names[0]
    print(f"\nЛидер: {leader_name}, ведомые: {names[1:]}")
    leader = swarm.get(leader_name)

    # === Взлёт ===
    print("\n[ВЗЛЁТ] GUIDED + arm + взлёт на 10 м...")
    swarm.set_mode_all("GUIDED")
    time.sleep(0.5)
    swarm.arm_all()
    time.sleep(0.5)
    swarm.takeoff_all(10.0)
    print("   набор высоты (~8с)...")
    time.sleep(8)

    # === Контур формации "клин" ===
    ctrl = SwarmController(swarm, leader_name, formation="wedge",
                           spacing_m=4.0, cruise_alt=10.0,
                           control_hz=2.0, min_separation_m=2.5)
    ctrl.start()
    print("\n[ФАЗА A] Формация 'клин'. Развёртывание роя (~6с)...")
    time.sleep(6)
    show(swarm, ctrl, "Клин развёрнут")

    # Лидер летит по маршруту - клин должен вести за ним
    ls = leader.state.snapshot()
    base_lat, base_lon = ls["lat"], ls["lon"]
    path = [
        (base_lat + 0.00015, base_lon,                "точка 1 (север)"),
        (base_lat + 0.00030, base_lon + 0.00012,      "точка 2 (северо-восток)"),
    ]
    for plat, plon, plabel in path:
        print(f"\n[ФАЗА A] Лидер -> {plabel} ({plat:.6f},{plon:.6f}), клин ведёт следом")
        leader.goto(plat, plon, 10.0, wait_ack=False)
        observe(swarm, ctrl, 8, f"ведение клина, {plabel}")

    # === Смена формации на круг ===
    print("\n[ФАЗА B] Лидер зависает -> смена формации: клин -> КРУГ")
    ls2 = leader.state.snapshot()
    leader.goto(ls2["lat"], ls2["lon"], 10.0, wait_ack=False)  # зависание на месте
    time.sleep(2)
    ctrl.set_formation("circle")
    observe(swarm, ctrl, 12, "перестроение в круг", step=2)

    # === Возврат ===
    print("\n[ФАЗА C] Остановка контура + RTL...")
    ctrl.stop()
    swarm.rtl_all()
    time.sleep(5)
    show(swarm, ctrl, "После RTL")

    swarm.close_all()
    print("\nДемо завершено.")


if __name__ == "__main__":
    main()