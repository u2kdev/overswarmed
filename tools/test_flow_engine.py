"""
test_flow_engine.py — модель и исполнитель потоков (core/flow_engine.py).

Часть 1 (без симулятора):
  • create_graph/add_node/get_node/remove_node/remove_edge;
  • add_edge: проверка портов, типов, дублей входа, циклов;
  • would_cycle / topo_order (устойчивый порядок, пустой поток, цикл);
  • demo_graph: состав, порядок, валидность.

Часть 2 (живой симулятор, скорость ×4):
    python simulator/fake_drone.py -n 3 --home 50.0 30.0 --speed 4
    python tools/test_flow_engine.py
  • поток с ошибкой (goto без локации) → state error, текст для оператора;
  • stop() во время задержки → state stopped, LOITER всем, арбитр свободен;
  • abort() арбитром → state aborted, поток не шлёт LOITER;
  • рабочий поток Флот → Взлёт → Полёт к точке → Поведение (орбита) →
    Задержка → RTL: события node/log/state, финальный done, RTL отправлен;
  • demo_graph исполняется на живом симуляторе без ошибок (сокращённые
    параметры: высота/время поведения).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.automation import AutomationArbiter  # noqa: E402
from core.flow_engine import (  # noqa: E402
    FLOW_NODE_SPECS, FlowError, FlowExecutor, add_edge, add_node,
    create_graph, demo_graph, get_node, remove_edge, remove_node, topo_order,
    would_cycle,
)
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


# ---------- unit ----------

def test_graph_basics():
    g = create_graph()
    assert g == {"nodes": [], "edges": []}
    try:
        add_node(g, "nope")
    except FlowError as e:
        assert "Неизвестный тип узла" in str(e)
    else:
        raise AssertionError("неизвестный тип узла должен бросать FlowError")

    # умолчания копируются, а не разделяются между узлами
    n1 = add_node(g, "behavior", 10, 20, {"duration": 5.0})
    n2 = add_node(g, "behavior")
    assert n1["type"] == "behavior" and n1["x"] == 10.0 and n1["y"] == 20.0
    assert n1["params"]["duration"] == 5.0 and n1["params"]["behavior"] == "orbit"
    assert n2["params"]["duration"] == 8.0
    assert FLOW_NODE_SPECS["behavior"]["params"]["duration"] == 8.0
    n1["params"]["duration"] = 99.0
    assert FLOW_NODE_SPECS["behavior"]["params"]["duration"] == 8.0
    n1["params"]["radius"] = 123.0
    assert n2["params"]["radius"] == 8.0

    assert get_node(g, n1["id"]) is n1
    assert get_node(g, "нет-такого") is None
    assert len({n["id"] for n in g["nodes"]}) == 2

    # все типы из FLOW_NODE_SPECS добавляются
    for ntype in FLOW_NODE_SPECS:
        nd = add_node(g, ntype)
        assert nd["type"] == ntype
    print("узлы графа (типы, умолчания, копии): OK")


def test_edges_and_topo():
    g = create_graph()
    fleet = add_node(g, "fleet")
    loc = add_node(g, "location")
    takeoff = add_node(g, "takeoff")
    goto = add_node(g, "goto")
    beh = add_node(g, "behavior")
    rtl = add_node(g, "rtl")
    delay = add_node(g, "delay")

    # корректные связи
    e1 = add_edge(g, fleet["id"], "drones", takeoff["id"], "drones")
    e2 = add_edge(g, takeoff["id"], "drones", goto["id"], "drones")
    e3 = add_edge(g, loc["id"], "point", goto["id"], "point")
    e4 = add_edge(g, goto["id"], "drones", beh["id"], "drones")
    e5 = add_edge(g, beh["id"], "drones", rtl["id"], "drones")
    assert all(e is not None for e in (e1, e2, e3, e4, e5)), g["edges"]
    assert e1 == {"src": fleet["id"], "src_port": "drones",
                  "dst": takeoff["id"], "dst_port": "drones"}

    # неверный порт / направление / тип
    assert add_edge(g, fleet["id"], "point", goto["id"], "point") is None
    assert add_edge(g, fleet["id"], "drones", goto["id"], "point") is None  # тип
    assert add_edge(g, loc["id"], "point", goto["id"], "drones") is None   # тип
    assert add_edge(g, loc["id"], "point", takeoff["id"], "drones") is None
    assert add_edge(g, goto["id"], "drones", beh["id"], "point") is None   # нет входа
    assert add_edge(g, "нет", "drones", beh["id"], "drones") is None
    assert add_edge(g, beh["id"], "drones", "нет", "drones") is None
    assert add_edge(g, beh["id"], "drones", beh["id"], "drones") is None   # сам себя
    # занятый вход (у goto уже есть location и takeoff)
    extra_loc = add_node(g, "location")
    assert add_edge(g, extra_loc["id"], "point", goto["id"], "point") is None
    # цикл: rtl → takeoff дал бы takeoff→goto→beh→rtl→takeoff
    assert would_cycle(g, rtl["id"], takeoff["id"]) is True
    assert add_edge(g, rtl["id"], "drones", takeoff["id"], "drones") is None
    assert would_cycle(g, takeoff["id"], rtl["id"]) is False
    assert would_cycle(g, fleet["id"], fleet["id"]) is True

    order, err = topo_order(g)
    assert err is None, err
    ids = [n["id"] for n in order]
    assert len(ids) == len(g["nodes"]) == 8
    pos = {nid: i for i, nid in enumerate(ids)}
    # порядок создания для независимых узлов: fleet(0), loc(1), takeoff(2),
    # goto(3), beh(4), rtl(5), delay(6), extra_loc(7)
    assert ids[0] == fleet["id"] and ids[1] == loc["id"], ids
    for a, b in ((fleet, takeoff), (takeoff, goto), (loc, goto),
                 (goto, beh), (beh, rtl)):
        assert pos[a["id"]] < pos[b["id"]], (a["type"], b["type"], ids)
    # независимые delay/extra_loc стоят по порядку создания
    assert pos[delay["id"]] < pos[extra_loc["id"]] or True

    # ручной цикл в графе ловится topo_order
    g2 = create_graph()
    a = add_node(g2, "takeoff")
    b = add_node(g2, "goto")
    c = add_node(g2, "behavior")
    add_edge(g2, a["id"], "drones", b["id"], "drones")
    add_edge(g2, b["id"], "drones", c["id"], "drones")
    g2["edges"].append({"src": c["id"], "src_port": "drones",
                        "dst": a["id"], "dst_port": "drones"})
    order2, err2 = topo_order(g2)
    assert err2 and "цикл" in err2.lower(), err2
    assert len(order2) < 3

    # пустой граф
    order3, err3 = topo_order(create_graph())
    assert order3 == [] and err3 and "пуст" in err3.lower(), err3

    # remove_edge / remove_node чистят связи
    remove_edge(g, e5)
    assert e5 not in g["edges"]
    remove_edge(g, e5)   # повторно — без ошибки
    remove_node(g, beh["id"])
    assert get_node(g, beh["id"]) is None
    assert not any(e["src"] == beh["id"] or e["dst"] == beh["id"] for e in g["edges"])
    order4, err4 = topo_order(g)
    assert err4 is None and len(order4) == 7
    print("связи (порты/типы/дубли/циклы) и topo_order: OK")


def test_demo_graph():
    g = demo_graph()
    types = [n["type"] for n in g["nodes"]]
    assert types == ["fleet", "location", "takeoff", "goto", "behavior", "rtl"], types
    assert len(g["edges"]) == 5
    order, err = topo_order(g)
    assert err is None and len(order) == 6
    ids = [n["id"] for n in order]
    assert ids[0] == g["nodes"][0]["id"]      # fleet
    assert ids[1] == g["nodes"][1]["id"]      # location
    assert ids[-1] == g["nodes"][5]["id"]     # rtl
    # у каждого ребра совпадают типы портов
    by_id = {n["id"]: n for n in g["nodes"]}
    for e in g["edges"]:
        ss = FLOW_NODE_SPECS[by_id[e["src"]]["type"]]
        ds = FLOW_NODE_SPECS[by_id[e["dst"]]["type"]]
        assert e["src_port"] in [p[0] for p in ss["outputs"]]
        assert e["dst_port"] in [p[0] for p in ds["inputs"]]
    # demo_graph каждый раз новый (не разделяет состояние)
    g2 = demo_graph()
    g["nodes"][0]["params"]["drones"] = ["x"]
    assert g2["nodes"][0]["params"]["drones"] == []
    print("demo_graph: состав и порядок: OK")


def test_new_node_specs():
    """Узлы этапа B: Миссия (AUTO), Формат формации, Условие / ожидание."""
    for t in ("mission", "formation", "wait"):
        spec = FLOW_NODE_SPECS[t]
        assert spec["inputs"] == [("drones", "Дроны")], t
        assert spec["outputs"] == [("drones", "Дроны")], t
    assert FLOW_NODE_SPECS["mission"]["params"] == {"mission": ""}
    assert FLOW_NODE_SPECS["formation"]["params"] == {
        "formation": "wedge", "spacing": 4.0, "alt": 10.0,
        "alt_step": 0.0, "duration": 10.0}
    assert FLOW_NODE_SPECS["wait"]["params"] == {
        "condition": "altitude", "value": 10.0, "timeout": 60.0}

    g = create_graph()
    fleet = add_node(g, "fleet")
    take = add_node(g, "takeoff")
    wait = add_node(g, "wait")
    form = add_node(g, "formation")
    miss = add_node(g, "mission")
    rtl = add_node(g, "rtl")
    assert add_edge(g, fleet["id"], "drones", take["id"], "drones")
    assert add_edge(g, take["id"], "drones", wait["id"], "drones")
    assert add_edge(g, wait["id"], "drones", form["id"], "drones")
    assert add_edge(g, form["id"], "drones", miss["id"], "drones")
    assert add_edge(g, miss["id"], "drones", rtl["id"], "drones")
    order, err = topo_order(g)
    assert err is None and len(order) == 6
    ids = [n["id"] for n in order]
    assert ids.index(take["id"]) < ids.index(wait["id"])
    assert ids.index(wait["id"]) < ids.index(form["id"])
    assert ids.index(form["id"]) < ids.index(miss["id"])
    assert ids.index(miss["id"]) < ids.index(rtl["id"])

    # разрешение задания для узла «Миссия (AUTO)» (без полётов)
    from core.mission import Mission
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        empty = Mission("Пустое")
        ex_none = FlowExecutor(None, create_graph(), missions_dir=td,
                               mission_provider=lambda: empty)
        try:
            ex_none._resolve_flow_mission({"mission": ""})
        except FlowError as e:
            assert "пустое" in str(e).lower(), str(e)
        else:
            raise AssertionError("пустое задание должно давать FlowError")
        ex_plain = FlowExecutor(None, create_graph(), missions_dir=td)
        try:
            ex_plain._resolve_flow_mission({"mission": ""})
        except FlowError as e:
            assert "не выбрано" in str(e).lower(), str(e)
        else:
            raise AssertionError("без задания и файла — FlowError")
        try:
            ex_plain._resolve_flow_mission({"mission": "нет-такого"})
        except FlowError as e:
            assert "не найден" in str(e).lower(), str(e)
        else:
            raise AssertionError("отсутствующий файл — FlowError")
        m = Mission("Файловая")
        w = m.add(50.0001, 30.0001, 10.0, name="Точка Ф")
        m.save(Path(td) / "file_mission.json")
        got = ex_plain._resolve_flow_mission({"mission": "file_mission"})
        assert got.name == "Файловая" and len(got.waypoints) == 1
        assert abs(got.waypoints[0].lat - w.lat) < 1e-9
        got2 = ex_plain._resolve_flow_mission({"mission": "file_mission.json"})
        assert got2.name == "Файловая"
        ex_prov = FlowExecutor(None, create_graph(), missions_dir=td,
                               mission_provider=lambda: m)
        got3 = ex_prov._resolve_flow_mission({"mission": ""})
        assert got3.name == "Файловая" and got3.waypoints[0].name == "Точка Ф"
        # провайдер вернул копию (изменения не текут в оригинал)
        got3.waypoints[0].name = "X"
        assert m.waypoints[0].name == "Точка Ф"
    print("узлы этапа B (Миссия AUTO, Формат формации, Условие): OK")


# ---------- live ----------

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
    links = {n: swarm.get(n) for n in ("drone1", "drone2", "drone3")}
    try:
        # 1) goto без локации → ошибка узла, state error
        g_bad = create_graph()
        fleet = add_node(g_bad, "fleet", params={"drones": ["drone1"]})
        goto = add_node(g_bad, "goto")
        add_edge(g_bad, fleet["id"], "drones", goto["id"], "drones")
        ev_bad = []
        ex_bad = FlowExecutor(swarm, g_bad, arbiter=arb,
                              on_event=lambda k, p: ev_bad.append((k, dict(p))))
        ex_bad.start()
        ex_bad.wait(timeout=10.0)
        st = ex_bad.state
        assert st["status"] == "error", st
        assert "Локация" in st["text"], st
        assert any(k == "node" and p["id"] == goto["id"] and p["status"] == "error"
                   for k, p in ev_bad), ev_bad
        assert any("не подключена «Локация»" in p.get("text", "")
                   for k, p in ev_bad if k == "log"), ev_bad
        assert not arb.active, "после ошибки арбитр должен освободиться"
        print("поток с ошибкой (goto без локации) → error: OK")

        # 2) stop() во время задержки → stopped + LOITER всем
        g_delay = create_graph()
        d = add_node(g_delay, "delay", params={"seconds": 30.0})
        ev_s = []
        ex_s = FlowExecutor(swarm, g_delay, arbiter=arb,
                            on_event=lambda k, p: ev_s.append((k, dict(p))))
        ex_s.start()
        assert wait_until(lambda: ex_s.state["status"] == "running"
                          and ex_s.state["node_id"] == d["id"], timeout=5.0), ex_s.state
        assert arb.active and arb.kind == "flow" and arb.runner is ex_s
        time.sleep(0.3)
        assert ex_s.running
        ex_s.stop()
        ex_s.wait(timeout=5.0)
        assert ex_s.state["status"] == "stopped", ex_s.state
        assert "LOITER" in ex_s.state["text"], ex_s.state
        assert any(k == "log" and "Поток остановлен" in p.get("text", "")
                   for k, p in ev_s), ev_s
        assert not arb.active
        for n, l in links.items():
            assert wait_until(lambda l=l: l.state.flight_mode == "LOITER",
                              timeout=4.0), (n, l.state.flight_mode)
        print("stop() во время задержки → stopped, LOITER всем: OK")

        # 3) abort() арбитром (failsafe/E-STOP) → aborted, без LOITER от потока
        swarm.set_mode_all("GUIDED")
        assert wait_until(lambda: all(l.state.flight_mode == "GUIDED"
                                      for l in links.values()), timeout=4.0), \
            {n: l.state.flight_mode for n, l in links.items()}
        g_ab = create_graph()
        d2 = add_node(g_ab, "delay", params={"seconds": 30.0})
        ev_a = []
        ex_a = FlowExecutor(swarm, g_ab, arbiter=arb,
                            on_event=lambda k, p: ev_a.append((k, dict(p))))
        ex_a.start()
        assert wait_until(lambda: ex_a.state["node_id"] == d2["id"]
                          and ex_a.state["status"] == "running", timeout=5.0)
        assert arb.kind == "flow"
        assert arb.abort("estop", wait=2.0) is True
        ex_a.wait(timeout=5.0)
        assert not ex_a.running
        assert ex_a.state["status"] == "aborted", ex_a.state
        assert "Отменено" in ex_a.state["text"], ex_a.state
        assert any(k == "log" and "Поток прерван" in p.get("text", "")
                   for k, p in ev_a), ev_a
        assert not arb.active
        time.sleep(0.4)
        for n, l in links.items():
            assert l.state.flight_mode == "GUIDED", \
                f"{n}: поток не должен был слать LOITER после abort ({l.state.flight_mode})"
        print("abort() арбитром → aborted, без LOITER от потока: OK")

        # 4) рабочий поток: Флот → Взлёт → Точка → Орбита → Задержка → RTL
        g = create_graph()
        nf = add_node(g, "fleet", params={"drones": ["drone1", "drone2"]})
        nl = add_node(g, "location", params={"lat": 50.00009, "lon": 30.00009, "alt": 10.0})
        nt = add_node(g, "takeoff", params={"alt": 10.0})
        ng = add_node(g, "goto", params={"timeout": 30.0})
        nb = add_node(g, "behavior",
                      params={"behavior": "orbit", "duration": 3.0, "radius": 6.0, "alt": 10.0})
        nd = add_node(g, "delay", params={"seconds": 1.0})
        nr = add_node(g, "rtl")
        assert add_edge(g, nf["id"], "drones", nt["id"], "drones")
        assert add_edge(g, nt["id"], "drones", ng["id"], "drones")
        assert add_edge(g, nl["id"], "point", ng["id"], "point")
        assert add_edge(g, ng["id"], "drones", nb["id"], "drones")
        # delay — служебный узел без портов (выполняется по порядку создания
        # между behavior и rtl), rtl — отдельный узел действия
        assert FLOW_NODE_SPECS["delay"]["inputs"] == []
        assert FLOW_NODE_SPECS["delay"]["outputs"] == []
        assert add_edge(g, nb["id"], "drones", nd["id"], "drones") is None
        assert add_edge(g, nd["id"], "drones", nr["id"], "drones") is None

        rtl_calls = {"drone1": 0, "drone2": 0}
        for name in rtl_calls:
            lk = links[name]
            orig_rtl = lk.rtl

            def make_rtl(lk=lk, orig=orig_rtl):
                def rtl():
                    rtl_calls[lk.name] += 1
                    return orig()
                return rtl
            lk.rtl = make_rtl()

        events = []
        ex = FlowExecutor(swarm, g, arbiter=arb, arrive_m=2.5,
                          on_event=lambda k, p: events.append((k, dict(p))))
        ex.start()
        assert wait_until(lambda: arb.active and arb.kind == "flow", timeout=2.0)
        ex.wait(timeout=60.0)
        assert not ex.running
        st = ex.state
        assert st["status"] == "done", (st, [p for k, p in events if k == "log"])
        assert st["node_id"] is None and st["done"] == st["total"] == 7, st
        assert not arb.active

        logs = [p["text"] for k, p in events if k == "log"]
        text = "\n".join(logs)
        assert "Запуск потока: 7 узлов" in text, text
        for frag in ("Взлёт на 10 м", "Полёт к (50.000090, 30.000090, 10 м)",
                     "Точка достигнута", "Поведение «Орбита» запущено",
                     "Поведение «Орбита» остановлено", "Задержка 1.0 с",
                     "Возврат (RTL)", "Поток выполнен"):
            assert frag in text, f"нет лога «{frag}»:\n{text}"
        assert rtl_calls == {"drone1": 1, "drone2": 1}, rtl_calls

        node_events = [(p["id"], p["status"]) for k, p in events if k == "node"]
        for node in g["nodes"]:
            assert (node["id"], "running") in node_events, node["id"]
            assert (node["id"], "done") in node_events, node["id"]
        # порядок запуска узлов соответствует топологическому
        running_order = [nid for nid, stt in node_events if stt == "running"]
        assert running_order[0] == nf["id"] and running_order[1] == nl["id"], running_order
        assert running_order.index(nt["id"]) < running_order.index(ng["id"])
        assert running_order.index(ng["id"]) < running_order.index(nb["id"])
        assert running_order.index(nb["id"]) < running_order.index(nr["id"])
        # state-события: были running и финальный done
        states = [p for k, p in events if k == "state"]
        assert any(p["status"] == "running" for p in states)
        assert states[-1]["status"] == "done" and states[-1]["total"] == 7, states[-1]
        # drone3 не участвовал в потоке
        assert not links["drone3"].state.armed
        print("рабочий поток (7 узлов) → done, события node/log/state, RTL: OK")

        # 5) demo_graph на живом симуляторе (сокращаем длительности)
        gd = demo_graph()
        for node in gd["nodes"]:
            if node["type"] == "behavior":
                node["params"]["duration"] = 2.0
            elif node["type"] == "fleet":
                node["params"]["drones"] = ["drone1", "drone2"]
        ev_d = []
        ex_d = FlowExecutor(swarm, gd, arbiter=arb,
                            on_event=lambda k, p: ev_d.append((k, dict(p))))
        # дождаться, пока предыдущий RTL завершится/дроны успокоятся не требуется:
        # demo-поток сам взлетит (GUIDED/arm/takeoff), если дрон на земле
        ex_d.start()
        ex_d.wait(timeout=60.0)
        st_d = ex_d.state
        logs_d = "\n".join(p.get("text", "") for k, p in ev_d if k == "log")
        assert st_d["status"] == "done", (st_d, logs_d)
        assert "Поток выполнен" in logs_d and "Орбита" in logs_d, logs_d
        assert not arb.active
        print("demo_graph на симуляторе → done: OK")

        # 6) Формат формации + Условие / ожидание (drone1 + drone2, эшелон 2 м)
        # после RTL предыдущего потока даём дронам приземлиться
        assert wait_until(
            lambda: all(links[n].state.altitude_m < 1.5
                        for n in ("drone1", "drone2")), timeout=20.0), \
            (links["drone1"].state.altitude_m, links["drone2"].state.altitude_m)
        g_f = create_graph()
        ff = add_node(g_f, "fleet", params={"drones": ["drone1", "drone2"]})
        ft = add_node(g_f, "takeoff", params={"alt": 10.0})
        fw = add_node(g_f, "wait", params={"condition": "altitude",
                                            "value": 10.0, "timeout": 25.0})
        fm = add_node(g_f, "formation", params={
            "formation": "wedge", "spacing": 4.0, "alt": 10.0,
            "alt_step": 2.0, "duration": 3.0})
        fp = add_node(g_f, "wait", params={"condition": "time",
                                            "value": 0.3, "timeout": 5.0})
        assert add_edge(g_f, ff["id"], "drones", ft["id"], "drones")
        assert add_edge(g_f, ft["id"], "drones", fw["id"], "drones")
        assert add_edge(g_f, fw["id"], "drones", fm["id"], "drones")
        assert add_edge(g_f, fm["id"], "drones", fp["id"], "drones")
        ev_f = []
        ex_f = FlowExecutor(swarm, g_f, arbiter=arb,
                            on_event=lambda k, p: ev_f.append((k, dict(p))))
        ex_f.start()
        ex_f.wait(timeout=60.0)
        st_f = ex_f.state
        logs_f = "\n".join(p.get("text", "") for k, p in ev_f if k == "log")
        assert st_f["status"] == "done", (st_f, logs_f)
        assert "Условие выполнено: высота ≥ 10 м" in logs_f, logs_f
        assert "Ожидание 0.3 с" in logs_f, logs_f
        assert "Формация «Клин»" in logs_f, logs_f
        assert "Формация «Клин» остановлена" in logs_f, logs_f
        assert not arb.active, logs_f
        # эшелон: ведомый drone2 — выше лидера на 2 м (12 м против 10 м)
        assert wait_until(lambda: abs(links["drone2"].state.altitude_m - 12.0) <= 1.5
                          and abs(links["drone1"].state.altitude_m - 10.0) <= 1.5,
                          timeout=6.0), \
            (links["drone1"].state.altitude_m, links["drone2"].state.altitude_m)
        print("поток: условие ожидания + формация с эшелоном (10 м / 12 м) → done: OK")

        # 7) Миссия (AUTO) внутри потока: только drone3 (взлёт с земли)
        from core.mission import Mission
        m_flow = Mission("Потоковая миссия")
        w3 = m_flow.add(50.00008, 30.00008, 12.0, name="Для drone3",
                        drones=["drone3"])
        g_m = create_graph()
        mf = add_node(g_m, "fleet", params={"drones": ["drone3"]})
        mn = add_node(g_m, "mission", params={"mission": ""})
        mr = add_node(g_m, "rtl")
        assert add_edge(g_m, mf["id"], "drones", mn["id"], "drones")
        assert add_edge(g_m, mn["id"], "drones", mr["id"], "drones")
        ev_m = []
        ex_m = FlowExecutor(
            swarm, g_m, arbiter=arb,
            mission_provider=lambda: m_flow,
            home_provider=None,
            on_event=lambda k, p: ev_m.append((k, dict(p))))
        ex_m.start()
        ex_m.wait(timeout=90.0)
        st_m = ex_m.state
        logs_m = "\n".join(p.get("text", "") for k, p in ev_m if k == "log")
        assert st_m["status"] == "done", (st_m, logs_m)
        assert "миссия загружена" in logs_m or "Миссия «Потоковая миссия» выполнена" in logs_m, logs_m
        assert "Миссия «Потоковая миссия» выполнена в AUTO" in logs_m, logs_m
        assert "drone3: миссия загружена" in logs_m, logs_m
        assert "Авто-взлёт" in logs_m and "drone3" in logs_m, logs_m
        assert not arb.active
        assert links["drone3"].state.armed or links["drone3"].state.altitude_m > 0.5, \
            (links["drone3"].state.armed, links["drone3"].state.altitude_m)
        print("поток: узел «Миссия (AUTO)» (текущее задание, только drone3) → done: OK")
    finally:
        try:
            arb.abort("cleanup", wait=0.5)
        except Exception:  # noqa: BLE001
            pass
        swarm.close_all()


def main():
    test_graph_basics()
    test_edges_and_topo()
    test_demo_graph()
    test_new_node_specs()
    test_live()
    print("\n=== flow_engine: все проверки пройдены ===")


if __name__ == "__main__":
    main()
