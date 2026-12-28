"""
flow_engine.py — модель и исполнитель визуальных потоков (стиль ComfyUI).

Поток — направленный граф из узлов-источников (Флот, Локация) и узлов-
действий (Взлёт, Полёт к точке, Поведение, Задержка, Посадка, RTL).
Данные передаются по портам: «Дроны» (список имён) и «Точка» (lat, lon, alt).
Узлы действий пробрасывают «Дроны» дальше, поэтому поток читается как
конвейер: Флот → Взлёт → Полёт к точке → Поведение → Возврат.

FlowExecutor выполняет граф в топологическом порядке в фоновом потоке
и шлёт события (log/progress/node) через callback. GUI только рисует граф.
"""

from __future__ import annotations

import copy
import math
import threading
import time
import uuid
from typing import Callable, Optional

from core.behaviors import (
    Orbit, Scatter, Patrol, Column, Boids, Coverage, Perimeter, BehaviorRunner,
)
from core.mission import haversine_m, square_route, M_PER_DEG

# ---------- описание типов узлов ----------

BEHAVIOR_OPTIONS = {
    "orbit": "Орбита",
    "scatter": "Рассеивание",
    "patrol": "Патруль (клин)",
    "column": "Колонна (follow-me)",
    "boids": "Стаи (boids)",
    "coverage": "Покрытие территории",
    "perimeter": "Периметр (квадрат)",
}

PORT_COLORS = {"drones": "#F4F4F6", "point": "#369EFF"}
PORT_LABELS = {"drones": "Дроны", "point": "Точка"}

FLOW_NODE_SPECS: dict[str, dict] = {
    "fleet": {
        "title": "Флот", "category": "source", "icon": "fleet", "color": "#369EFF",
        "desc": "Источник дронов. Пустой выбор = все подключённые.",
        "inputs": [], "outputs": [("drones", "Дроны")],
        "params": {"drones": []},
    },
    "location": {
        "title": "Локация", "category": "source", "icon": "pin", "color": "#20B8CD",
        "desc": "Точка маршрута: широта, долгота, высота.",
        "inputs": [], "outputs": [("point", "Точка")],
        "params": {"lat": 50.0003, "lon": 30.0003, "alt": 10.0},
    },
    "takeoff": {
        "title": "Взлёт", "category": "action", "icon": "takeoff", "color": "#49C970",
        "desc": "Режим GUIDED, ARM и взлёт на высоту с ожиданием набора.",
        "inputs": [("drones", "Дроны")], "outputs": [("drones", "Дроны")],
        "params": {"alt": 10.0},
    },
    "goto": {
        "title": "Полёт к точке", "category": "action", "icon": "mission", "color": "#369EFF",
        "desc": "Полёт к подключённой «Локации» с ожиданием прибытия.",
        "inputs": [("drones", "Дроны"), ("point", "Точка")],
        "outputs": [("drones", "Дроны")],
        "params": {"timeout": 30.0},
    },
    "behavior": {
        "title": "Поведение", "category": "action", "icon": "orbit", "color": "#8B5CF6",
        "desc": "Запуск поведения роя на заданное время, затем остановка.",
        "inputs": [("drones", "Дроны")], "outputs": [("drones", "Дроны")],
        "params": {"behavior": "orbit", "duration": 8.0, "radius": 8.0, "alt": 10.0},
    },
    "delay": {
        "title": "Задержка", "category": "utility", "icon": "clock", "color": "#8A8A8D",
        "desc": "Пауза в выполнении потока.",
        "inputs": [], "outputs": [], "params": {"seconds": 3.0},
    },
    "land": {
        "title": "Посадка", "category": "action", "icon": "land", "color": "#E7AF36",
        "desc": "Посадка на месте (MAV_CMD_NAV_LAND).",
        "inputs": [("drones", "Дроны")], "outputs": [("drones", "Дроны")],
        "params": {},
    },
    "rtl": {
        "title": "Возврат (RTL)", "category": "action", "icon": "rtl", "color": "#E5484D",
        "desc": "Возврат на точку старта и посадка.",
        "inputs": [("drones", "Дроны")], "outputs": [("drones", "Дроны")],
        "params": {},
    },
}


