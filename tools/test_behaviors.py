"""
test_behaviors.py — демо поведений роя.

Прогоняет подряд: орбита -> рассеивание -> патруль по маршруту -> колонна
(follow-me), печатая позиции дронов на каждом шаге.

Запуск (симулятор должен быть поднят):
    python simulator/fake_drone.py -n 3 &
    python tools/test_behaviors.py
"""

from __future__ import annotations

import math
import time
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import SwarmManager
from core.behaviors import (Orbit, Scatter, Patrol, Column, Boids, Coverage,
                            Perimeter, BehaviorRunner, _to_local)

# Маршрут-петля вокруг домашней точки (50, 30) для Patrol/Column
WAYPOINTS = [
    (50.00020, 30.00000),
    (50.00040, 30.00020),
    (50.00020, 30.00040),
    (50.00000, 30.00020),
]


def show(swarm, label: str, center=None):
    print(f"\n--- {label} ---")
    for name, s in swarm.all_states().items():
        extra = ""
        if center:
            e, n = _to_local(s["lat"], s["lon"], center[0], center[1])
            extra = f" | от центра {math.hypot(e, n):.1f}м"
        print(f"  {name}: alt={s['alt_m']:.1f}м "
              f"pos=({s['lat']:.6f},{s['lon']:.6f}){extra}")


def run_behavior(swarm, behavior, duration: int, alt: float, label: str,
                 show_center: bool = False):
    print(f"\n================ {label} ================")
    runner = BehaviorRunner(swarm, behavior, cruise_alt=alt)
    runner.start()
    center = behavior._center
    elapsed = 0
    while elapsed < duration:
        time.sleep(3)
        elapsed += 3
        show(swarm, f"{label}, t={elapsed}с, циклов={runner.cycles}",
             center=center if show_center else None)
    runner.stop()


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
    leader = names[0]

    # Взлёт
    print("\n[ВЗЛЁТ] GUIDED + arm + взлёт на 10 м...")
    swarm.set_mode_all("GUIDED")
    time.sleep(0.5)
    swarm.arm_all()
    time.sleep(0.5)
    swarm.takeoff_all(10.0)
    time.sleep(8)
    show(swarm, "После взлёта")

    # 1. Орбита
    run_behavior(swarm, Orbit(radius_m=8.0, omega=0.3), 12, 10.0,
                 "ПОВЕДЕНИЕ 1: ОРБИТА (r=8м, w=0.3 рад/с)", show_center=True)

    # 2. Рассеивание
    run_behavior(swarm, Scatter(max_radius_m=15.0, speed=2.5), 10, 10.0,
                 "ПОВЕДЕНИЕ 2: РАССЕИВАНИЕ (R=15м)", show_center=True)

    # 3. Патруль (клин ведёт за лидером по маршруту)
    run_behavior(swarm, Patrol(WAYPOINTS, leader_name=leader, speed=2.0,
                               formation="wedge", spacing_m=4.0),
                 18, 10.0, "ПОВЕДЕНИЕ 3: ПАТРУЛЬ по маршруту (клин)")

    # 4. Колонна (follow-me)
    run_behavior(swarm, Column(WAYPOINTS, leader_name=leader, speed=2.0,
                               spacing_m=5.0),
                 12, 10.0, "ПОВЕДЕНИЕ 4: КОЛОННА / follow-me")

    # 5. Стаи (boids)
    run_behavior(swarm, Boids(sep_radius=6.0, neighbor_radius=20.0,
                              w_sep=1.5, w_coh=0.03, w_ali=0.4),
                 15, 10.0, "ПОВЕДЕНИЕ 5: СТАИ (boids: разделение+выравнивание+сплочение)")

    # 6. Покрытие территории
    run_behavior(swarm, Coverage(width_m=40.0, height_m=40.0),
                 12, 10.0, "ПОВЕДЕНИЕ 6: ПОКРЫТИЕ 40x40м (сетка)")

    # 7. Периметр (квадрат вокруг дома)
    perimeter = [
        (50.00020, 30.00000),
        (50.00020, 30.00040),
        (49.99980, 30.00040),
        (49.99980, 30.00000),
    ]
    run_behavior(swarm, Perimeter(perimeter, speed=2.0),
                 15, 10.0, "ПОВЕДЕНИЕ 7: ПЕРИМЕТР (квадрат ~44x28м)")

    # Возврат
    print("\n[ВОЗВРАТ] RTL...")
    swarm.rtl_all()
    time.sleep(5)
    show(swarm, "После RTL")

    swarm.close_all()
    print("\nДемо поведений завершено.")


if __name__ == "__main__":
    main()