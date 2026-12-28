# overswarmed

Python Ground Station for a swarm of 2–5 ArduPilot drones.

![logo](screenshots/01_center_empty.png){width=300}

## Overview

Control station for a swarm of 2–5 ArduPilot drones (SpeedyBee F405 v3 + u-blox M10, SIYI MK32 manual link, SiK 915 MHz coordinator link).

- **Verified in** the in‑repo MAVLink simulator (`simulator/fake_drone.py -n 3`).
- **Frontend**: Graphite style — no pastel, no emoji, no checkboxes. Neutral charcoal (`#111113`), JetBrains Mono monospace, Inter UI, single blue accent `#369EFF`, saturated status colors, vector icons only, flat panels, radius 6–10 px.
- **Tabs**: «Центр» / «Миссия» / «Дроны» / «Поток».
- **Core A** (stage A): mission upload/download/verify (HOME at `seq 0`, real way‑points `seq 1..N`), auto‑takeoff, GUIDED/AUTO execution, failsafe (battery/link/GPS/geofence/EKF → RTL/LOITER), E‑STOP, `AutomationArbiter` (single active scenario, no auto‑resume after failsafe).
- **Stage B** (planned): leader/follower with failover, per‑point drone bindings, task allocator (battery‑weighted), formation `alt_step_m`, behavior parameters on «Центр», flow save/load `missions/flows/*.json`.

## Screenshots

All screenshots rendered with the real `windows` platform (1440×900), not `offscreen` — no “tofu”/Cyrillic issues.

| # | Description |
|---|---|
| ![01_center_empty](screenshots/01_center_empty.png) | «Центр» before connection |
| ![02_center_connected](screenshots/02_center_connected.png) | «Центр» with 3 connected drones, map, floating dock |
| ![03_mission](screenshots/03_mission.png) | «Миссия»: square route, inspector, GUIDED/AUTO controls |
| ![04_setup_station](screenshots/04_setup_station.png) | «Дроны»: Station tab — HOME, tile provider, defaults |
| ![05_setup_drone](screenshots/05_setup_drone.png) | «Дроны»: Drone profile — connection, role, base location, Write HOME |
| ![06_flow](screenshots/06_flow.png) | «Поток»: demo graph on QGraphicsView, node states (running/done/error) |
| ![07_estop_dialog](screenshots/07_estop_dialog.png) | E‑STOP dialog: LOITER / RTL / LAND choice then confirmation |
| ![08_confirm_dialog](screenshots/08_confirm_dialog.png) | Confirmation dialog for mission launch |

> **Note**: Screenshots use the `windows` Qt platform for correct Cyrillic font rendering. The `offscreen` mode produces “□” (tofu) characters.

## Installation

```bash
# 1. Clone the repo (or download the files)
git clone https://github.com/u2kdev/overswarmed.git
cd overswarmed

# 2. Install dependencies
pip install PySide6 pymavlink PyYAML numpy

# 3. (Optional) Start the simulator
python simulator/fake_drone.py -n 3 --home 50.0 30.0

# 4. Launch the ground station
python run_gui.py [--config path/to/swarm.yaml]
```

### Requirements

- Python 3.10+
- PySide6 6.12.1, pymavlink 2.4.50, PyYAML, numpy
- Tested on Windows 10/11 (other platforms may work but screenshots are Windows‑specific)

## Architecture

### Styling (Graphite)

- **Palette**: `BG_0 #111113`, `BG_1 #161618`, `BG_2 #1C1C1F`, `BG_3 #232326`, `BG_4 #2A2A2D`
- **Borders**: `BORDER #2B2B2E`, `BORDER_STRONG #3D3D41`
- **Text**: `TEXT_1 #F4F4F6`, `TEXT_2 #C4C4C6`, `TEXT_3 #8A8A8D`, `TEXT_4 #626264`
- **Accent**: `#369EFF` / `#5CB0FF` (hover)
- **Status**: `OK #49C970`, `WARN #E7AF36`, `DANGER #E5484D`
- **Fonts**: Inter (Regular/Medium/SemiBold/Bold), JetBrains Mono (tables/coordinates)
- **No**: pastel, gradients, glass, emoji, `QCheckBox` — only `Segmented` (pills) and `SelectChip` (chips)

### Core modules (stage A)

