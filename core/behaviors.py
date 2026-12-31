"""
behaviors.py — Динамические поведения роя.

Каждое поведение (Behavior) генерирует целевые позиции для дронов в момент
времени t. BehaviorRunner исполняет поведение в фоновом контуре: читает
состояние дронов, спрашивает цели у поведения и рассылает goto.

Реализованные поведения:
  - Orbit   — дроны орбитают вокруг центра с постоянной угловой скоростью;
  - Scatter — дроны рассеиваются из общей точки в разлёт;
  - Patrol  — лидер летит по маршруту (waypoints), рой держит формацию;
  - Column  — лидер летит по маршруту, ведомые тянутся колонной следом
              (по сути follow-me).

Все поведения командуют ВСЕМИ дронами (включая лидера) — лидер в Patrol/
Column ведётся маршрутом, в Orbit/Scatter участвует наравче.
"""

from __future__ import annotations

import math
import time
import threading
from typing import Dict, Iterable, List, Optional, Tuple

from formations import apply_formation

M_PER_DEG = 111_320.0


# ---------- геодезические утилиты (локальная плоская система) ----------

def _to_local(lat: float, lon: float, ref_lat: float, ref_lon: float) -> Tuple[float, float]:
    e = (lon - ref_lon) * M_PER_DEG * math.cos(math.radians(ref_lat))
    n = (lat - ref_lat) * M_PER_DEG
    return e, n


def _to_geodetic(e: float, n: float, ref_lat: float, ref_lon: float) -> Tuple[float, float]:
    lat = ref_lat + n / M_PER_DEG
    lon = ref_lon + e / (M_PER_DEG * math.cos(math.radians(ref_lat)))
    return lat, lon


class _PathGeom:
    """Геометрия полилинии в локальных метрах: позиция и курс по длине дуги."""

    def __init__(self, waypoints: List[Tuple[float, float]], loop: bool = True):
        self.loop = loop
        if not waypoints:
            self.ref = (0.0, 0.0)
            self.pts = [(0.0, 0.0)]
            self.cum = [0.0]
            self.total = 0.0
            return
        self.ref = waypoints[0]
        self.pts = [_to_local(lat, lon, *self.ref) for (lat, lon) in waypoints]
        self.cum = [0.0]
        for i in range(1, len(self.pts)):
            d = math.hypot(self.pts[i][0] - self.pts[i - 1][0],
                           self.pts[i][1] - self.pts[i - 1][1])
            self.cum.append(self.cum[-1] + d)
        self.total = self.cum[-1]

    def position_at(self, dist: float) -> Tuple[float, float, float]:
        """(восток_м, север_м, heading_deg) на длине дуги dist."""
        if self.total <= 1e-6 or len(self.pts) < 2:
            e, n = self.pts[0] if self.pts else (0.0, 0.0)
            return (e, n, 0.0)
        dist = (dist % self.total) if self.loop else min(max(dist, 0.0), self.total)
        seg = len(self.cum) - 2
        for i in range(1, len(self.cum)):
            if self.cum[i] >= dist:
                seg = i - 1
                break
        seg_len = self.cum[seg + 1] - self.cum[seg]
        frac = (dist - self.cum[seg]) / seg_len if seg_len > 1e-6 else 0.0
        e = self.pts[seg][0] + (self.pts[seg + 1][0] - self.pts[seg][0]) * frac
        n = self.pts[seg][1] + (self.pts[seg + 1][1] - self.pts[seg][1]) * frac
        de = self.pts[seg + 1][0] - self.pts[seg][0]
        dn = self.pts[seg + 1][1] - self.pts[seg][1]
        heading = math.degrees(math.atan2(de, dn)) % 360.0
        return (e, n, heading)

    def to_geodetic(self, e: float, n: float) -> Tuple[float, float]:
        return _to_geodetic(e, n, self.ref[0], self.ref[1])


