"""
failsafe.py — предполётная проверка и супервизор отказов (failsafe).

preflight_check(state, purpose, safety_cfg) — список замечаний
    [{level: "error"|"warn", text}]; ошибки блокируют действие.

FailsafeSupervisor(swarm, safety_cfg, on_event, arbiter) — фоновый поток
    с шагом 0.5 с (tick() доступен для тестов):
      • низкий заряд: предупреждение < battery_warn_pct; < battery_critical_pct
        (вооружён или высота > 1 м) → failsafe_action один раз;
      • потеря связи: connected True→False у вооружённого дрона → событие;
      • потеря GPS: fix < 3 или спутников < gps_min_sats дольше
        gps_loss_grace_s (вооружён, alt > 2 м) → предупреждение + LOITER один раз;
      • геозона: включена, вооружён, дальше geofence_radius_m от HOME станции
        дольше 1 с → failsafe_action один раз до возврата в зону;
      • EKF: ekf_ok=False у вооружённого → предупреждение (один раз).

Перед действием вызывается arbiter.abort() — активный сценарий отменяется;
после failsafe автоматика не возобновляется. emergency_stop() — E-STOP:
abort() и параллельно выбранное действие всем подключённым дронам.
"""

from __future__ import annotations

import math
import threading
import time
from typing import Any, Callable, Optional

from .mission import haversine_m

_ACTION_TEXT = {"loiter": "LOITER", "rtl": "RTL", "land": "посадка"}


# ---------- предполётная проверка ----------

def preflight_check(state: dict, purpose: str, safety_cfg: Optional[dict] = None) -> list[dict]:
    """Проверяет готовность дрона к действию. Возвращает список замечаний."""
    st = state or {}
    sf = safety_cfg or {}
    purpose = str(purpose or "arm").lower()
    out: list[dict] = []

    def err(text: str):
        out.append({"level": "error", "text": text})

    def warn(text: str):
        out.append({"level": "warn", "text": text})

    connected = bool(st.get("connected", False))
    if not connected:
        err("нет связи с дроном")

    fix = int(st.get("gps_fix_type", 0) or 0)
    sats = int(st.get("satellites", 0) or 0)
    min_sats = int(sf.get("gps_min_sats", 6) or 6)
    if fix < 3:
        err(f"нет GPS-фикса (fix {fix}, нужен 3D)")
    if sats < min_sats:
        err(f"мало спутников: {sats} (нужно не меньше {min_sats})")

    if not bool(st.get("ekf_ok", True)):
        err("EKF не готов (нет навигационного решения)")

    bat = st.get("battery_remaining", -1)
    try:
        bat = float(bat)
    except (TypeError, ValueError):
        bat = -1.0
    warn_pct = float(sf.get("battery_warn_pct", 30.0))
    crit_pct = float(sf.get("battery_critical_pct", 20.0))
    if bat >= 0:
        if bat < crit_pct:
            err(f"заряд {bat:.0f}% ниже критического ({crit_pct:.0f}%)")
        elif bat < warn_pct:
            warn(f"заряд {bat:.0f}% ниже предупреждающего ({warn_pct:.0f}%)")

    armed = bool(st.get("armed", False))
    alt = float(st.get("alt_m", 0.0) or 0.0)

    if purpose == "arm":
        if armed:
            warn("дрон уже вооружён")
    elif purpose == "launch":
        pass
    elif purpose == "set_home":
        alt_amsl = st.get("altitude_amsl_m")
        home_alt = st.get("home_alt_m")
        have_alt = (isinstance(alt_amsl, (int, float)) and alt_amsl not in (0, None)) or \
                   (isinstance(home_alt, (int, float)) and home_alt not in (0, None)) or \
                   bool(st.get("home_valid", False))
        if not have_alt:
            err("неизвестна высота AMSL для HOME: укажите home_alt_m в профиле дрона")
    # HOME
    if not bool(st.get("home_valid", False)):
        if purpose == "set_home":
            pass  # для set_home важна высота, координаты задаём сами
        else:
            warn("HOME не задан (нет HOME_POSITION) — дрон может не вернуться по RTL")
    elif purpose in ("arm", "takeoff", "launch") and not armed and alt > 1.0:
        warn("дрон в воздухе — команда Arm не требуется")

    return out


def preflight_blocking(checks: list[dict]) -> bool:
    return any(c.get("level") == "error" for c in checks or [])


# ---------- супервизор ----------

