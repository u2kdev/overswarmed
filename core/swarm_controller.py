"""
swarm_controller.py — Контур управления роем.

Фоновый поток с частотой control_hz:
  1. читает живую позицию лидера;
  2. строит цели формации вокруг лидера (через formations.apply_formation);
  3. рассылает ведомым цели (goto fire-and-forget, без ожидания ACK);
  4. базовое избегание столкновений (расталкивание слишком близких целей);
  5. умеет менять формацию на лету (set_formation).

Лидер управляется кем-то другим (миссия/пульт) — контроллер только
следит за его позицией и строит формацию вокруг неё. Ведомые (все, кроме
лидера) управляются контроллером.
"""

from __future__ import annotations

import math
import time
import threading
from typing import Iterable, Optional

from formations import apply_formation

M_PER_DEG = 111_320.0


def _to_local(lat: float, lon: float, ref_lat: float, ref_lon: float):
    """широта/долгота -> локальные метры (восток, север) относительно ref."""
    e = (lon - ref_lon) * M_PER_DEG * math.cos(math.radians(ref_lat))
    n = (lat - ref_lat) * M_PER_DEG
    return e, n


def _to_geodetic(e: float, n: float, ref_lat: float, ref_lon: float):
    lat = ref_lat + n / M_PER_DEG
    lon = ref_lon + e / (M_PER_DEG * math.cos(math.radians(ref_lat)))
    return lat, lon


_UNSET = object()   # «не передано» → арбитр берётся из swarm; None → без арбитра


