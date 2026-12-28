"""
drone_link.py — связь с одним дроном по MAVLink (ArduPilot).

Поддерживаемые строки подключения:
  tcp:host:port      — TCP-клиент (симулятор, Wi-Fi телеметрия);
  udpin:host:port    — UDP-сервер (станция слушает);
  udpout:host:port   — UDP-клиент к конкретному дрону;
  udp:host:port      — legacy UDP;
  COMx:baud / /dev/ttyUSB0:baud — последовательный порт (SiK-модем).

Один DroneLink — один дрон (sysid). Приём телеметрии идёт в фоновом
потоке: собственном (TCP/UDP) или общем потоке `MavlinkBus` (несколько
дронов на одном serial-канале — один SiK-модем на ПК).

Возможности:
  • расширенный DroneState (ATTITUDE, VFR_HUD, SYS_STATUS, GPS_RAW_INT,
    GLOBAL_POSITION_INT, HOME_POSITION, EKF_STATUS_REPORT, RC_CHANNELS,
    RADIO_STATUS, STATUSTEXT, MISSION_CURRENT, MISSION_ITEM_REACHED);
  • очередь ожиданий COMMAND_ACK (FIFO по коду команды), повторы, текст
    результата в `last_ack_text`;
  • подписки на входящие сообщения (`subscribe`/`unsubscribe`) — для
    протоколов миссий и параметров;
  • события `on_event(kind, payload)`: connected, disconnected, statustext.
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from pymavlink import mavutil

# Идентификаторы MAV_CMD (стандартные номера, не зависят от диалекта).
MAV_CMD_COMPONENT_ARM_DISARM = 400
MAV_CMD_NAV_WAYPOINT = 16
MAV_CMD_NAV_LOITER_TIME = 19
MAV_CMD_NAV_RETURN_TO_LAUNCH = 20
MAV_CMD_NAV_LAND = 21
MAV_CMD_TAKEOFF = 22
MAV_CMD_DO_SET_HOME = 179

# Числовые режимы полёта ArduPilot Copter
COPTER_MODES = {
    0: "STABILIZE", 1: "ACRO", 2: "ALT_HOLD", 3: "AUTO", 4: "GUIDED",
    5: "LOITER", 6: "RTL", 7: "CIRCLE", 9: "LAND", 11: "OF_LOITER",
    15: "DRIFT", 16: "SPORT", 17: "FLIP", 18: "AUTOTUNE", 19: "POSHOLD",
    20: "BRAKE", 21: "THROW",
}
MODE_NUMBERS = {v: k for k, v in COPTER_MODES.items()}

MAV_RESULT_TEXT = {
    0: "принято",
    1: "отклонено (временно)",
    2: "отклонено",
    3: "не поддерживается",
    4: "выполнено",
    5: "отменено",
    6: "нет связи",
}

# Флаги EKF_STATUS_REPORT, необходимые для исправной навигации
EKF_REQUIRED_FLAGS = 0x01 | 0x02 | 0x04 | 0x08 | 0x10 | 0x20   # attitude..pos_vert_abs

STATUSTEXT_LIMIT = 50


@dataclass
class DroneState:
    """Кэшированное состояние дрона (обновляется фоновым приёмом)."""
    sysid: int
    connected: bool = False
    armed: bool = False
    flight_mode: str = "UNKNOWN"
    battery_v: float = 0.0
    battery_current_a: float = -1.0
    battery_remaining: float = -1.0   # %
    load_pct: int = 0
    sensors_health: int = 0
    sensors_present: int = 0
    gps_fix_type: int = 0             # 0=no gps, 3=3D fix, 4/5=RTK
    satellites: int = 0
    gps_hdop: float = 99.9
    latitude: float = 0.0
    longitude: float = 0.0
    altitude_m: float = 0.0           # относительная высота, м
    altitude_amsl_m: float = 0.0      # абсолютная высота, м
    heading_deg: float = 0.0
    roll_deg: float = 0.0
    pitch_deg: float = 0.0
    yaw_deg: float = 0.0
    groundspeed_mps: float = 0.0
    airspeed_mps: float = 0.0
    climb_mps: float = 0.0
    throttle_pct: int = 0
    home_lat: float = 0.0
    home_lon: float = 0.0
    home_alt_m: float = 0.0           # AMSL, м
    home_valid: bool = False
    ekf_ok: bool = True
    ekf_flags: int = 0
    rc_rssi: int = 0
    radio_rssi: int = 0
    radio_remrssi: int = 0
    radio_noise: int = 0
    radio_remnoise: int = 0
    radio_rxerrors: int = 0
    mission_current_seq: int = 0
    mission_last_reached: int = -1
    statustexts: list = field(default_factory=list)   # [{t, severity, text}] последние 50
    last_heartbeat: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def snapshot(self) -> dict:
        """Потокобезопасная копия состояния (все поля + старые ключи)."""
        with self.lock:
            return {
                "sysid": self.sysid,
                "connected": self.connected,
                "armed": self.armed,
                "flight_mode": self.flight_mode,
                "battery_v": self.battery_v,
                "battery_current_a": self.battery_current_a,
                "battery_remaining": self.battery_remaining,
                "load_pct": self.load_pct,
                "sensors_health": self.sensors_health,
                "sensors_present": self.sensors_present,
                "gps_fix_type": self.gps_fix_type,
                "satellites": self.satellites,
                "gps_hdop": self.gps_hdop,
                "lat": self.latitude,
                "lon": self.longitude,
                "alt_m": self.altitude_m,
                "altitude_amsl_m": self.altitude_amsl_m,
                "heading_deg": self.heading_deg,
                "roll_deg": self.roll_deg,
                "pitch_deg": self.pitch_deg,
                "yaw_deg": self.yaw_deg,
                "groundspeed_mps": self.groundspeed_mps,
                "airspeed_mps": self.airspeed_mps,
                "climb_mps": self.climb_mps,
                "throttle_pct": self.throttle_pct,
                "home_lat": self.home_lat,
                "home_lon": self.home_lon,
                "home_alt_m": self.home_alt_m,
                "home_valid": self.home_valid,
                "ekf_ok": self.ekf_ok,
                "ekf_flags": self.ekf_flags,
                "rc_rssi": self.rc_rssi,
                "radio_rssi": self.radio_rssi,
                "radio_remrssi": self.radio_remrssi,
                "radio_noise": self.radio_noise,
                "radio_remnoise": self.radio_remnoise,
                "radio_rxerrors": self.radio_rxerrors,
                "mission_current_seq": self.mission_current_seq,
                "mission_last_reached": self.mission_last_reached,
                "statustexts": list(self.statustexts),
            }


def _decode_text(raw: Any) -> str:
    if isinstance(raw, bytes):
        raw = raw.split(b"\x00", 1)[0]
        try:
            return raw.decode("utf-8", errors="replace")
        except Exception:
            return str(raw)
    s = str(raw)
    return s.split("\x00", 1)[0]


class DroneLink:
    """Одно MAVLink-соединение с дроном + приём телеметрии."""

    HB_INTERVAL = 1.0   # период heartbeat GCS, сек
    TIMEOUT = 3.0       # секунд без heartbeat => дрон считается отключённым

    def __init__(self, name: str, sysid: int, connection: str, bus: Any = None):
        self.name = name
        self.sysid = int(sysid)
        self.connection = connection
        self.bus = bus
        self.state = DroneState(sysid=self.sysid)
        self.master: Optional[mavutil.mavlink.Connection] = None
        self.on_event: Optional[Callable[[str, dict], None]] = None
        self.last_ack_text: str = ""
        self.last_ack_result: Optional[int] = None
        self.last_error: str = ""

        self._running = False
        self._gen = 0
        self._threads: list[threading.Thread] = []
        self._send_lock = threading.RLock()

        # Ожидание COMMAND_ACK: command -> [entries] (FIFO)
        self._pending_acks: dict[int, list[dict]] = {}
        self._ack_lock = threading.Lock()

        # Подписки на входящие сообщения: [(set(types), Queue)]
        self._subs: list[tuple[set, "queue.Queue"]] = []
        self._subs_lock = threading.Lock()

    # ---------- подключение ----------

    def connect(self, timeout: float = 10.0) -> bool:
        """Открывает соединение (или подключается к шине) и ждёт heartbeat."""
        self.close_connection()
        if self.bus is not None:
            if not self.bus.ensure_open():
                self.last_error = self.bus.error or "не удалось открыть общий канал"
                return False
            self._running = True
            self.bus.register(self)
            deadline = time.time() + timeout
            while time.time() < deadline:
                if self.state.connected:
                    return True
                time.sleep(0.05)
            return False

        try:
            self.master = mavutil.mavlink_connection(self.connection, source_system=255)
        except Exception as e:  # noqa: BLE001
            self.last_error = str(e)
            self.master = None
            return False
        self._running = True
        self._gen += 1
        gen = self._gen
        self._threads = [
            threading.Thread(target=self._rx_loop, args=(gen,), daemon=True,
                             name=f"{self.name}-rx"),
            threading.Thread(target=self._hb_loop, args=(gen,), daemon=True,
                             name=f"{self.name}-hb"),
        ]
        for t in self._threads:
            t.start()
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.state.connected:
                return True
            time.sleep(0.05)
        return False

    def close_connection(self):
        """Останавливает фоновые потоки и закрывает собственное соединение."""
        self._running = False
        self._gen += 1
        if self.bus is not None:
            self.bus.unregister(self)
        master, self.master = self.master, None
        if master is not None:
            try:
                master.close()
            except Exception:
                pass
        with self.state.lock:
            self.state.connected = False

    def close(self):
        self.close_connection()

    def _alive(self, gen: int) -> bool:
        return self._running and gen == self._gen

    # ---------- фоновый приём (собственное соединение) ----------

    def _rx_loop(self, gen: int):
        while self._alive(gen):
            master = self.master
            if master is None:
                break
            try:
                msg = master.recv_match(blocking=True, timeout=0.5)
            except Exception:
                if not self._alive(gen):
                    break
                time.sleep(0.05)
                continue
            if not self._alive(gen):
                break
            if msg is None:
                self._check_timeout()
                continue
            try:
                mtype = msg.get_type()
                if mtype == "BAD_DATA":
                    continue
                self._handle_message(mtype, msg)
            except Exception:
                continue

    def _hb_loop(self, gen: int):
        while self._alive(gen):
            try:
                master = self.master
                if master is not None:
                    master.mav.heartbeat_send(
                        mavutil.mavlink.MAV_TYPE_GCS,
                        mavutil.mavlink.MAV_AUTOPILOT_INVALID,
                        0, 0, mavutil.mavlink.MAV_STATE_ACTIVE,
                    )
            except Exception:
                pass
            time.sleep(self.HB_INTERVAL)

    def _check_timeout(self):
        dropped = False
        with self.state.lock:
            if (self.state.connected
                    and (time.time() - self.state.last_heartbeat) > self.TIMEOUT):
                self.state.connected = False
                dropped = True
        if dropped:
            self._emit("disconnected", reason="heartbeat timeout")

    # ---------- события / подписки ----------

    def _emit(self, kind: str, **payload):
        cb = self.on_event
        if cb is not None:
            try:
                cb(kind, payload)
            except Exception:
                pass

    def subscribe(self, types) -> "queue.Queue":
        """Очередь входящих сообщений указанных типов (например {"COMMAND_ACK"})."""
        q: queue.Queue = queue.Queue()
        with self._subs_lock:
            self._subs.append((set(types), q))
        return q

    def unsubscribe(self, q: "queue.Queue"):
        with self._subs_lock:
            self._subs = [(t, qq) for (t, qq) in self._subs if qq is not q]

    def _dispatch(self, mtype: str, msg):
        with self._subs_lock:
            subs = list(self._subs)
        for types, q in subs:
            if mtype in types:
                q.put(msg)

    # ---------- обработка входящих ----------

    def _handle_message(self, mtype: str, msg):
        events: list[tuple[str, dict]] = []
        if mtype == "HEARTBEAT":
            if int(getattr(msg, "type", 0) or 0) == mavutil.mavlink.MAV_TYPE_GCS:
                return
        self._dispatch(mtype, msg)
        with self.state.lock:
            st = self.state
            if mtype == "HEARTBEAT":
                was = st.connected
                st.connected = True
                st.last_heartbeat = time.time()
                st.flight_mode = COPTER_MODES.get(msg.custom_mode, f"MODE_{msg.custom_mode}")
                st.armed = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
                if not was:
                    events.append(("connected", {}))
            elif mtype == "COMMAND_ACK":
                pass   # обрабатывается ниже, вне блокировки состояния
            elif mtype == "ATTITUDE":
                st.roll_deg = float(msg.roll) * 57.2957795
                st.pitch_deg = float(msg.pitch) * 57.2957795
                st.yaw_deg = float(msg.yaw) * 57.2957795
            elif mtype == "VFR_HUD":
                st.groundspeed_mps = float(msg.groundspeed)
                st.airspeed_mps = float(msg.airspeed)
                st.heading_deg = float(msg.heading)
                st.throttle_pct = int(msg.throttle)
                st.altitude_m = float(msg.alt)
                st.climb_mps = float(msg.climb)
            elif mtype == "SYS_STATUS":
                if msg.voltage_battery not in (0, 65535):
                    st.battery_v = msg.voltage_battery / 1000.0
                if msg.current_battery != -1:
                    st.battery_current_a = msg.current_battery / 100.0
                st.battery_remaining = float(msg.battery_remaining)
                st.load_pct = int(msg.load)
                st.sensors_health = int(msg.onboard_control_sensors_health)
                st.sensors_present = int(msg.onboard_control_sensors_present)
            elif mtype == "GPS_RAW_INT":
                st.gps_fix_type = int(msg.fix_type)
                st.satellites = int(msg.satellites_visible)
                eph = int(getattr(msg, "eph", 65535))
                st.gps_hdop = round(eph / 100.0, 2) if eph not in (65535, 0) else 99.9
            elif mtype == "GLOBAL_POSITION_INT":
                st.latitude = msg.lat / 1e7
                st.longitude = msg.lon / 1e7
                st.altitude_m = msg.relative_alt / 1000.0
                st.altitude_amsl_m = msg.alt / 1000.0
                if msg.hdg != 65535:
                    st.heading_deg = msg.hdg / 100.0
                # горизонтальная скорость из vx/vy (см/с), если есть
                vx = int(getattr(msg, "vx", 0) or 0)
                vy = int(getattr(msg, "vy", 0) or 0)
                if vx != 0 or vy != 0:
                    st.groundspeed_mps = (vx * vx + vy * vy) ** 0.5 / 100.0
            elif mtype == "HOME_POSITION":
                st.home_lat = msg.latitude / 1e7
                st.home_lon = msg.longitude / 1e7
                st.home_alt_m = msg.altitude / 1000.0
                st.home_valid = (st.home_lat != 0.0 or st.home_lon != 0.0)
            elif mtype == "EKF_STATUS_REPORT":
                flags = int(getattr(msg, "flags", 0) or 0)
                st.ekf_flags = flags
                st.ekf_ok = (flags & EKF_REQUIRED_FLAGS) == EKF_REQUIRED_FLAGS
            elif mtype == "RC_CHANNELS":
                st.rc_rssi = int(msg.rssi)
            elif mtype == "RADIO_STATUS":
                st.radio_rssi = int(msg.rssi)
                st.radio_remrssi = int(msg.remrssi)
                st.radio_noise = int(msg.noise)
                st.radio_remnoise = int(msg.remnoise)
                st.radio_rxerrors = int(msg.rxerrors)
            elif mtype == "MISSION_CURRENT":
                st.mission_current_seq = int(msg.seq)
            elif mtype == "MISSION_ITEM_REACHED":
                st.mission_last_reached = int(msg.seq)
            elif mtype == "STATUSTEXT":
                text = _decode_text(msg.text)
                sev = int(getattr(msg, "severity", 6))
                st.statustexts.append({"t": time.time(), "severity": sev, "text": text})
                if len(st.statustexts) > STATUSTEXT_LIMIT:
                    del st.statustexts[:-STATUSTEXT_LIMIT]
                events.append(("statustext", {"severity": sev, "text": text, "t": time.time()}))

        if mtype == "COMMAND_ACK":
            self._on_command_ack(msg)
        for kind, payload in events:
            self._emit(kind, **payload)

    def _on_command_ack(self, msg):
        with self._ack_lock:
            entries = self._pending_acks.get(int(msg.command))
            if not entries:
                return
            entry = next((e for e in entries if not e["done"]), None)
            if entry is None:
                return
            entry["result"] = int(msg.result)
            entry["done"] = True
            entry["event"].set()

    # ---------- отправка ----------

    def _mav(self):
        if self.bus is not None:
            master = self.bus.master
        else:
            master = self.master
        if master is None:
            raise RuntimeError(f"{self.name}: нет соединения")
        return master.mav

    @property
    def target_system(self) -> int:
        if self.bus is not None:
            return self.sysid
        if self.master is not None and getattr(self.master, "target_system", 0):
            return int(self.master.target_system)
        return self.sysid

    @property
    def target_component(self) -> int:
        return 1

    def send_message(self, name: str, *args):
        """Отправляет MAVLink-сообщение по имени pymavlink-метода (…_send)."""
        with self._send_lock:
            if self.bus is not None:
                return self.bus.send(name, *args)
            fn = getattr(self._mav(), name)
            return fn(*args)

    def command_long(self, command: int, params: tuple = (),
                     wait_ack: bool = True, timeout: float = 5.0,
                     retries: int = 1, retry_interval: float = 1.0) -> bool:
        """
        Отправляет COMMAND_LONG (до 7 параметров). При wait_ack=True ждёт
        COMMAND_ACK (очередь FIFO по коду команды), повторяет отправку при
        отсутствии ответа (retries раз через retry_interval), возвращает
        True только при MAV_RESULT_ACCEPTED (0). Текст результата —
        в `last_ack_text`, код — в `last_ack_result`.
        """
        p = list(params) + [0] * (7 - len(params))
        target_sys = self.target_system
        target_comp = 1

        entry = {"done": False, "result": None, "event": threading.Event()}
        if wait_ack:
            with self._ack_lock:
                self._pending_acks.setdefault(int(command), []).append(entry)

        def _send():
            self.send_message("command_long_send", target_sys, target_comp,
                              int(command), 0, *p[:7])

        try:
            _send()
        except Exception as e:  # noqa: BLE001
            self.last_ack_text = f"ошибка отправки: {e}"
            self.last_ack_result = None
            if wait_ack:
                self._remove_ack(int(command), entry)
            return False

        if not wait_ack:
            self.last_ack_text = "отправлено"
            self.last_ack_result = None
            return True

        deadline = time.time() + max(0.05, timeout)
        retries_left = max(0, int(retries))
        next_retry = time.time() + max(0.05, retry_interval)
        while time.time() < deadline:
            remaining = deadline - time.time()
            if entry["event"].wait(min(0.05, max(0.0, remaining))):
                break
            now = time.time()
            if retries_left > 0 and now >= next_retry and now < deadline:
                retries_left -= 1
                next_retry = now + max(0.05, retry_interval)
                try:
                    _send()
                except Exception:
                    pass
        self._remove_ack(int(command), entry)

        if entry["done"]:
            self.last_ack_result = entry["result"]
            text = MAV_RESULT_TEXT.get(entry["result"], f"код {entry['result']}")
            self.last_ack_text = text
            return entry["result"] == 0
        self.last_ack_result = None
        self.last_ack_text = "нет ответа (таймаут)"
        return False

    def _remove_ack(self, command: int, entry: dict):
        with self._ack_lock:
            arr = self._pending_acks.get(command)
            if arr:
                try:
                    arr.remove(entry)
                except ValueError:
                    pass
                if not arr:
                    self._pending_acks.pop(command, None)

    # ---------- высокоуровневые команды ----------

    def arm(self) -> bool:
        return self.command_long(MAV_CMD_COMPONENT_ARM_DISARM, (1,))

    def disarm(self) -> bool:
        return self.command_long(MAV_CMD_COMPONENT_ARM_DISARM, (0,))

    def takeoff(self, altitude_m: float) -> bool:
        # MAV_CMD_TAKEOFF: param7 = целевая высота (м); lat/lon = 0 -> взлёт на месте.
        return self.command_long(MAV_CMD_TAKEOFF,
                                 (0, 0, 0, 0, 0, 0, float(altitude_m)))

    def goto(self, lat: float, lon: float, alt_m: float, wait_ack: bool = True) -> bool:
        # wait_ack=False — «отправил и забыл» для частого управления в контуре
        return self.command_long(MAV_CMD_NAV_WAYPOINT,
                                 (0, 0, 0, 0, float(lat), float(lon), float(alt_m)),
                                 wait_ack=wait_ack)

    def land(self) -> bool:
        return self.command_long(MAV_CMD_NAV_LAND)

    def rtl(self) -> bool:
        return self.command_long(MAV_CMD_NAV_RETURN_TO_LAUNCH)

    def do_set_home(self, lat: float, lon: float, alt_amsl: float) -> bool:
        """MAV_CMD_DO_SET_HOME (179): param1=1 — использовать заданные координаты."""
        return self.command_long(MAV_CMD_DO_SET_HOME,
                                 (1, 0, 0, 0, float(lat), float(lon), float(alt_amsl)))

    def set_mode(self, mode: str) -> bool:
        m = MODE_NUMBERS.get(str(mode).upper())
        if m is None:
            return False
        try:
            self.send_message("set_mode_send", self.target_system,
                              mavutil.mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED, m)
            return True
        except Exception:
            return False

    # ---------- удобные сводки ----------

    def status_text(self) -> str:
        """Короткое описание последней ошибки команды для журнала."""
        return self.last_ack_text or "—"
