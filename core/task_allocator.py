"""
task_allocator.py — распределение целей (точек) по дронам + исполнение миссии.

TaskAllocator жадно раздаёт цели дронам так, чтобы минимизировать суммарный
путь (каждая цель - дрону, которому от его последней точки ближе всего).

MissionRunner заставляет каждый дрон последовательно облететь свои цели:
goto(цель) -> ждём прибытия (<= arrival_radius_m) или таймаут -> следующая.
"""

from __future__ import annotations

import math
import time
import threading
from typing import Dict, List, Optional, Tuple

M_PER_DEG = 111_320.0


def _dist_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dlat = (lat2 - lat1) * M_PER_DEG
    dlon = (lon2 - lon1) * M_PER_DEG * math.cos(math.radians(lat1))
    return math.hypot(dlat, dlon)


class TaskAllocator:
    """Распределяет список целей по подключённым дронам."""

    def __init__(self, swarm):
        self.swarm = swarm

    def _positions(self) -> Dict[str, Tuple[float, float]]:
        pos = {}
        for l in self.swarm.connected_drones():
            s = l.state.snapshot()
            if s["gps_fix_type"] >= 3:
                pos[l.name] = (s["lat"], s["lon"])
        return pos

    def assign(self, targets: List[Tuple[float, float]],
               strategy: str = "balanced") -> Dict[str, List[Tuple[float, float]]]:
        """
        Возвращает {drone_name: [цели в порядке облёта]}.

        strategy:
          "balanced" - жадно, каждая цель ближайшему дрону от его последней точки
                       (балансирует нагрузку и минимизирует суммарный путь);
          "nearest"  - каждая цель географически ближайшему дрону (цель может
                       "дублировать" область, если целей меньше чем дронов).
        """
        pos = self._positions()
        drones = sorted(pos.keys())
        result = {d: [] for d in pos}
        if not drones or not targets:
            return result

        if strategy == "nearest":
            # каждая цель - ближайшему дрону к ней (от текущего положения)
            for t in targets:
                best = min(drones, key=lambda d: _dist_m(pos[d][0], pos[d][1], t[0], t[1]))
                result[best].append(t)
            return result

        # "balanced": жадный обход, учитываем накопленную точку дрона
        last = {d: pos[d] for d in drones}
        for t in targets:
            best = min(drones, key=lambda d: _dist_m(last[d][0], last[d][1], t[0], t[1]))
            result[best].append(t)
            last[best] = t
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
        for i, (lat, lon) in enumerate(targets):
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