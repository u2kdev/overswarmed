"""
mavlink_bus.py — одно физическое MAVLink-соединение на группу дронов.

Рабочий сценарий: один SiK-модем (serial) на ПК — все дроны в эфире.
Шина читает поток в одном фоновом потоке и раздаёт сообщения
зарегистрированным DroneLink по `srcSystem`; отправка идёт через тот же
`master` с явным `target_system = sysid` дрона. GCS-heartbeat шлётся
один на шину.

Для тестов можно передать готовый канал (`master=`) с интерфейсом
pymavlink-мастера: `.mav`, `.recv_match(blocking, timeout)`, `.close()`.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

from pymavlink import mavutil


class MavlinkBus:
    """Разделяемое соединение: один rx-поток, маршрутизация по sysid."""

    HEARTBEAT_INTERVAL = 1.0

    def __init__(self, connection: str, master: Any = None):
        self.connection = connection
        self._injected = master
        self.master: Any = master
        self.error: str = ""

        self._lock = threading.RLock()
        self._links: dict[int, Any] = {}      # sysid -> DroneLink
        self._running = False
        self._gen = 0
        self._thread: Optional[threading.Thread] = None
        self._last_hb = 0.0
        self.connect_count = 0                 # для тестов/диагностики

    # ---------- жизненный цикл ----------

    def ensure_open(self) -> bool:
        with self._lock:
            if self._running and self.master is not None:
                return True
            if self.master is None:
                try:
                    self.master = mavutil.mavlink_connection(
                        self.connection, source_system=255)
                except Exception as e:  # noqa: BLE001
                    self.error = str(e)
                    self.master = None
                    return False
                self.connect_count += 1
            self.error = ""
            self._running = True
            self._gen += 1
            self._last_hb = 0.0
            gen = self._gen
            self._thread = threading.Thread(target=self._loop, args=(gen,),
                                            daemon=True, name="mavlink-bus")
            self._thread.start()
            return True

    def close(self):
        with self._lock:
            self._running = False
            self._gen += 1
            self._links.clear()
            master, self.master = self.master, None
        if master is not None and master is not self._injected:
            try:
                master.close()
            except Exception:  # noqa: BLE001
                pass

    @property
    def running(self) -> bool:
        return self._running

    # ---------- регистрация ссылок ----------

    def register(self, link: Any):
        with self._lock:
            self._links[int(link.sysid)] = link

    def unregister(self, link: Any):
        with self._lock:
            if self._links.get(int(link.sysid)) is link:
                self._links.pop(int(link.sysid), None)

    def links(self) -> list:
        with self._lock:
            return list(self._links.values())

    # ---------- цикл ----------

    def _loop(self, gen: int):
        while self._running and gen == self._gen:
            master = self.master
            if master is None:
                break
            now = time.time()
            if now - self._last_hb >= self.HEARTBEAT_INTERVAL:
                self.send_heartbeat()
                self._last_hb = now
            try:
                msg = master.recv_match(blocking=True, timeout=0.1)
            except Exception:  # noqa: BLE001
                if not (self._running and gen == self._gen):
                    break
                time.sleep(0.05)
                continue
            if not (self._running and gen == self._gen):
                break
            if msg is None:
                self._check_timeouts()
                continue
            try:
                mtype = msg.get_type()
                if mtype == "BAD_DATA":
                    continue
                src = int(msg.get_srcSystem())
                with self._lock:
                    link = self._links.get(src)
                if link is not None:
                    link._handle_message(mtype, msg)
            except Exception:  # noqa: BLE001
                continue

    def _check_timeouts(self):
        for link in self.links():
            try:
                link._check_timeout()
            except Exception:  # noqa: BLE001
                pass

    def send_heartbeat(self):
        master = self.master
        if master is None:
            return
        try:
            master.mav.heartbeat_send(
                mavutil.mavlink.MAV_TYPE_GCS,
                mavutil.mavlink.MAV_AUTOPILOT_INVALID,
                0, 0, mavutil.mavlink.MAV_STATE_ACTIVE)
        except Exception:  # noqa: BLE001
            pass

    # ---------- отправка ----------

    def send(self, name: str, *args):
        master = self.master
        if master is None:
            raise RuntimeError("шина закрыта")
        with self._lock:
            fn = getattr(master.mav, name)
            return fn(*args)
