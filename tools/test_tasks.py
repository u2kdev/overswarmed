"""
test_tasks.py — демо распределения задач и облёта целей.

Сценарий:
  1. взлёт роя;
  2. задать N целей вокруг домашней точки;
  3. TaskAllocator раздаёт цели дронам (баланс пути);
  4. MissionRunner - каждый дрон облетает свои цели по очереди;
  5. по завершении - RTL.

Запуск (симулятор должен быть поднят):
    python simulator/fake_drone.py -n 3 &
    python tools/test_tasks.py
"""

from __future__ import annotations

import time
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import SwarmManager
from core.task_allocator import TaskAllocator, MissionRunner


def show(swarm, label: str, progress=None):
    print(f"\n--- {label} ---")
    for name, s in swarm.all_states().items():
        pr = f" прогресс={progress[name]}" if progress and name in progress else ""
        print(f"  {name}: alt={s['alt_m']:.1f}м "
              f"pos=({s['lat']:.6f},{s['lon']:.6f}){pr}")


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

    # Взлёт
    print("\n[ВЗЛЁТ] GUIDED + arm + взлёт на 10 м...")
    swarm.set_mode_all("GUIDED")
    time.sleep(0.5)
    swarm.arm_all()
    time.sleep(0.5)
    swarm.takeoff_all(10.0)
    time.sleep(8)

    # Цели вокруг домашней точки (50, 30), радиус ~20-25 м
    targets = [
        (50.00020, 30.00000),   # север
        (50.00015, 30.00020),   # северо-восток
        (49.99985, 30.00020),   # северо-запад
        (49.99980, 30.00000),   # юг
        (49.99985, 29.99980),   # юго-запад
        (50.00015, 29.99980),   # юго-восток
    ]
    print(f"\n[ЗАДАЧИ] Задано {len(targets)} целей")

    # Распределение
    allocator = TaskAllocator(swarm)
    assignments = allocator.assign(targets, strategy="balanced")
    print("\n[РАСПРЕДЕЛЕНИЕ] Цели по дронам:")
    for drone, ts in assignments.items():
        print(f"  {drone}: {len(ts)} целей -> "
              + ", ".join(f"({t[0]:.5f},{t[1]:.5f})" for t in ts))

    # Миссия
    print("\n[МИССИЯ] Дроны облетают свои цели...")
    mission = MissionRunner(swarm, assignments, cruise_alt=10.0,
                            arrival_radius_m=2.5, target_timeout=40.0)
    mission.start()

    # мониторинг до завершения
    start = time.time()
    while not mission.is_done() and (time.time() - start) < 120:
        time.sleep(3)
        show(swarm, f"миссия, t={int(time.time()-start)}с",
             progress=mission.get_progress())

    print("\n[ЗАВЕРШЕНИЕ] Миссия выполнена. RTL...")
    mission.stop()
    swarm.rtl_all()
    time.sleep(5)
    show(swarm, "После RTL")

    swarm.close_all()
    print("\nДемо задач завершено.")


if __name__ == "__main__":
    main()