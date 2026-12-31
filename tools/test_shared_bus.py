"""
test_shared_bus.py — общая шина MAVLink (core/mavlink_bus.py).

Без реального последовательного порта: шине передаётся fake-master.

Проверяет:
  • один rx-поток на шину, регистрацию/снятие DroneLink;
  • маршрутизацию входящих сообщений по srcSystem (sysid);
  • отправку через общий master с target_system = sysid дрона;
  • один GCS-heartbeat на шину (не на каждый DroneLink);
  • таймаут heartbeat → событие disconnected, восстановление по новому HB;
  • unregister: сообщения снятому дрону не доставляются;
  • close(): связь снимается, потоки останавливаются, инжектированный
    master не закрывается;
  • SwarmManager: три дрона с одним serial-подключением получают одну шину.

Запуск (симулятор не нужен):
    python tools/test_shared_bus.py
"""
from __future__ import annotations

import queue
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core.swarm_manager as sm_module  # noqa: E402
from core.drone_link import DroneLink  # noqa: E402
from core.mavlink_bus import MavlinkBus  # noqa: E402
from core.swarm_manager import SwarmManager  # noqa: E402


class FakeMsg:
    def __init__(self, mtype: str, src: int = 1, **kw):
        self._type = mtype
        self._src = int(src)
        self.__dict__.update(kw)

    def get_type(self):
        return self._type

    def get_srcSystem(self):
        return self._src


class Recorder:
    """Фейковый mav: записывает вызовы методов *_send."""

    def __init__(self):
        self.calls: list[tuple[str, tuple, dict]] = []
        self._lock = threading.Lock()

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def fn(*args, **kwargs):
            with self._lock:
                self.calls.append((name, args, kwargs))
            return None
        return fn

    def count(self, name: str) -> int:
        with self._lock:
            return sum(1 for n, _, _ in self.calls if n == name)

    def named(self, name: str) -> list[tuple]:
        with self._lock:
            return [args for n, args, _ in self.calls if n == name]