| Module | Responsibility |
|---|---|
| `AutomationArbiter` | One active scenario (mission / flow / behavior). Failsafe / E‑STOP / manual commands call `abort()` first. No auto‑resume after failsafe. |
| `RouteRunner` | Execute mission in background (GUIDED `goto` or AUTO `set_mode` + `MISSION_SET_CURRENT`). Auto‑takeoff for grounded drones. Progress/events via `on_event(kind, payload)`. |
| `BehaviorRunner` | Run swarm behaviors (Orbit, Scatter, Patrol, Column, Boids, Coverage, Perimeter). Claims `kind="behavior"` through arbiter. `_ensure_airborne` (GUIDED → arm → takeoff). Loop emits `log` events, checks `_cancelled()` before each `goto`. |
| `FlowExecutor` | Run a graph of nodes (Fleet → Takeoff → Goto → Behavior → RTL). `FlowExecutor(swarm, graph, on_event, arbiter=None)`. Node states: `running` (white border), `done` (green dot), `error` (red). Graph JSON (`nodes`/`edges`), `demo_graph()` loaded at start. |
| `FailsafeSupervisor` | Tick‑based (0.5 s). Rules: low battery → RTL once, GPS loss → LOITER once, geofence → RTL once, EKF → warning. After fail safe does **not** resume automatically. |
| `SwarmManager` | Connect/disconnect pool (TCP `tcp:host:port`, UDP `udpin:0.0.0.0:port`, Serial `COMx:baud`). Same serial string ⇒ shared `MavlinkBus`. Mass commands: `arm_all`, `disarm_all`, `takeoff_all`, `land_all`, `rtl_all`. Roles `leader`/`follower`, temporary leader election on loss. |
| `DroneLink` | Extended `DroneState` (ATTITUDE, VFR_HUD, SYS_STATUS, GPS_RAW_INT, GLOBAL_POSITION_INT, HOME_POSITION, EKF_STATUS_REPORT, RC_CHANNELS, RADIO_STATUS, STATUSTEXT, MISSION_CURRENT, MISSION_ITEM_REACHED). FIFO pending ACK entries per command code, retry 1× after 1 s, timeout 5 s, success only `MAV_RESULT_ACCEPTED (0)`. `last_ack_result`, `last_ack_text` (Russian). |
| `MavMission` | `upload_mission(link, wps, home=None, timeout=15) → count` (incl. HOME). `download_mission(link, timeout=10) → DownloadedMission` (HOME separate, `skipped` unknown commands). `verify_mission(link, expected) → list` (empty = ok). `clear_mission`, `set_current_mission_item`. `waypoints_for_drone(mission, drone_name)`. |
| `MavParams` | `download_params`, `read_param`, `set_param`, `save_param_file(path, header)`, `load_param_file`, `diff_params`. |
| `config_store` | `load_config / save_config / validate_config / normalize_config`. Drone dict: `name, sysid, connection, role, home [lat,lon]|None, home_alt_m, home_label`. Endpoints: `tcp|udpin|udpout|udp:host:port`, `COMx:baud`. `parse_endpoint / format_endpoint`. |
| `TelemetryLogger` | JSONL telemetry + events, session directories, `toggle()` / `start()` / `stop()`. |

### UI (Graphite)

- **Top bar** 46 px: drone icon (24 px square) + “SWARM · НАЗЕМНАЯ СТАНЦИЯ”, central `SegmentedTabs([("map","Центр"),("mission","Миссия"),("drone","Дроны"),("flow","Поток")])`, right: connection pill (“3/3 онлайн”), recording dot + “ЗАПИСЬ”, clock `ЧЧ:ММ:СС` (1‑s timer), E‑STOT button (contour red → `choose_estop` dialog).
- **Body**: `QStackedWidget`. Tabs 0‑2 share a `TileMapWidget` (map + left dock ~300 px + right dock ~340 px). Tab 3 (Flow) replaces the whole body with the graph canvas.
- **Left dock** (~300 px): fleet cards + summary (`armed / battery / leader`) + “Connect / Reconnect” buttons.
- **Right dock** (~340 px): telemetry (mini‑attitude indicator, metrics grid: altitude / speed / course / battery / voltage / current / GPS fix / satellites / HDOP / RSSI / EKF / mode), quick commands (Arm/Disarm/Takeoff/LOITER/RTL/Land), behavior dropdown + params + “Start/Stop”, log box.
- **Bottom dock** (map): flat dark panel with “Connect / Takeoff / Arm / RTL / Stop”.
- **Map** (`TileMapWidget`): satellite/provider tiles (Esri/Google/OSM, offline fallback with grid + pins), `set_home`, `set_waypoints`, `set_drones`, `set_base_pins`, `set_pick_mode` (click‑to‑set, Esc → cancel), `fit_to_waypoints`, `fit_to_drones`, 5 Hz refresh.
- **No `QCheckBox`** anywhere — all choices are `Segmented` (2‑4 items) or `SelectChip` (clickable pill, selected = filled accent/white).
- **No emoji / unicode pictograms** — only vector icons from `gui/icons.py` (alert, arm, battery, bolt, check, close, copy, cursor, disarm, download, drone, edit, fit, fleet, flock, flow, folder, grid, land, layers, leader, link, map, minus, mission, orbit, pin, plus, position, record, refresh, rtl, satellite, save, search, settings, setup, shield, signal, sliders, star, stop, takeoff, target/crosshair, trash, upload, wifi, arrow-down, arrow-up, chevron-down, chevron-right, crosshair, disconnect).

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

### GUI tabs (detailed)

#### «Центр»

- Map with provider tiles, drones as colored circles (leader = cyan ring), way‑point pins.
- Below map: floating dock “Connect / Takeoff / Arm / RTL / Stop”.
- Left: fleet cards + summary + Connect/Reconnect.
- Right: mini‑attitude indicator + metrics grid + quick commands + behavior dropdown + log box.

