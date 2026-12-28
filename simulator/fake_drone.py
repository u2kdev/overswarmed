"""
fake_drone.py — MAVLink-симулятор дрона ArduPilot (эталон для тестов станции).

Эмулирует ArduPilot Copter на уровне протокола MAVLink:
  - телеметрия: HEARTBEAT, GPS_RAW_INT, GLOBAL_POSITION_INT, SYS_STATUS,
    VFR_HUD, ATTITUDE, HOME_POSITION, RC_CHANNELS, RADIO_STATUS,
    EKF_STATUS_REPORT, MISSION_CURRENT, MISSION_ITEM_REACHED, STATUSTEXT;
  - команды: COMMAND_LONG (arm/disarm, takeoff, goto, land, rtl, DO_SET_HOME),
    SET_MODE, COMMAND_ACK;
  - протокол миссий (HOME в seq 0): MISSION_COUNT → MISSION_REQUEST_INT →
    MISSION_ITEM_INT → MISSION_ACK; MISSION_REQUEST_LIST/REQUEST_INT для
    выгрузки; MISSION_CLEAR_ALL; MISSION_SET_CURRENT; выполнение в AUTO;
  - параметры: PARAM_REQUEST_LIST / PARAM_REQUEST_READ / PARAM_SET
    (read-only параметры и отказ при --fault param_reject);
  - отказы через CLI: --fault ПРАВИЛО:ЗАДЕРЖКА[:ДЛИТЕЛЬНОСТЬ[:ЗНАЧЕНИЕ]]
    (gps_loss, link_drop, battery, ekf, param_reject);
  - --speed (множитель скоростей), --battery-drain-pct-per-min.

Топология: TCP-СЕРВЕР (tcpin) на фиксированный порт; станция — TCP-клиент.

Запуск:
    python simulator/fake_drone.py -n 3 --home 50.0 30.0
    python simulator/fake_drone.py -n 1 --fault gps_loss:6:10 --fault battery:20:30:15
"""

from __future__ import annotations

import math
import threading
import time
from typing import Optional, Tuple

from pymavlink import mavutil

# Числовые режимы ArduCopter
MODE = {"STABILIZE": 0, "AUTO": 3, "GUIDED": 4, "LOITER": 5,
        "RTL": 6, "LAND": 9, "POSHOLD": 19}
MODE_NAMES = {v: k for k, v in MODE.items()}

# MAV_CMD
CMD_NAV_WAYPOINT = 16
CMD_NAV_LOITER_TIME = 19
CMD_NAV_RETURN_TO_LAUNCH = 20
CMD_NAV_LAND = 21
CMD_TAKEOFF = 22
CMD_DO_SET_HOME = 179
CMD_COMPONENT_ARM_DISARM = 400

# MAV_RESULT
RES_ACCEPTED = 0
RES_TEMPORARILY_REJECTED = 1
RES_DENIED = 2
RES_UNSUPPORTED = 3
RES_FAILED = 4

# MAV_MISSION_RESULT
MISSION_ACCEPTED = 0
MISSION_ERROR = 1
MISSION_INVALID = 2
MISSION_INVALID_SEQUENCE = 11
MISSION_UNSUPPORTED = 8

# EKF flags (здоровый набор: attitude, velocity, pos horiz rel/abs, pos vert abs)
EKF_GOOD = 0x01 | 0x02 | 0x04 | 0x08 | 0x10 | 0x20

# Динамика квадрокоптера
CLIMB_RATE = 2.0      # м/с вертикальная
HSPEED = 3.0          # м/с горизонтальная
TICK_HZ = 20
M_PER_DEG_LAT = 111_320.0

SEV_INFO = 6
SEV_NOTICE = 5
SEV_WARNING = 4
SEV_CRITICAL = 2

ARRIVE_H_M = 0.8      # горизонтальный допуск прибытия в AUTO
ARRIVE_V_M = 0.5      # вертикальный допуск прибытия в AUTO


# ---------- параметры дрона ----------

# имя: (значение, read_only)
DEFAULT_PARAMS: dict[str, tuple[float, bool]] = {
    "RTL_ALT": (1500.0, False),             # см
    "RTL_ALT_FINAL": (0.0, False),
    "WPNAV_SPEED": (300.0, False),          # см/с
    "WPNAV_ACCEL": (250.0, False),
    "BATT_LOW_VOLT": (10.5, False),
    "FS_THR_ENABLE": (1.0, False),
    "PILOT_SPEED_UP": (250.0, False),
    "ARMING_CHECK": (1.0, False),
    "LAND_SPEED": (50.0, False),
    "SYSID_THISMAV": (1.0, False),
    "VEHICLE_VERSION": (450.0, True),       # только чтение
}


class Fault:
    """Запланированный отказ: правило, задержка, длительность, значение."""

    def __init__(self, rule: str, delay: float, duration: Optional[float] = None,
                 value: Optional[float] = None):
        self.rule = rule
        self.delay = max(0.0, float(delay))
        self.duration = None if duration is None else max(0.0, float(duration))
        self.value = value
        self._was_active = False

    def active(self, elapsed: float) -> bool:
        if elapsed < self.delay:
            return False
        if self.duration is None:
            return True
        return elapsed < self.delay + self.duration

    def just_changed(self, elapsed: float) -> Optional[bool]:
        act = self.active(elapsed)
        if act != self._was_active:
            self._was_active = act
            return act
        return None

    @classmethod
    def parse(cls, spec: str) -> "Fault":
        parts = str(spec).strip().split(":")
        if len(parts) < 2:
            raise ValueError(f"некорректный отказ «{spec}» (ожидается ПРАВИЛО:ЗАДЕРЖКА[:ДЛИТЕЛЬНОСТЬ[:ЗНАЧЕНИЕ]])")
        rule = parts[0].strip().lower()
        try:
            delay = float(parts[1])
            duration = float(parts[2]) if len(parts) >= 3 and parts[2] != "" else None
            value = float(parts[3]) if len(parts) >= 4 and parts[3] != "" else None
        except ValueError as e:
            raise ValueError(f"некорректные числа в отказе «{spec}»") from e
        return cls(rule, delay, duration, value)


