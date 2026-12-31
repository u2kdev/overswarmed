# overswarmed

![overswarmed — Graphite ground station](screenshots/02_center_connected.png)

## 🚀 Python Ground Station for ArduPilot Swarms

A feature-rich, production-ready ground station for fleets of 2–5 ArduPilot-based drones (SpeedyBee F405 v3 + u-blox M10, SIYI MK32 video, SiK 915 MHz coordinator).

🟢 **Verified in-repo MAVLink simulator** – `python simulator/fake_drone.py -n 3`  
🟢 **Graphite UI** – no pastel, no emoji, no checkboxes. Neutral charcoal, Inter + JetBrains Mono, single blue accent `#369EFF`.  
🟢 **4 tabs** – Центр, Миссия, Дроны, Поток – shared map for the first three, full-width QGraphicsView workspace for the flow editor.  
🟢 **Stage A** – missions, parameters, station, safety, E-STOP, GUIDED/AUTO execution, auto-takeoff.  
🟢 **Stage B** – leader/follower, point bindings, battery/priority task allocator, formations with altitude step, behavior launch on a drone subset, flow new nodes + save/load, session logs + export.  
🟢 **UX pass** – recognizable menu bar (Файл / Вид / Карта / Полёт / Справка), application settings, help & hotkeys dialogs, map point-picking button, session logs dialog.

