"""
mission.py — полётные задания (Mission Planner): модель + исполнитель.

Модель:
  Waypoint — точка задания: TAKEOFF / WAYPOINT / LOITER / LAND / RTL,
             координаты, высота, параметр (время зависания), привязка к
             конкретным дронам (пусто = весь флот).
  Mission  — упорядоченный список точек, сохранение/загрузка JSON,
             генератор «квадрата», оценка дистанции и времени.

Исполнитель:
  RouteRunner (бывш. MissionRunner) — выполняет задание в фоновом потоке:
    • execution="guided" — команды с ПК (GUIDED + goto), ожидание прибытия;
    • execution="auto"   — загрузка миссии в полётник (HOME = seq 0) и
      выполнение в режиме AUTO с контролем MISSION_CURRENT / MISSION_ITEM_REACHED.

  Перед сценарием дрон на земле автоматически переводится в GUIDED,
  вооружается и взлетает (высота первого TAKEOFF-пункта или
  default_takeoff_alt). Уже летящий дрон не перевзлетает.

  Работает через AutomationArbiter: одновременно активен только один
  сценарий. Остановка оператором → LOITER; потеря арбитра (failsafe,
  E-STOP, другой сценарий) → раннер просто прекращает слать команды.
"""

from __future__ import annotations

import json
import math
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional, Union

M_PER_DEG = 111_320.0

# Типы точек задания и их метаданные для UI/карты (палитра Graphite)
WAYPOINT_TYPES: dict[str, dict] = {
    "TAKEOFF": {"label": "Взлёт", "color": "#49C970", "icon": "takeoff",
                "uses_coords": False, "uses_alt": True, "param": None},
    "WAYPOINT": {"label": "Точка маршрута", "color": "#369EFF", "icon": "pin",
                 "uses_coords": True, "uses_alt": True, "param": None},
    "LOITER": {"label": "Зависание", "color": "#8B5CF6", "icon": "orbit",
               "uses_coords": True, "uses_alt": True, "param": "Время зависания, с"},
    "LAND": {"label": "Посадка", "color": "#E7AF36", "icon": "land",
             "uses_coords": False, "uses_alt": False, "param": None},
    "RTL": {"label": "Возврат (RTL)", "color": "#E5484D", "icon": "rtl",
            "uses_coords": False, "uses_alt": False, "param": None},
}


# ---------- геометрия ----------