class FlowError(Exception):
    pass


# ---------- граф ----------

def create_graph() -> dict:
    return {"nodes": [], "edges": []}


def add_node(graph: dict, node_type: str, x: float = 0.0, y: float = 0.0,
             params: Optional[dict] = None) -> dict:
    spec = FLOW_NODE_SPECS.get(node_type)
    if spec is None:
        raise FlowError(f"Неизвестный тип узла: {node_type}")
    p = copy.deepcopy(spec["params"])
    if params:
        p.update(params)
    node = {"id": "n_" + uuid.uuid4().hex[:6], "type": node_type,
            "x": float(x), "y": float(y), "params": p}
    graph["nodes"].append(node)
    return node


def get_node(graph: dict, node_id: str) -> Optional[dict]:
    for n in graph["nodes"]:
        if n["id"] == node_id:
            return n
    return None


def remove_node(graph: dict, node_id: str):
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != node_id]
    graph["edges"] = [e for e in graph["edges"]
                      if e["src"] != node_id and e["dst"] != node_id]


def remove_edge(graph: dict, edge: dict):
    try:
        graph["edges"].remove(edge)
    except ValueError:
        pass


def _port_type(spec: dict, direction: str, port: str) -> Optional[str]:
    for name, _label in spec[direction]:
        if name == port:
            return name
    return None


def would_cycle(graph: dict, src: str, dst: str) -> bool:
    """Появится ли цикл, если добавить ребро src -> dst."""
    if src == dst:
        return True
    # ищем путь dst -> ... -> src
    stack = [dst]
    seen = set()
    while stack:
        cur = stack.pop()
        if cur == src:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        for e in graph["edges"]:
            if e["src"] == cur:
                stack.append(e["dst"])
    return False


def add_edge(graph: dict, src: str, src_port: str, dst: str, dst_port: str) -> Optional[dict]:
    """Добавляет связь с проверкой портов, типов, дублей и циклов."""
    sn = get_node(graph, src)
    dn = get_node(graph, dst)
    if sn is None or dn is None or src == dst:
        return None
    sspec, dspec = FLOW_NODE_SPECS[sn["type"]], FLOW_NODE_SPECS[dn["type"]]
    st = _port_type(sspec, "outputs", src_port)
    dt = _port_type(dspec, "inputs", dst_port)
    if st is None or dt is None or st != dt:
        return None
    # на один вход — только одна связь
    for e in graph["edges"]:
        if e["dst"] == dst and e["dst_port"] == dst_port:
            return None
    if would_cycle(graph, src, dst):
        return None
    edge = {"src": src, "src_port": src_port, "dst": dst, "dst_port": dst_port}
    graph["edges"].append(edge)
    return edge


def topo_order(graph: dict) -> tuple[list[dict], Optional[str]]:
    """Топологический порядок узлов (устойчивый: по порядку создания)."""
    nodes = graph["nodes"]
    index = {n["id"]: i for i, n in enumerate(nodes)}
    indeg = {n["id"]: 0 for n in nodes}
    for e in graph["edges"]:
        if e["src"] in indeg and e["dst"] in indeg:
            indeg[e["dst"]] += 1
    ready = sorted([nid for nid, d in indeg.items() if d == 0], key=lambda x: index[x])
    order: list[dict] = []
    while ready:
        nid = ready.pop(0)
        order.append(nodes[index[nid]])
        for e in graph["edges"]:
            if e["src"] == nid and e["dst"] in indeg:
                indeg[e["dst"]] -= 1
                if indeg[e["dst"]] == 0:
                    ready.append(e["dst"])
                    ready.sort(key=lambda x: index[x])
    if len(order) != len(nodes):
        return order, "В потоке обнаружен цикл — связь невозможна"
    if not order:
        return order, "Поток пуст — добавьте узлы"
    return order, None