#### «Миссия»

- Left: point list (number‑colored-by-type, name, type, altitude, bound drones), “Точка”, “Квадрат”, “Распределить по дронам”, “Удалить всё”, summary (points / distance / time), “Открыть…” / “Сохранить…”.
- Right: inspector for selected point (name, type, coordinates, altitude, loiter time, drone‑binding chips via `SelectChip`, up/down, duplicate, delete).
- Execution block: `Segmented` GUIDED/AUTO, target switch “Все / drone1 / drone2…”, “В полётник” (upload + verify via `mav_mission.upload_mission`/`verify_mission`), “Из полётника” (download → confirm → replace mission, `download_mission`), “Выполнить” (`RouteRunner(swarm, mission, on_event, execution=..., arbiter=win.arbiter, home_provider=..., default_takeoff_alt=defaults.takeoff_altitude_m)`), “Стоп”, progress bar, status, log.
- “В полётник” with target “Все” uploads filtered mission to each connected drone (offline skipped with warning); with specific drone → that drone only.
- “Из полётника” downloads that drone’s mission (without HOME, unknown commands → `skipped` with warning) and after confirm replaces shared mission; downloaded way‑points have empty binding (names “Точка N”).
- Map: click empty → add waypoint; click pin → select waypoint; route line + pins update immediately.

#### «Дроны»

- Left: list “Station” then drones + “Add drone” button.
- Right for “Station”: sub‑tabs “Station” (HOME lat/lon + “Указать на карте”, tile provider combo, defaults: takeoff alt, cruise speed, formation, spacing, RTL alt) and “Безопасность” (confirm toggle via Segmented, battery warn/critical %, failsafe action, E‑STOP action, grace timeouts, GPS min sats, geofence enabled/radius, event journal from `supervisor.history`).
- Right for a drone: sub‑tabs “Профиль” (name, sysid, connection Segmented TCP/UDP-out/UDP-in/Serial + host/port or port/baud via `parse_endpoint`/`format_endpoint`, role leader/follower, base location: combo of mission point names + “Station” + “Указать на карте” + lat/lon + optional `home_alt_m`, button “Записать HOME в полётник” → `DO_SET_HOME` after on‑map pick or stored base; `home_label` field) and “Параметры” (table, filter QLineEdit, buttons download via `download_params`, load file `load_param_file`, save file `save_param_file`, apply diffs via `set_param`/`diff_params`).
- Bottom: “Сохранить и применить” / “Сбросить” (`config_store.validate_config → save_config(path, cfg, keep_header=True)`; apply = rebuild/reconfigure swarm, supervisor safety cfg, tile provider, rename buttons).
- Pick mode: `map.set_pick_mode(True, hint)`; on `map.mapClicked` set spin values once and clear pick mode; Esc → `map.pickCancelled`.

#### «Поток»

- Left: palette by categories (Источники: Флот, Локация; Действия: Взлёт, Полёт к точке, Поведение, Посадка, RTL; Утилиты: Задержка), buttons “Демо”, “Открыть…”, “Сохранить…” (`missions/flows/*.json`).
- Center: QGraphicsView canvas with dot grid, rounded‑9 px nodes (header icon + colored type dot, ports as circles: drones neutral/white, point blue, param value fields), cubic Bezier edges gray / active‑selected white, drag nodes, middle‑button/space pan, wheel zoom 0.5–1.6, Delete remove, drag from output port to input port with type/duplicate/cycle validation (`would_cycle`, `add_edge` returning None → message), highlight valid ports, node highlight during run (running white border, done green dot, error red).
- Right: inspector (desc, params, delete) + run panel “Запустить”, “Стоп”, status, progress, log. During execution nodes highlighted: running white border, done green dot, error red.
- Graph JSON saved to `missions/flows/*.json`; demo flow loaded at start (`demo_graph()`); save/load functions.

### Acceptance criteria (stage A)

- Mission loads into simulator and executes in AUTO mode.
- Parameters read/write correctly (.param round‑trip).
- Failsafe triggers per scenario (low battery → RTL, GPS loss → LOITER, geofence → RTL, link loss → event).
- Logs present; GUI does not freeze when drone unavailable.
- All core tests pass (see `tools/test_*.py`).
- Screenshots clean: no “tofu”, no emoji, no checkboxes, correct Cyrillic.

### Acceptance criteria (stage B)

- Leader and bindings work in simulator.
- Allocator and formations verified by tests.
- Flow saves/loads and executes with bindings.

## Roadmap

| Phase | Description |
|---|---|
| **A** (current) | Missions, parameters, station, safety, E‑STOP, mission execution GUIDED/AUTO, core tests. |
| **B** | Leader/follower, point bindings, task allocator, formations, behavior params, flow save/load + new nodes, new tests. |
| **C** | Real‑drone exit‑callibration, ROS 2 bridge, multi‑site coordination. |

## License

MIT — free for research and open‑source use.

## Contact

Project maintained by the developer. Issues & PRs welcome on GitHub.