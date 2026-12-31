"""
test_mav_mission.py — протокол миссий MAVLink (core/mav_mission.py).

Проверяет:
  • конвенцию HOME = seq 0: загрузка N+1 элементов, выгрузка возвращает HOME
    отдельно и пропускает его в списке точек;
  • round-trip миссии с WAYPOINT / LOITER / RTL, verify_mission без расхождений;
  • set_current / clear_mission;
  • незнакомые команды в полётнике → skipped (не ломают выгрузку);
  • привязку точек к дронам (waypoints_for_drone);
  • resolve_home (переданный home → HOME_POSITION → ошибка/alt_warn);
  • ошибки протокола: отказ ACK, таймауты (через fake-link).

Живая часть требует свежий симулятор:
    python simulator/fake_drone.py -n 3 --home 50.0 30.0
"""
from __future__ import annotations

import queue
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.mav_mission import (  # noqa: E402
    MavMissionError, clear_mission, download_mission, item_to_waypoint,
    resolve_home, set_current_mission_item, upload_mission, verify_mission,
    waypoint_to_item, waypoints_for_drone,
)
from core.mission import Mission, Waypoint  # noqa: E402
from core.swarm_manager import SwarmManager  # noqa: E402


# ---------- fake link ----------

class FakeMsg:
    def __init__(self, mtype: str, **kw):
        self._type = mtype
        self.__dict__.update(kw)

    def get_type(self):
        return self._type


class FakeLink:
    target_system = 1
    target_component = 1

    def __init__(self):
        self.sent: list[tuple[str, tuple]] = []
        self.state = SimpleNamespace(home_valid=False, home_lat=0.0,
                                     home_lon=0.0, home_alt_m=0.0)
        self._q = queue.Queue()

    def subscribe(self, types):
        self._q = queue.Queue()
        return self._q

    def unsubscribe(self, q):
        pass

    def send_message(self, name, *args):
        self.sent.append((name, args))
        self._react(name, args)

    def _react(self, name, args):
        pass


class DenyAckLink(FakeLink):
    def _react(self, name, args):
        if name in ("mission_count_send", "mission_request_list_send",
                    "mission_clear_all_send"):
            self._q.put(FakeMsg("MISSION_ACK", type=2))   # MAV_MISSION_ERROR


# ---------- unit ----------

def test_item_conversion():
    wp = Waypoint(type="LOITER", lat=50.1234567, lon=30.7654321, alt=12.5,
                  param=15.0)
    item = waypoint_to_item(wp, 3)
    assert item["seq"] == 3 and item["command"] == 19
    assert item["x"] == int(round(50.1234567 * 1e7))
    assert item["y"] == int(round(30.7654321 * 1e7))
    assert item["z"] == 12.5 and item["param1"] == 15.0
    back = item_to_waypoint(item, 3, index=2)
    assert back.type == "LOITER" and back.lat == 50.1234567
    assert abs(back.lon - 30.7654321) < 1e-8 and back.alt == 12.5
    assert back.param == 15.0 and back.name == "Точка 3"

    home = {"lat": 49.9, "lon": 30.1, "alt_amsl": 140.0}
    rtl = waypoint_to_item(Waypoint(type="RTL", lat=0.0, lon=0.0, alt=0.0), 4)
    assert rtl["command"] == 20
    got = item_to_waypoint(rtl, 4, home=home, index=1)
    assert (got.lat, got.lon, got.alt, got.param) == (49.9, 30.1, 0.0, 0.0)
    to = waypoint_to_item(Waypoint(type="TAKEOFF", lat=0.0, lon=0.0, alt=9.0), 1)
    assert to["command"] == 22 and to["z"] == 9.0
    got_to = item_to_waypoint(to, 1, home=home, index=0)
    assert got_to.type == "TAKEOFF" and got_to.lat == 49.9 and got_to.alt == 9.0

    # незнакомая команда
    unknown = dict(item, command=999)
    assert item_to_waypoint(unknown, 5) is None
    print("конвертация Waypoint <-> элемент миссии: OK")


