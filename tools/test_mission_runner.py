"""
test_mission_runner.py — исполнитель задания RouteRunner (core/mission.py).

Живые сценарии на симуляторе (запускать свежим, скорость ×4 для быстроты):
    python simulator/fake_drone.py -n 3 --home 50.0 30.0 --speed 4
    python tools/test_mission_runner.py

Проверяет:
  1. GUIDED с земли: авто-взлёт (GUIDED → arm → takeoff), полёт по точкам,
     прогресс/события, финальный статус done, арбитр освобождён;
     дрон, не участвующий в точках, остаётся на земле.
  2. Стоп в полёте → LOITER всем подключённым, статус stopped, дрон в воздухе.
  3. Перезапуск в воздухе после стопа: без arm/takeoff и без «Авто-взлёт».
  4. Отмена арбитром (как failsafe/E-STOP): статус aborted, раннер не шлёт
     LOITER (режим не меняется на LOITER), арбитр свободен.
  5. AUTO: миссии по привязкам точек загружаются в полётники (HOME + N),
     авто-взлёт наземного дрона, выполнение, финальный статус done;
     выгрузка из полётника не содержит HOME (seq 0).
  6. Пустое задание → статус error, «Задание пустое».
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.automation import AutomationArbiter  # noqa: E402
from core.mav_mission import download_mission, verify_mission  # noqa: E402
from core.mission import Mission, RouteRunner, haversine_m  # noqa: E402
from core.mission import MissionRunner as RouteRunnerAlias  # noqa: E402
from core.swarm_manager import SwarmManager  # noqa: E402


def wait_until(cond, timeout=10.0, step=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if cond():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(step)
    try:
        return bool(cond())
    except Exception:  # noqa: BLE001
        return False


class Events:
    def __init__(self):
        self.items: list[tuple[str, dict]] = []

    def __call__(self, kind: str, payload: dict):
        self.items.append((kind, dict(payload)))

    def kinds(self, kind: str) -> list[dict]:
        return [p for k, p in self.items if k == kind]

    def logs_text(self) -> str:
        return "\n".join(p.get("text", "") for p in self.kinds("log"))


def run_mission(swarm, mission, execution="guided", timeout=45.0, **kw):
    ev = Events()
    runner = RouteRunner(swarm, mission, on_event=ev, execution=execution, **kw)
    runner.start()
    runner.wait(timeout=timeout)
    assert not runner.running, f"раннер не завершился за {timeout} с: {runner.progress}"
    return runner, ev


def mode_of(link) -> str:
    return str(link.state.flight_mode)


def test_live():
    assert RouteRunnerAlias is RouteRunner, "MissionRunner — совместимый алиас RouteRunner"
    cfg = yaml.safe_load((ROOT / "config" / "swarm.yaml").read_text(encoding="utf-8"))
    arb = AutomationArbiter()
    swarm = SwarmManager(cfg, arbiter=arb)
    res = swarm.connect_all(timeout=8.0)
    if not any(res.values()):
        print("!! live: симулятор недоступен — живая часть пропущена")
        swarm.close_all()
        return
    assert all(res.values()), res
    links = {n: swarm.get(n) for n in ("drone1", "drone2", "drone3")}
    d1, d2, d3 = links["drone1"], links["drone2"], links["drone3"]
    try:
        # все на земле, не вооружены
        assert wait_until(lambda: all(not l.state.armed and l.state.altitude_m < 1.0
                                      for l in links.values()), timeout=4.0), \
            {n: (l.state.armed, l.state.altitude_m) for n, l in links.items()}

        # ---------- 6. пустое задание (быстро, до полётов) ----------
        empty = Mission("Пустое")
        r_empty, ev_empty = run_mission(swarm, empty, execution="guided", timeout=8.0)
        assert r_empty.progress["status"] == "error", r_empty.progress
        assert "пустое" in r_empty.progress["text"].lower()
        assert "Задание пустое" in ev_empty.logs_text()
        assert not arb.active, "арбитр должен освободиться после пустого задания"
        print("пустое задание → error: OK")

        # ---------- 1. GUIDED с земли ----------
        m1 = Mission("GUIDED с земли")
        wp1 = m1.add(50.00007, 30.00007, 10.0, name="Точка A")
        wp2 = m1.add(50.00004, 30.00012, 12.0, name="Точка B")
        wp1.drones = ["drone1", "drone2"]
        wp2.drones = ["drone1", "drone2"]
        r1, ev1 = run_mission(swarm, m1, execution="guided", timeout=45.0,
                              default_timeout=25.0, arrive_m=2.5)
        assert r1.progress["status"] == "done", (r1.progress, ev1.logs_text())
        assert r1.progress["execution"] == "guided"
        assert r1.progress["index"] == -1 and r1.progress["total"] == 2
        wps_ev = ev1.kinds("waypoint")
        assert [p["id"] for p in wps_ev] == [wp1.id, wp2.id], wps_ev
        assert [p["index"] for p in wps_ev] == [0, 1]
        prog = ev1.kinds("progress")
        assert any(p["status"] == "running" and p["wp_id"] == wp1.id for p in prog)
        assert any(p["status"] == "running" and p["wp_id"] == wp2.id for p in prog)
        assert prog[-1]["status"] == "done", prog[-1]
        logs1 = ev1.logs_text()
        assert "Авто-взлёт" in logs1, logs1
        assert "Задание выполнено" in logs1
        assert not arb.active and arb.kind is None, "арбитр не освобождён после миссии"
        for n, l in (("drone1", d1), ("drone2", d2)):
            st = l.state
            dist = haversine_m(st.latitude, st.longitude, wp2.lat, wp2.lon)
            assert st.armed and st.altitude_m > 5.0, (n, st.armed, st.altitude_m)
            assert dist <= 3.5, f"{n}: далеко от финальной точки {dist:.2f} м"
            assert abs(st.altitude_m - 12.0) <= 1.5, (n, st.altitude_m)
        # drone3 не был привязан к точкам — остался на земле
        assert not d3.state.armed and d3.state.altitude_m < 1.0, \
            (d3.state.armed, d3.state.altitude_m)
        print(f"GUIDED с земли: авто-взлёт, 2 точки, done (d1={d1.state.altitude_m:.1f} м, "
              f"d2={d2.state.altitude_m:.1f} м): OK")

        # ---------- 2. стоп в полёте → LOITER ----------
        m_stop = Mission("Долгий маршрут")
        far = m_stop.add(50.002, 30.0, 10.0, name="Далёкая")
        far.drones = ["drone1", "drone2"]
        ev_s = Events()
        r_stop = RouteRunner(swarm, m_stop, on_event=ev_s, execution="guided",
                             default_timeout=40.0)
        r_stop.start()
        assert wait_until(lambda: r_stop.progress["status"] == "running"
                          and r_stop.progress["index"] == 0, timeout=8.0), r_stop.progress
        time.sleep(1.2)
        assert r_stop.running, "маршрут слишком короткий для проверки стопа"
        moved = haversine_m(d1.state.latitude, d1.state.longitude, 50.0, 30.0)
        assert moved > 1.0, f"дрон не начал движение: {moved:.2f} м"
        r_stop.stop()
        r_stop.wait(timeout=8.0)
        assert not r_stop.running
        assert r_stop.progress["status"] == "stopped", r_stop.progress
        assert "LOITER" in r_stop.progress["text"], r_stop.progress
        assert "Задание остановлено" in ev_s.logs_text()
        for n, l in (("drone1", d1), ("drone2", d2)):
            assert wait_until(lambda l=l: mode_of(l) == "LOITER", timeout=4.0), \
                (n, mode_of(l))
        assert not arb.active
        for n, l in (("drone1", d1), ("drone2", d2)):
            assert l.state.armed and l.state.altitude_m > 5.0, \
                (n, l.state.armed, l.state.altitude_m)
        assert not d3.state.armed and d3.state.altitude_m < 1.0
        print("стоп в полёте → LOITER, статус stopped: OK")

        # ---------- 3. перезапуск в воздухе после стопа ----------
        lat_mid = (d1.state.latitude + d2.state.latitude) / 2.0
        lon_mid = (d1.state.longitude + d2.state.longitude) / 2.0
        m_air = Mission("Перезапуск в воздухе")
        air_wp = m_air.add(lat_mid - 0.00005, lon_mid + 0.00007, 10.0,
                           name="Рядом")
        air_wp.drones = ["drone1", "drone2"]
        calls = {"arm": 0, "takeoff": 0}

        def wrap_no_takeoff(link):
            orig_arm, orig_takeoff = link.arm, link.takeoff

            def arm():
                calls["arm"] += 1
                return orig_arm()

            def takeoff(alt):
                calls["takeoff"] += 1
                return orig_takeoff(alt)
            link.arm = arm
            link.takeoff = takeoff

        for l in (d1, d2):
            wrap_no_takeoff(l)
        r_air, ev_air = run_mission(swarm, m_air, execution="guided",
                                    timeout=30.0, default_timeout=20.0, arrive_m=2.5)
        assert r_air.progress["status"] == "done", (r_air.progress, ev_air.logs_text())
        assert calls == {"arm": 0, "takeoff": 0}, f"в воздухе не должно быть arm/takeoff: {calls}"
        assert "Авто-взлёт" not in ev_air.logs_text(), ev_air.logs_text()
        for n, l in (("drone1", d1), ("drone2", d2)):
            dist = haversine_m(l.state.latitude, l.state.longitude,
                               air_wp.lat, air_wp.lon)
            assert dist <= 3.5, (n, dist)
        assert not arb.active
        print("перезапуск в воздухе: без arm/takeoff и без «Авто-взлёт»: OK")

        # ---------- 4. отмена арбитром (failsafe / E-STOP) ----------
        m_abort = Mission("Отмена")
        far2 = m_abort.add(50.003, 30.0, 10.0, name="Ещё дальше")
        far2.drones = ["drone1"]
        ev_a = Events()
        r_abort = RouteRunner(swarm, m_abort, on_event=ev_a, execution="guided",
                              default_timeout=40.0)
        r_abort.start()
        assert wait_until(lambda: r_abort.progress["status"] == "running", timeout=8.0)
        assert wait_until(lambda: mode_of(d1) == "GUIDED", timeout=4.0)
        time.sleep(0.6)
        aborted = arb.abort("estop", wait=2.0)
        assert aborted is True
        r_abort.wait(timeout=8.0)
        assert not r_abort.running
        assert r_abort.progress["status"] == "aborted", r_abort.progress
        assert "Отменено" in r_abort.progress["text"], r_abort.progress
        assert "прервано" in ev_a.logs_text()
        assert not arb.active
        # раннер не должен был слать LOITER: режим остаётся GUIDED (его задал сам полёт)
        time.sleep(0.5)
        assert mode_of(d1) == "GUIDED", \
            f"после отмены арбитром раннер не должен переводить в LOITER: {mode_of(d1)}"
        assert d1.state.armed and d1.state.altitude_m > 5.0
        print("отмена арбитром: статус aborted, LOITER от раннера не отправлен: OK")

        # ---------- 5. AUTO: привязки, загрузка, авто-взлёт, выполнение ----------
        assert not d3.state.armed and d3.state.altitude_m < 1.0, \
            "drone3 должен всё ещё стоять на земле перед AUTO"
        m_auto = Mission("AUTO по привязкам")
        wp3 = m_auto.add(50.00006, 30.00010, 12.0, name="Для drone3")
        wp3.drones = ["drone3"]
        wp1_auto = m_auto.add(d1.state.latitude + 0.00006, d1.state.longitude, 10.0,
                              name="Для drone1")
        wp1_auto.drones = ["drone1"]
        r_auto, ev_auto = run_mission(swarm, m_auto, execution="auto", timeout=60.0)
        logs_auto = ev_auto.logs_text()
        assert r_auto.progress["status"] == "done", (r_auto.progress, logs_auto)
        assert r_auto.progress["execution"] == "auto"
        assert "AUTO" in logs_auto and "миссия загружена" in logs_auto, logs_auto
        assert "Задание выполнено (AUTO)" in logs_auto, logs_auto
        assert "Авто-взлёт" in logs_auto, "наземный drone3 должен взлететь в AUTO"
        assert ev_auto.kinds("waypoint"), "нет события waypoint по завершении AUTO"
        assert ev_auto.kinds("progress")[-1]["status"] == "done"
        assert not arb.active
        assert wait_until(lambda: (d3.state.armed and d3.state.altitude_m > 5.0
                                   and abs(d3.state.altitude_m - 12.0) <= 1.5
                                   and haversine_m(d3.state.latitude, d3.state.longitude,
                                                   wp3.lat, wp3.lon) <= 3.5), timeout=6.0), \
            (d3.state.armed, d3.state.altitude_m,
             haversine_m(d3.state.latitude, d3.state.longitude, wp3.lat, wp3.lon))
        assert haversine_m(d1.state.latitude, d1.state.longitude,
                           wp1_auto.lat, wp1_auto.lon) <= 3.5, \
            (d1.state.latitude, d1.state.longitude, wp1_auto.lat, wp1_auto.lon)
        assert abs(d1.state.altitude_m - 10.0) <= 1.5, d1.state.altitude_m

        # В полётниках — только свои точки (HOME seq 0 не попадает в waypoints)
        dl1 = download_mission(d1, timeout=6.0)
        assert dl1.home is not None, "HOME должен быть в полётнике (seq 0)"
        assert len(dl1.waypoints) == 1, [w.name for w in dl1.waypoints]
        w_dl1 = dl1.waypoints[0]
        assert abs(w_dl1.lat - wp1_auto.lat) < 1e-5 and abs(w_dl1.lon - wp1_auto.lon) < 1e-5
        assert verify_mission(d1, [wp1_auto], timeout=6.0) == []
        dl3 = download_mission(d3, timeout=6.0)
        assert dl3.home is not None and len(dl3.waypoints) == 1, \
            (dl3.home, len(dl3.waypoints))
        w_dl3 = dl3.waypoints[0]
        assert abs(w_dl3.lat - wp3.lat) < 1e-5 and abs(w_dl3.lon - wp3.lon) < 1e-5
        assert verify_mission(d3, [wp3], timeout=6.0) == []
        print("AUTO: привязки, загрузка без HOME в списке, авто-взлёт drone3, "
              "выполнение и сверка: OK")
    finally:
        try:
            arb.abort("cleanup", wait=0.5)
        except Exception:  # noqa: BLE001
            pass
        swarm.close_all()


def main():
    test_live()
    print("\n=== mission_runner: все проверки пройдены ===")


if __name__ == "__main__":
    main()