class FakeMaster:
    """Канал с интерфейсом pymavlink-мастера.

    auto_hb=True — на каждый recv_match отдаёт HEARTBEAT по кругу для sysids
    (имитация эфира с несколькими дронами). Иначе — читает очередь queue,
    которую наполняет тест.
    """

    def __init__(self, sysids=(1, 2, 3), auto_hb: bool = False):
        self.sysids = list(sysids)
        self.auto_hb = auto_hb
        self.q: queue.Queue = queue.Queue()
        self.mav = Recorder()
        self.closed = False
        self._i = 0

    def push(self, msg):
        self.q.put(msg)

    def recv_match(self, blocking=True, timeout=0.1):
        if self.auto_hb:
            time.sleep(0.02)
            self._i += 1
            src = self.sysids[(self._i - 1) % len(self.sysids)]
            return FakeMsg("HEARTBEAT", src=src, type=2, autopilot=3,
                           base_mode=0x51, custom_mode=0, system_status=3)
        try:
            return self.q.get(block=bool(blocking), timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        self.closed = True


def hb(src: int, armed: bool = False):
    return FakeMsg("HEARTBEAT", src=src, type=2, autopilot=3,
                   base_mode=0x80 if armed else 0x00,
                   custom_mode=0, system_status=3)


def wait_for(cond, timeout=2.0, step=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(step)
    return cond()


def test_bus_routing_and_single_heartbeat():
    master = FakeMaster(auto_hb=False)
    bus = MavlinkBus("fake-bus", master=master)
    assert bus.ensure_open() is True
    assert bus.ensure_open() is True, "повторный ensure_open идемпотентен"
    assert bus.connect_count == 0, "инжектированный master не открывается заново"
    assert bus.running
    try:
        # 3 ссылки на одну шину
        links = []
        events = {}
        for name, sysid in (("drone1", 1), ("drone2", 2), ("drone3", 3)):
            lk = DroneLink(name, sysid, "COM9:57600", bus=bus)
            evs = []
            lk.on_event = lambda kind, payload, evs=evs: evs.append((kind, payload))
            events[name] = evs
            lk._running = True
            bus.register(lk)
            links.append(lk)
        l1, l2, l3 = links
        assert [x.name for x in bus.links()] == ["drone1", "drone2", "drone3"]
        assert l1.target_system == 1 and l2.target_system == 2 and l3.target_system == 3

        # heartbeat каждому → все connected
        for s in (1, 2, 3):
            master.push(hb(s))
        assert wait_for(lambda: all(x.state.connected for x in links)), \
            [x.state.connected for x in links]
        assert l1.state.flight_mode == "STABILIZE"
        assert any(k == "connected" for k, _ in events["drone1"])

        # один GCS-heartbeat на шину, а не на каждую ссылку
        # (сразу после открытия шина уже отправила один HB)
        time.sleep(0.35)
        n_hb = master.mav.count("heartbeat_send")
        assert n_hb == 1, f"ожидался 1 heartbeat GCS на шину, отправлено {n_hb}"
        hb_args = master.mav.named("heartbeat_send")[0]
        assert len(hb_args) >= 5

        # маршрутизация по sysid: GPS от drone2 виден только ему
        before1, before3 = l1.state.satellites, l3.state.satellites
        master.push(FakeMsg("GPS_RAW_INT", src=2, fix_type=3,
                            satellites_visible=11, eph=120))
        assert wait_for(lambda: l2.state.satellites == 11), l2.state.satellites
        assert l2.state.gps_fix_type == 3
        assert l1.state.satellites == before1 and l3.state.satellites == before3

        # сообщение от неизвестного sysid игнорируется без ошибок
        master.push(FakeMsg("HEARTBEAT", src=99, type=2, autopilot=3,
                            base_mode=0, custom_mode=0, system_status=3))
        master.push(FakeMsg("GPS_RAW_INT", src=99, fix_type=3,
                            satellites_visible=20, eph=100))
        master.push(FakeMsg("BAD_DATA", src=2))
        master.push(FakeMsg("STATUSTEXT", src=2, severity=4, text=b"hello bus"))
        assert wait_for(lambda: any(t["text"] == "hello bus"
                                    for t in l2.state.statustexts))
        assert all(x.state.satellites <= 11 for x in links)

        # отправка через общий master с target_system = sysid
        assert l2.set_mode("GUIDED")
        assert l3.set_mode("RTL")
        assert l1.command_long(400, (1.0,), wait_ack=False)
        ms = master.mav.named("set_mode_send")
        assert len(ms) == 2
        assert ms[0][0] == 2 and ms[1][0] == 3, ms
        cl = master.mav.named("command_long_send")
        assert len(cl) == 1 and cl[0][0] == 1 and cl[0][2] == 400, cl

        # таймаут heartbeat → disconnected (только у drone2)
        l2.TIMEOUT = 0.15
        assert wait_for(lambda: not l2.state.connected, timeout=1.5), \
            "таймаут heartbeat не сработал"
        assert any(k == "disconnected" for k, _ in events["drone2"])
        assert l1.state.connected and l3.state.connected
        # восстановление новым heartbeat
        master.push(hb(2, armed=True))
        assert wait_for(lambda: l2.state.connected)
        assert len([e for e in events["drone2"] if e[0] == "connected"]) >= 2

        # unregister: снятая ссылка больше не получает сообщений
        l1.close_connection()
        assert l1 not in bus.links()
        assert not l1.state.connected
        sat_before = l1.state.satellites
        master.push(FakeMsg("GPS_RAW_INT", src=1, fix_type=3,
                            satellites_visible=15, eph=100))
        time.sleep(0.25)
        assert l1.state.satellites == sat_before
        # оставшиеся ссылки продолжают работать
        master.push(FakeMsg("GPS_RAW_INT", src=3, fix_type=3,
                            satellites_visible=9, eph=100))
        assert wait_for(lambda: l3.state.satellites == 9)

        # close шины: ссылки сняты, поток завершён, инжектированный master жив
        t = bus._thread
        bus.close()
        assert not bus.running and bus.links() == []
        assert t is not None
        t.join(timeout=1.5)
        assert not t.is_alive(), "rx-поток шины не завершился"
        assert master.closed is False, "инжектированный master не должен закрываться"
        print("шина: маршрутизация, target_system, один heartbeat, таймаут, "
              "unregister, close: OK")
    finally:
        bus.close()


def test_swarm_manager_shares_bus():
    real_bus = MavlinkBus
    created: list[MavlinkBus] = []

    def factory(conn: str):
        b = real_bus(conn, master=FakeMaster(sysids=(1, 2, 3), auto_hb=True))
        created.append(b)
        return b

    conn = "COM9:57600"
    cfg = {
        "station": {"home_lat": 50.0, "home_lon": 30.0},
        "drones": [
            {"name": "drone1", "sysid": 1, "connection": conn},
            {"name": "drone2", "sysid": 2, "connection": conn},
            {"name": "drone3", "sysid": 3, "connection": conn},
        ],
    }
    sm_module.MavlinkBus = factory
    swarm = None
    try:
        swarm = SwarmManager(cfg, auto_reconnect=False)
        res = swarm.connect_all(timeout=3.0)
        assert res == {"drone1": True, "drone2": True, "drone3": True}, res
        assert len(created) == 1, f"должна быть одна шина на serial, создано {len(created)}"
        bus = created[0]
        assert list(swarm.buses.values()) == [bus]
        links = [swarm.get(n) for n in ("drone1", "drone2", "drone3")]
        assert all(lk is not None and lk.bus is bus for lk in links)
        assert all(lk.state.connected for lk in links)
        assert [lk.target_system for lk in links] == [1, 2, 3]
        # connect_all идемпотентен и не создаёт новую шину
        res2 = swarm.connect_all(timeout=2.0)
        assert all(res2.values()) and len(created) == 1
        swarm.close_all()
        assert not bus.running
        assert swarm.buses == {}
        print("SwarmManager: 3 дрона на одном serial → одна шина: OK")
    finally:
        if swarm is not None:
            swarm.close_all()
        sm_module.MavlinkBus = real_bus


def main():
    test_bus_routing_and_single_heartbeat()
    test_swarm_manager_shares_bus()
    print("\n=== shared_bus: все проверки пройдены ===")


if __name__ == "__main__":
    main()