def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Расстояние между двумя точками на сфере, метры."""
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def offset_latlon(lat: float, lon: float, north_m: float, east_m: float) -> tuple[float, float]:
    """Смещение от точки на north_m метров север и east_m метров восток."""
    dlat = north_m / M_PER_DEG
    dlon = east_m / (M_PER_DEG * math.cos(math.radians(lat)))
    return lat + dlat, lon + dlon


def square_route(lat: float, lon: float, half_m: float = 20.0) -> list[tuple[float, float]]:
    """Квадратный маршрут вокруг точки: СЗ -> СВ -> ЮВ -> ЮЗ."""
    dlat = half_m / M_PER_DEG
    dlon = half_m / (M_PER_DEG * math.cos(math.radians(lat)))
    return [(lat + dlat, lon - dlon), (lat + dlat, lon + dlon),
            (lat - dlat, lon + dlon), (lat - dlat, lon - dlon)]


# ---------- модель ----------

@dataclass
class Waypoint:
    type: str = "WAYPOINT"
    lat: float = 50.0
    lon: float = 30.0
    alt: float = 10.0
    param: float = 0.0          # для LOITER — секунды зависания
    drones: list[str] = field(default_factory=list)   # [] = весь флот
    name: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    priority: float = 1.0       # 1..10, учитывается «Распределить по дронам»

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.name, "type": self.type,
            "lat": self.lat, "lon": self.lon, "alt": self.alt,
            "param": self.param, "drones": list(self.drones),
            "priority": self.priority,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Waypoint":
        t = str(d.get("type", "WAYPOINT")).upper()
        if t not in WAYPOINT_TYPES:
            t = "WAYPOINT"
        return cls(
            type=t,
            lat=float(d.get("lat", 50.0)),
            lon=float(d.get("lon", 30.0)),
            alt=float(d.get("alt", 10.0)),
            param=float(d.get("param", 0.0)),
            drones=[str(x) for x in d.get("drones", [])],
            name=str(d.get("name", "")) or WAYPOINT_TYPES[t]["label"],
            id=str(d.get("id") or uuid.uuid4().hex[:8]),
            priority=max(1.0, float(d.get("priority", 1.0) or 1.0)),
        )

    @property
    def type_label(self) -> str:
        return WAYPOINT_TYPES.get(self.type, WAYPOINT_TYPES["WAYPOINT"])["label"]

    @property
    def color(self) -> str:
        return WAYPOINT_TYPES.get(self.type, WAYPOINT_TYPES["WAYPOINT"])["color"]


class Mission:
    """Упорядоченный список точек полётного задания."""

    def __init__(self, name: str = "Новое задание"):
        self.name = name
        self.waypoints: list[Waypoint] = []

    # --- изменение состава ---

    def _auto_name(self, prefix: str) -> str:
        n = 1
        existing = {w.name for w in self.waypoints}
        while f"{prefix} {n}" in existing:
            n += 1
        return f"{prefix} {n}"

    def add(self, lat: float, lon: float, alt: float = 10.0, type: str = "WAYPOINT",
            name: Optional[str] = None, param: float = 0.0,
            drones: Optional[list[str]] = None, index: Optional[int] = None,
            priority: float = 1.0) -> Waypoint:
        t = type.upper()
        if t not in WAYPOINT_TYPES:
            t = "WAYPOINT"
        if not name:
            prefix = {"WAYPOINT": "Точка", "LOITER": "Зависание"}.get(t)
            name = self._auto_name(prefix) if prefix else WAYPOINT_TYPES[t]["label"]
        wp = Waypoint(type=t, lat=float(lat), lon=float(lon), alt=float(alt),
                      param=float(param), drones=list(drones or []), name=name,
                      priority=max(1.0, float(priority or 1.0)))
        if index is None or not (0 <= index <= len(self.waypoints)):
            self.waypoints.append(wp)
        else:
            self.waypoints.insert(index, wp)
        return wp

    def remove(self, wp_id: str) -> bool:
        for i, w in enumerate(self.waypoints):
            if w.id == wp_id:
                del self.waypoints[i]
                return True
        return False

    def duplicate(self, wp_id: str) -> Optional[Waypoint]:
        for i, w in enumerate(self.waypoints):
            if w.id == wp_id:
                copy = Waypoint.from_dict(w.to_dict())
                copy.id = uuid.uuid4().hex[:8]
                copy.name = f"{w.name} (копия)"
                copy.lat += 0.00012
                copy.lon += 0.00012
                self.waypoints.insert(i + 1, copy)
                return copy
        return None

    def move(self, wp_id: str, delta: int) -> bool:
        for i, w in enumerate(self.waypoints):
            if w.id == wp_id:
                j = i + delta
                if 0 <= j < len(self.waypoints):
                    self.waypoints[i], self.waypoints[j] = self.waypoints[j], self.waypoints[i]
                    return True
                return False
        return False

    def replace_all(self, waypoints: list[Waypoint], name: Optional[str] = None):
        """Заменяет всё задание (например, после выгрузки из полётника)."""
        self.waypoints = list(waypoints)
        if name:
            self.name = name

    def get(self, wp_id: str) -> Optional[Waypoint]:
        for w in self.waypoints:
            if w.id == wp_id:
                return w
        return None

    def index_of(self, wp_id: str) -> int:
        for i, w in enumerate(self.waypoints):
            if w.id == wp_id:
                return i
        return -1

    def clear(self):
        self.waypoints.clear()

    def rename_drone(self, old: str, new: str):
        """Обновляет привязку при переименовании дрона в настройках."""
        for w in self.waypoints:
            w.drones = [new if d == old else d for d in w.drones]

    # --- генератор демо-маршрута ---

    def add_square(self, lat: float, lon: float, half_m: float = 20.0, alt: float = 10.0,
                   drones: Optional[list[str]] = None) -> list[Waypoint]:
        created: list[Waypoint] = []
        created.append(self.add(lat, lon, alt=alt, type="TAKEOFF", drones=drones))
        for la, lo in square_route(lat, lon, half_m):
            created.append(self.add(la, lo, alt=alt, type="WAYPOINT", drones=drones))
        created.append(self.add(lat, lon, alt=0.0, type="RTL", drones=drones))
        return created

    # --- оценка ---

    def total_distance_m(self) -> float:
        total = 0.0
        prev = None
        for w in self.waypoints:
            if w.type not in ("WAYPOINT", "LOITER"):
                continue
            if prev is not None:
                total += haversine_m(prev.lat, prev.lon, w.lat, w.lon)
            prev = w
        last = next((w for w in reversed(self.waypoints) if w.type in ("RTL", "LAND")), None)
        if last is not None and prev is not None:
            total += haversine_m(prev.lat, prev.lon, last.lat, last.lon)
        return total

    def estimate_duration_s(self, speed_mps: float = 3.0, climb_mps: float = 2.0) -> float:
        t = 0.0
        alt = 0.0
        for w in self.waypoints:
            if w.type == "TAKEOFF":
                t += abs(w.alt - alt) / climb_mps + 1.0
                alt = w.alt
            elif w.type in ("WAYPOINT", "LOITER"):
                t += abs(w.alt - alt) / climb_mps * 0.5
                alt = w.alt
                if w.type == "LOITER":
                    t += max(1.0, w.param if w.param > 0 else 5.0)
            elif w.type == "LAND":
                t += alt / climb_mps + 1.0
                alt = 0.0
            elif w.type == "RTL":
                t += 1.0
        t += self.total_distance_m() / max(0.5, speed_mps)
        return t

    # --- сериализация ---

    def to_dict(self) -> dict:
        return {"name": self.name, "waypoints": [w.to_dict() for w in self.waypoints]}

    @classmethod
    def from_dict(cls, d: dict) -> "Mission":
        m = cls(str(d.get("name", "Задание")))
        m.waypoints = [Waypoint.from_dict(x) for x in d.get("waypoints", [])]
        return m

    def save(self, path: str | Path):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
                     encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "Mission":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(data)


# ---------- исполнитель ----------

_UNSET = object()   # «не передано» → арбитр берётся из swarm; None → без арбитра


class RouteRunner:
    """Выполняет Mission в фоновом потоке (GUIDED с ПК или AUTO в полётнике)."""

    def __init__(self, swarm, mission: Mission,
                 on_event: Optional[Callable[[str, dict], None]] = None,
                 arrive_m: float = 2.5, default_timeout: float = 30.0,
                 execution: str = "guided", arbiter=_UNSET,
                 home_provider: Optional[Callable[[str], Optional[dict]]] = None,
                 default_takeoff_alt: float = 10.0,
                 drone_filter: Optional[Iterable[str]] = None):
        self.swarm = swarm
        self.mission = mission
        self.on_event = on_event
        self.arrive_m = float(arrive_m)
        self.default_timeout = float(default_timeout)
        self.execution = "auto" if str(execution).lower() == "auto" else "guided"
        # arbiter=None — сценарий выполняется внутри потока (FlowExecutor),
        # который сам владеет арбитром; иначе — берём арбитр из swarm.
        self.arbiter = (getattr(swarm, "arbiter", None) if arbiter is _UNSET
                        else arbiter)
        self.home_provider = home_provider
        self.default_takeoff_alt = float(default_takeoff_alt)
        # Ограничение подмножеством дронов (узел «Миссия (AUTO)» потока):
        # None = все подключённые.
        self.drone_filter = (list(drone_filter) if drone_filter is not None else None)

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._claimed = False
        self._progress = {
            "index": -1, "total": len(mission.waypoints), "wp_id": None,
            "status": "idle", "text": "Готово к запуску", "execution": self.execution,
        }

    # --- управление ---

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def progress(self) -> dict:
        with self._lock:
            return dict(self._progress)

    @property
    def cancel_event(self) -> threading.Event:
        return self._stop

    def start(self):
        if self.running:
            return
        self._stop.clear()
        self._claimed = False
        if self.arbiter is not None:
            self.arbiter.claim("mission", self)
        self._claimed = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="route-runner")
        self._thread.start()

    def stop(self):
        """Штатная остановка: дроны переходят в LOITER."""
        self._stop.set()

    def wait(self, timeout: Optional[float] = None):
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    # --- служебное ---

    def _emit(self, kind: str, **payload):
        if self.on_event:
            try:
                self.on_event(kind, payload)
            except Exception:  # noqa: BLE001
                pass

    def _log(self, text: str, level: str = "info"):
        self._emit("log", level=level, text=text)

    def _set_progress(self, index: int, total: int, wp_id: Optional[str],
                      status: str, text: str):
        with self._lock:
            self._progress = {"index": index, "total": total, "wp_id": wp_id,
                              "status": status, "text": text,
                              "execution": self.execution}
        self._emit("progress", **self.progress)

    def _cancelled(self) -> bool:
        """Остановка оператором или потеря арбитра (failsafe/E-STOP/другой сценарий)."""
        if self._stop.is_set():
            return True
        if self.arbiter is not None and not self.arbiter.is_owner(self):
            return True
        return False

    def _released_by_arbiter(self) -> bool:
        # Владелец арбитра потерян (failsafe / E-STOP / другой сценарий):
        # даже если арбитр вызвал stop(), раннер не шлёт LOITER — действие
        # уже задаёт тот, кто отменил сценарий (RTL / LAND / новый сценарий).
        return self.arbiter is not None and not self.arbiter.is_owner(self)

    def _connected_links(self) -> dict:
        links = {l.name: l for l in self.swarm.connected_drones()}
        if self.drone_filter is not None:
            allowed = set(self.drone_filter)
            links = {n: l for n, l in links.items() if n in allowed}
        return links

    def _targets(self, wp: Waypoint) -> tuple[list[str], dict]:
        connected = self._connected_links()
        wanted = wp.drones if wp.drones else list(connected.keys())
        names = [n for n in wanted if n in connected]
        return names, {n: connected[n] for n in names}

    def _wait_until(self, cond: Callable[[], bool], timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._cancelled():
                return False
            try:
                if cond():
                    return True
            except Exception:  # noqa: BLE001
                pass
            self._stop.wait(0.15)
            if self._released_by_arbiter():
                return False
        return False

    def _hold(self, names_or_links) -> None:
        links = []
        for x in names_or_links:
            if isinstance(x, str):
                lk = self.swarm.get(x)
                if lk is not None:
                    links.append(lk)
            else:
                links.append(x)
        for link in links:
            if self._released_by_arbiter():
                return
            try:
                link.set_mode("LOITER")
            except Exception:  # noqa: BLE001
                pass

    def _hold_all(self):
        self._hold(self._connected_links().values())

    # --- авто-взлёт ---

    def _takeoff_alt_for(self, drone_name: str, wps: Optional[list[Waypoint]] = None) -> float:
        if wps is None:
            from .mav_mission import waypoints_for_drone
            wps = waypoints_for_drone(self.mission, drone_name)
        for w in wps:
            if w.type == "TAKEOFF":
                return float(w.alt) if w.alt > 0 else self.default_takeoff_alt
        return self.default_takeoff_alt

    @staticmethod
    def _is_flying(link) -> bool:
        st = link.state
        return bool(st.connected and st.armed and float(st.altitude_m or 0.0) > 1.0)

    def _ensure_airborne(self, links: dict, alt_map: dict[str, float],
                         label: str = "") -> bool:
        """GUIDED → arm → takeoff для дронов на земле; летящие не трогаем."""
        to_fly: dict[str, float] = {}
        for name, link in links.items():
            if self._cancelled():
                return False
            if self._is_flying(link):
                continue
            alt = float(alt_map.get(name, self.default_takeoff_alt))
            link.set_mode("GUIDED")
            if not link.state.armed:
                ok = link.arm()
                if not ok:
                    self._log(f"{name}: Arm не подтверждён ({link.last_ack_text})", "warn")
                    continue
            link.takeoff(alt)
            to_fly[name] = alt
        if not to_fly:
            return True
        self._log(f"Авто-взлёт{(' (' + label + ')') if label else ''}: "
                  + ", ".join(f"{n} → {a:.0f} м" for n, a in to_fly.items()), "info")
        max_alt = max(to_fly.values())
        timeout = max(15.0, max_alt / 1.5 + 12.0)
        ok = self._wait_until(
            lambda: all((not links[n].state.armed) or links[n].state.altitude_m >= a - 0.8
                        for n, a in to_fly.items()),
            timeout=timeout)
        if not ok and not self._cancelled():
            self._log("Не все дроны набрали высоту (таймаут)", "warn")
        return ok

    # --- основной сценарий ---

    def _run(self):
        total = len(self.mission.waypoints)
        try:
            if total == 0:
                self._set_progress(-1, 0, None, "error", "Задание пустое")
                self._log("Задание пустое — добавьте точки", "warn")
                return
            mode_txt = "AUTO" if self.execution == "auto" else "GUIDED"
            self._set_progress(0, total, None, "running", f"Выполнение ({mode_txt})...")
            self._log(f"Старт задания «{self.mission.name}» [{mode_txt}]: {total} точек", "info")
            if self.execution == "auto":
                self._run_auto(total)
            else:
                self._run_guided(total)
        except Exception as e:  # noqa: BLE001
            if not self._cancelled():
                self._hold_all()
                self._set_progress(max(0, self.progress.get("index", 0)), total, None,
                                   "error", f"Ошибка: {e}")
                self._log(f"Ошибка выполнения: {e}", "error")
        finally:
            if self.arbiter is not None and self.arbiter.is_owner(self):
                self.arbiter.release(self)

    def _finish_cancelled(self, total: int):
        if self._released_by_arbiter():
            self._set_progress(max(0, self.progress.get("index", 0)), total, None,
                               "aborted", "Отменено (failsafe / E-STOP / другой сценарий)")
            self._log("Выполнение задания прервано", "warn")
        else:
            self._hold_all()
            self._set_progress(max(0, self.progress.get("index", 0)), total, None,
                               "stopped", "Остановлено — дроны удерживают позицию (LOITER)")
            self._log("Задание остановлено, дроны удерживают позицию (LOITER)", "warn")

    # --- GUIDED ---

    def _run_guided(self, total: int):
        for i, wp in enumerate(self.mission.waypoints):
            if self._cancelled():
                self._finish_cancelled(total)
                return
            self._set_progress(i, total, wp.id, "running", f"{i + 1}/{total} · {wp.name}")
            self._emit("waypoint", index=i, id=wp.id)
            self._log(f"[{i + 1}/{total}] {wp.name} — {wp.type_label}", "info")
            try:
                self._exec_guided_waypoint(wp)
            except Exception as e:  # noqa: BLE001
                self._log(f"Ошибка на точке «{wp.name}»: {e}", "error")
        if self._cancelled():
            self._finish_cancelled(total)
            return
        self._set_progress(-1, total, None, "done", "Задание выполнено")
        self._log("Задание выполнено", "ok")

    def _exec_guided_waypoint(self, wp: Waypoint):
        names, links = self._targets(wp)
        if not names:
            self._log(f"Нет подключённых дронов для «{wp.name}» — пропуск", "warn")
            return

        if wp.type == "TAKEOFF":
            alt = wp.alt if wp.alt > 0 else self.default_takeoff_alt
            ok = self._ensure_airborne(links, {n: alt for n in names}, wp.name)
            if ok:
                self._log(f"Взлёт на {alt:.0f} м: {', '.join(names)}", "info")
            return

        if wp.type in ("WAYPOINT", "LOITER"):
            # дроны на земле — сначала автоматический взлёт
            grounded = {n: links[n] for n in names if not self._is_flying(links[n])}
            if grounded:
                alt_map = {n: self._takeoff_alt_for(n) for n in grounded}
                self._ensure_airborne(grounded, alt_map, "перед маршрутом")
            if self._cancelled():
                return
            for n in names:
                link = links[n]
                link.set_mode("GUIDED")
                link.goto(wp.lat, wp.lon, wp.alt, wait_ack=True)
            self._log(f"Курс на «{wp.name}» ({wp.lat:.6f}, {wp.lon:.6f}, {wp.alt:.0f} м): "
                      f"{', '.join(names)}", "info")
            timeout = self.default_timeout
            if wp.type == "WAYPOINT" and wp.param > 0:
                timeout = wp.param
            ok = self._wait_until(
                lambda: all(
                    haversine_m(links[n].state.latitude, links[n].state.longitude,
                                wp.lat, wp.lon) <= self.arrive_m
                    and abs(links[n].state.altitude_m - wp.alt) <= 1.2
                    for n in names),
                timeout=timeout)
            if self._cancelled():
                return
            if not ok:
                self._log(f"Точка «{wp.name}»: не все дроны прибыли за "
                          f"{self.default_timeout if wp.type == 'WAYPOINT' else timeout:.0f} с",
                          "warn")
            else:
                self._log(f"Точка «{wp.name}» достигнута", "ok")
            if wp.type == "LOITER":
                dur = wp.param if wp.param > 0 else 5.0
                self._log(f"Зависание {dur:.0f} с...", "info")
                self._wait_until(lambda: False, timeout=dur)

        elif wp.type == "LAND":
            for n in names:
                links[n].land()
            self._log(f"Посадка: {', '.join(names)}", "info")
            self._wait_until(lambda: False, timeout=1.2)

        elif wp.type == "RTL":
            for n in names:
                links[n].rtl()
            self._log(f"Возврат на home (RTL): {', '.join(names)}", "info")
            self._wait_until(lambda: False, timeout=1.2)

        else:
            self._log(f"Неизвестный тип точки: {wp.type}", "warn")

    # --- AUTO ---

    def _home_for(self, name: str) -> Optional[dict]:
        if self.home_provider is None:
            return None
        try:
            return self.home_provider(name)
        except Exception:  # noqa: BLE001
            return None

    def _run_auto(self, total: int):
        from . import mav_mission as mm

        connected = self._connected_links()
        if not connected:
            self._set_progress(0, total, None, "error", "Нет подключённых дронов")
            self._log("Нет подключённых дронов — задание не запущено", "error")
            return

        # 1. Отфильтрованные списки точек по дронам
        plans: dict[str, list[Waypoint]] = {}
        for name in connected:
            wps = mm.waypoints_for_drone(self.mission, name)
            if wps:
                plans[name] = wps
            else:
                self._log(f"{name}: нет точек в задании — пропуск", "warn")
        if not plans:
            self._set_progress(0, total, None, "error",
                               "Ни одному подключённому дрону не назначено точек")
            self._log("Ни одному подключённому дрону не назначено точек", "error")
            return

        # исходные индексы точек для агрегата прогресса
        all_ids = [w.id for w in self.mission.waypoints]
        orig_index = {w.id: i for i, w in enumerate(self.mission.waypoints)}
        plans_links = {n: connected[n] for n in plans}

        # 2. Загрузка миссий в полётники
        self._log(f"Загрузка миссий в полётники: {', '.join(plans.keys())}", "info")
        for name, wps in plans.items():
            if self._cancelled():
                self._finish_cancelled(total)
                return
            link = plans_links[name]
            try:
                home = self._home_for(name)
                count = mm.upload_mission(link, wps, home=home, timeout=15.0)
                self._log(f"{name}: миссия загружена ({count - 1} точек + HOME)", "info")
            except mm.MavMissionError as e:
                self._set_progress(0, total, None, "error",
                                   f"Ошибка загрузки миссии для {name}: {e}")
                self._log(f"{name}: не удалось загрузить миссию — {e}", "error")
                return

        # 3. Авто-взлёт дронов на земле
        alt_map = {n: self._takeoff_alt_for(n, wps) for n, wps in plans.items()}
        if self._cancelled():
            self._finish_cancelled(total)
            return
        self._ensure_airborne(plans_links, alt_map, "AUTO")
        if self._cancelled():
            self._finish_cancelled(total)
            return

        # 4. MISSION_SET_CURRENT + режим AUTO
        first_seq: dict[str, int] = {}
        for name, wps in plans.items():
            seq = 2 if wps[0].type == "TAKEOFF" else 1
            first_seq[name] = seq
            link = plans_links[name]
            if self._cancelled():
                self._finish_cancelled(total)
                return
            try:
                mm.set_current_mission_item(link, seq, timeout=5.0)
            except mm.MavMissionError as e:
                self._log(f"{name}: MISSION_SET_CURRENT({seq}) — {e}", "warn")
            link.set_mode("AUTO")
            self._log(f"{name}: AUTO с элемента {seq}", "info")

        # 5. Мониторинг прогресса
        last_seq = {n: len(wps) for n, wps in plans.items()}
        seq_to_orig = {
            n: [orig_index[w.id] for w in wps] for n, wps in plans.items()
        }
        reached_by: dict[str, int] = {n: -1 for n in plans}
        done: set[str] = set()
        self._log("Выполнение в AUTO...", "info")
        started = time.time()
        limit_s = max(60.0, self.mission.estimate_duration_s(speed_mps=2.5) * 4.0 + 40.0)
        while True:
            if self._cancelled():
                self._finish_cancelled(total)
                return
            all_done = True
            best_idx = -1
            for name, wps in plans.items():
                st = plans_links[name].state
                k = int(st.mission_last_reached)
                if k > reached_by[name]:
                    reached_by[name] = k
                    if 1 <= k <= len(wps):
                        self._log(f"{name}: достигнута точка «{wps[k - 1].name}» "
                                  f"(seq {k}/{last_seq[name]})", "ok")
                if k >= last_seq[name] or (name in done):
                    done.add(name)
                    cur = seq_to_orig[name][-1]
                else:
                    all_done = False
                    cur = seq_to_orig[name][k - 1] if 1 <= k <= len(wps) else 0
                if cur > best_idx:
                    best_idx = cur
            if best_idx >= 0:
                wp = self.mission.waypoints[best_idx]
                self._set_progress(best_idx, total, wp.id, "running",
                                   f"AUTO · {best_idx + 1}/{total} · {wp.name}")
            if all_done:
                break
            if time.time() - started > limit_s:
                self._set_progress(best_idx, total, None, "error",
                                   "Таймаут выполнения AUTO — проверьте дроны")
                self._log(f"AUTO: таймаут {limit_s:.0f} с — задание не завершено", "error")
                return
            self._stop.wait(0.15)

        self._emit("waypoint", index=total - 1, id=all_ids[-1] if all_ids else None)
        self._set_progress(-1, total, None, "done", "Задание выполнено (AUTO)")
        self._log("Задание выполнено (AUTO)", "ok")


# совместимость со старым именем
MissionRunner = RouteRunner


# ---------- помощники ----------

def mission_for_drone(mission: Mission, drone_name: str) -> list[Waypoint]:
    """Точки задания для конкретного дрона (пустая привязка = всем)."""
    from .mav_mission import waypoints_for_drone
    return waypoints_for_drone(mission, drone_name)
