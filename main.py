"""
main.py — Точка входа наземной станции управления роем.

Демонстрирует полный цикл:
  1. Загрузка конфига роя.
  2. Подключение всех дронов.
  3. Мониторинг телеметрии.
  4. Отправка команд (arm / takeoff / формирование / land).

Использование:
  python main.py                 # интерактивное демо
  python main.py --config путь   # свой конфиг
"""

from __future__ import annotations

import argparse
import time
import sys
from pathlib import Path

import yaml

from core import SwarmManager
from formations import apply_formation


def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def print_status(swarm: SwarmManager):
    """Печатает состояние всех дронов."""
    print("\n=== СОСТОЯНИЕ РОЯ ===")
    states = swarm.all_states()
    if not states:
        print("  дроны не подключены")
        return
    for name, s in states.items():
        conn = "ONLINE " if s["connected"] else "OFFLINE"
        arm = "ARMED" if s["armed"] else "disarm"
        print(f"  [{conn}] {name} (sysid={s['sysid']}): {s['flight_mode']}, "
              f"{arm}, bat={s['battery_remaining']}%, "
              f"alt={s['alt_m']:.1f}м, "
              f"gps={'OK' if s['gps_fix_type'] >= 3 else 'NO'} "
              f"({s['satellites']} спутн.), "
              f"pos=({s['lat']:.6f}, {s['lon']:.6f})")


def demo_swarm(swarm: SwarmManager, config: dict):
    """Демо-сценарий: взлёт, формирование, посадка."""
    defaults = config.get("defaults", {})
    alt = defaults.get("takeoff_altitude_m", 10.0)
    formation_name = defaults.get("formation", "wedge")
    spacing = defaults.get("spacing_m", 3.0)

    drones = swarm.connected_drones()
    if not drones:
        print("Нет подключённых дронов — пропускаю демо команд.")
        return

    print(f"\n--- Демо-сценарий: {len(drones)} дронов ---")

    # 1. Перевод в GUIDED
    print("1) Перевод в режим GUIDED...")
    print("   ", swarm.set_mode_all("GUIDED"))

    # 2. Arm
    print("2) Arm...")
    print("   ", swarm.arm_all())
    time.sleep(1)

    # 3. Взлёт
    print(f"3) Взлёт на {alt} м...")
    print("   ", swarm.takeoff_all(alt))
    time.sleep(3)

    # 4. Формирование вокруг первого подключённого дрона (лидера)
    leader = drones[0]
    ls = leader.state.snapshot()
    if ls["gps_fix_type"] >= 3:
        print(f"4) Формирование '{formation_name}' вокруг {leader.name}...")
        targets = apply_formation(ls["lat"], ls["lon"], formation_name,
                                  len(drones), spacing_m=spacing)
        for link, (lat, lon) in zip(drones, targets):
            ok = link.goto(lat, lon, alt)
            print(f"   {link.name} -> ({lat:.6f}, {lon:.6f}): {ok}")
    else:
        print("4) Пропускаю формирование: у лидера нет GPS-fix.")

    # 5. Посадка / RTL
    input("\nНажми Enter для посадки (RTL)...")
    print("5) RTL...")
    print("   ", swarm.rtl_all())


def main():
    parser = argparse.ArgumentParser(description="Наземная станция роя дронов")
    parser.add_argument("--config", default=str(Path(__file__).parent / "config" / "swarm.yaml"),
                        help="Путь к YAML-конфигу роя")
    args = parser.parse_args()

    config = load_config(args.config)
    swarm = SwarmManager(config)

    print("Подключение дронов...")
    results = swarm.connect_all(timeout=8.0)
    for name, ok in results.items():
        print(f"  {name}: {'OK' if ok else 'НЕТ СВЯЗИ'}")

    try:
        # Мониторинг + демо
        while True:
            print_status(swarm)
            demo_swarm(swarm, config)
            break  # один проход демо; для непрерывного мониторинга раскомментируй:
            # time.sleep(2)
    except KeyboardInterrupt:
        print("\nОстановено пользователем.")
    finally:
        swarm.close_all()


if __name__ == "__main__":
    main()