def path_position(waypoints: List[Tuple[float, float]], speed: float,
                  t: float, loop: bool = True) -> Tuple[float, float, float]:
    """
    Позиция (lat, lon, heading_deg) в момент t вдоль полилинии waypoints.
    speed — м/с. При loop=True маршрут циклический.
    """
    geom = _PathGeom(waypoints, loop=loop)
    e, n, heading = geom.position_at(speed * t)
    lat, lon = geom.to_geodetic(e, n)
    return (lat, lon, heading)


# ---------- базовое поведение ----------

class Behavior:
    """База: генерирует {name: (lat, lon)} для дронов с GPS-fix."""
    name = "base"

    def __init__(self, **params):
        self.params = params
        self.swarm = None
        self._t0: Optional[float] = None
        self._center: Optional[Tuple[float, float]] = None

    def bind(self, swarm):
        self.swarm = swarm

    def start(self, names=None):
        """Фиксирует центр (центроид текущих позиций) и отсчёт времени.

        names — необязательный список имён дронов, участвующих в поведении
        (например, выбранных в узле «Флот» потока); None = все подключённые.
        """
        self._t0 = time.time()
        pts = []
        if self.swarm:
            allowed = set(names) if names is not None else None
            for l in self.swarm.connected_drones():
                if allowed is not None and l.name not in allowed:
                    continue
                s = l.state.snapshot()
                if s["gps_fix_type"] >= 3:
                    pts.append((s["lat"], s["lon"]))
        if pts:
            self._center = (sum(p[0] for p in pts) / len(pts),
                            sum(p[1] for p in pts) / len(pts))

    def elapsed(self) -> float:
        return (time.time() - self._t0) if self._t0 else 0.0

    def _gps_names(self, states: dict) -> List[str]:
        return sorted([n for n, s in states.items() if s["gps_fix_type"] >= 3])

    def compute(self, states: dict, t: float) -> Dict[str, Tuple[float, float]]:
        raise NotImplementedError


class Orbit(Behavior):
    """Дроны равноудалённо орбитают вокруг центра с угловой скоростью omega."""
    name = "orbit"

    def __init__(self, radius_m: float = 8.0, omega: float = 0.4, **kw):
        super().__init__(**kw)
        self.radius_m = radius_m
        self.omega = omega  # рад/с

    def compute(self, states, t):
        if self._center is None:
            return {}
        names = self._gps_names(states)
        n = len(names)
        if n == 0:
            return {}
        c_lat, c_lon = self._center
        targets = {}
        for i, name in enumerate(names):
            ang = 2 * math.pi * i / n + self.omega * t
            e = self.radius_m * math.cos(ang)
            nn = self.radius_m * math.sin(ang)
            targets[name] = _to_geodetic(e, nn, c_lat, c_lon)
        return targets


class Scatter(Behavior):
    """Дроны разлетаются из центральной точки на заданный радиус."""
    name = "scatter"

    def __init__(self, max_radius_m: float = 15.0, speed: float = 2.0, **kw):
        super().__init__(**kw)
        self.max_radius_m = max_radius_m
        self.speed = speed

    def compute(self, states, t):
        if self._center is None:
            return {}
        names = self._gps_names(states)
        n = len(names)
        if n == 0:
            return {}
        c_lat, c_lon = self._center
        dist = min(self.max_radius_m, self.speed * t)
        targets = {}
        for i, name in enumerate(names):
            ang = 2 * math.pi * i / n
            e = dist * math.cos(ang)
            nn = dist * math.sin(ang)
            targets[name] = _to_geodetic(e, nn, c_lat, c_lon)
        return targets


class _PathBase(Behavior):
    """Общая база для поведений с маршрутом лидера (Patrol, Column)."""

    def __init__(self, waypoints, leader_name, speed=2.0, **kw):
        super().__init__(**kw)
        self.waypoints = waypoints
        self.leader_name = leader_name
        self.speed = speed

    def _leader_pos(self, t):
        return path_position(self.waypoints, self.speed, t, loop=True)

    def _ordered_names(self, states) -> List[str]:
        """Лидер первым, затем остальные с GPS (стабильный порядок)."""
        rest = sorted([n for n in states
                       if n != self.leader_name and states[n]["gps_fix_type"] >= 3])
        if self.leader_name in states and states[self.leader_name]["gps_fix_type"] >= 3:
            return [self.leader_name] + rest
        return rest


