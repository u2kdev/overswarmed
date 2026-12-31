"""
task_allocator.py — распределение целей (точек) по дронам + исполнение миссии.

TaskAllocator жадно раздаёт цели дронам так, чтобы минимизировать суммарный
путь. Стоимость «дрон → цель» учитывает:
  • расстояние от последней точки дрона (позиция или предыдущая цель);
  • заряд батареи: чем ниже заряд, тем дороже отправлять дрона далеко
    (вес батареи `battery_weight`, 0 — чистый учёт расстояния);
  • низкий заряд (< `low_battery_pct`) — штраф ×2, если есть дрон с запасом;
  • приоритет цели (третий элемент кортежа `(lat, lon, priority)`):
    более приоритетные цели распределяются первыми и получают лучшего дрона.

MissionRunner заставляет каждый дрон последовательно облететь свои цели:
goto(цель) -> ждём прибытия (<= arrival_radius_m) или таймаут -> следующая.
"""

from __future__ import annotations

import math
import time
import threading
from typing import Dict, List, Optional, Sequence, Tuple

M_PER_DEG = 111_320.0


def _dist_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat = (lat2 - lat1) * M_PER_DEG
    dlon = (lon2 - lon1) * M_PER_DEG * math.cos(math.radians(lat1))
    return math.hypot(dlat, dlon)


def _target_latlon(t) -> Tuple[float, float]:
    """Цель: (lat, lon) или (lat, lon, priority)."""
    return float(t[0]), float(t[1])


def _target_priority(t) -> float:
    if len(t) >= 3:
        try:
            return max(0.0, float(t[2]))
        except (TypeError, ValueError):
            return 1.0
    return 1.0


class TaskAllocator:
    """Распределяет список целей по подключённым дронам."""

    def __init__(self, swarm, battery_weight: float = 1.0,
                 low_battery_pct: float = 20.0):
        self.swarm = swarm
        self.battery_weight = max(0.0, float(battery_weight))
        self.low_battery_pct = float(low_battery_pct)

    def _drone_info(self) -> Dict[str, dict]:
        """{имя: {lat, lon, battery}} для подключённых дронов с GPS-fix."""
        info: Dict[str, dict] = {}
        for link in self.swarm.connected_drones():
            s = link.state.snapshot()
            if s.get("gps_fix_type", 0) < 3:
                continue
            bat = s.get("battery_remaining", -1)
            try:
                bat = float(bat)
            except (TypeError, ValueError):
                bat = -1.0
            if bat < 0:
                bat = 100.0          # заряд неизвестен — штрафа нет
            info[link.name] = {"lat": float(s["lat"]), "lon": float(s["lon"]),
                               "battery": max(0.0, min(100.0, bat))}
        return info

    def _positions(self) -> Dict[str, Tuple[float, float]]:
        return {n: (d["lat"], d["lon"]) for n, d in self._drone_info().items()}

    def _score(self, dist_m: float, battery: float, any_good: bool) -> float:
        """Стоимость поручения цели дрону с учётом заряда."""
        factor = 1.0 + self.battery_weight * (1.0 - battery / 100.0)
        if any_good and battery < self.low_battery_pct:
            factor *= 2.0
        return dist_m * factor

    def assign(self, targets: Sequence,
               strategy: str = "balanced") -> Dict[str, List[Tuple[float, float]]]:
        """
        Возвращает {drone_name: [цели в порядке облёта]}.

        Цель — `(lat, lon)` или `(lat, lon, priority)`. В результат попадают
        исходные кортежи целей.

        strategy:
          "balanced" - жадно, каждая цель (в порядке приоритета) — дрону
                       с минимальной стоимостью от его последней цели
                       (балансирует нагрузку и минимизирует суммарный путь);
          "nearest"  - каждая цель — географически ближайшему дрону
                       (цель может "дублировать" область, если целей меньше
                       чем дронов).
        """
        info = self._drone_info()
        drones = sorted(info.keys())
        result: Dict[str, List[Tuple[float, float]]] = {d: [] for d in info}
        targets = list(targets or [])
        if not drones or not targets:
            return result

        any_good = any(info[d]["battery"] >= self.low_battery_pct for d in drones)
        # приоритетные цели — первыми (устойчивая сортировка)
        ordered = [t for _i, t in sorted(
            enumerate(targets), key=lambda it: (-_target_priority(it[1]), it[0]))]

        if strategy == "nearest":
            for t in ordered:
                lat, lon = _target_latlon(t)
                best = min(
                    drones,
                    key=lambda d: self._score(
                        _dist_m(info[d]["lat"], info[d]["lon"], lat, lon),
                        info[d]["battery"], any_good))
                result[best].append(t)
            return result

        # "balanced": жадный обход, учитываем последнюю точку дрона
        last = {d: (info[d]["lat"], info[d]["lon"]) for d in drones}
        for t in ordered:
            lat, lon = _target_latlon(t)
            best = min(
                drones,
                key=lambda d: self._score(
                    _dist_m(last[d][0], last[d][1], lat, lon),
                    info[d]["battery"], any_good))
            result[best].append(t)
            last[best] = (lat, lon)
        return result


class MissionRunner:
    """Заставляет каждый дрон последовательно облететь его цели."""

    def __init__(self, swarm, assignments: Dict[str, List[Tuple[float, float]]],
                 cruise_alt: float = 10.0, arrival_radius_m: float = 2.0,
                 target_timeout: float = 40.0):
        self.swarm = swarm
        self.assignments = assignments
        self.cruise_alt = cruise_alt
        self.arrival_radius_m = arrival_radius_m
        self.target_timeout = target_timeout
        self._threads: List[threading.Thread] = []
        self._running = False
        # {drone: [текущий_индекс, всего_целей]}
        self.progress: Dict[str, List[int]] = {}
        self._lock = threading.Lock()

    def start(self):
        if self._running:
            return
        self._running = True
        with self._lock:
            self.progress = {d: [0, len(ts)] for d, ts in self.assignments.items()}
        for drone, targets in self.assignments.items():
            if not targets:
                continue
            th = threading.Thread(target=self._fly_drone, args=(drone, targets),
                                  daemon=True, name=f"mission-{drone}")
            self._threads.append(th)
            th.start()

    def stop(self):
        self._running = False

    def _fly_drone(self, drone: str, targets: List[Tuple[float, float]]):
        link = self.swarm.get(drone)
        if link is None:
            return
        for i, t in enumerate(targets):
            lat, lon = _target_latlon(t)
            if not self._running:
                return
            link.goto(lat, lon, self.cruise_alt, wait_ack=False)
            with self._lock:
                if drone in self.progress:
                    self.progress[drone][0] = i
            deadline = time.time() + self.target_timeout
            while self._running and time.time() < deadline:
                s = link.state.snapshot()
                if _dist_m(s["lat"], s["lon"], lat, lon) <= self.arrival_radius_m:
                    break
                time.sleep(0.3)
        with self._lock:
            if drone in self.progress:
                self.progress[drone][0] = len(targets)

    def is_done(self) -> bool:
        with self._lock:
            if not self.progress:
                return False
            return all(cur >= total for cur, total in self.progress.values())

    def get_progress(self) -> Dict[str, str]:
        with self._lock:
            return {d: f"{cur}/{total}" for d, (cur, total) in self.progress.items()}
