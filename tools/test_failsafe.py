"""
test_failsafe.py — предполётные проверки и супервизор отказов (core/failsafe.py).

Часть 1 (без симулятора, детерминированные tick(now=...)):
  • preflight_check: ошибки/предупреждения, purpose="launch" не требует «не вооружён»;
  • низкий заряд → RTL (failsafe_action), гистерезис без спама;
  • потеря GPS дольше grace → LOITER один раз, восстановление сбрасывает правило;
  • геозона → RTL, возврат в зону сбрасывает правило;
  • потеря связи у вооружённого → событие (без команды);
  • EKF → предупреждение один раз;
  • failsafe отменяет активный сценарий через AutomationArbiter (без автопродолжения);
  • emergency_stop: abort + действие всем подключённым.

Часть 2 (живой симулятор, если поднят):
  • BehaviorRunner шлёт goto, ручной abort останавливает поток goto;
  • E-STOP отменяет поведение и переводит все дроны в выбранный режим.

Запуск:
    python simulator/fake_drone.py -n 3 --home 50.0 30.0
    python tools/test_failsafe.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.automation import AutomationArbiter  # noqa: E402
from core.behaviors import BehaviorRunner, Orbit  # noqa: E402
from core.failsafe import (  # noqa: E402
    FailsafeSupervisor, preflight_blocking, preflight_check,
)
from core.swarm_manager import SwarmManager  # noqa: E402


# ---------- заглушки ----------

class FakeLink:
    def __init__(self, name):
        self.name = name
        self.calls = []
        self.state = SimpleNamespace(connected=True)

    def set_mode(self, mode):
        self.calls.append(("mode", mode))
        return True

    def rtl(self):
        self.calls.append(("rtl",))
        return True

    def land(self):
        self.calls.append(("land",))
        return True


class FakeSwarm:
    def __init__(self, states, station=None):
        self.states = states
        self.links = {n: FakeLink(n) for n in states}
        self.station = station or {"home_lat": 50.0, "home_lon": 30.0}
        self.arbiter = None

    def all_states(self):
        return {n: dict(s) for n, s in self.states.items()}

    def get(self, name):
        link = self.links.get(name)
        if link is not None and name in self.states:
            link.state.connected = bool(self.states[name].get("connected", False))
        return link

    def connected_drones(self):
        return [l for l in self.links.values()
                if self.states[l.name].get("connected")]

    def station_cfg(self):
        return dict(self.station)


def base_state(**kw):
    st = {
        "connected": True, "armed": True, "alt_m": 10.0,
        "battery_remaining": 80.0, "gps_fix_type": 3, "satellites": 12,
        "ekf_ok": True, "lat": 50.0, "lon": 30.0,
    }
    st.update(kw)
    return st


class FakeRunner:
    def __init__(self, name="runner"):
        self.name = name
        self.stopped = False
        self.waited = False

    def stop(self):
        self.stopped = True

    def wait(self, timeout=None):
        self.waited = True


SAFETY = {
    "battery_warn_pct": 30.0, "battery_critical_pct": 20.0,
    "failsafe_action": "rtl", "emergency_action": "loiter",
    "gps_loss_grace_s": 3.0, "gps_min_sats": 6,
    "geofence_enabled": False, "geofence_radius_m": 100.0,
}


# ---------- unit ----------

def test_preflight():
    good = base_state(armed=False, alt_m=0.0, home_valid=True,
                      altitude_amsl_m=150.0, home_alt_m=150.0)
    assert preflight_check(good, "arm", SAFETY) == []
    assert not preflight_blocking(preflight_check(good, "arm", SAFETY))
    # уже вооружён — только предупреждение
    already = preflight_check(base_state(armed=True, home_valid=True), "arm", SAFETY)
    assert [c["text"] for c in already] == ["дрон уже вооружён"], already

    bad = base_state(connected=False, gps_fix_type=1, satellites=2,
                     ekf_ok=False, battery_remaining=10.0, home_valid=False)
    checks = preflight_check(bad, "arm", SAFETY)
    text = " | ".join(c["text"] for c in checks)
    assert "нет связи" in text and "GPS-фикса" in text
    assert "мало спутников" in text and "EKF" in text
    assert "ниже критического" in text
    assert preflight_blocking(checks)

    # в воздухе, не вооружён: для arm — предупреждение, для launch — без него
    air = base_state(armed=False, alt_m=5.0, home_valid=True)
    arm_checks = preflight_check(air, "arm", SAFETY)
    launch_checks = preflight_check(air, "launch", SAFETY)
    assert any("в воздухе" in c["text"] for c in arm_checks), arm_checks
    assert not any("в воздухе" in c["text"] for c in launch_checks), launch_checks
    assert preflight_check(air, "launch", SAFETY) == []

    # set_home: нужна известная высота AMSL
    sh = preflight_check(base_state(armed=False, alt_m=0.0, home_valid=False,
                                    altitude_amsl_m=None, home_alt_m=None),
                         "set_home", SAFETY)
    assert preflight_blocking(sh)
    assert any("высота AMSL" in c["text"] for c in sh), sh
    ok_sh = preflight_check(base_state(armed=False, alt_m=0.0, home_valid=False,
                                       altitude_amsl_m=150.0, home_alt_m=None),
                            "set_home", SAFETY)
    assert not preflight_blocking(ok_sh), ok_sh
    # низкий заряд — предупреждение, а не ошибка, если выше критического
    warn = preflight_check(base_state(battery_remaining=25.0), "launch", SAFETY)
    assert any(c["level"] == "warn" and "предупреждающего" in c["text"] for c in warn), warn
    assert not preflight_blocking(warn)
    print("preflight_check (arm/launch/set_home, блокировка): OK")


def test_battery_rule():
    swarm = FakeSwarm({"d1": base_state(battery_remaining=15.0)})
    sup = FailsafeSupervisor(swarm, SAFETY, tick_s=0.5)
    ev = sup.tick(now=100.0)
    assert len(ev) == 1 and ev[0]["rule"] == "battery" and ev[0]["action"] == "rtl", ev
    assert ("rtl",) in swarm.links["d1"].calls
    assert sup.tick(now=101.0) == [], "повторный тик не должен спамить"
    # гистерезис: 19% (< crit+2) правило не сбрасывает
    swarm.states["d1"]["battery_remaining"] = 19.0
    assert sup.tick(now=102.0) == []
    swarm.states["d1"]["battery_remaining"] = 25.0
    ev_w = sup.tick(now=103.0)
    assert len(ev_w) == 1 and ev_w[0]["rule"] == "battery", ev_w
    assert ev_w[0]["level"] == "warn" and ev_w[0]["action"] is None, ev_w
    assert sup.tick(now=103.5) == [], "предупреждение о заряде — один раз"
    swarm.states["d1"]["battery_remaining"] = 15.0
    ev2 = sup.tick(now=104.0)
    assert len(ev2) == 1 and ev2[0]["rule"] == "battery", ev2
    assert ev2[0]["action"] == "rtl" and ev2[0]["level"] == "critical", ev2
    assert swarm.links["d1"].calls.count(("rtl",)) == 2
    # на земле и не вооружён — критический заряд не шлёт RTL
    sw2 = FakeSwarm({"d1": base_state(armed=False, alt_m=0.0, battery_remaining=10.0)})
    sup2 = FailsafeSupervisor(sw2, SAFETY)
    assert not any(e["action"] for e in sup2.tick(now=100.0))
    assert sw2.links["d1"].calls == []
    # предупреждение о низком заряде — один раз
    sw3 = FakeSwarm({"d1": base_state(armed=False, alt_m=0.0, battery_remaining=25.0)})
    sup3 = FailsafeSupervisor(sw3, SAFETY)
    e1 = sup3.tick(now=100.0)
    assert len(e1) == 1 and e1[0]["level"] == "warn" and e1[0]["rule"] == "battery"
    assert sup3.tick(now=101.0) == []
    print("низкий заряд → RTL, гистерезис без спама: OK")


def test_gps_rule():
    swarm = FakeSwarm({"d1": base_state(gps_fix_type=1, satellites=2)})
    sup = FailsafeSupervisor(swarm, SAFETY)
    assert sup.tick(now=100.0) == []
    assert sup.tick(now=102.5) == [], "grace 3 с ещё не истёк"
    ev = sup.tick(now=103.1)
    assert len(ev) == 1 and ev[0]["rule"] == "gps" and ev[0]["action"] == "loiter", ev
    assert ("mode", "LOITER") in swarm.links["d1"].calls
    assert sup.tick(now=104.0) == []
    # восстановление GPS сбрасывает правило
    swarm.states["d1"].update({"gps_fix_type": 3, "satellites": 12})
    assert sup.tick(now=105.0) == []
    swarm.states["d1"].update({"gps_fix_type": 0, "satellites": 0})
    assert sup.tick(now=200.0) == []
    ev2 = sup.tick(now=203.1)
    assert len(ev2) == 1 and ev2[0]["rule"] == "gps", ev2
    # на земле (alt <= 2) правило не срабатывает
    sw2 = FakeSwarm({"d1": base_state(alt_m=0.5, gps_fix_type=1, satellites=0)})
    sup2 = FailsafeSupervisor(sw2, SAFETY)
    assert sup2.tick(now=100.0) == [] and sup2.tick(now=110.0) == []
    print("потеря GPS → LOITER (grace + сброс): OK")


def test_geofence_rule():
    sf = dict(SAFETY, geofence_enabled=True, geofence_radius_m=100.0)
    far = {"lat": 50.002, "lon": 30.0}   # ~222 м от (50, 30)
    swarm = FakeSwarm({"d1": base_state(**far)})
    sup = FailsafeSupervisor(swarm, sf)
    assert sup.tick(now=100.0) == []
    assert sup.tick(now=100.7) == [], "нужно продержаться 1 с"
    ev = sup.tick(now=101.1)
    assert len(ev) == 1 and ev[0]["rule"] == "geofence" and ev[0]["action"] == "rtl", ev
    assert ("rtl",) in swarm.links["d1"].calls
    assert sup.tick(now=102.0) == []
    # возврат в зону сбрасывает правило
    swarm.states["d1"].update({"lat": 50.0001, "lon": 30.0})
    assert sup.tick(now=103.0) == []
    swarm.states["d1"].update(far)
    assert sup.tick(now=110.0) == []
    ev2 = sup.tick(now=111.1)
    assert len(ev2) == 1 and ev2[0]["rule"] == "geofence", ev2
    # выключенная геозона не срабатывает
    swarm2 = FakeSwarm({"d1": base_state(**far)})
    sup2 = FailsafeSupervisor(swarm2, SAFETY)
    assert sup2.tick(now=100.0) == [] and sup2.tick(now=102.0) == []
    print("геозона → RTL (1 с + сброс при возврате): OK")


def test_link_and_ekf_rules():
    swarm = FakeSwarm({"d1": base_state(armed=True, alt_m=12.0)})
    sup = FailsafeSupervisor(swarm, SAFETY)
    assert sup.tick(now=100.0) == []
    swarm.states["d1"]["connected"] = False
    ev = sup.tick(now=101.0)
    assert len(ev) == 1 and ev[0]["rule"] == "link" and ev[0]["action"] is None, ev
    assert "потеря связи" in ev[0]["text"]
    assert swarm.links["d1"].calls == [], "при потере связи команды недоступны"
    assert sup.tick(now=102.0) == []
    # невооружённый — событие не шлётся
    sw2 = FakeSwarm({"d1": base_state(armed=False, alt_m=0.0)})
    sup2 = FailsafeSupervisor(sw2, SAFETY)
    sup2.tick(now=100.0)
    sw2.states["d1"]["connected"] = False
    assert sup2.tick(now=101.0) == []

    # EKF — один раз, с восстановлением
    sw3 = FakeSwarm({"d1": base_state(ekf_ok=False)})
    sup3 = FailsafeSupervisor(sw3, SAFETY)
    e1 = sup3.tick(now=100.0)
    assert len(e1) == 1 and e1[0]["rule"] == "ekf" and e1[0]["level"] == "warn", e1
    assert sup3.tick(now=101.0) == []
    sw3.states["d1"]["ekf_ok"] = True
    assert sup3.tick(now=102.0) == []
    sw3.states["d1"]["ekf_ok"] = False
    e2 = sup3.tick(now=103.0)
    assert len(e2) == 1 and e2[0]["rule"] == "ekf", e2
    print("потеря связи (событие) и EKF (warn один раз): OK")


def test_abort_on_failsafe_and_estop():
    ab_events = []
    arb = AutomationArbiter(on_event=lambda ev, p: ab_events.append((ev, p)))
    swarm = FakeSwarm({"d1": base_state(battery_remaining=10.0),
                       "d2": base_state()})
    swarm.arbiter = arb
    runner = FakeRunner("mission")
    arb.claim("mission", runner)
    assert arb.is_owner(runner) and arb.kind == "mission"
    events = []
    sup = FailsafeSupervisor(swarm, SAFETY, on_event=events.append, arbiter=arb)
    ev = sup.tick(now=100.0)
    assert any(e["rule"] == "battery" and e["action"] == "rtl" for e in ev), ev
    assert runner.stopped and runner.waited, "failsafe должен отменить активный сценарий"
    assert not arb.active and not arb.is_owner(runner)
    assert any(ev_name == "abort" and p.get("reason") == "failsafe"
               for ev_name, p in ab_events), ab_events
    assert any(ev_name == "abort" for ev_name, _ in ab_events)
    assert ("rtl",) in swarm.links["d1"].calls
    # автоматика не возобновляется сама
    assert not arb.active
    assert len(events) == 1 and events[0] is not None

    # E-STOP: abort + действие всем подключённым параллельно
    ab2 = []
    arb2 = AutomationArbiter(on_event=lambda ev, p: ab2.append((ev, p)))
    swarm2 = FakeSwarm({"d1": base_state(), "d2": base_state(),
                        "d3": base_state(connected=False)})
    swarm2.arbiter = arb2
    r2 = FakeRunner("flow")
    arb2.claim("flow", r2)
    evs2 = []
    sup2 = FailsafeSupervisor(swarm2, SAFETY, on_event=evs2.append)
    res = sup2.emergency_stop("land")
    assert res == {"d1": True, "d2": True}, res
    assert r2.stopped and not arb2.active
    assert ("land",) in swarm2.links["d1"].calls
    assert ("land",) in swarm2.links["d2"].calls
    assert swarm2.links["d3"].calls == [], "отключённому дрону команда не шлётся"
    assert any(ev["rule"] == "estop" and ev["action"] == "land" for ev in evs2), evs2
    assert any(ev_name == "abort" and p.get("reason") == "estop"
               for ev_name, p in ab2), ab2
    # действие по умолчанию из safety_cfg
    sw3 = FakeSwarm({"d1": base_state()})
    sup3 = FailsafeSupervisor(sw3, dict(SAFETY, emergency_action="rtl"))
    assert sup3.emergency_stop() == {"d1": True}
    assert ("rtl",) in sw3.links["d1"].calls
    print("failsafe/E-STOP отменяют сценарий (арбитр, без автопродолжения): OK")


# ---------- live (симулятор) ----------

def test_live_estop_and_manual_abort():
    cfg = yaml.safe_load((ROOT / "config" / "swarm.yaml").read_text(encoding="utf-8"))
    ab_events = []
    arb = AutomationArbiter(on_event=lambda ev, p: ab_events.append((ev, p)))
    swarm = SwarmManager(cfg, arbiter=arb)
    res = swarm.connect_all(timeout=6.0)
    ok = sum(1 for v in res.values() if v)
    if ok == 0:
        print("!! live: симулятор недоступен — часть с E-STOP пропущена")
        swarm.close_all()
        return
    print(f"live: подключено {ok}/{len(res)}")

    # счётчик goto на каждом канале
    goto_counts = {}
    for link in swarm.connected_drones():
        goto_counts[link.name] = 0

        def make_wrap(lk):
            orig = lk.goto

            def wrap(*a, **kw):
                goto_counts[lk.name] += 1
                return orig(*a, **kw)
            return wrap
        link.goto = make_wrap(link)

    try:
        # 1) ручная команда: abort останавливает поведение и поток goto
        beh = Orbit(radius_m=6.0, omega=0.5)
        runner = BehaviorRunner(swarm, beh, cruise_alt=5.0, control_hz=4.0,
                                arbiter=arb)
        runner.start()
        deadline = time.time() + 25.0
        while time.time() < deadline and runner.cycles < 3 and runner.running:
            time.sleep(0.1)
        assert runner.cycles >= 3, f"поведение не набрало циклов: {runner.cycles}"
        gotos_before = sum(goto_counts.values())
        assert gotos_before >= 3, goto_counts
        aborted = swarm.abort_automation("manual")
        assert aborted is True
        assert not arb.active
        time.sleep(0.5)   # даём раннеру заметить отмену
        assert not runner.running, "раннер должен остановиться после abort"
        frozen = dict(goto_counts)
        time.sleep(1.2)
        assert goto_counts == frozen, f"после отмены раннер шлёт goto: {frozen} -> {goto_counts}"
        assert any(ev == "abort" and p.get("reason") == "manual" for ev, p in ab_events)
        swarm.set_mode_all("LOITER")
        time.sleep(0.4)
        modes = {l.name: l.state.flight_mode for l in swarm.connected_drones()}
        assert all(m == "LOITER" for m in modes.values()), modes
        print(f"live: ручной abort остановил поведение (goto={gotos_before}→{frozen}), "
              f"режимы={modes}")

        # 2) E-STOP: отменяет новое поведение и переводит всех в RTL
        runner2 = BehaviorRunner(swarm, Orbit(radius_m=6.0, omega=0.5),
                                 cruise_alt=5.0, control_hz=4.0, arbiter=arb)
        runner2.start()
        deadline = time.time() + 15.0
        base_cycles = 0
        while time.time() < deadline and runner2.cycles < 2 and runner2.running:
            time.sleep(0.1)
        base_cycles = runner2.cycles
        # дроны уже в воздухе — авто-взлёт не нужен, циклы идут быстро
        assert base_cycles >= 2, f"второе поведение не запустилось: {base_cycles}"
        sup = FailsafeSupervisor(swarm, dict(SAFETY, emergency_action="loiter"),
                                 on_event=lambda e: None)
        sup.arbiter = arb
        estop_res = sup.emergency_stop("rtl")
        assert estop_res and all(estop_res.values()), estop_res
        assert not arb.active
        time.sleep(0.3)
        assert not runner2.running
        c1 = runner2.cycles
        g1 = dict(goto_counts)
        time.sleep(1.0)
        assert runner2.cycles == c1, "после E-STOP поведение не должно крутить циклы"
        assert goto_counts == g1, "после E-STOP не должно быть goto"
        modes2 = {l.name: l.state.flight_mode for l in swarm.connected_drones()}
        assert all(m == "RTL" for m in modes2.values()), modes2
        assert any(ev == "abort" and p.get("reason") == "estop" for ev, p in ab_events)
        print(f"live: E-STOP отменил поведение, режимы={modes2}")
    finally:
        try:
            swarm.abort_automation("cleanup")
        except Exception:
            pass
        swarm.close_all()


def main():
    test_preflight()
    test_battery_rule()
    test_gps_rule()
    test_geofence_rule()
    test_link_and_ekf_rules()
    test_abort_on_failsafe_and_estop()
    test_live_estop_and_manual_abort()
    print("\n=== failsafe: все проверки пройдены ===")


if __name__ == "__main__":
    main()