class Patrol(_PathBase):
    """Лидер летит по маршруту, рой держит формацию (клин и т.п.)."""
    name = "patrol"

    def __init__(self, waypoints, leader_name, speed=2.0,
                 formation="wedge", spacing_m=4.0, **kw):
        super().__init__(waypoints, leader_name, speed, **kw)
        self.formation = formation
        self.spacing_m = spacing_m

    def compute(self, states, t):
        names = self._ordered_names(states)
        if not names:
            return {}
        lat, lon, _hdg = self._leader_pos(t)
        n = len(names)
        targets = apply_formation(lat, lon, self.formation, n,
                                  spacing_m=self.spacing_m)
        return {names[i]: targets[i] for i in range(n)}


class Column(_PathBase):
    """Лидер летит по маршруту, ведомые тянутся колонной следом (follow-me)."""
    name = "column"

    def __init__(self, waypoints, leader_name, speed=2.0, spacing_m=4.0, **kw):
        super().__init__(waypoints, leader_name, speed, **kw)
        self.spacing_m = spacing_m

    def compute(self, states, t):
        names = self._ordered_names(states)
        if not names:
            return {}
        lat, lon, hdg = self._leader_pos(t)
        targets = {names[0]: (lat, lon)}  # лидер на маршруте
        h = math.radians(hdg)
        # направление назад (против движения)
        back_e, back_n = -math.sin(h), -math.cos(h)
        for i, name in enumerate(names[1:], start=1):
            back = i * self.spacing_m
            e = back_e * back
            nn = back_n * back
            targets[name] = _to_geodetic(e, nn, lat, lon)
        return targets


class Boids(Behavior):
    """Стаи (boids): разделение + выравнивание + сплочение.

    Дроны держатся кучей, но не сталкиваются. Скорость соседей оценивается
    по истории их позиций.
    """
    name = "boids"

    def __init__(self, sep_radius=6.0, neighbor_radius=20.0,
                 w_sep=1.5, w_coh=0.03, w_ali=0.4, max_step=2.5, **kw):
        super().__init__(**kw)
        self.sep_radius = sep_radius
        self.neighbor_radius = neighbor_radius
        self.w_sep = w_sep
        self.w_coh = w_coh
        self.w_ali = w_ali
        self.max_step = max_step
        self._hist: Dict[str, list] = {}

    def compute(self, states, t):
        names = self._gps_names(states)
        if not names:
            return {}
        for nm in names:
            s = states[nm]
            h = self._hist.setdefault(nm, [])
            h.append((s["lat"], s["lon"], t))
            self._hist[nm] = [p for p in h if t - p[2] < 2.0][-8:]

        ref_lat = sum(states[nm]["lat"] for nm in names) / len(names)
        ref_lon = sum(states[nm]["lon"] for nm in names) / len(names)
        pos = {nm: _to_local(states[nm]["lat"], states[nm]["lon"], ref_lat, ref_lon)
               for nm in names}
        vel = {}
        for nm in names:
            h = self._hist[nm]
            if len(h) >= 2:
                (la0, lo0, t0), (la1, lo1, t1) = h[0], h[-1]
                dt = max(t1 - t0, 1e-3)
                vel[nm] = ((lo1 - lo0) * M_PER_DEG * math.cos(math.radians(la0)) / dt,
                           (la1 - la0) * M_PER_DEG / dt)
            else:
                vel[nm] = (0.0, 0.0)

        targets = {}
        for i, nm in enumerate(names):
            px, py = pos[nm]
            sx = sy = 0.0
            cx = cy = 0.0; nc = 0
            ax = ay = 0.0; na = 0
            for j, om in enumerate(names):
                if i == j:
                    continue
                ox, oy = pos[om]
                dx, dy = px - ox, py - oy
                d = math.hypot(dx, dy)
                if d < 1e-6:
                    continue
                if d < self.sep_radius:
                    sx += dx / d; sy += dy / d
                if d < self.neighbor_radius:
                    cx += ox; cy += oy; nc += 1
                    ax += vel[om][0]; ay += vel[om][1]; na += 1
            fx = self.w_sep * sx
            fy = self.w_sep * sy
            if nc:
                fx += self.w_coh * (cx / nc - px)
                fy += self.w_coh * (cy / nc - py)
            if na:
                fx += self.w_ali * (ax / na - vel[nm][0])
                fy += self.w_ali * (ay / na - vel[nm][1])
            mag = math.hypot(fx, fy)
            if mag > self.max_step:
                fx *= self.max_step / mag
                fy *= self.max_step / mag
            targets[nm] = _to_geodetic(px + fx, py + fy, ref_lat, ref_lon)
        return targets