def test_resolve_home():
    st = SimpleNamespace(home_valid=True, home_lat=50.2, home_lon=30.3,
                         home_alt_m=180.0)
    link = SimpleNamespace(state=st)
    h = resolve_home(link)
    assert h["lat"] == 50.2 and h["lon"] == 30.3 and h["alt_amsl"] == 180.0
    assert h["source"] == "HOME_POSITION" and not h["alt_warn"]

    # переданный home приоритетнее HOME_POSITION
    h2 = resolve_home(link, {"lat": 51.0, "lon": 31.0, "alt_amsl": 200.0})
    assert (h2["lat"], h2["lon"], h2["alt_amsl"], h2["source"]) == \
        (51.0, 31.0, 200.0, "профиль")
    # home_alt_m вместо alt_amsl
    h3 = resolve_home(link, {"lat": 51.0, "lon": 31.0, "home_alt_m": 123.0})
    assert h3["alt_amsl"] == 123.0 and not h3["alt_warn"]
    # высота не задана: берётся из HOME_POSITION, иначе 0 + alt_warn
    st2 = SimpleNamespace(home_valid=True, home_lat=50.2, home_lon=30.3,
                          home_alt_m=195.0)
    h4 = resolve_home(SimpleNamespace(state=st2), {"lat": 51.0, "lon": 31.0})
    assert h4["alt_amsl"] == 195.0
    st3 = SimpleNamespace(home_valid=False, home_lat=0.0, home_lon=0.0,
                          home_alt_m=0.0)
    h5 = resolve_home(SimpleNamespace(state=st3), {"lat": 51.0, "lon": 31.0})
    assert h5["alt_amsl"] == 0.0 and h5["alt_warn"] is True

    # координат нет вовсе — ошибка с подсказкой
    try:
        resolve_home(SimpleNamespace(state=st3))
    except MavMissionError as e:
        assert "HOME не задан" in str(e) and "профиле" in str(e)
    else:
        raise AssertionError("ожидалась MavMissionError")
    # HOME_POSITION с нулевыми координатами не считается заданным
    st0 = SimpleNamespace(home_valid=True, home_lat=0.0, home_lon=0.0,
                          home_alt_m=0.0)
    try:
        resolve_home(SimpleNamespace(state=st0))
    except MavMissionError:
        pass
    else:
        raise AssertionError("нулевые координаты HOME — ожидалась ошибка")
    print("resolve_home (профиль / HOME_POSITION / alt_warn / ошибка): OK")


def test_waypoints_for_drone():
    m = Mission("Тест")
    a = m.add(50.0, 30.0, 10.0)
    b = m.add(50.0001, 30.0, 10.0)
    c = m.add(50.0002, 30.0, 10.0)
    b.drones = ["drone1"]
    c.drones = ["drone2", "drone3"]
    n1 = [w.id for w in waypoints_for_drone(m, "drone1")]
    n2 = [w.id for w in waypoints_for_drone(m, "drone2")]
    n3 = [w.id for w in waypoints_for_drone(m, "drone3")]
    n4 = [w.id for w in waypoints_for_drone(m, "drone4")]
    assert n1 == [a.id, b.id], n1
    assert n2 == [a.id, c.id], n2
    assert n3 == [a.id, c.id], n3
    assert n4 == [a.id], "точка без привязки — всем"
    # принимает и просто список точек
    assert len(waypoints_for_drone([a, b, c], "drone2")) == 2
    assert waypoints_for_drone([], "x") == []
    print("waypoints_for_drone (пустая привязка = всем): OK")


