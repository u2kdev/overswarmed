# overswarmed

![](screenshots/01_center_empty.png){width=400}

## 🚀 Python Ground Station for ArduPilot Swarms

A feature‑rich, production‑ready ground station for fleets of 2–5 ArduPilot‑based drones (SpeedyBee F405 v3 + u‑blox M10, SIYI MK32 video, SiK 915 MHz coordinator).

🟢 **Verified in‑repo MAVLink simulator** – `python simulator/fake_drone.py -n 3`  
🟢 **Graphite UI** – no pastel, no emoji, no checkboxes. Neutral charcoal, Inter + JetBrains Mono, single blue accent `#369EFF`.  
🟢 **4 tabs** – Centre, Mission, Drones, Flow – shared map for first three, full‑width QGraphicsView for Flow.  
🟢 **Stage A** – missions, parameters, station, safety, E‑STOP, GUIDED/AUTO execution, auto‑takeoff.  
🟢 **Stage B** (planned) – leader/follower, point bindings, task allocator, formations, flow save/load, new nodes.

[![GitHub license](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/u2kdev/overswarmed/blob/main/LICENSE)  
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-yellow.svg)](https://www.python.org/)  
[![PySide6](https://img.shields.io/badge/PySide6-6.12.1-brightgreen.svg)](https://www.pyside.io/)  
[![pymavlink](https://img.shields.io/badge/pymavlink-2.4.50-orange.svg)](https://pypi.org/project/pymavlink/)  

### Quick start

```bash
git clone https://github.com/u2kdev/overswarmed.git
cd overswarmed
pip install PySide6 pymavlink PyYAML numpy
python simulator/fake_drone.py -n 3 --home 50.0 30.0
python run_gui.py
```

### Architecture

| Module | Responsibility |
|---|---|
| `AutomationArbiter` | One active scenario (mission/flow/behavior). Failsafe/E‑STOP/manual abort the current runner first. No auto‑resume after failsafe. |
| `RouteRunner` | Execute mission in background (GUIDED `goto` or AUTO `set_mode` + `MISSION_SET_CURRENT`). Auto‑takeoff for grounded drones. Progress/events via `on_event(kind, payload)`. |
| `BehaviorRunner` | Run swarm behaviors (Orbit, Scatter, Patrol, Column, Boids, Coverage, Perimeter). Claims `kind="behavior"` through arbiter. `_ensure_airborne` (GUIDED→arm→takeoff). Loop emits `log` events, checks `_cancelled()` before each `goto`. |
| `FlowExecutor` | Run a graph of nodes (Fleet→Takeoff→Goto→Behavior→RTL). Node states: `running` (white border), `done` (green dot), `error` (red). Graph JSON (`nodes`/`edges`), `demo_graph()` loaded at start. |
| `FailsafeSupervisor` | Tick‑based (0.5 s). Rules: low battery → RTL once, GPS loss → LOITER once, geofence → RTL once, EKF → warning. After fail safe does **not** resume automatically. |
| `SwarmManager` | Connect/disconnect pool (TCP `tcp:host:port`, UDP `udpin:0.0.0.0:port`, Serial `COMx:baud`). Same serial string ⇒ shared `MavlinkBus`. Mass commands: `arm_all`, `disarm_all`, `takeoff_all`, `land_all`, `rtl_all`. Roles `leader`/`follower`, temporary leader election on loss. |
| `DroneLink` | Extended `DroneState` (ATTITUDE, VFR_HUD, SYS_STATUS, GPS_RAW_INT, GLOBAL_POSITION_INT, HOME_POSITION, EKF_STATUS_REPORT, RC_CHANNELS, RADIO_STATUS, STATUSTEXT, MISSION_CURRENT, MISSION_ITEM_REACHED). FIFO pending ACK entries per command code, retry 1× after 1 s, timeout 5 s, success only `MAV_RESULT_ACCEPTED (0)`. |
| `MavMission` | `upload_mission(link, wps, home=None, timeout=15) → count` (incl. HOME). `download_mission(link, timeout=10) → DownloadedMission` (HOME separate, `skipped` unknown commands). `verify_mission`, `clear_mission`, `set_current_mission_item`. |
| `MavParams` | `download_params`, `read_param`, `set_param`, `save_param_file`, `load_param_file`, `diff_params`. |
| `config_store` | `load_config / save_config / validate_config / normalize_config`. Drone dict: `name, sysid, connection, role, home [lat,lon]|None, home_alt_m, home_label`. Endpoints: `tcp|udpin|udpout|udp:host:port`, `COMx:baud`. `parse_endpoint / format_endpoint`. |
| `TelemetryLogger` | JSONL telemetry + events, session directories, `toggle()` / `start()` / `stop()`. |

### Stage A (current)

- Missions: `seq 0 = HOME`, real way‑points `seq 1..N`; upload always `N+1` items; download skips HOME, unknown commands → `skipped`; simulator repeats this convention.
- One active scenario at a time through `AutomationArbiter`; failsafe/E‑STOP/manual abort the current runner first.
- Auto‑takeoff: before mission/flow/behavior a disarmed/grounded drone is switched GUIDED → armed → takeoff automatically; “not armed” check only for `purpose="arm"`; flying drone is not re‑taken off.
- HOME altitude: optional `home_alt_m` (AMSL) in drone profile; else `DO_SET_HOME` uses current `altitude_amsl_m`; if unknown → reject with hint; map pick sets lat/lon only.
- Mission tab autopilot buttons: target switch “Все / конкретный дрон”; “В полётник” with “Все” uploads filtered mission to each connected drone (offline skipped with warning); “Из полётника” only for a specific connected drone, after confirm replaces shared mission (bindings cleared, names “Точка N”).
- GUI tabs: «Центр» / «Миссия» / «Дроны» / «Поток»; shared map for first three; «Поток» full‑width QGraphicsView workspace; top bar 46 px, left dock ~300 px, right dock ~340 px.
- `BehaviorRunner(swarm, behavior, cruise_alt=10.0, control_hz=2.0, arbiter=_UNSET, auto_takeoff=True, on_event=None)`; `arbiter` defaults to `swarm.arbiter` when unset, explicit `None` disables; claims `kind "behavior"`; `running` property; `stop(hold=False, timeout=2.0)` joins thread, releases arbiter if owner, `hold=True` sends LOITER to all connected; `_ensure_airborne` GUIDED→arm→takeoff wait; loop emits `log` events and checks `_cancelled()` before each `goto`.
- `FlowExecutor(swarm, graph, on_event, arbiter=None)` events `log/node/state`; graph JSON via `graph["nodes"]`/`graph["edges"]`, node `{id,type,x,y,params}`; `demo_graph()` loaded at start; save/load functions.

### Stage B (planned)

- **Roles & leader**: `role: leader|follower` in profile; leader shown on map with ring + badge; on loss of leader (link/disarm) temporary leader becomes next connected according to rule “senior by role”.
- **Point bindings**: `waypoints_for_drone` filter works in GUIDED and AUTO; on map selected point highlights bound drones; empty = whole fleet.
- **Task allocator**: in “Mission” action “Распределить по дронам” — assign `WAYPOINT` points greedily/balanced considering position and battery (extension `TaskAllocator`: battery weight, priorities); result written to `wp.drones`.
- **Formations**: elevation step `alt_step_m`, re‑formation on drone drop‑out, leader formation choice; formation params on “Центр”.
- **Behaviors**: each behavior’s params shown in panel (radius, speed, altitude, route); launch on selected subset of drones.
- **Flow**: save/load `missions/flows/*.json`; nodes “Mission (load + AUTO)”, “Formation format”, “Condition / Wait”; launch with bindings and arbiter consideration.
- **Logs**: session summary, export events.

### Acceptance criteria (stage A)

- Mission loads into simulator and executes in AUTO mode.
- Parameters read/write correctly (.param round‑trip).
- Failsafe triggers per scenario (low battery → RTL, GPS loss → LOITER, geofence → RTL, link loss → event).
- Logs present; GUI does not freeze when drone unavailable.
- All core tests pass (`tools/test_*.py`).
- Screenshots clean: no “tofu”, no emoji, no checkboxes, correct Cyrillic.

### Acceptance criteria (stage B)

- Leader and bindings work in simulator.
- Allocator and formations verified by tests.
- Flow saves/loads and executes with bindings.

### Roadmap

| Phase | Description |
|---|---|
| **A** (current) | Missions, parameters, station, safety, E‑STOP, mission execution GUIDED/AUTO, core tests. |
| **B** | Leader/follower, point bindings, task allocator, formations, behavior params, flow save/load + new nodes, new tests. |
| **C** | Real‑drone exit‑callibration, ROS 2 bridge, multi‑site coordination. |

### License

MIT – free for research and open‑source use.

### Contact

Project maintained by the developer. Issues & PRs welcome on GitHub.