def m_to_dlat(m: float) -> float:
    return m / M_PER_DEG_LAT


def m_to_dlon(m: float, lat: float) -> float:
    return m / (M_PER_DEG_LAT * math.cos(math.radians(lat)))


class FakeDrone:
    """Один виртуальный дрон на своём TCP-порту."""

    def __init__(self, name: str, sysid: int, port: int,
                 home: Tuple[float, float] = (50.0, 0.0),
                 speed_scale: float = 1.0,
                 battery_drain_pct_per_min: float = 1.2,
                 faults: Optional[list] = None,
                 home_alt_m: float = 150.0,
                 verbose: bool = False):
        self.name = name
        self.sysid = sysid
        self.port = port
        self.home_lat, self.home_lon = float(home[0]), float(home[1])
        self.home_alt_m = float(home_alt_m)   # AMSL, м
        self.verbose = verbose
        self.speed_scale = max(0.1, float(speed_scale))
        self.battery_drain_pct_per_min = float(battery_drain_pct_per_min)

        self.faults: list[Fault] = []
        for f in (faults or []):
            if isinstance(f, Fault):
                self.faults.append(f)
            elif isinstance(f, str):
                self.faults.append(Fault.parse(f))

        # --- состояние полёта ---
        self.armed = False
        self.mode = MODE["STABILIZE"]
        self.lat, self.lon = self.home_lat, self.home_lon
        self.alt = 0.0                 # относительная высота над HOME, м
        self.heading = 0.0             # градусы
        self.roll = 0.0                # градусы
        self.pitch = 0.0               # градусы
        self.gspeed = 0.0              # м/с
        self.climb = 0.0               # м/с
        self.throttle = 0
        self.battery = 100.0           # %
        self.current_a = 18.0          # А
        self.gps_fix = 0
        self.satellites = 0
        self.ekf_flags = EKF_GOOD
        self.rc_rssi = 200
        self.radio = {"rssi": 190, "remrssi": 185, "txbuf": 98,
                      "noise": 30, "remnoise": 28, "rxerrors": 0}
        self._was_armed = False
        self._t0 = time.time()

        # --- GUIDED / режимы ---
        self.phase = "idle"            # idle/hold/takeoff/goto/land/rtl
        self.target_alt: Optional[float] = None
        self.target_lat: Optional[float] = None
        self.target_lon: Optional[float] = None

        # --- миссия в полётнике ---
        self.mission_items: list[dict] = []
        self.current_seq = 0
        self.last_reached = -1
        self.in_auto = False
        self.auto_seq = 0
        self.auto_phase = "idle"       # idle/takeoff/goto/loiter/land/rtl/hold
        self._auto_loiter_until = 0.0
        self._staging: dict[int, dict] = {}
        self._staging_count = 0
        self._dl_pending: set[int] = set()
        self._last_req_time = 0.0
        self._req_seq: Optional[int] = None
        self._last_mission_current_sent = -1

        # --- параметры ---
        self.params: dict[str, tuple[float, bool]] = {}
        for k, (v, ro) in DEFAULT_PARAMS.items():
            val = float(self.sysid) if k == "SYSID_THISMAV" else float(v)
            self.params[k] = (val, ro)
        self.param_reject = False

        # --- связь ---
        self.conn = mavutil.mavlink_connection(
            f"tcpin:0.0.0.0:{port}", source_system=sysid)
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._gcs_seen = False
        self._gcs_sys = 255
        self._gcs_comp = 190
        self._last_statustext = 0.0
        self._link_drop = False
        self._batt_saved: Optional[float] = None

    # ---------- жизненный цикл ----------

    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name=f"sim-{self.name}")
        self._thread.start()
        print(f"[{self.name}] симулятор запущен: sysid={self.sysid} порт={self.port} "
              f"home=({self.home_lat:.5f},{self.home_lon:.5f})")

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)

    # ---------- главный цикл ----------

    def _loop(self):
        last = time.time()
        last_telemetry = 0.0
        while self._running:
            now = time.time()
            dt = min(now - last, 0.2)
            last = now

            self._process_rx()
            self._apply_faults()
            self._update(dt)

            now = time.time()
            if self._gcs_seen and not self._link_drop and (now - last_telemetry) >= 0.2:
                self._send_telemetry()
                last_telemetry = now
            # повтор запроса элемента миссии при потере пакета
            if self._req_seq is not None and (now - self._last_req_time) > 1.5:
                self._retry_mission_request()

    # ---------- отказы ----------

    def _apply_faults(self):
        elapsed = time.time() - self._t0
        link_drop = False
        for f in self.faults:
            active = f.active(elapsed)
            changed = f.just_changed(elapsed)
            if f.rule == "gps_loss":
                if active:
                    v = 1 if f.value is None else int(f.value)
                    if self.gps_fix != v:
                        self.gps_fix = v
                        self.satellites = 0
                elif changed is False:
                    self.gps_fix = 3
                    self.satellites = 12
                    self._statustext(SEV_INFO, "GPS fix regained")
            elif f.rule == "link_drop":
                if active:
                    link_drop = True
            elif f.rule == "battery":
                if changed is True:
                    self._batt_saved = self.battery
                    self.battery = 15.0 if f.value is None else float(f.value)
                elif changed is False:
                    if self._batt_saved is not None:
                        self.battery = self._batt_saved
                        self._batt_saved = None
            elif f.rule == "ekf":
                if active:
                    self.ekf_flags = 0 if f.value is None else int(f.value)
                elif changed is False:
                    self.ekf_flags = EKF_GOOD
            elif f.rule == "param_reject":
                self.param_reject = active
            else:
                if changed is True:
                    print(f"[{self.name}] неизвестное правило отказа: {f.rule}")
        self._link_drop = link_drop

    # ---------- приём команд ----------

    def _process_rx(self):
        try:
            msg = self.conn.recv_match(blocking=True, timeout=0.05)
        except Exception:
            return
        if msg is None:
            return
        self._gcs_seen = True
        try:
            src_sys = int(msg.get_srcSystem())
            src_comp = int(msg.get_srcComponent())
            if src_sys not in (0, self.sysid):
                self._gcs_sys, self._gcs_comp = src_sys, src_comp
        except Exception:
            pass
        mtype = msg.get_type()
        try:
            if mtype == "COMMAND_LONG":
                self._handle_command_long(msg)
            elif mtype == "SET_MODE":
                self._handle_set_mode(msg)
            elif mtype == "MISSION_COUNT":
                self._handle_mission_count(msg)
            elif mtype == "MISSION_ITEM_INT":
                self._handle_mission_item(msg, is_int=True)
            elif mtype == "MISSION_ITEM":
                self._handle_mission_item(msg, is_int=False)
            elif mtype == "MISSION_REQUEST_LIST":
                self._handle_mission_request_list(msg)
            elif mtype == "MISSION_REQUEST_INT":
                self._handle_mission_request(msg, want_int=True)
            elif mtype == "MISSION_REQUEST":
                self._handle_mission_request(msg, want_int=False)
            elif mtype == "MISSION_ACK":
                self._dl_pending.clear()
            elif mtype == "MISSION_CLEAR_ALL":
                self.mission_items = []
                self._send_ack_mission(MISSION_ACCEPTED)
                self.current_seq = 0
                self.in_auto = False
                self.auto_phase = "idle"
                self._send_mission_current(force=True)
            elif mtype == "MISSION_SET_CURRENT":
                self._handle_mission_set_current(msg)
            elif mtype == "PARAM_REQUEST_LIST":
                self._handle_param_request_list(msg)
            elif mtype == "PARAM_REQUEST_READ":
                self._handle_param_request_read(msg)
            elif mtype == "PARAM_SET":
                self._handle_param_set(msg)
            elif mtype == "HEARTBEAT":
                pass
        except Exception as e:  # noqa: BLE001
            print(f"[{self.name}] ошибка обработки {mtype}: {e}")

    # ---------- команды ----------

    def _ack(self, command: int, result: int = RES_ACCEPTED):
        try:
            self.conn.mav.command_ack_send(int(command), int(result))
        except Exception:
            pass

    def _statustext(self, severity: int, text: str):
        """Отправляет STATUSTEXT (не чаще 5 раз в секунду)."""
        now = time.time()
        if now - self._last_statustext < 0.2:
            return
        self._last_statustext = now
        try:
            # mavutil использует диалект v1.0, где text ожидается bytes (UTF-8)
            raw = str(text).encode("utf-8")[:50]
            self.conn.mav.statustext_send(int(severity), raw)
        except Exception:
            pass

    def _handle_command_long(self, msg):
        cmd = int(msg.command)
        p = [msg.param1, msg.param2, msg.param3, msg.param4,
             msg.param5, msg.param6, msg.param7]
        if self.verbose or cmd != CMD_NAV_WAYPOINT:
            print(f"[{self.name}] <- COMMAND_LONG #{cmd} params={p}")

        if cmd == CMD_COMPONENT_ARM_DISARM:
            if int(p[0]) == 1:
                was = self.armed
                self.armed = True
                if not was:
                    self.phase = "hold" if self.alt > 0.05 else "idle"
                    self.auto_phase = "idle"
                    self.in_auto = False
                    self._statustext(SEV_INFO, "Throttle armed")
                self._ack(cmd, RES_ACCEPTED)
            else:
                self.armed = False
                self._reset_flight()
                self.auto_phase = "idle"
                self.in_auto = False
                self._statustext(SEV_INFO, "Disarmed")
                self._ack(cmd, RES_ACCEPTED)

        elif cmd == CMD_TAKEOFF:
            alt = p[6] if p[6] not in (0, None) else (p[3] if p[3] else 10.0)
            self.mode = MODE["GUIDED"]
            self.in_auto = False
            self.target_alt = float(alt)
            self.target_lat = self.lat
            self.target_lon = self.lon
            self.phase = "takeoff"
            self._ack(cmd, RES_ACCEPTED)

        elif cmd == CMD_NAV_WAYPOINT:
            self.target_lat = float(p[4])
            self.target_lon = float(p[5])
            self.target_alt = float(p[6]) if p[6] else self.alt
            if not self.in_auto:
                self.phase = "goto"
            self._ack(cmd, RES_ACCEPTED)

        elif cmd == CMD_NAV_LOITER_TIME:
            # используется редко; трактуем как точку с ожиданием на месте
            self.target_lat = float(p[4]) or self.lat
            self.target_lon = float(p[5]) or self.lon
            self.target_alt = float(p[6]) if p[6] else self.alt
            if not self.in_auto:
                self.phase = "goto"
            self._ack(cmd, RES_ACCEPTED)

        elif cmd == CMD_NAV_LAND:
            self.in_auto = False
            self.mode = MODE["LAND"]
            self.phase = "land"
            self._ack(cmd, RES_ACCEPTED)

        elif cmd == CMD_NAV_RETURN_TO_LAUNCH:
            self.in_auto = False
            self.mode = MODE["RTL"]
            self.phase = "rtl"
            self._ack(cmd, RES_ACCEPTED)

        elif cmd == CMD_DO_SET_HOME:
            if int(round(float(p[0]))) == 1:
                lat, lon = float(p[4]), float(p[5])
                alt = float(p[6]) if p[6] else (self.home_alt_m + self.alt)
                if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
                    self._ack(cmd, RES_DENIED)
                    self._statustext(SEV_WARNING, "DO_SET_HOME: invalid coordinates")
                    return
                self.home_lat, self.home_lon = lat, lon
                self.home_alt_m = alt
            else:
                self.home_lat, self.home_lon = self.lat, self.lon
                self.home_alt_m = self.home_alt_m + self.alt
            if not self.armed and self.alt < 0.1:
                self.lat, self.lon = self.home_lat, self.home_lon
            self._send_home_position()
            self._ack(cmd, RES_ACCEPTED)

        else:
            self._ack(cmd, RES_UNSUPPORTED)

    def _handle_set_mode(self, msg):
        mode = int(msg.custom_mode)
        self.mode = mode
        print(f"[{self.name}] <- SET_MODE -> {MODE_NAMES.get(mode, mode)}")
        if mode == MODE["AUTO"]:
            self.phase = "hold" if self.alt > 0.05 else "idle"
            if self.armed and self.mission_items:
                self._auto_begin()
        elif mode == MODE["RTL"]:
            self.in_auto = False
            self.phase = "rtl"
        elif mode == MODE["LAND"]:
            self.in_auto = False
            self.phase = "land"
        elif mode == MODE["GUIDED"]:
            self.in_auto = False
            self.auto_phase = "idle"
            self.phase = "hold" if self.alt > 0.05 else "idle"
        else:
            self.in_auto = False
            self.auto_phase = "idle"
            self.phase = "hold" if self.alt > 0.05 else "idle"

    # ---------- протокол миссий ----------

    def _send_ack_mission(self, result: int):
        try:
            self.conn.mav.mission_ack_send(self._gcs_sys, self._gcs_comp, int(result))
        except Exception:
            pass

    def _send_mission_current(self, force: bool = False):
        if not force and self._last_mission_current_sent == self.current_seq:
            return
        self._last_mission_current_sent = self.current_seq
        try:
            self.conn.mav.mission_current_send(int(self.current_seq))
        except Exception:
            pass

    def _request_item(self, seq: int):
        self._req_seq = int(seq)
        self._last_req_time = time.time()
        try:
            self.conn.mav.mission_request_int_send(self._gcs_sys, self._gcs_comp, int(seq))
        except Exception:
            pass

    def _retry_mission_request(self):
        seq = self._req_seq
        if seq is None:
            return
        waited = time.time() - self._last_req_time
        if waited > 6.0:
            # станция так и не прислала элемент
            self._req_seq = None
            self._staging.clear()
            self._staging_count = 0
            self._send_ack_mission(MISSION_ERROR)
            return
        try:
            self.conn.mav.mission_request_int_send(self._gcs_sys, self._gcs_comp, int(seq))
        except Exception:
            pass

    def _handle_mission_count(self, msg):
        count = int(msg.count)
        self._staging.clear()
        self._req_seq = None
        if count <= 0:
            self.mission_items = []
            self._staging_count = 0
            self.current_seq = 0
            self._send_ack_mission(MISSION_ACCEPTED)
            self._send_mission_current(force=True)
            return
        if count > 700:
            self._send_ack_mission(MISSION_UNSUPPORTED)
            return
        self._staging_count = count
        self._request_item(0)

    def _handle_mission_item(self, msg, is_int: bool):
        seq = int(msg.seq)
        if self._staging_count <= 0 or seq >= self._staging_count:
            self._send_ack_mission(MISSION_INVALID_SEQUENCE)
            return
        if is_int:
            lat_i, lon_i = int(msg.x), int(msg.y)
        else:
            lat_i, lon_i = int(round(float(msg.x) * 1e7)), int(round(float(msg.y) * 1e7))
        item = {
            "seq": seq, "frame": int(msg.frame), "command": int(msg.command),
            "current": int(msg.current), "autocontinue": int(msg.autocontinue),
            "param1": float(msg.param1), "param2": float(msg.param2),
            "param3": float(msg.param3), "param4": float(msg.param4),
            "x": lat_i, "y": lon_i, "z": float(msg.z),
        }
        self._staging[seq] = item
        nxt = None
        for s in range(self._staging_count):
            if s not in self._staging:
                nxt = s
                break
        if nxt is None:
            self.mission_items = [self._staging[s] for s in range(self._staging_count)]
            self._staging.clear()
            self._staging_count = 0
            self._req_seq = None
            self.current_seq = min(self.current_seq, max(0, len(self.mission_items) - 1))
            self.in_auto = False
            self.auto_phase = "idle"
            self._send_ack_mission(MISSION_ACCEPTED)
            self._send_mission_current(force=True)
            self._statustext(SEV_INFO, f"Mission: {len(self.mission_items)} items")
        else:
            self._request_item(nxt)

    def _handle_mission_request_list(self, msg):
        self._dl_pending = set(range(len(self.mission_items)))
        try:
            self.conn.mav.mission_count_send(self._gcs_sys, self._gcs_comp,
                                             len(self.mission_items))
        except Exception:
            pass

    def _handle_mission_request(self, msg, want_int: bool):
        seq = int(msg.seq)
        if seq < 0 or seq >= len(self.mission_items):
            self._send_ack_mission(MISSION_INVALID_SEQUENCE)
            return
        it = self.mission_items[seq]
        try:
            if want_int:
                self.conn.mav.mission_item_int_send(
                    self._gcs_sys, self._gcs_comp, seq, it["frame"], it["command"],
                    1 if seq == self.current_seq else 0, 1,
                    it["param1"], it["param2"], it["param3"], it["param4"],
                    int(it["x"]), int(it["y"]), float(it["z"]))
            else:
                self.conn.mav.mission_item_send(
                    self._gcs_sys, self._gcs_comp, seq, it["frame"], it["command"],
                    1 if seq == self.current_seq else 0, 1,
                    it["param1"], it["param2"], it["param3"], it["param4"],
                    it["x"] / 1e7, it["y"] / 1e7, float(it["z"]))
        except Exception:
            pass

    def _handle_mission_set_current(self, msg):
        seq = int(msg.seq)
        if not self.mission_items:
            return
        if seq < 0 or seq >= len(self.mission_items):
            return
        self.current_seq = seq
        self.auto_seq = seq
        self.last_reached = seq - 1
        self._send_mission_current(force=True)
        if self.mode == MODE["AUTO"] and self.armed and self.in_auto:
            self._auto_start_item()

    # ---------- параметры ----------

    def _param_names(self) -> list[str]:
        return list(self.params.keys())

    def _send_param(self, name: str):
        if name not in self.params:
            return
        val, _ro = self.params[name]
        names = self._param_names()
        idx = names.index(name)
        try:
            self.conn.mav.param_value_send(
                name.encode("ascii")[:16], float(val),
                mavutil.mavlink.MAV_PARAM_TYPE_REAL32, len(names), idx)
        except Exception:
            pass

    def _handle_param_request_list(self, msg):
        for name in self._param_names():
            self._send_param(name)

    def _handle_param_request_read(self, msg):
        raw = msg.param_id
        if isinstance(raw, bytes):
            pid = raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore")
        else:
            pid = str(raw).split("\x00", 1)[0]
        idx = int(msg.param_index)
        if pid and pid in self.params:
            self._send_param(pid)
        elif 0 <= idx < len(self.params):
            self._send_param(self._param_names()[idx])

    def _handle_param_set(self, msg):
        raw = msg.param_id
        if isinstance(raw, bytes):
            pid = raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore")
        else:
            pid = str(raw).split("\x00", 1)[0]
        value = float(msg.param_value)
        if pid not in self.params:
            self._statustext(SEV_WARNING, f"Param {pid} not found")
            return
        cur, ro = self.params[pid]
        if ro or self.param_reject:
            # отказ: эхо со старым значением (станция увидит расхождение)
            self._send_param(pid)
            self._statustext(SEV_WARNING, f"Param {pid} write denied")
            return
        self.params[pid] = (value, False)
        self._send_param(pid)

    # ---------- миссия в AUTO ----------

    def _item_latlon(self, it: dict) -> tuple[float, float]:
        return it["x"] / 1e7, it["y"] / 1e7

    def _auto_begin(self):
        if not self.mission_items:
            return
        seq = max(0, min(self.current_seq, len(self.mission_items) - 1))
        if seq == 0 and len(self.mission_items) > 1:
            # HOME (seq 0) не выполняется как путевая точка
            seq = 1
        self.in_auto = True
        self.auto_seq = seq
        self.current_seq = seq
        self._send_mission_current(force=True)
        self._auto_start_item()

    def _auto_start_item(self):
        if not self.in_auto or not self.mission_items:
            self.auto_phase = "idle"
            return
        seq = self.auto_seq
        if seq == 0 and len(self.mission_items) > 1:
            seq = self.auto_seq = 1
        if seq < 0 or seq >= len(self.mission_items):
            self.auto_phase = "hold"
            return
        it = self.mission_items[seq]
        cmd = it["command"]
        self.current_seq = seq
        self._send_mission_current(force=True)
        if cmd == CMD_TAKEOFF:
            self.auto_phase = "takeoff"
            self.target_alt = float(it["z"])
            self.target_lat, self.target_lon = self.lat, self.lon
        elif cmd in (CMD_NAV_WAYPOINT, CMD_NAV_LOITER_TIME):
            lat, lon = self._item_latlon(it)
            if cmd == CMD_NAV_WAYPOINT and lat == 0.0 and lon == 0.0:
                # «пустая» точка — считаем достигнутой сразу
                self.auto_phase = "reached_immediate"
                return
            self.target_lat, self.target_lon = lat, lon
            self.target_alt = float(it["z"]) if it["z"] else self.alt
            if cmd == CMD_NAV_LOITER_TIME:
                self.auto_phase = "goto_loiter"
            else:
                self.auto_phase = "goto"
        elif cmd == CMD_NAV_LAND:
            self.auto_phase = "land"
        elif cmd == CMD_NAV_RETURN_TO_LAUNCH:
            self.auto_phase = "rtl"
        else:
            # неизвестная команда в AUTO — пропускаем
            self.auto_phase = "reached_immediate"

    def _auto_reach(self):
        """Текущий элемент AUTO выполнен: MISSION_ITEM_REACHED и следующий."""
        seq = self.auto_seq
        self.last_reached = seq
        try:
            self.conn.mav.mission_item_reached_send(int(seq))
        except Exception:
            pass
        self._statustext(SEV_INFO, f"Reached waypoint #{seq}")
        nxt = seq + 1
        if nxt < len(self.mission_items):
            self.auto_seq = nxt
            self.current_seq = nxt
            self._auto_start_item()
        else:
            self.auto_phase = "hold"
            self.phase = "hold"
            self.in_auto = False
            self.target_alt = self.alt

    def _auto_step(self, dt: float):
        if not self.armed:
            return
        ap = self.auto_phase
        if ap == "reached_immediate":
            self._auto_reach()
            return
        if ap == "takeoff":
            step = self._climb_rate() * dt
            self.alt = self._approach(self.alt, self.target_alt, step)
            self.climb = math.copysign(self._climb_rate(), (self.target_alt or 0) - self.alt) \
                if abs((self.target_alt or 0) - self.alt) > 0.05 else 0.0
            self._set_hover_attitude(dt)
            if abs(self.alt - (self.target_alt or 0)) <= 0.1:
                self.climb = 0.0
                self.phase = "hold"
                self._auto_reach()
        elif ap in ("goto", "goto_loiter"):
            it = self.mission_items[self.auto_seq]
            step = self._h_speed() * dt
            moved = self._move_toward(self.target_lat, self.target_lon, step, dt)
            self.alt = self._approach(self.alt, self.target_alt, self._climb_rate() * dt)
            d = self._dist_m(self.lat, self.lon, self.target_lat, self.target_lon)
            if d <= ARRIVE_H_M and abs(self.alt - (self.target_alt or 0)) <= ARRIVE_V_M:
                if ap == "goto":
                    self.gspeed = 0.0
                    self._set_hover_attitude(dt)
                    self.phase = "hold"
                    self._auto_reach()
                else:
                    if self._auto_loiter_until <= 0:
                        dur = max(0.2, float(it.get("param1", 0.0)) or 5.0)
                        self._auto_loiter_until = time.time() + dur
                    if time.time() >= self._auto_loiter_until:
                        self._auto_loiter_until = 0.0
                        self.gspeed = 0.0
                        self._set_hover_attitude(dt)
                        self.phase = "hold"
                        self._auto_reach()
                    else:
                        self.gspeed = 0.0
                        self._set_hover_attitude(dt)
            elif not moved:
                self.gspeed = 0.0
        elif ap == "land":
            self.alt = self._approach(self.alt, 0.0, self._climb_rate() * dt)
            self.climb = -self._climb_rate() if self.alt > 0.05 else 0.0
            self.gspeed = 0.0
            self._set_hover_attitude(dt)
            if self.alt < 0.05:
                self.alt = 0.0
                self.climb = 0.0
                self._touchdown()
                self._auto_reach()
        elif ap == "rtl":
            d = self._dist_m(self.lat, self.lon, self.home_lat, self.home_lon)
            if d > 1.0 and self.alt > 0.3:
                self._move_toward(self.home_lat, self.home_lon, self._h_speed() * dt, dt)
            else:
                self.alt = self._approach(self.alt, 0.0, self._climb_rate() * dt)
                self.climb = -self._climb_rate() if self.alt > 0.05 else 0.0
                self.gspeed = 0.0
                self._set_hover_attitude(dt)
                if self.alt < 0.05:
                    self.alt = 0.0
                    self.climb = 0.0
                    self._touchdown()
                    self._auto_reach()
        elif ap == "hold":
            self.gspeed = 0.0
            self.climb = 0.0
            self._set_hover_attitude(dt)

    # ---------- динамика ----------

    def _h_speed(self) -> float:
        return HSPEED * self.speed_scale

    def _climb_rate(self) -> float:
        return CLIMB_RATE * self.speed_scale

    def _reset_flight(self):
        """Сброс после дизарма: дрон на земле в точке посадки."""
        self.phase = "idle"
        self.auto_phase = "idle"
        self.target_alt = self.target_lat = self.target_lon = None
        self.alt = 0.0
        self.gspeed = 0.0
        self.climb = 0.0
        self.roll = 0.0
        self.pitch = 0.0
        self.throttle = 0

    def _touchdown(self):
        """Касание земли в LAND/RTL/AUTO-LAND: ArduPilot дизармится."""
        self.alt = 0.0
        self.gspeed = 0.0
        self.climb = 0.0
        self.armed = False
        self.phase = "idle"
        self.in_auto = False
        self.auto_phase = "idle"
        self.roll = 0.0
        self.pitch = 0.0
        self.throttle = 0
        self._statustext(SEV_INFO, "Landing complete, disarmed")

    def _update(self, dt: float):
        # GPS «схватывает» спутники через ~1 с после старта
        gps_fault = any(f.rule == "gps_loss" and f.active(time.time() - self._t0)
                        for f in self.faults)
        if not gps_fault and self.gps_fix < 3 and (time.time() - self._t0) > 1.0:
            self.gps_fix = 3
            self.satellites = 12

        if not self.armed:
            self._was_armed = False
            self.gspeed = 0.0
            self.climb = 0.0
            if self.alt > 0.05:
                # дизарм в воздухе — падение (в тестах не используется)
                self.alt = max(0.0, self.alt - self._climb_rate() * 2.0 * dt)
            return

        # Расход батареи в полёте
        batt_fault = any(f.rule == "battery" and f.active(time.time() - self._t0)
                         for f in self.faults)
        if not batt_fault:
            self.battery = max(0.0, self.battery - self.battery_drain_pct_per_min / 60.0 * dt)
        self._check_battery_text()

        if self.mode == MODE["AUTO"] and self.in_auto:
            self._auto_step(dt)
            return

        if self.phase == "takeoff":
            self.alt = self._approach(self.alt, self.target_alt, self._climb_rate() * dt)
            self.climb = self._climb_rate() if abs((self.target_alt or 0) - self.alt) > 0.05 else 0.0
            self.gspeed = 0.0
            self._set_hover_attitude(dt)
            if abs(self.alt - (self.target_alt or 0)) <= 0.1:
                self.climb = 0.0
                self.phase = "hold"

        elif self.phase == "goto":
            self._move_toward(self.target_lat, self.target_lon, self._h_speed() * dt, dt)
            self.alt = self._approach(self.alt, self.target_alt, self._climb_rate() * dt)
            self.climb = 0.0
            if abs(self.alt - (self.target_alt or 0)) <= 0.1:
                self.climb = 0.0
            else:
                self.climb = math.copysign(self._climb_rate(), (self.target_alt or 0) - self.alt)

        elif self.phase == "rtl":
            d = self._dist_m(self.lat, self.lon, self.home_lat, self.home_lon)
            if d > 1.0 and self.alt > 0.3:
                self._move_toward(self.home_lat, self.home_lon, self._h_speed() * dt, dt)
            elif self.alt > 0.05:
                self.gspeed = 0.0
                self._set_hover_attitude(dt)
                self.alt = self._approach(self.alt, 0.0, self._climb_rate() * dt)
                self.climb = -self._climb_rate()
            else:
                self._touchdown()

        elif self.phase == "land":
            self.gspeed = 0.0
            self._set_hover_attitude(dt)
            self.alt = self._approach(self.alt, 0.0, self._climb_rate() * dt)
            self.climb = -self._climb_rate() if self.alt > 0.05 else 0.0
            if self.alt < 0.05:
                self._touchdown()

        elif self.phase == "hold":
            self.gspeed = 0.0
            self.climb = 0.0
            self._set_hover_attitude(dt)

        self.throttle = 0 if not self.armed else int(min(100, 50 + self.climb * 6))

    def _check_battery_text(self):
        b = self.battery
        if 19.5 <= b < 20.5:
            self._statustext(SEV_CRITICAL, "Battery critical")
        elif 29.5 <= b < 30.5:
            self._statustext(SEV_WARNING, "Battery low")

    def _set_hover_attitude(self, dt: float, roll_target: float = 0.0,
                            pitch_target: float = 0.0):
        k = min(1.0, dt * 4.0)
        self.roll += (roll_target - self.roll) * k
        self.pitch += (pitch_target - self.pitch) * k

    def _approach(self, current: float, target: Optional[float], step: float) -> float:
        if target is None:
            return current
        diff = target - current
        if abs(diff) <= step:
            return target
        return current + math.copysign(step, diff)

    def _move_toward(self, tlat: Optional[float], tlon: Optional[float],
                     step_m: float, dt: float = 0.05) -> bool:
        """Двигает дрон к цели. Возвращает True, если дрон реально движется."""
        if tlat is None or tlon is None:
            self.gspeed = 0.0
            return False
        dlat_m = (tlat - self.lat) * M_PER_DEG_LAT
        dlon_m = (tlon - self.lon) * M_PER_DEG_LAT * math.cos(math.radians(self.lat))
        dist = math.hypot(dlat_m, dlon_m)
        if dist < 0.02:
            self.gspeed = 0.0
            self._set_hover_attitude(dt)
            return False
        step = min(step_m, dist)
        move_lat = (dlat_m / dist) * step
        move_lon = (dlon_m / dist) * step
        self.lat += move_lat / M_PER_DEG_LAT
        self.lon += move_lon / (M_PER_DEG_LAT * math.cos(math.radians(self.lat)))
        target_hdg = (math.degrees(math.atan2(move_lon, move_lat)) + 360.0) % 360.0
        # плавный поворот курса
        diff = (target_hdg - self.heading + 540.0) % 360.0 - 180.0
        self.heading = (self.heading + max(-180.0 * dt, min(180.0 * dt, diff))) % 360.0
        self.gspeed = step / dt if dt > 0 else 0.0
        # осмысленные крен/тангаж в движении
        turn = max(-1.0, min(1.0, diff / 45.0))
        self._set_hover_attitude(dt, roll_target=14.0 * turn, pitch_target=-6.0)
        return True

    def _dist_m(self, lat1, lon1, lat2, lon2) -> float:
        dlat = (lat2 - lat1) * M_PER_DEG_LAT
        dlon = (lon2 - lon1) * M_PER_DEG_LAT * math.cos(math.radians(lat1))
        return math.hypot(dlat, dlon)

    # ---------- отправка телеметрии ----------

    def _boot_ms(self) -> int:
        return int((time.time() - self._t0) * 1000) & 0xFFFFFFFF

    def _amsl(self) -> float:
        return self.home_alt_m + self.alt

    def _send_home_position(self):
        try:
            self.conn.mav.home_position_send(
                int(self.home_lat * 1e7), int(self.home_lon * 1e7),
                int(self.home_alt_m * 1000), 0.0, 0.0, 0.0, [1.0, 0.0, 0.0, 0.0],
                0.0, 0.0, 0.0)
        except Exception:
            pass

    def _send_telemetry(self):
        t_us = int(time.time() * 1e6)
        boot = self._boot_ms()
        try:
            mav = self.conn.mav
            base_mode = 0
            if self.armed:
                base_mode |= mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED
            mav.heartbeat_send(
                mavutil.mavlink.MAV_TYPE_QUADROTOR,
                mavutil.mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA,
                base_mode, self.mode,
                mavutil.mavlink.MAV_STATE_ACTIVE if self.armed
                else mavutil.mavlink.MAV_STATE_STANDBY)

            # GPS_RAW_INT: time_usec, fix, lat, lon, alt(мм AMSL), eph, epv, vel(см/с),
            #              cog(сантиградусы), satellites
            mav.gps_raw_int_send(
                t_us, self.gps_fix,
                int(self.lat * 1e7), int(self.lon * 1e7),
                int(self._amsl() * 1000),
                100 if self.gps_fix >= 3 else 65535, 100,
                int(self.gspeed * 100),
                int(self.heading * 100) if self.gps_fix >= 3 else 65535,
                self.satellites)

            # GLOBAL_POSITION_INT: time_boot_ms, lat, lon, alt(мм), relative_alt(мм),
            #                      vx, vy, vz (см/с), hdg (сантиградусы)
            hdg_rad = math.radians(self.heading)
            vx = int(self.gspeed * math.sin(hdg_rad) * 100)
            vy = int(self.gspeed * math.cos(hdg_rad) * 100)
            vz = int(self.climb * 100)
            mav.global_position_int_send(
                boot, int(self.lat * 1e7), int(self.lon * 1e7),
                int(self._amsl() * 1000), int(self.alt * 1000),
                vx, vy, vz, int(self.heading * 100) % 36000)

            # SYS_STATUS
            vbat_mv = int(12600 + self.battery * 42)
            present = 0x3FFFF
            health = present if self.ekf_flags else (present & ~0x60)
            mav.sys_status_send(
                present, present, health,
                50, vbat_mv, int(self.current_a * 100) if self.armed else 0,
                int(self.battery), 0, 0, 0, 0, 0, 0)

            # VFR_HUD: airspeed, groundspeed, heading, throttle, alt, climb
            mav.vfr_hud_send(
                float(self.gspeed), float(self.gspeed), int(round(self.heading)) % 360,
                self.throttle, float(self.alt), float(self.climb))

            # ATTITUDE
            mav.attitude_send(
                boot, math.radians(self.roll), math.radians(self.pitch),
                math.radians(self.heading), 0.0, 0.0, 0.0)

            # HOME_POSITION
            self._send_home_position()

            # RC_CHANNELS
            rssi = 0 if self._link_drop else self.rc_rssi
            mav.rc_channels_send(
                boot, 8, 1500, 1500, 1500, 1000, 1500, 1000, 1500, 1000,
                0, 0, 0, 0, 0, 0, 0, 0, 0, 0, rssi)

            # RADIO_STATUS
            r = self.radio
            mav.radio_status_send(r["rssi"], r["remrssi"], r["txbuf"],
                                  r["noise"], r["remnoise"], r["rxerrors"], 0)

            # EKF_STATUS_REPORT
            bad = 0 if self.ekf_flags & 0x20 else 2.5
            mav.ekf_status_report_send(
                int(self.ekf_flags), 0.05 + bad, 0.1 + bad, 0.1 + bad, 0.05, 0.05)

            # MISSION_CURRENT (1 Гц и при изменениях)
            if self.mission_items or self.current_seq:
                if boot % 1000 < 250:
                    self._last_mission_current_sent = -2
                self._send_mission_current()
        except Exception as e:  # noqa: BLE001
            print(f"[{self.name}] ошибка отправки телеметрии: {e}")