def demo_graph() -> dict:
    """Готовый пример: Флот → Взлёт → Полёт к точке → Орбита → RTL."""
    g = create_graph()
    fleet = add_node(g, "fleet", 30, 70)
    loc = add_node(g, "location", 30, 330, {"lat": 50.00025, "lon": 30.00025, "alt": 10.0})
    takeoff = add_node(g, "takeoff", 360, 70, {"alt": 10.0})
    goto = add_node(g, "goto", 690, 110, {"timeout": 30.0})
    beh = add_node(g, "behavior", 1020, 110,
                   {"behavior": "orbit", "duration": 10.0, "radius": 8.0, "alt": 10.0})
    rtl = add_node(g, "rtl", 1350, 110)
    add_edge(g, fleet["id"], "drones", takeoff["id"], "drones")
    add_edge(g, takeoff["id"], "drones", goto["id"], "drones")
    add_edge(g, loc["id"], "point", goto["id"], "point")
    add_edge(g, goto["id"], "drones", beh["id"], "drones")
    add_edge(g, beh["id"], "drones", rtl["id"], "drones")
    return g


def _norm_graph(graph: dict) -> dict:
    g = copy.deepcopy(graph)
    g.setdefault("nodes", [])
    g.setdefault("edges", [])
    return g


# ---------- исполнитель ----------

