"""
test_swarm.py — end-to-end тест станции против MAVLink-симулятора.

Прогоняет полный сценарий:
  подключение -> GUIDED -> arm -> взлёт -> формирование -> посадка.
Печатает состояние роя на каждом шаге, чтобы видеть, что телеметрия
и команды работают.

Запуск (симулятор должен быть поднят):
    python simulator/fake_drone.py -n 3 &
    python tools/test_swarm.py
"""

from __future__ import annotations

import time
import sys
from pathlib import Path

import yaml

# Добавляем корень проекта в path, чтобы импортировать core/formations
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import SwarmManager
from formations import apply_formation


def show(swarm: SwarmManager, label: str):
    print(f"\n--- {label} ---")
    for name, s in swarm.all_states().items():
        conn = "ON" if s["connected"] else "OFF"
        print(f"  {name}: [{conn}] {s['flight_mode']} "
              f"{'ARMED' if s['armed'] else 'disarm'} "
              f"alt={s['alt_m']:.1f}м gps={s['gps_fix_type']}({s['satellites']}) "
              f"pos=({s['lat']:.6f},{s['lon']:.6f})")


def main():
    cfg_path = ROOT / "config" / "swarm.yaml"
    config = yaml.safe_load(open(cfg_path, encoding="utf-8"))
    swarm = SwarmManager(config)

    print("Подключение к дронам...")
    results = swarm.connect_all(timeout=6.0)
    for name, ok in results.items():
        print(f"  {name}: {'OK' if ok else 'НЕТ СВЯЗИ'}")

    connected = swarm.connected_drones()
    if not connected:
        print("!! Ни один дрон не подключился. Запусти симулятор:")
        print("   python simulator/fake_drone.py -n 3")
        return

    time.sleep(1.5)  # даём телеметрии накопиться
    show(swarm, "Исходное состояние")

    # 1. GUIDED
    print("\n[1] Перевод в GUIDED...")
    print("   ", swarm.set_mode_all("GUIDED"))
    time.sleep(1)

    # 2. Arm
    print("\n[2] Arm...")
    print("   ", swarm.arm_all())
    time.sleep(1)
    show(swarm, "После arm")

    # 3. Взлёт
    alt = config.get("defaults", {}).get("takeoff_altitude_m", 10.0)
    print(f"\n[3] Взлёт на {alt} м...")
    print("   ", swarm.takeoff_all(alt))
    time.sleep(4)
    show(swarm, "После взлёта (ожидаем ~%.0f м)" % alt)

    # 4. Формирование вокруг лидера
    leader = connected[0]
    ls = leader.state.snapshot()
    form_name = config.get("defaults", {}).get("formation", "wedge")
    spacing = config.get("defaults", {}).get("spacing_m", 3.0)
    print(f"\n[4] Формирование '{form_name}' вокруг {leader.name}...")
    if ls["gps_fix_type"] >= 3:
        targets = apply_formation(ls["lat"], ls["lon"], form_name,
                                  len(connected), spacing_m=spacing)
        for link, (lat, lon) in zip(connected, targets):
            ok = link.goto(lat, lon, alt)
            print(f"   {link.name} -> goto({lat:.6f},{lon:.6f},{alt}): {ok}")
        time.sleep(5)
        show(swarm, "После перелёта по формированиям")
    else:
        print("   у лидера нет GPS-fix, пропускаю")

    # 5. Посадка (RTL)
    print("\n[5] RTL (возврат на домашнюю точку)...")
    print("   ", swarm.rtl_all())
    time.sleep(6)
    show(swarm, "После RTL")

    swarm.close_all()
    print("\nТест завершён.")


if __name__ == "__main__":
    main()