# ---------- запуск нескольких дронов ----------

def _parse_faults(specs) -> list[Fault]:
    out: list[Fault] = []
    for s in (specs or []):
        for part in str(s).split(","):
            if part.strip():
                out.append(Fault.parse(part))
    return out


def run_swarm(n: int = 3, base_port: int = 14551, base_sysid: int = 1,
              home=(50.0, 30.0), speed: float = 1.0,
              battery_drain: float = 1.2, faults=None, home_alt: float = 150.0,
              verbose: bool = False):
    parsed = _parse_faults(faults)
    drones = []
    for i in range(n):
        d = FakeDrone(f"drone{i + 1}", sysid=base_sysid + i,
                      port=base_port + i, home=home, speed_scale=speed,
                      battery_drain_pct_per_min=battery_drain,
                      faults=list(parsed), home_alt_m=home_alt, verbose=verbose)
        d.start()
        drones.append(d)
    print(f"\nЗапущено {n} дронов. Ожидание команд станции... (Ctrl+C для выхода)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nОстановка симуляторов...")
        for d in drones:
            d.stop()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="MAVLink-симулятор роя дронов ArduPilot")
    ap.add_argument("-n", "--count", type=int, default=3, help="число дронов")
    ap.add_argument("--base-port", type=int, default=14551)
    ap.add_argument("--base-sysid", type=int, default=1)
    ap.add_argument("--home", type=float, nargs=2, default=[50.0, 30.0],
                    metavar=("LAT", "LON"))
    ap.add_argument("--home-alt", type=float, default=150.0,
                    help="высота HOME над уровнем моря, м (AMSL)")
    ap.add_argument("--speed", type=float, default=1.0,
                    help="множитель скоростей (1.0 = 3 м/с горизонтально, 2 м/с вверх)")
    ap.add_argument("--battery-drain-pct-per-min", type=float, default=1.2)
    ap.add_argument("--fault", action="append", default=[],
                    metavar="RULE:DELAY[:DURATION[:VALUE]]",
                    help="отказ: gps_loss, link_drop, battery, ekf, param_reject "
                         "(можно несколько через запятую или повторять --fault)")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    run_swarm(args.count, args.base_port, args.base_sysid, tuple(args.home),
              speed=args.speed, battery_drain=args.battery_drain_pct_per_min,
              faults=args.fault, home_alt=args.home_alt, verbose=args.verbose)