class FlowExecutor:
    """Выполняет граф потока в фоновом потоке."""

    def __init__(self, swarm, graph: dict,
                 on_event: Optional[Callable[[str, dict], None]] = None,
                 arrive_m: float = 2.5, arbiter=None):
        self.swarm = swarm
        self.graph = _norm_graph(graph)
        self.on_event = on_event
        self.arrive_m = arrive_m
        self.arbiter = arbiter if arbiter is not None else getattr(swarm, "arbiter", None)

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._behavior_runner: Optional[BehaviorRunner] = None
        self._state = {"status": "idle", "node_id": None, "text": "Готово к запуску",
                       "done": 0, "total": len(self.graph["nodes"])}

    # --- управление ---

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def state(self) -> dict:
        with self._lock:
            return dict(self._state)

    def start(self):
        if self.running:
            return
        self.graph = _norm_graph(self.graph)
        self._stop.clear()
        if self.arbiter is not None:
            self.arbiter.claim("flow", self)
        self._thread = threading.Thread(target=self._run, daemon=True, name="flow-executor")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def wait(self, timeout: Optional[float] = None):
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    @property
    def cancel_event(self) -> threading.Event:
        return self._stop

    def _cancelled(self) -> bool:
        """Остановка оператором или потеря арбитра (failsafe/E-STOP/другой сценарий)."""
        if self._stop.is_set():
            return True
        if self.arbiter is not None and not self.arbiter.is_owner(self):
            return True
        return False

    def _released_by_arbiter(self) -> bool:
        return (self.arbiter is not None and not self.arbiter.is_owner(self)
                and not self._stop.is_set())

    # --- служебное ---

    def _emit(self, kind: str, **payload):
        if self.on_event:
            try:
                self.on_event(kind, payload)
            except Exception:
                pass

    def _log(self, text: str, level: str = "info"):
        self._emit("log", level=level, text=text)

    def _set_state(self, **kw):
        with self._lock:
            self._state.update(kw)
        self._emit("state", **self.state)

    def _pause(self, seconds: float):
        """Пауза с прерыванием по stop или отмене арбитром."""
        deadline = time.time() + max(0.0, seconds)
        while time.time() < deadline and not self._cancelled():
            self._stop.wait(min(0.15, max(0.0, deadline - time.time())))

    def _wait_until(self, cond: Callable[[], bool], timeout: float) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._cancelled():
                return False
            try:
                if cond():
                    return True
            except Exception:  # noqa: BLE001
                pass
            self._stop.wait(0.15)
        return False

    def _connected_links(self) -> dict:
        return {l.name: l for l in self.swarm.connected_drones()}

    def _input(self, node: dict, port: str, outputs: dict):
        for e in self.graph["edges"]:
            if e["dst"] == node["id"] and e["dst_port"] == port:
                src_out = outputs.get(e["src"], {})
                if e["src_port"] in src_out:
                    return src_out[e["src_port"]]
        return None

    # --- основной сценарий ---

    def _run(self):
        order, err = topo_order(self.graph)
        if err:
            self._set_state(status="error", text=err)
            self._log(err, "error")
            return
        total = len(order)
        self._set_state(status="running", node_id=None, done=0, total=total,
                        text="Выполнение потока...")
        self._log(f"Запуск потока: {total} узлов", "info")
        outputs: dict[str, dict] = {}
        try:
            for i, node in enumerate(order):
                if self._cancelled():
                    break
                title = FLOW_NODE_SPECS[node["type"]]["title"]
                self._set_state(node_id=node["id"], done=i, total=total,
                                text=f"{i + 1}/{total} · {title}", status="running")
                self._emit("node", id=node["id"], status="running")
                try:
                    out = self._exec_node(node, outputs)
                    outputs[node["id"]] = out
                    self._emit("node", id=node["id"], status="done")
                except Exception:  # noqa: BLE001
                    self._emit("node", id=node["id"], status="error")
                    raise
                if self._cancelled():
                    break
            if self._cancelled():
                if self._released_by_arbiter():
                    self._set_state(node_id=None, status="aborted",
                                    text="Отменено (failsafe / E-STOP / другой сценарий)")
                    self._log("Поток прерван", "warn")
                else:
                    self._hold_all()
                    self._set_state(node_id=None, status="stopped",
                                    text="Поток остановлен — дроны в LOITER")
                    self._log("Поток остановлен, дроны удерживают позицию (LOITER)", "warn")
            else:
                self._set_state(status="done", node_id=None, done=total, total=total,
                                text="Поток выполнен")
                self._log("Поток выполнен", "ok")
        except Exception as e:  # noqa: BLE001
            if not self._released_by_arbiter():
                self._hold_all()
                self._set_state(status="error", text=f"Ошибка: {e}")
                self._log(f"Ошибка потока: {e}", "error")
        finally:
            if self.arbiter is not None and self.arbiter.is_owner(self):
                self.arbiter.release(self)

    def _hold_all(self):
        for link in self.swarm.connected_drones():
            if self._released_by_arbiter():
                return
            try:
                link.set_mode("LOITER")
            except Exception:  # noqa: BLE001
                pass

    # --- исполнение узла ---

    def _exec_node(self, node: dict, outputs: dict) -> dict:
        ntype = node["type"]
        p = node["params"]
        spec = FLOW_NODE_SPECS[ntype]

        if ntype == "fleet":
            connected = list(self._connected_links().keys())
            wanted = p.get("drones") or []
            names = [n for n in wanted if n in connected] if wanted else connected
            missing = [n for n in wanted if n not in connected] if wanted else []
            if missing:
                self._log(f"Флот: нет на связи {', '.join(missing)}", "warn")
            self._log(f"Флот: {', '.join(names) if names else 'нет подключённых дронов'}", "info")
            return {"drones": names}

        if ntype == "location":
            self._log(f"Локация: {p['lat']:.6f}, {p['lon']:.6f}, {p['alt']:.0f} м", "info")
            return {"point": (float(p["lat"]), float(p["lon"]), float(p["alt"]))}

        if ntype == "delay":
            sec = max(0.0, float(p.get("seconds", 3.0)))
            self._log(f"Задержка {sec:.1f} с", "info")
            self._pause(sec)
            return {}

        # --- узлы действий ---
        links_all = self._connected_links()
        names = self._input(node, "drones", outputs)
        if names is None:
            names = list(links_all.keys())
            self._log(f"{spec['title']}: вход «Дроны» не подключён — используется весь флот", "warn")
        names = [n for n in names if n in links_all]
        links = {n: links_all[n] for n in names}
        if not links:
            self._log(f"{spec['title']}: нет подключённых дронов — пропуск", "warn")
            return {"drones": []}

        if ntype == "takeoff":
            alt = float(p.get("alt", 10.0))
            for n, link in links.items():
                link.set_mode("GUIDED")
                if not link.state.armed:
                    link.arm()
                link.takeoff(alt)
            self._log(f"Взлёт на {alt:.0f} м: {', '.join(names)}", "info")
            ok = self._wait_until(
                lambda: all(links[n].state.altitude_m >= alt - 0.6 for n in names),
                timeout=max(15.0, alt / 1.5 + 10.0))
            if not ok and not self._cancelled():
                self._log("Не все дроны набрали высоту (таймаут)", "warn")
            return {"drones": names}

        if ntype == "goto":
            point = self._input(node, "point", outputs)
            if point is None:
                raise FlowError("к узлу «Полёт к точке» не подключена «Локация»")
            lat, lon, alt = point
            timeout = float(p.get("timeout", 30.0))
            for n, link in links.items():
                link.set_mode("GUIDED")
                link.goto(lat, lon, alt, wait_ack=True)
            self._log(f"Полёт к ({lat:.6f}, {lon:.6f}, {alt:.0f} м): {', '.join(names)}", "info")
            ok = self._wait_until(
                lambda: all(
                    haversine_m(links[n].state.latitude, links[n].state.longitude,
                                lat, lon) <= self.arrive_m
                    and abs(links[n].state.altitude_m - alt) <= 1.2
                    for n in names),
                timeout=timeout)
            if not ok and not self._cancelled():
                self._log(f"Не все дроны прибыли за {timeout:.0f} с", "warn")
            elif ok:
                self._log("Точка достигнута", "ok")
            return {"drones": names}

        if ntype == "behavior":
            self._run_behavior(p, names, links)
            return {"drones": names}

        if ntype == "land":
            for link in links.values():
                link.land()
            self._log(f"Посадка: {', '.join(names)}", "info")
            self._pause(1.0)
            return {"drones": names}

        if ntype == "rtl":
            for link in links.values():
                link.rtl()
            self._log(f"Возврат (RTL): {', '.join(names)}", "info")
            self._pause(1.0)
            return {"drones": names}

        raise FlowError(f"Узел «{spec['title']}» не поддерживается")

    def _run_behavior(self, p: dict, names: list[str], links: dict):
        bname = str(p.get("behavior", "orbit"))
        duration = max(1.0, float(p.get("duration", 8.0)))
        radius = float(p.get("radius", 8.0))
        alt = float(p.get("alt", 10.0))

        states = {n: links[n].state.snapshot() for n in names}
        gps = [s for s in states.values() if s.get("gps_fix_type", 3) >= 3]
        if gps:
            clat = sum(s["lat"] for s in gps) / len(gps)
            clon = sum(s["lon"] for s in gps) / len(gps)
        else:
            clat, clon = 50.0, 30.0

        leader = names[0]
        route = square_route(clat, clon, half_m=max(radius * 2.0, 12.0))
        if bname == "orbit":
            beh = Orbit(radius_m=radius, omega=0.3)
        elif bname == "scatter":
            beh = Scatter(max_radius_m=max(radius * 1.8, 10.0), speed=2.5)
        elif bname == "patrol":
            beh = Patrol(route, leader_name=leader, formation="wedge", speed=2.0)
        elif bname == "column":
            beh = Column(route, leader_name=leader, spacing_m=5.0, speed=2.0)
        elif bname == "boids":
            beh = Boids()
        elif bname == "coverage":
            side = max(radius * 4.0, 30.0)
            beh = Coverage(width_m=side, height_m=side)
        elif bname == "perimeter":
            beh = Perimeter(route, speed=2.0)
        else:
            raise FlowError(f"неизвестное поведение: {bname}")

        label = BEHAVIOR_OPTIONS.get(bname, bname)
        # арбитром владеет сам поток (kind="flow"), поведение — его часть
        runner = BehaviorRunner(self.swarm, beh, cruise_alt=alt, arbiter=None)
        self._behavior_runner = runner
        runner.start()
        self._log(f"Поведение «{label}» запущено на {duration:.0f} с", "info")
        self._pause(duration)
        runner.stop()
        self._behavior_runner = None
        if self._cancelled():
            if not self._released_by_arbiter():
                self._hold_all()
        else:
            self._log(f"Поведение «{label}» остановлено", "info")