class SwarmController:
    """Удержание формации + следование за лидером + избегание столкновений.

    Если у роя есть арбитр автоматизации (или он передан явно), контроллер
    становится активным сценарием kind="behavior" и прекращает слать goto,
    как только арбитр отменил его (failsafe, E-STOP, миссия, поток).
    arbiter=None — контроллер выполняется внутри потока (FlowExecutor),
    который сам владеет арбитром.
    """

    def __init__(self, swarm, leader_name: str,
                 formation: str = "wedge", spacing_m: float = 3.0,
                 cruise_alt: float = 10.0, control_hz: float = 2.0,
                 min_separation_m: float = 2.0, alt_step_m: float = 0.0,
                 arbiter=_UNSET, drone_names: Optional[Iterable[str]] = None):
        self.swarm = swarm
        self.leader_name = leader_name
        self._preferred_leader = leader_name
        self.formation = formation
        self.spacing_m = spacing_m
        self.cruise_alt = cruise_alt
        self.control_hz = control_hz
        self.min_separation_m = min_separation_m
        self.alt_step_m = float(alt_step_m or 0.0)
        self.arbiter = (getattr(swarm, "arbiter", None) if arbiter is _UNSET
                        else arbiter)
        # Подмножество дронов (узел «Формат формации» потока); None = весь флот.
        self.drone_names = list(drone_names) if drone_names is not None else None

        self._running = False
        self._claimed = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.cycles = 0
        self.leader_changes = 0
        # {name: (отклонение_м, цель_lat, цель_lon)} по последнему циклу
        self.deviation: dict[str, float] = {}

    # ---------- жизненный цикл ----------

    @property
    def running(self) -> bool:
        return bool(self._running and self._thread is not None and self._thread.is_alive())

    def _cancelled(self) -> bool:
        if not self._running:
            return True
        if self.arbiter is not None and not self.arbiter.is_owner(self):
            return True
        return False

    def start(self):
        if self.running:
            return
        self._claimed = False
        if self.arbiter is not None:
            try:
                self.arbiter.claim("behavior", self)
                self._claimed = True
            except Exception:  # noqa: BLE001
                self._claimed = False
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="swarm-controller")
        self._thread.start()

    def stop(self, hold: bool = False, timeout: float = 2.0):
        self._running = False
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=timeout)
        if self._claimed and self.arbiter is not None and self.arbiter.is_owner(self):
            try:
                self.arbiter.release(self)
            except Exception:  # noqa: BLE001
                pass
        self._claimed = False
        if hold:
            allowed = set(self.drone_names) if self.drone_names is not None else None
            for link in self.swarm.connected_drones():
                if allowed is not None and link.name not in allowed:
                    continue
                try:
                    link.set_mode("LOITER")
                except Exception:  # noqa: BLE001
                    pass

    def wait(self, timeout: Optional[float] = None):
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=timeout)

    def set_formation(self, name: str, spacing_m: Optional[float] = None):
        """Смена формации на лету. Неизвестное имя игнорируется (с предупреждением),
        чтобы не убить контур управления."""
        from formations import FORMATIONS
        if name not in FORMATIONS:
            print(f"[controller] Предупреждение: неизвестная формация '{name}', "
                  f"оставлена '{self.formation}'. Доступны: {sorted(set(FORMATIONS))}")
            return
        with self._lock:
            self.formation = name
            if spacing_m is not None:
                self.spacing_m = spacing_m

    # ---------- контур ----------

    def _loop(self):
        dt = 1.0 / self.control_hz
        try:
            while not self._cancelled():
                try:
                    self._control_step()
                except Exception:
                    # ошибка одного цикла не убивает контур
                    pass
                end = time.time() + dt
                while time.time() < end and not self._cancelled():
                    time.sleep(min(0.05, max(0.0, end - time.time())))
        finally:
            self._running = False
            if self._claimed and self.arbiter is not None and self.arbiter.is_owner(self):
                try:
                    self.arbiter.release(self)
                except Exception:  # noqa: BLE001
                    pass
                self._claimed = False

    def _resolve_leader(self) -> Optional[str]:
        """Активный лидер: штатный, если на связи; иначе первый подключённый.

        При возвращении штатного лидера (по роли) управление возвращается ему.
        """
        allowed = set(self.drone_names) if self.drone_names is not None else None
        preferred = self._preferred_leader
        leader = self.swarm.get(preferred)
        if (leader is not None and leader.state.connected
                and (allowed is None or preferred in allowed)):
            return preferred
        cand = None
        getter = getattr(self.swarm, "leader_name", None)
        if callable(getter):
            try:
                cand = getter()
            except Exception:  # noqa: BLE001
                cand = None
        if cand and cand != preferred and (allowed is None or cand in allowed):
            link = self.swarm.get(cand)
            if link is not None and link.state.connected:
                return cand
        for link in self.swarm.connected_drones():
            if link.name != preferred and (allowed is None or link.name in allowed):
                return link.name
        return None

    def _control_step(self):
        with self._lock:
            formation = self.formation
            spacing = self.spacing_m
            alt_step = self.alt_step_m

        active_leader = self._resolve_leader()
        if active_leader is None:
            return
        if active_leader != self.leader_name:
            with self._lock:
                self.leader_name = active_leader
                self.leader_changes += 1
        leader = self.swarm.get(self.leader_name)
        if leader is None or not leader.state.connected:
            return
        ls = leader.state.snapshot()
        if ls["gps_fix_type"] < 3:
            return  # у лидера нет GPS-fix — не откуда строить формацию

        allowed = set(self.drone_names) if self.drone_names is not None else None
        followers = [l for l in self.swarm.connected_drones()
                     if l.name != self.leader_name
                     and (allowed is None or l.name in allowed)]
        if not followers:
            return

        n = len(followers) + 1  # формация включает лидера
        try:
            targets = apply_formation(ls["lat"], ls["lon"], formation, n,
                                      spacing_m=spacing)
        except Exception:
            # невалидная формация - пропускаем цикл, контур остаётся жив
            return
        # targets[0] - позиция лидера (мы его не командуюм), остальные - ведомым
        follower_targets = targets[1:]

        # избегание столкновений: расталкиваем слишком близкие цели
        follower_targets = self._avoid_collisions(ls["lat"], ls["lon"],
                                                  follower_targets)

        # отправка целей ведомым (fire-and-forget)
        dev = {}
        for i, (link, (tlat, tlon)) in enumerate(zip(followers, follower_targets)):
            if self._cancelled():
                return
            alt = float(self.cruise_alt) + (alt_step * (i + 1) if alt_step else 0.0)
            link.goto(tlat, tlon, alt, wait_ack=False)
            cur = link.state.snapshot()
            d = self._dist_m(cur["lat"], cur["lon"], tlat, tlon)
            dev[link.name] = round(d, 2)

        with self._lock:
            self.cycles += 1
            self.deviation = dev

    def _avoid_collisions(self, ref_lat: float, ref_lon: float,
                          targets: list) -> list:
        """Расталкивает цели ведомых, если они ближе min_separation_m
        к лидеру (ref) или друг к другу. Двигает только цели ведомых."""
        locs = [list(_to_local(la, lo, ref_lat, ref_lon)) for (la, lo) in targets]
        leader = [0.0, 0.0]
        for _ in range(2):
            for i in range(len(locs)):
                self._push(locs[i], leader)
                for j in range(len(locs)):
                    if i != j:
                        self._push(locs[i], locs[j])
        return [_to_geodetic(e, n, ref_lat, ref_lon) for (e, n) in locs]

    def _push(self, pt: list, other: list):
        dx = pt[0] - other[0]
        dy = pt[1] - other[1]
        d = math.hypot(dx, dy)
        if 1e-6 < d < self.min_separation_m:
            push = (self.min_separation_m - d) / 2.0
            ux, uy = dx / d, dy / d
            pt[0] += ux * push
            pt[1] += uy * push

    @staticmethod
    def _dist_m(lat1, lon1, lat2, lon2) -> float:
        dlat = (lat2 - lat1) * M_PER_DEG
        dlon = (lon2 - lon1) * M_PER_DEG * math.cos(math.radians(lat1))
        return math.hypot(dlat, dlon)

    def get_status(self) -> dict:
        """Сводка для мониторинга: формация, циклы, отклонения ведомых."""
        with self._lock:
            return {
                "formation": self.formation,
                "spacing_m": self.spacing_m,
                "cruise_alt": self.cruise_alt,
                "alt_step_m": self.alt_step_m,
                "leader_name": self.leader_name,
                "leader_changes": self.leader_changes,
                "cycles": self.cycles,
                "deviation_m": dict(self.deviation),
            }