class Coverage(Behavior):
    """Равномерное покрытие прямоугольной территории (сетка ячеек)."""
    name = "coverage"

    def __init__(self, width_m=40.0, height_m=40.0, center=None, **kw):
        super().__init__(**kw)
        self.width_m = width_m
        self.height_m = height_m
        self._center_override = center

    def compute(self, states, t):
        names = self._gps_names(states)
        n = len(names)
        c = self._center_override or self._center
        if n == 0 or c is None:
            return {}
        cols = max(1, int(math.ceil(math.sqrt(n))))
        rows = max(1, int(math.ceil(n / cols)))
        se = self.width_m / cols
        sn = self.height_m / rows
        targets = {}
        for i, nm in enumerate(names):
            r, col = divmod(i, cols)
            e = (col + 0.5) * se - self.width_m / 2
            nn = (r + 0.5) * sn - self.height_m / 2
            targets[nm] = _to_geodetic(e, nn, c[0], c[1])
        return targets


class Perimeter(Behavior):
    """Патрулирование замкнутого маршрута (периметра): дроны равномерно
    распределены по длине и движутся с скоростью speed."""
    name = "perimeter"

    def __init__(self, vertices: List[Tuple[float, float]], speed=2.0, **kw):
        super().__init__(**kw)
        self.vertices = list(vertices)
        if len(self.vertices) >= 2:
            self.vertices.append(self.vertices[0])  # замкнуть петлю
        self.speed = speed
        self._geom: Optional[_PathGeom] = None

    def start(self, names=None):
        super().start(names=names)
        self._geom = _PathGeom(self.vertices, loop=True)

    def compute(self, states, t):
        if self._geom is None:
            self._geom = _PathGeom(self.vertices, loop=True)
        names = self._gps_names(states)
        n = len(names)
        if n == 0 or self._geom.total <= 0:
            return {}
        L = self._geom.total
        targets = {}
        for i, nm in enumerate(names):
            dist = (i * L / n) + self.speed * t   # равномерный сдвиг по периметру
            e, nn, _hdg = self._geom.position_at(dist)
            targets[nm] = self._geom.to_geodetic(e, nn)
        return targets


# ---------- раннер ----------

_UNSET = object()


