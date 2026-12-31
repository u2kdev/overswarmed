"""
test_phase_b.py — живые проверки роевых возможностей этапа B:

  1. BehaviorRunner с подмножеством дронов (drone_names): авто-взлёт только
     выбранных, третий дрон остаётся на земле; stop(hold=True) → LOITER только
     участникам; арбитр освобождён.
  2. RouteRunner с drone_filter и arbiter=None: миссия выполняется только
     выбранным дроном (остальные не трогаются), арбитр НЕ захватывается.
  3. SwarmController с drone_names и arbiter=None: формация с эшелоном
     (alt_step_m) на подмножестве, третий дрон не задействован.

Запуск со свежим симулятором:
    python simulator/fake_drone.py -n 3 --home 50.0 30.0 --speed 4
    python tools/test_phase_b.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.automation import AutomationArbiter  # noqa: E402
from core.behaviors import BehaviorRunner, Orbit  # noqa: E402
from core.mission import Mission, RouteRunner, haversine_m  # noqa: E402
from core.swarm_controller import SwarmController  # noqa: E402
from core.swarm_manager import SwarmManager  # noqa: E402


def pos(link):
    s = link.state.snapshot()
    return float(s["lat"]), float(s["lon"])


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


def test_live():
    cfg = yaml.safe_load((ROOT / "config" / "swarm.yaml").read_text(encoding="utf-8"))
    arb = AutomationArbiter()
    swarm = SwarmManager(cfg, arbiter=arb)
    res = swarm.connect_all(timeout=8.0)
    if not any(res.values()):
        print("!! live: симулятор недоступен — живая часть пропущена")
        swarm.close_all()
        return
    assert all(res.values()), res
    d1 = swarm.get("drone1")
    d2 = swarm.get("drone2")
    d3 = swarm.get("drone3")
    try:
        assert wait_until(lambda: all(not l.state.armed and l.state.altitude_m < 1.0
                                      for l in (d1, d2, d3)), timeout=5.0), \
            {l.name: (l.state.armed, l.state.altitude_m) for l in (d1, d2, d3)}

        # ---------- 1. поведение на подмножестве дронов ----------
        beh_events = []
        runner = BehaviorRunner(
            swarm, Orbit(radius_m=6.0, omega=0.5), cruise_alt=10.0,
            arbiter=arb, drone_names=["drone1", "drone2"],
            on_event=lambda k, p: beh_events.append((k, dict(p))))
        runner.start()
        assert arb.active and arb.kind == "behavior", (arb.active, arb.kind)
        assert wait_until(
            lambda: d1.state.armed and d2.state.armed
            and d1.state.altitude_m >= 8.0 and d2.state.altitude_m >= 8.0,
            timeout=20.0), (d1.state.altitude_m, d2.state.altitude_m)
        # третий дрон не должен вооружаться/взлетать
        assert not d3.state.armed and d3.state.altitude_m < 1.0, \
            (d3.state.armed, d3.state.altitude_m)
        assert wait_until(lambda: runner.cycles >= 4, timeout=8.0), runner.cycles
        runner.stop(hold=True)
        assert not arb.active, "арбитр не освобождён после остановки поведения"
        assert wait_until(
            lambda: str(d1.state.flight_mode) == "LOITER"
            and str(d2.state.flight_mode) == "LOITER", timeout=5.0), \
            (d1.state.flight_mode, d2.state.flight_mode)
        # дрон вне подмножества не тронут (на земле, не вооружён)
        assert not d3.state.armed and d3.state.altitude_m < 1.0, \
            (d3.state.armed, d3.state.altitude_m)
        print("поведение на подмножестве (drone1, drone2; drone3 не тронут): OK")

        # ---------- 2. RouteRunner: drone_filter + arbiter=None ----------
        p1_before = pos(d1)
        p2_before = pos(d2)
        m = Mission("Фильтр drone3")
        m.add(50.00009, 30.0, 10.0, name="Точка для drone3")  # без привязки
        ev = []
        rr = RouteRunner(
            swarm, m, execution="guided", arbiter=None,
            drone_filter=["drone3"], default_timeout=25.0, arrive_m=2.5,
            on_event=lambda k, p: ev.append((k, dict(p))))
        rr.start()
        rr.wait(timeout=60.0)
        assert not rr.running, rr.progress
        logs = "\n".join(p.get("text", "") for k, p in ev if k == "log")
        assert rr.progress.get("status") == "done", (rr.progress, logs)
        assert "drone3" in logs and "Авто-взлёт" in logs, logs
        assert not arb.active, "arbiter=None не должен захватывать арбитр"
        # drone1/drone2 остались в LOITER примерно на прежних местах
        assert str(d1.state.flight_mode) == "LOITER", d1.state.flight_mode
        assert str(d2.state.flight_mode) == "LOITER", d2.state.flight_mode
        assert haversine_m(p1_before[0], p1_before[1], *pos(d1)) < 3.0, \
            (p1_before, pos(d1))
        assert haversine_m(p2_before[0], p2_before[1], *pos(d2)) < 3.0, \
            (p2_before, pos(d2))
        # drone3 взлетел и выполнил миссию
        assert d3.state.armed or d3.state.altitude_m > 0.5, \
            (d3.state.armed, d3.state.altitude_m)
        print("RouteRunner: drone_filter=[drone3], arbiter=None → done: OK")

        # ---------- 3. SwarmController: подмножество + эшелон ----------
        p3_before = pos(d3)
        d1.set_mode("GUIDED")
        d2.set_mode("GUIDED")
        assert wait_until(lambda: all(str(l.state.flight_mode) == "GUIDED"
                                      for l in (d1, d2)), timeout=4.0), \
            (d1.state.flight_mode, d2.state.flight_mode)
        ctrl = SwarmController(
            swarm, leader_name="drone1", formation="wedge", spacing_m=4.0,
            cruise_alt=10.0, control_hz=4.0, alt_step_m=2.0,
            arbiter=None, drone_names=["drone1", "drone2"])
        ctrl.start()
        assert not arb.active, "SwarmController(arbiter=None) не должен захватывать арбитр"
        assert wait_until(lambda: ctrl.cycles >= 8, timeout=8.0), ctrl.cycles
        assert "drone3" not in ctrl.deviation, ctrl.deviation
        # эшелон: ведомый drone2 выше лидера drone1 на шаг 2 м
        assert wait_until(
            lambda: abs(d1.state.altitude_m - 10.0) <= 2.0
            and abs(d2.state.altitude_m - 12.0) <= 2.0, timeout=8.0), \
            (d1.state.altitude_m, d2.state.altitude_m)
        ctrl.stop()
        assert not ctrl.running
        assert not arb.active
        # drone3 не задействован контроллером (остался на месте после миссии)
        assert haversine_m(p3_before[0], p3_before[1], *pos(d3)) < 3.0, \
            (p3_before, pos(d3))
        print("SwarmController: drone_names=[drone1, drone2], arbiter=None, эшелон 2 м: OK")
    finally:
        try:
            swarm.close_all()
        except Exception:  # noqa: BLE001
            pass


def main():
    test_live()
    print("\n=== phase_b: все проверки пройдены ===")


if __name__ == "__main__":
    main()