class FailsafeSupervisor:
    """Следит за телеметрией и применяет правила безопасности."""

    def __init__(self, swarm: Any, safety_cfg: Optional[dict] = None,
                 on_event: Optional[Callable[[dict], None]] = None,
                 arbiter: Any = None, tick_s: float = 0.5):
        self.swarm = swarm
        self.safety_cfg = dict(safety_cfg or {})
        self.on_event = on_event
        if arbiter is not None:
            self.arbiter = arbiter
        else:
            self.arbiter = getattr(swarm, "arbiter", None)
        self.tick_s = float(tick_s)

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self.history: list[dict] = []

        # состояние правил по дронам
        self._prev: dict[str, dict] = {}          # name -> {connected, armed, alt}
        self._gps_since: dict[str, float] = {}
        self._gps_fired: set[str] = set()
        self._geo_since: dict[str, float] = {}
        self._geo_fired: set[str] = set()
        self._batt_warned: set[str] = set()
        self._batt_fired: set[str] = set()
        self._link_fired: set[str] = set()
        self._ekf_fired: set[str] = set()

    # ---------- жизненный цикл ----------

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="failsafe-supervisor")
        self._thread.start()

    def stop(self):
        self._stop.set()
        t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                pass
            self._stop.wait(self.tick_s)

    # ---------- события ----------

    def _emit(self, rule: str, drone: str, level: str, action: Optional[str],
              text: str, **extra) -> dict:
        ev = {"kind": "failsafe", "rule": rule, "drone": drone, "level": level,
              "action": action, "text": text, "t": time.time()}
        ev.update(extra)
        with self._lock:
            self.history.append(ev)
            if len(self.history) > 300:
                del self.history[:-300]
        cb = self.on_event
        if cb is not None:
            try:
                cb(dict(ev))
            except Exception:  # noqa: BLE001
                pass
        return ev

    # ---------- действие ----------

    def _action_for(self, action: Optional[str]) -> str:
        act = str(action or self.safety_cfg.get("failsafe_action") or "rtl").lower()
        if act not in ("loiter", "rtl", "land"):
            act = "rtl"
        return act

    def _apply_action(self, link: Any, action: str) -> bool:
        try:
            if action == "loiter":
                return bool(link.set_mode("LOITER"))
            if action == "rtl":
                return bool(link.rtl())
            if action == "land":
                return bool(link.land())
        except Exception:  # noqa: BLE001
            return False
        return False

    def _abort_automation(self, reason: str = "failsafe"):
        ab = self.arbiter
        if ab is None:
            return
        try:
            ab.abort(reason=reason)
        except Exception:  # noqa: BLE001
            pass

    def _trigger(self, rule: str, drone: str, action: str, text: str) -> dict:
        """Отменяет автоматику и шлёт действие дрону."""
        self._abort_automation("failsafe")
        link = self.swarm.get(drone) if hasattr(self.swarm, "get") else None
        ok = False
        if link is not None and link.state.connected:
            ok = self._apply_action(link, action)
        return self._emit(rule, drone, "critical", action, text, ok=ok)

    # ---------- правила ----------

    def tick(self, now: Optional[float] = None) -> list[dict]:
        """Один шаг правил. Возвращает события этого шага (для тестов)."""
        now = time.time() if now is None else float(now)
        sf = self.safety_cfg
        warn_pct = float(sf.get("battery_warn_pct", 30.0))
        crit_pct = float(sf.get("battery_critical_pct", 20.0))
        gps_grace = float(sf.get("gps_loss_grace_s", 3.0))
        geo_enabled = bool(sf.get("geofence_enabled", False))
        geo_radius = float(sf.get("geofence_radius_m", 300.0))
        min_sats = int(sf.get("gps_min_sats", 6) or 6)
        default_action = self._action_for(None)

        station = {}
        try:
            station = self.swarm.station_cfg() if hasattr(self.swarm, "station_cfg") else {}
        except Exception:  # noqa: BLE001
            station = {}
        home_lat = float(station.get("home_lat", 0.0) or 0.0)
        home_lon = float(station.get("home_lon", 0.0) or 0.0)

        events: list[dict] = []
        try:
            states = self.swarm.all_states()
        except Exception:  # noqa: BLE001
            return events
        names = set(states.keys())

        # очистка состояний исчезнувших дронов
        for store in (self._prev,):
            for n in list(store.keys()):
                if n not in names:
                    store.pop(n, None)

        for name, st in states.items():
            connected = bool(st.get("connected", False))
            armed = bool(st.get("armed", False))
            alt = float(st.get("alt_m", 0.0) or 0.0)
            prev = self._prev.get(name)
            # --- потеря связи: переход connected True -> False у вооружённого ---
            if prev is not None:
                was_armed = bool(prev.get("armed", False))
                if prev.get("connected") and not connected:
                    if was_armed and name not in self._link_fired:
                        self._link_fired.add(name)
                        events.append(self._emit(
                            "link", name, "alarm", None,
                            f"{name}: потеря связи — дрон был вооружён ({alt:.0f} м). "
                            "Команды недоступны, на борту работает FS_THR_ENABLE"))
                elif connected and not prev.get("connected"):
                    self._link_fired.discard(name)
            self._prev[name] = {"connected": connected, "armed": armed, "alt": alt}

            if not connected:
                # пока связи нет — таймеры/действия недоступны, но состояние сбрасываем
                self._gps_since.pop(name, None)
                self._geo_since.pop(name, None)
                continue

            # --- низкий заряд ---
            bat = st.get("battery_remaining", -1)
            try:
                bat = float(bat)
            except (TypeError, ValueError):
                bat = -1.0
            if bat >= 0:
                if bat < warn_pct:
                    if name not in self._batt_warned and bat >= crit_pct:
                        self._batt_warned.add(name)
                        events.append(self._emit(
                            "battery", name, "warn", None,
                            f"{name}: заряд {bat:.0f}% ниже предупреждающего ({warn_pct:.0f}%)"))
                elif bat >= warn_pct + 2.0:
                    self._batt_warned.discard(name)
                if bat < crit_pct and (armed or alt > 1.0):
                    if name not in self._batt_fired:
                        self._batt_fired.add(name)
                        ev = self._trigger(
                            "battery", name, default_action,
                            f"{name}: критический заряд {bat:.0f}% (< {crit_pct:.0f}%) — "
                            f"{_ACTION_TEXT[default_action]}")
                        events.append(ev)
                elif bat >= crit_pct + 2.0 or (not armed and alt <= 1.0):
                    self._batt_fired.discard(name)
                if bat >= crit_pct + 2.0:
                    self._batt_warned.discard(name)

            # --- потеря GPS ---
            fix = int(st.get("gps_fix_type", 0) or 0)
            sats = int(st.get("satellites", 0) or 0)
            gps_bad = (fix < 3) or (sats < min_sats)
            if gps_bad and armed and alt > 2.0:
                since = self._gps_since.setdefault(name, now)
                if (now - since) >= gps_grace and name not in self._gps_fired:
                    self._gps_fired.add(name)
                    ev = self._trigger(
                        "gps", name, "loiter",
                        f"{name}: потеря GPS (fix {fix}, спутников {sats}) дольше "
                        f"{gps_grace:.0f} с — LOITER")
                    events.append(ev)
            else:
                self._gps_since.pop(name, None)
                if not gps_bad:
                    self._gps_fired.discard(name)

            # --- геозона ---
            if geo_enabled and armed and (home_lat or home_lon):
                lat = float(st.get("lat", 0.0) or 0.0)
                lon = float(st.get("lon", 0.0) or 0.0)
                dist = haversine_m(home_lat, home_lon, lat, lon)
                if dist > geo_radius:
                    since = self._geo_since.setdefault(name, now)
                    if (now - since) >= 1.0 and name not in self._geo_fired:
                        self._geo_fired.add(name)
                        ev = self._trigger(
                            "geofence", name, default_action,
                            f"{name}: выход за геозону ({dist:.0f} м > {geo_radius:.0f} м) — "
                            f"{_ACTION_TEXT[default_action]}")
                        events.append(ev)
                else:
                    self._geo_since.pop(name, None)
                    self._geo_fired.discard(name)
            else:
                self._geo_since.pop(name, None)
                if not armed:
                    self._geo_fired.discard(name)

            # --- EKF ---
            if armed and not bool(st.get("ekf_ok", True)):
                if name not in self._ekf_fired:
                    self._ekf_fired.add(name)
                    events.append(self._emit(
                        "ekf", name, "warn", None,
                        f"{name}: EKF не готов (нет навигационного решения)"))
            elif bool(st.get("ekf_ok", True)):
                self._ekf_fired.discard(name)

        return events

    # ---------- E-STOP ----------

    def emergency_stop(self, action: Optional[str] = None) -> dict[str, bool]:
        """E-STOP: отменить автоматику и параллельно применить действие всем."""
        act = str(action or self.safety_cfg.get("emergency_action") or "loiter").lower()
        if act not in ("loiter", "rtl", "land"):
            act = "loiter"
        self._abort_automation("estop")
        links = list(self.swarm.connected_drones())
        results: dict[str, bool] = {}
        if not links:
            self._emit_action_event("estop", act, results, 0)
            return results

        def run(link):
            return self._apply_action(link, act)

        threads = []
        for link in links:
            t = threading.Thread(target=lambda l=link: results.__setitem__(l.name, run(l)),
                                 daemon=True)
            threads.append(t)
            t.start()
        for t in threads:
            t.join(timeout=6.0)
        for link in links:
            results.setdefault(link.name, False)
        self._emit_action_event("estop", act, results, len(links))
        return results

    def _emit_action_event(self, rule: str, act: str, results: dict, total: int):
        ok = sum(1 for v in results.values() if v)
        self._emit(rule, "*", "critical", act,
                   f"E-STOP: {_ACTION_TEXT[act]} — подтверждено {ok} из {total}",
                   results=dict(results))