[![GitHub license](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/u2kdev/overswarmed/blob/main/LICENSE)  
[![Version](https://img.shields.io/badge/version-0.2.0-brightgreen.svg)](version.py)  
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

Menu shortcuts: `Ctrl+O` open mission, `Ctrl+S` save mission, `Ctrl+,` application settings, `Ctrl+1…4` tabs, `Ctrl+M` make a point on the map, `Ctrl+L` toggle map legend, `F1` quick start, `F11` fullscreen, `Ctrl+Q` exit.

### Screenshots

| | |
|---|---|
| ![Center](screenshots/02_center_connected.png) **Центр** — fleet, map, telemetry, behavior card | ![Mission](screenshots/03_mission.png) **Миссия** — waypoints, priority, bindings, execution |
| ![Drones](screenshots/04_setup_station.png) **Дроны** — station, safety, profile, parameters | ![Flow](screenshots/06_flow.png) **Поток** — palette, graph canvas, inspector |
| ![Logs](screenshots/12_logs_dialog.png) **Журналы сессий** — summary + JSON/CSV export | ![Map pick](screenshots/11_map_add_point.png) **Постановка точки** — click on the map |
| ![Settings](screenshots/09_settings_dialog.png) **Настройки приложения** | ![Help](screenshots/10_help_dialog.png) **Справка** — quick start |

More in [`screenshots/`](screenshots): `01_center_empty`, `05_setup_drone`, `07_estop_dialog`, `08_confirm_dialog`.

### Architecture

| Module | Responsibility |
|---|---|
| `AutomationArbiter` | One active scenario (mission/flow/behavior). Failsafe/E-STOP/manual abort the current runner first. No auto-resume after failsafe. |
| `RouteRunner` | Execute mission in background (GUIDED `goto` or AUTO `set_mode` + `MISSION_SET_CURRENT`). Auto-takeoff for grounded drones. `drone_filter` selects participating drones; `arbiter=None` lets the flow own arbitration. Progress/events via `on_event(kind, payload)`. |
| `BehaviorRunner` | Run swarm behaviors (Orbit, Scatter, Patrol, Column, Boids, Coverage, Perimeter). Claims `kind="behavior"` through arbiter (unless `arbiter=None`). `drone_names` runs the behavior on a subset; `_ensure_airborne` (GUIDED→arm→takeoff). Loop emits `log` events, checks `_cancelled()` before each `goto`. |
| `SwarmController` | Formation keeper: wedge/circle/line/column/grid, spacing, `alt_step_m` elevation, collision avoidance, temporary leader election. Supports `drone_names` subset and `arbiter=None` inside a flow. |
| `FlowExecutor` | Run a graph of nodes (Fleet→Takeoff→Goto→Behavior→Mission (AUTO)→Formation→Wait→RTL). Node states: `running` (white border), `done` (green dot), `error` (red). Graph JSON (`nodes`/`edges`), `demo_graph()` loaded at start. Mission node resolves the current Mission tab or a file from `missions/`; wait node supports altitude/battery/time conditions. |
| `TaskAllocator` | Greedy/nearest assignment of targets with battery weight, low-battery ×2 penalty, and target priority `(lat, lon, priority)`. Result written to `wp.drones` by «Распределить по дронам». |
| `FailsafeSupervisor` | Tick-based (0.5 s). Rules: low battery → RTL once, GPS loss → LOITER once, geofence → RTL once, EKF → warning. After failsafe does **not** resume automatically. |
| `SwarmManager` | Connect/disconnect pool (TCP `tcp:host:port`, UDP `udpin:0.0.0.0:port`, Serial `COMx:baud`). Same serial string ⇒ shared `MavlinkBus`. Mass commands: `arm_all`, `disarm_all`, `takeoff_all`, `land_all`, `rtl_all`. Roles `leader`/`follower`, temporary leader election on loss. |
| `DroneLink` | Extended `DroneState` (ATTITUDE, VFR_HUD, SYS_STATUS, GPS_RAW_INT, GLOBAL_POSITION_INT, HOME_POSITION, EKF_STATUS_REPORT, RC_CHANNELS, RADIO_STATUS, STATUSTEXT, MISSION_CURRENT, MISSION_ITEM_REACHED). FIFO pending ACK entries per command code, retry 1× after 1 s, timeout 5 s, success only `MAV_RESULT_ACCEPTED (0)`. |
| `MavMission` | `upload_mission(link, wps, home=None, timeout=15) → count` (incl. HOME). `download_mission(link, timeout=10) → DownloadedMission` (HOME separate, `skipped` unknown commands). `verify_mission`, `clear_mission`, `set_current_mission_item`. |
| `MavParams` | `download_params`, `read_param`, `set_param`, `save_param_file`, `load_param_file`, `diff_params`. |
| `config_store` | `load_config / save_config / validate_config / normalize_config`. Drone dict: `name, sysid, connection, role, home [lat,lon]|None, home_alt_m, home_label`. Endpoints: `tcp|udpin|udpout|udp:host:port`, `COMx:baud`. `parse_endpoint / format_endpoint`. |
| `app_settings` | User application settings in `config/app.yaml`: start tab, hints, toasts, confirm exit, map legend/trails/auto-fit, autoconnect, auto-record. |
| `TelemetryLogger` | JSONL telemetry + events, session directories, `toggle()` / `start()` / `stop()`, `list_sessions()` / `read_events()` for the logs dialog. |

### Stage A

- Missions: `seq 0 = HOME`, real way-points `seq 1..N`; upload always `N+1` items; download skips HOME, unknown commands → `skipped`; simulator repeats this convention.
- One active scenario at a time through `AutomationArbiter`; failsafe/E-STOP/manual abort the current runner first.
- Auto-takeoff: before mission/flow/behavior a disarmed/grounded drone is switched GUIDED → armed → takeoff automatically; “not armed” check only for `purpose="arm"`; flying drone is not re-taken off.
- HOME altitude: optional `home_alt_m` (AMSL) in drone profile; else `DO_SET_HOME` uses current `altitude_amsl_m`; if unknown → reject with hint; map pick sets lat/lon only.
- Mission tab autopilot buttons: target switch “Все / конкретный дрон”; “В полётник” with “Все” uploads filtered mission to each connected drone (offline skipped with warning); “Из полётника” only for a specific connected drone, after confirm replaces shared mission (bindings cleared, names “Точка N”).
- GUI tabs: «Центр» / «Миссия» / «Дроны» / «Поток»; shared map for the first three; «Поток» full-width QGraphicsView workspace; top bar 46 px, left dock ~300 px, right dock ~340 px.
- Menu bars and dialogs: Файл (missions/flow open & save, session logs, application settings, exit), Вид (tabs, legend, trails, hints, fullscreen), Карта (make point, square, HOME, center fleet, zoom, tile provider), Полёт (connect, arm, takeoff, LOITER, RTL, land, stop scenarios, E-STOP), Справка (quick start, hotkeys, about).
- Map interactions: button «Поставить точку» on any tab, click on empty map activates point picking, right-click context menu (copy coordinates, point/square/HOME), crosshair and hints.

### Stage B

- **Roles & leader**: `role: leader|follower` in profile; leader shown on map with ring + badge; on loss of leader (link/disarm) temporary leader becomes next connected according to rule “senior by role”.
- **Point bindings**: `waypoints_for_drone` filter works in GUIDED and AUTO; on map selected point highlights bound drones; empty = whole fleet; inspector chips (no checkboxes).
- **Task allocator**: in “Mission” action “Распределить по дронам” — assign `WAYPOINT` points greedily/balanced considering position and battery (battery weight, low-battery penalty ×2, target priority 1–10); result written to `wp.drones`.
- **Formations**: elevation step `alt_step_m`, re-formation on drone drop-out, leader formation choice; formation params on “Центр”; formation node in flow can run on a drone subset.
- **Behaviors**: each behavior’s params shown in panel (radius, speed, altitude, route, elevation step); launch on selected subset of drones via chips.
- **Flow**: save/load `missions/flows/*.json`; nodes “Миссия (AUTO)” (current mission tab or file under `missions/`), “Формат формации”, “Условие / ожидание” (altitude / battery / time); launch with bindings and arbiter consideration.
- **Logs**: session summary dialog (Файл → «Журналы сессий…»), open session folder, export events to JSON or CSV.

### Tests

All test scripts are plain `tools/test_*.py` and use a fresh simulator before each run:

```bash
python simulator/fake_drone.py -n 3 --home 50.0 30.0 --speed 4
python tools/test_swarm.py
python tools/test_mission_runner.py
python tools/test_flow_engine.py
python tools/test_phase_b.py
python tools/test_tasks.py
python tools/test_task_allocator.py
python tools/test_gui_construct.py
python tools/test_gui_features.py
python tools/test_gui_integration.py
```

Additional tests: `test_config_store.py`, `test_app_settings.py`, `test_mav_mission.py`, `test_mav_params.py`, `test_failsafe.py`, `test_shared_bus.py`.

Screenshots: `python tools/_screenshot.py` renders real platform `windows` (not offscreen) at 1440×900 into `screenshots/` (12 shots including dialogs and map point-picking).

### Acceptance criteria (stage A)

- Mission loads into simulator and executes in AUTO mode.
- Parameters read/write correctly (.param round-trip).
- Failsafe triggers per scenario (low battery → RTL, GPS loss → LOITER, geofence → RTL, link loss → event).
- Logs present; GUI does not freeze when drone unavailable.
- All core tests pass (`tools/test_*.py`).
- Screenshots clean: no “tofu”, no emoji, no checkboxes, correct Cyrillic.

### Acceptance criteria (stage B)

- Leader and bindings work in simulator.
- Allocator and formations verified by tests.
- Flow saves/loads and executes with bindings.

### Roadmap

| Phase | Description |
|---|---|
| **A** (done) | Missions, parameters, station, safety, E-STOP, mission execution GUIDED/AUTO, core tests. |
| **B** (done) | Leader/follower, point bindings, task allocator, formations, behavior params & subsets, flow save/load + new nodes, session logs, new tests. |
| **C** | Real-drone exit-calibration, ROS 2 bridge, multi-site coordination. |

### License

MIT – see [LICENSE](LICENSE).

### Contact

Project maintained by the developer. Issues & PRs welcome on GitHub.