class BehaviorRunner:
    """Исполняет поведение в фоновом контуре, рассылая goto всем дронам.

    Через арбитра автоматизации (если он есть у роя или передан явно) поведение
    становится активным сценарием kind="behavior": новый сценарий, failsafe,
    E-STOP или ручная команда его отменяют, и раннер перестаёт слать goto.
    Перед началом дрон на земле переводится в GUIDED, вооружается и взлетает.
    """

    def __init__(self, swarm, behavior: Behavior,
                 cruise_alt: float = 10.0, control_hz: float = 2.0,
                 arbiter=_UNSET, auto_takeoff: bool = True,
                 on_event: Optional[Callable[[str, dict], None]] = None,
                 drone_names: Optional[Iterable[str]] = None):
        self.swarm = swarm
        self.behavior = behavior
        self.cruise_alt = cruise_alt
        self.control_hz = control_hz
        self.arbiter = (getattr(swarm, "arbiter", None) if arbiter is _UNSET
                        else arbiter)
        self.auto_takeoff = auto_takeoff
        self.on_event = on_event
        # Ограничение поведения подмножеством дронов (например, из узла
        # «Флот» потока). None = все подключённые дроны.
        self.drone_names = (list(drone_names) if drone_names is not None else None)
        self._running = False
        self._claimed = False
        self._thread: Optional[threading.Thread] = None
        self.cycles = 0
        self.last_targets: Dict[str, Tuple[float, float]] = {}

    @property
    def running(self) -> bool:
        return bool(self._running and self._thread is not None and self._thread.is_alive())

    def _emit(self, kind: str, **payload):
        if self.on_event is not None:
            try:
                self.on_event(kind, payload)
            except Exception:  # noqa: BLE001
                pass

    def _log(self, text: str, level: str = "info"):
        self._emit("log", level=level, text=text)

    def _cancelled(self) -> bool:
        if not self._running:
            return True
        if self.arbiter is not None and not self.arbiter.is_owner(self):
            return True
        return False

    def start(self):
        if self.running:
            return
        self._running = True
        self._claimed = False
        if self.arbiter is not None:
            self.arbiter.claim("behavior", self)
            self._claimed = True
        self.behavior.bind(self.swarm)
        self.behavior.start(names=self.drone_names)
        self.cycles = 0
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name=f"behavior-{self.behavior.name}")
        self._thread.start()

    def stop(self, hold: bool = False, timeout: float = 2.0):
        """Остановить. hold=True — дополнительно удержать дроны в LOITER (оператор)."""
        self._running = False
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=timeout)
        if self._claimed and self.arbiter is not None and self.arbiter.is_owner(self):
            self.arbiter.release(self)
        self._claimed = False
        if hold:
            for link in self._active_links().values():
                try:
                    link.set_mode("LOITER")
                except Exception:  # noqa: BLE001
                    pass

    def _active_links(self) -> dict:
        """Подключённые дроны, участвующие в поведении (с учётом drone_names)."""
        allowed = set(self.drone_names) if self.drone_names is not None else None
        return {l.name: l for l in self.swarm.connected_drones()
                if allowed is None or l.name in allowed}

    def _ensure_airborne(self, links: dict):
        alt = float(self.cruise_alt)
        to_fly: Dict[str, float] = {}
        for name, link in links.items():
            if self._cancelled():
                return
            st = link.state
            if st.connected and st.armed and float(st.altitude_m or 0.0) > 1.0:
                continue
            link.set_mode("GUIDED")
            if not st.armed and not link.arm():
                self._log(f"{name}: Arm не подтверждён ({link.last_ack_text})", "warn")
                continue
            link.takeoff(alt)
            to_fly[name] = alt
        if not to_fly:
            return
        self._log("Авто-взлёт: " + ", ".join(f"{n} → {a:.0f} м" for n, a in to_fly.items()))
        deadline = time.time() + max(15.0, alt / 1.5 + 12.0)
        while time.time() < deadline and not self._cancelled():
            if all((not links[n].state.armed)
                   or links[n].state.altitude_m >= a - 0.8
                   for n, a in to_fly.items()):
                return
            time.sleep(0.15)
        if not self._cancelled():
            self._log("Не все дроны набрали высоту (таймаут)", "warn")

    def _loop(self):
        dt = 1.0 / self.control_hz
        try:
            if self.auto_takeoff:
                links = self._active_links()
                if links:
                    self._ensure_airborne(links)
            while not self._cancelled():
                try:
                    states = {l.name: l.state.snapshot()
                              for l in self._active_links().values()}
                    t = self.behavior.elapsed()
                    targets = self.behavior.compute(states, t)
                    for name, (lat, lon) in targets.items():
                        if self._cancelled():
                            break
                        link = self.swarm.get(name)
                        if not link or not link.state.connected:
                            continue
                        if link.state.flight_mode != "GUIDED":
                            link.set_mode("GUIDED")
                        link.goto(lat, lon, self.cruise_alt, wait_ack=False)
                    self.last_targets = targets
                    self.cycles += 1
                except Exception:  # noqa: BLE001
                    pass
                end = time.time() + dt
                while time.time() < end and not self._cancelled():
                    time.sleep(min(0.05, max(0.0, end - time.time())))
        finally:
            self._running = False
            if self._claimed and self.arbiter is not None and self.arbiter.is_owner(self):
                self.arbiter.release(self)
                self._claimed = False