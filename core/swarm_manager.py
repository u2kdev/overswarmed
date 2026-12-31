"""
swarm_manager.py — Координация нескольких дронов.

Отвечает за:
  - создание/подключение DroneLink для каждого дрона из конфига
    (одинаковые serial-строки автоматически получают общую шину MavlinkBus);
  - параллельное идемпотентное connect_all();
  - фоновое переподключение с backoff 1 → 2 → 4 → 8 с;
  - массовые команды (параллельно по подключённым дронам);
  - роли/лидер (leader | follower) с временным заместителем;
  - аварийный стоп E-STOP (через AutomationArbiter, если он задан).
"""

from __future__ import annotations

import concurrent.futures as _cf
import threading
import time
from typing import Any, Callable, Optional

from .config_store import ConfigError, is_serial_endpoint
from .drone_link import DroneLink, DroneState
from .mavlink_bus import MavlinkBus


class SwarmManager:
    """Управляет пулом дронов (роем)."""

    BACKOFF = (1.0, 2.0, 4.0, 8.0)

    def __init__(self, config: dict, arbiter: Any = None,
                 on_event: Optional[Callable[[str, dict], None]] = None,
                 auto_reconnect: bool = True):
        self.config = config or {}
        self.drones: dict[int, DroneLink] = {}   # sysid -> link
        self._by_name: dict[str, DroneLink] = {}
        self.buses: dict[str, MavlinkBus] = {}
        self.arbiter = arbiter
        self.on_event = on_event
        self.auto_reconnect = auto_reconnect

        # роли из конфига: порядок дронов + роль
        self._order: list[str] = []
        self._roles: dict[str, str] = {}
        for i, d in enumerate(self._config_drones()):
            name = str(d.get("name", f"drone{i + 1}"))
            role = str(d.get("role", "") or "").lower()
            if role not in ("leader", "follower"):
                role = "leader" if i == 0 else "follower"
            if role == "leader" and any(r == "leader" for r in self._roles.values()):
                role = "follower"
            self._order.append(name)
            self._roles[name] = role
        if self._order and not any(r == "leader" for r in self._roles.values()):
            self._roles[self._order[0]] = "leader"
        self._active_leader: Optional[str] = None

        self._connect_lock = threading.RLock()
        self._leader_lock = threading.RLock()
        self._sup_stop = threading.Event()
        self._sup_thread: Optional[threading.Thread] = None
        self._backoff: dict[str, int] = {}
        self._next_retry: dict[str, float] = {}
        self._closing = False

    # ---------- конфиг ----------

    def _config_drones(self) -> list[dict]:
        drones = self.config.get("drones") if isinstance(self.config, dict) else None
        return [d for d in (drones or []) if isinstance(d, dict)]

    def station_cfg(self) -> dict:
        st = self.config.get("station") if isinstance(self.config, dict) else None
        return dict(st) if isinstance(st, dict) else {}

    def safety_cfg(self) -> dict:
        sf = self.config.get("safety") if isinstance(self.config, dict) else None
        return dict(sf) if isinstance(sf, dict) else {}

    def defaults_cfg(self) -> dict:
        df = self.config.get("defaults") if isinstance(self.config, dict) else None
        return dict(df) if isinstance(df, dict) else {}

    # ---------- события ----------

    def _emit(self, kind: str, **payload):
        cb = self.on_event
        if cb is not None:
            try:
                cb(kind, payload)
            except Exception:  # noqa: BLE001
                pass

    # ---------- жизненный цикл ----------

    def _stop_supervisor(self):
        self._sup_stop.set()
        t, self._sup_thread = self._sup_thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)

    def _start_supervisor(self):
        if not self.auto_reconnect or self._closing:
            return
        if self._sup_thread is not None and self._sup_thread.is_alive():
            return
        self._sup_stop.clear()
        self._sup_thread = threading.Thread(target=self._supervise, daemon=True,
                                            name="swarm-reconnect")
        self._sup_thread.start()

    def connect_all(self, timeout: float = 10.0) -> dict[str, bool]:
        """Подключает все дроны из конфига параллельно и идемпотентно."""
        with self._connect_lock:
            self._closing = False
            self._stop_supervisor()
            # закрываем старые ссылки (кроме случая, когда уже подключены и живы)
            existing = dict(self._by_name)
            old_ok = {n: l.state.connected for n, l in existing.items()}
            new_drones = self._config_drones()
            new_names = [str(d.get("name", f"drone{i + 1}")) for i, d in enumerate(new_drones)]
            if existing and all(n in old_ok and old_ok[n] for n in new_names) \
                    and set(new_names) == set(existing.keys()):
                # уже подключены — возвращаем как есть (идемпотентность)
                return {n: True for n in new_names}
            self._close_links_locked()

            links: list[DroneLink] = []
            for i, d in enumerate(new_drones):
                name = str(d.get("name", f"drone{i + 1}"))
                sysid = int(d.get("sysid", i + 1))
                conn = str(d.get("connection", ""))
                bus = None
                if is_serial_endpoint(conn):
                    bus = self.buses.get(conn)
                    if bus is None:
                        bus = MavlinkBus(conn)
                        self.buses[conn] = bus
                link = DroneLink(name, sysid, conn, bus=bus)
                link.on_event = self._link_event_cb(name)
                self.drones[sysid] = link
                self._by_name[name] = link
                links.append(link)
                self._backoff[name] = 0
                self._next_retry[name] = 0.0

            results: dict[str, bool] = {}
            if links:
                with _cf.ThreadPoolExecutor(max_workers=len(links)) as pool:
                    futs = {pool.submit(link.connect, timeout): link for link in links}
                    for fut in _cf.as_completed(futs):
                        link = futs[fut]
                        try:
                            results[link.name] = bool(fut.result())
                        except Exception as e:  # noqa: BLE001
                            link.last_error = str(e)
                            results[link.name] = False
        self._refresh_leader()
        self._start_supervisor()
        return results

    def _link_event_cb(self, name: str):
        def cb(kind: str, payload: dict):
            self._emit(kind, drone=name, **dict(payload or {}))
            if kind in ("connected", "disconnected"):
                self._refresh_leader()
        return cb

    def _close_links_locked(self):
        for link in list(self._by_name.values()):
            try:
                link.close_connection()
            except Exception:  # noqa: BLE001
                pass
        for bus in list(self.buses.values()):
            try:
                bus.close()
            except Exception:  # noqa: BLE001
                pass
        self.drones.clear()
        self._by_name.clear()
        self.buses.clear()

    def close_all(self):
        """Останавливает переподключение и закрывает все соединения."""
        self._closing = True
        self._stop_supervisor()
        with self._connect_lock:
            self._close_links_locked()

    close = close_all

    # ---------- переподключение ----------

    def _supervise(self):
        while not self._sup_stop.is_set() and not self._closing:
            now = time.time()
            for link in list(self._by_name.values()):
                if self._sup_stop.is_set():
                    return
                if link.state.connected:
                    self._backoff[link.name] = 0
                    continue
                if now < self._next_retry.get(link.name, 0.0):
                    continue
                try:
                    ok = link.connect(timeout=1.5)
                except Exception:  # noqa: BLE001
                    ok = False
                if ok:
                    self._backoff[link.name] = 0
                    self._next_retry[link.name] = 0.0
                else:
                    n = min(self._backoff.get(link.name, 0) + 1, len(self.BACKOFF))
                    self._backoff[link.name] = n
                    self._next_retry[link.name] = time.time() + self.BACKOFF[n - 1]
            self._sup_stop.wait(0.25)

    def apply_config(self, cfg: dict) -> bool:
        """Применяет новый конфиг на лету.

        Если состав/подключения/роли дронов не изменились — активные соединения
        сохраняются (обновляются только station/defaults/safety). Иначе старые
        соединения закрываются, а новые появятся при следующем connect_all().
        Возвращает True, если соединения сохранены.
        """
        cfg = cfg if isinstance(cfg, dict) else {}
        old_drones = self._config_drones()
        new_drones = [d for d in (cfg.get("drones") or []) if isinstance(d, dict)]

        def sig(ds):
            return [(str(d.get("name", f"drone{i + 1}")), d.get("sysid", i + 1),
                     str(d.get("connection", "")), str(d.get("role", "") or ""))
                    for i, d in enumerate(ds)]

        changed = sig(old_drones) != sig(new_drones)
        if changed and self._by_name:
            self.close_all()
            self._closing = False
            self._active_leader = None
        self.config = cfg
        self._order = []
        self._roles = {}
        for i, d in enumerate(new_drones):
            name = str(d.get("name", f"drone{i + 1}"))
            role = str(d.get("role", "") or "").lower()
            if role not in ("leader", "follower"):
                role = "leader" if i == 0 else "follower"
            if role == "leader" and any(r == "leader" for r in self._roles.values()):
                role = "follower"
            self._order.append(name)
            self._roles[name] = role
        if self._order and not any(r == "leader" for r in self._roles.values()):
            self._roles[self._order[0]] = "leader"
        self._refresh_leader()
        return not changed

    # ---------- доступ ----------

    def get(self, name_or_sysid) -> Optional[DroneLink]:
        if isinstance(name_or_sysid, int):
            return self.drones.get(name_or_sysid)
        return self._by_name.get(name_or_sysid)

    def names(self) -> list[str]:
        return list(self._by_name.keys())

    def all_states(self) -> dict[str, dict]:
        """Снимок состояния всех дронов: {name: state_dict}."""
        return {link.name: link.state.snapshot() for link in self._by_name.values()}

    def connected_drones(self) -> list[DroneLink]:
        return [l for l in self._by_name.values() if l.state.connected]

    # ---------- роли / лидер ----------

    def configured_leader(self) -> Optional[str]:
        for n in self._order:
            if self._roles.get(n) == "leader":
                return n
        return None

    def role_of(self, name: str) -> str:
        return self._roles.get(name, "follower")

    def is_configured_leader(self, name: str) -> bool:
        return self._roles.get(name) == "leader"

    def leader_name(self) -> Optional[str]:
        """Активный лидер: штатный, если на связи; иначе первый подключённый."""
        conf = self.configured_leader()
        if conf is not None:
            link = self._by_name.get(conf)
            if link is not None and link.state.connected:
                return conf
        for n in self._order:
            link = self._by_name.get(n)
            if link is not None and link.state.connected:
                return n
        for link in self._by_name.values():
            if link.state.connected:
                return link.name
        return conf

    def _refresh_leader(self):
        new = self.leader_name()
        with self._leader_lock:
            old = self._active_leader
            if new == old:
                return
            self._active_leader = new
        if old is not None and new != old:
            conf = self.configured_leader()
            if new != conf:
                self._emit("leader_changed", leader=new, previous=old,
                           text=f"Лидер {old} недоступен — ведёт {new}")
            else:
                self._emit("leader_changed", leader=new, previous=old,
                           text=f"Лидер {new} снова на связи")

    @property
    def active_leader(self) -> Optional[str]:
        return self._active_leader

    # ---------- массовые команды ----------

    def _broadcast(self, fn, *args, **kwargs) -> dict[str, bool]:
        """Применяет fn(link, ...) ко всем подключённым дронам параллельно."""
        links = self.connected_drones()
        results: dict[str, bool] = {}
        if not links:
            return results
        with _cf.ThreadPoolExecutor(max_workers=min(8, len(links))) as pool:
            futs = {}
            for link in links:
                futs[pool.submit(self._safe_call, fn, link, args, kwargs)] = link
            for fut in _cf.as_completed(futs):
                link = futs[fut]
                try:
                    results[link.name] = bool(fut.result())
                except Exception:  # noqa: BLE001
                    results[link.name] = False
        return results

    @staticmethod
    def _safe_call(fn, link, args, kwargs):
        try:
            return fn(link, *args, **kwargs)
        except Exception:  # noqa: BLE001
            return False

    def abort_automation(self, reason: str = "manual") -> bool:
        """Отменяет активный сценарий через арбитра (если он есть)."""
        ab = self.arbiter
        if ab is None:
            return False
        try:
            return bool(ab.abort(reason=reason))
        except Exception:  # noqa: BLE001
            return False

    def arm_all(self) -> dict[str, bool]:
        return self._broadcast(lambda l: l.arm())

    def disarm_all(self) -> dict[str, bool]:
        return self._broadcast(lambda l: l.disarm())

    def takeoff_all(self, altitude_m: float) -> dict[str, bool]:
        return self._broadcast(lambda l: l.takeoff(altitude_m))

    def land_all(self) -> dict[str, bool]:
        return self._broadcast(lambda l: l.land())

    def rtl_all(self) -> dict[str, bool]:
        return self._broadcast(lambda l: l.rtl())

    def set_mode_all(self, mode: str) -> dict[str, bool]:
        return self._broadcast(lambda l: l.set_mode(mode))

    def apply_action(self, action: str) -> dict[str, bool]:
        """Действие безопасности: loiter | rtl | land — всем подключённым."""
        action = str(action or "").lower()
        if action == "rtl":
            return self.rtl_all()
        if action == "land":
            return self.land_all()
        return self.set_mode_all("LOITER")

    def emergency_stop(self, action: Optional[str] = None) -> dict[str, bool]:
        """E-STOP: сначала отменяет автоматику, затем шлёт действие всем дронам."""
        act = action or self.safety_cfg().get("emergency_action") or "loiter"
        self.abort_automation(reason="estop")
        results = self.apply_action(act)
        self._emit("estop", action=act, results=results,
                   text=f"E-STOP: {str(act).upper()} для {len(results)} дрон(ов)")
        return results