def test_fake_errors():
    # отказ ACK при загрузке / выгрузке / очистке
    link = DenyAckLink()
    wp = Waypoint(type="WAYPOINT", lat=50.0, lon=30.0, alt=10.0)
    try:
        upload_mission(link, [wp], home={"lat": 50.0, "lon": 30.0, "alt_amsl": 100.0},
                       timeout=2.0)
    except MavMissionError as e:
        assert "отклонил миссию" in str(e), e
    else:
        raise AssertionError("ожидалась ошибка отказа ACK (загрузка)")

    link2 = DenyAckLink()
    try:
        download_mission(link2, timeout=2.0)
    except MavMissionError as e:
        assert "отклонил запрос миссии" in str(e), e
    else:
        raise AssertionError("ожидалась ошибка отказа ACK (выгрузка)")

    link3 = DenyAckLink()
    try:
        clear_mission(link3, timeout=1.5)
    except MavMissionError as e:
        assert "отклонил очистку" in str(e), e
    else:
        raise AssertionError("ожидалась ошибка отказа ACK (очистка)")

    # таймауты: дрон молчит
    silent = FakeLink()
    try:
        upload_mission(silent, [wp], home={"lat": 50.0, "lon": 30.0, "alt_amsl": 100.0},
                       timeout=1.0)
    except MavMissionError as e:
        assert "таймаут загрузки" in str(e), e
    else:
        raise AssertionError("ожидался таймаут загрузки")

    silent2 = FakeLink()
    try:
        download_mission(silent2, timeout=1.0)
    except MavMissionError as e:
        assert "таймаут" in str(e), e
    else:
        raise AssertionError("ожидался таймаут выгрузки")
    assert any(n == "mission_request_list_send" for n, _ in silent2.sent)

    # прогресс загрузки: 0 → N
    class AckOnCount(FakeLink):
        def _react(self, name, args):
            if name == "mission_count_send":
                self._q.put(FakeMsg("MISSION_ACK", type=0))
    ack = AckOnCount()
    seen = []
    n = upload_mission(ack, [wp], home={"lat": 50.0, "lon": 30.0, "alt_amsl": 100.0},
                       timeout=2.0, progress_cb=lambda a, b: seen.append((a, b)))
    assert n == 2 and seen[0] == (0, 2) and seen[-1] == (2, 2), seen
    # первый элемент — HOME (seq 0)
    assert any(nm == "mission_count_send" and args[2] == 2
               for nm, args in ack.sent)
    print("ошибки протокола (ACK-отказ, таймауты, прогресс): OK")


def _custom_upload(link, items: list[dict], timeout: float = 5.0):
    """Загружает в полётник произвольные элементы (для теста skipped)."""
    q = link.subscribe({"MISSION_REQUEST_INT", "MISSION_REQUEST", "MISSION_ACK"})
    ts, tc = int(link.target_system), 1
    try:
        while not q.empty():
            q.get_nowait()
        link.send_message("mission_count_send", ts, tc, len(items))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                msg = q.get(timeout=0.1)
            except queue.Empty:
                continue
            mt = msg.get_type()
            if mt in ("MISSION_REQUEST_INT", "MISSION_REQUEST"):
                it = items[int(msg.seq)]
                if mt == "MISSION_REQUEST_INT":
                    link.send_message(
                        "mission_item_int_send", ts, tc, int(it["seq"]),
                        int(it["frame"]), int(it["command"]), 0, 1,
                        float(it.get("param1", 0.0)), 0.0, 0.0, 0.0,
                        int(it["x"]), int(it["y"]), float(it.get("z", 0.0)))
                else:
                    link.send_message(
                        "mission_item_send", ts, tc, int(it["seq"]),
                        int(it["frame"]), int(it["command"]), 0, 1,
                        float(it.get("param1", 0.0)), 0.0, 0.0, 0.0,
                        int(it["x"]) / 1e7, int(it["y"]) / 1e7,
                        float(it.get("z", 0.0)))
            elif mt == "MISSION_ACK":
                if int(msg.type) == 0:
                    return
                raise AssertionError(f"MISSION_ACK={msg.type}")
        raise AssertionError("таймаут _custom_upload")
    finally:
        link.unsubscribe(q)


# ---------- live (симулятор) ----------

def test_live_mission():
    cfg = yaml.safe_load((ROOT / "config" / "swarm.yaml").read_text(encoding="utf-8"))
    swarm = SwarmManager(cfg)
    res = swarm.connect_all(timeout=6.0)
    ok = [n for n, v in res.items() if v]
    if not ok:
        print("!! live: симулятор недоступен — живая часть пропущена")
        swarm.close_all()
        return
    print(f"live: подключено {len(ok)}/{len(res)}")
    link = swarm.get("drone1") or swarm.connected_drones()[0]
    try:
        # 1) пустая миссия
        clear_mission(link, timeout=5.0)
        dl = download_mission(link, timeout=5.0)
        assert dl.waypoints == [] and dl.home is None and dl.skipped == [], dl
        assert verify_mission(link, [], timeout=5.0) == []

        # 2) загрузка миссии: N+1 элементов (HOME + 3 точки)
        home = {"lat": 49.999, "lon": 29.999, "alt_amsl": 150.0}
        wps = [
            Waypoint(type="WAYPOINT", lat=50.0001, lon=30.0002, alt=10.0),
            Waypoint(type="LOITER", lat=50.0003, lon=30.0005, alt=12.0, param=15.0),
            Waypoint(type="RTL", lat=0.0, lon=0.0, alt=0.0),
        ]
        prog = []
        n = upload_mission(link, wps, home=home, timeout=8.0,
                           progress_cb=lambda a, b: prog.append((a, b)))
        assert n == 4, f"должно уйти 4 элемента (HOME + 3), ушло {n}"
        assert prog and prog[-1] == (4, 4), prog

        dl = download_mission(link, timeout=8.0)
        assert dl.home is not None, "HOME (seq 0) не вернулся"
        assert abs(dl.home["lat"] - 49.999) < 1e-6, dl.home
        assert abs(dl.home["lon"] - 29.999) < 1e-6, dl.home
        assert abs(dl.home["alt_amsl"] - 150.0) < 0.05, dl.home
        assert dl.skipped == []
        assert len(dl.waypoints) == 3, dl.waypoints
        got = dl.waypoints
        assert [w.type for w in got] == ["WAYPOINT", "LOITER", "RTL"], got
        assert abs(got[0].lat - 50.0001) < 1e-5 and abs(got[0].lon - 30.0002) < 1e-5
        assert abs(got[0].alt - 10.0) < 0.1
        assert abs(got[1].lat - 50.0003) < 1e-5 and abs(got[1].param - 15.0) < 0.1
        assert abs(got[2].lat - 49.999) < 1e-5 and abs(got[2].lon - 29.999) < 1e-5
        assert [w.name for w in got] == ["Точка 1", "Точка 2", "Точка 3"]
        assert all(w.drones == [] for w in got)

        # 3) сверка не находит расхождений; подменённая точка — находит
        assert verify_mission(link, wps, timeout=8.0) == []
        bad = [Waypoint(type="WAYPOINT", lat=50.5, lon=30.5, alt=20.0),
               wps[1], wps[2]]
        errs = verify_mission(link, bad, timeout=8.0)
        assert any("координаты" in e and "№1" in e for e in errs), errs
        errs2 = verify_mission(link, wps[:2], timeout=8.0)
        assert any("число точек" in e for e in errs2), errs2

        # 4) set_current на существующий элемент
        set_current_mission_item(link, 2, timeout=3.0)

        # 5) незнакомая команда в полётнике → skipped, а не ошибка
        items = [
            {"seq": 0, "frame": 0, "command": 16, "x": int(49.999 * 1e7),
             "y": int(29.999 * 1e7), "z": 150.0},
            {"seq": 1, "frame": 6, "command": 999, "x": 0, "y": 0, "z": 0.0},
            {"seq": 2, "frame": 6, "command": 16, "x": int(50.0001 * 1e7),
             "y": int(30.0002 * 1e7), "z": 10.0},
        ]
        _custom_upload(link, items)
        dl2 = download_mission(link, timeout=8.0)
        assert dl2.skipped == [{"seq": 1, "command": 999}], dl2.skipped
        assert len(dl2.waypoints) == 1 and dl2.waypoints[0].type == "WAYPOINT"
        assert dl2.home is not None
        errs3 = verify_mission(link, dl2.waypoints, timeout=8.0)
        assert any("незнакомые команды" in e for e in errs3), errs3

        # 6) очистка
        clear_mission(link, timeout=5.0)
        dl3 = download_mission(link, timeout=5.0)
        assert dl3.waypoints == [] and dl3.home is None, dl3
        print(f"live: HOME=seq 0, round-trip {len(wps)} точек, skipped, "
              f"set_current, clear: OK")
    finally:
        swarm.close_all()


def main():
    test_item_conversion()
    test_resolve_home()
    test_waypoints_for_drone()
    test_fake_errors()
    test_live_mission()
    print("\n=== mav_mission: все проверки пройдены ===")


if __name__ == "__main__":
    main()
