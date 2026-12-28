"""
mav_mission.py — протокол миссий MAVLink (Mission Planner-совместимый).

Конвенция HOME как в ArduPilot/Mission Planner: элемент полётника с seq = 0 —
это HOME, реальные точки задания — seq 1..N. Загрузка всегда шлёт N+1
элементов, выгрузка возвращает HOME отдельно и пропускает его в списке точек;
незнакомые команды попадают в `skipped`.

Все функции синхронные и бросают MavMissionError с понятным оператору текстом.
"""

from __future__ import annotations

import queue
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from pymavlink import mavutil

from .mission import Mission, Waypoint

# MAV_CMD
CMD_NAV_WAYPOINT = 16
CMD_NAV_LOITER_TIME = 19
CMD_NAV_RETURN_TO_LAUNCH = 20
CMD_NAV_LAND = 21
CMD_TAKEOFF = 22

FRAME_REL_INT = int(mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT)   # 6
FRAME_REL = int(mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT)         # 3
FRAME_ABS = int(mavutil.mavlink.MAV_FRAME_GLOBAL)                       # 0

# MAV_MISSION_RESULT
MISSION_ACCEPTED = 0
MISSION_RESULT_TEXT = {
    0: "принято",
    1: "ошибка",
    2: "неверные параметры",
    3: "неверные параметры (p1)",
    4: "неверные параметры (p2)",
    5: "неверные параметры (p3)",
    6: "неверные параметры (p4)",
    7: "неверные координаты X",
    8: "неверные координаты Y",
    9: "неверная высота Z",
    10: "неверный кадр координат",
    11: "неверный номер элемента",
    12: "неподдерживаемая команда",
    13: "неподдерживаемый кадр",
    14: "нет места",
    15: "отменено",
}

# Соответствие типов точек и команд MAVLink
WP_TO_CMD = {
    "TAKEOFF": CMD_TAKEOFF,
    "WAYPOINT": CMD_NAV_WAYPOINT,
    "LOITER": CMD_NAV_LOITER_TIME,
    "LAND": CMD_NAV_LAND,
    "RTL": CMD_NAV_RETURN_TO_LAUNCH,
}
CMD_TO_WP = {v: k for k, v in WP_TO_CMD.items()}

HOME_CMD = CMD_NAV_WAYPOINT


class MavMissionError(Exception):
    """Ошибка протокола миссий (текст — для оператора)."""


@dataclass
class DownloadedMission:
    """Результат выгрузки миссии из полётника."""

    home: Optional[dict] = None            # {"lat", "lon", "alt_amsl"}
    waypoints: list[Waypoint] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)   # [{"seq", "command"}]


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


# ---------- конвертация Waypoint <-> элемент миссии ----------

def waypoint_to_item(wp: Waypoint, seq: int) -> dict:
    """Waypoint → элемент миссии для отправки (seq — номер в полётнике, ≥ 1)."""
    t = str(wp.type).upper()
    cmd = WP_TO_CMD.get(t, CMD_NAV_WAYPOINT)
    p1 = p2 = p3 = p4 = 0.0
    lat_i = lon_i = 0
    z = 0.0
    if cmd == CMD_TAKEOFF:
        z = float(wp.alt)
    elif cmd == CMD_NAV_WAYPOINT:
        lat_i, lon_i = int(round(wp.lat * 1e7)), int(round(wp.lon * 1e7))
        z = float(wp.alt)
    elif cmd == CMD_NAV_LOITER_TIME:
        p1 = max(0.0, float(wp.param))
        lat_i, lon_i = int(round(wp.lat * 1e7)), int(round(wp.lon * 1e7))
        z = float(wp.alt)
    return {
        "seq": int(seq), "frame": FRAME_REL_INT, "command": cmd,
        "current": 0, "autocontinue": 1,
        "param1": p1, "param2": p2, "param3": p3, "param4": p4,
        "x": lat_i, "y": lon_i, "z": float(z),
    }


def home_to_item(home: dict) -> dict:
    """Элемент seq 0 (HOME). Координаты заданы, высота — AMSL."""
    return {
        "seq": 0, "frame": FRAME_ABS, "command": HOME_CMD,
        "current": 1, "autocontinue": 1,
        "param1": 0.0, "param2": 0.0, "param3": 0.0, "param4": 0.0,
        "x": int(round(float(home["lat"]) * 1e7)),
        "y": int(round(float(home["lon"]) * 1e7)),
        "z": float(home.get("alt_amsl") or 0.0),
    }


def item_to_waypoint(item: dict, seq: int, home: Optional[dict] = None,
                     index: Optional[int] = None) -> Optional[Waypoint]:
    """Элемент миссии → Waypoint. None, если команда незнакомая."""
    cmd = int(item.get("command", -1))
    wtype = CMD_TO_WP.get(cmd)
    if wtype is None:
        return None
    lat = _num(item.get("x")) / 1e7
    lon = _num(item.get("y")) / 1e7
    z = _num(item.get("z"))
    param = _num(item.get("param1")) if wtype == "LOITER" else 0.0
    if wtype in ("LAND", "RTL"):
        if home is not None:
            lat, lon = float(home.get("lat", 0.0)), float(home.get("lon", 0.0))
        else:
            lat, lon = 0.0, 0.0
        z = 0.0
    if wtype == "TAKEOFF":
        if home is not None:
            lat, lon = float(home.get("lat", 0.0)), float(home.get("lon", 0.0))
        else:
            lat, lon = 0.0, 0.0
        param = 0.0
    if wtype == "WAYPOINT":
        param = 0.0
    n = index if index is not None else (seq - 1)
    return Waypoint(type=wtype, lat=lat, lon=lon, alt=z, param=param,
                    drones=[], name=f"Точка {n + 1}")


def waypoint_from_item(item: dict) -> Optional[dict]:
    """Сырой элемент → словарь для сверки/отладки. None для незнакомой команды."""
    wtype = CMD_TO_WP.get(int(item.get("command", -1)))
    if wtype is None:
        return None
    return {"type": wtype, **item}


# ---------- HOME ----------

def resolve_home(link: Any, home: Optional[dict] = None) -> dict:
    """Определяет координаты и высоту AMSL для элемента HOME.

    Порядок: переданный `home` (базовая локация профиля/станции) → HOME_POSITION
    дрона. Высота: `home.alt_amsl` → HOME_POSITION дрона → 0.0 (с пометкой
    alt_warn). Если координат нет вовсе — MavMissionError.
    """
    st = link.state
    h_lat = h_lon = None
    alt = None
    src = ""
    if isinstance(home, dict) and home.get("lat") is not None and home.get("lon") is not None:
        h_lat, h_lon = float(home["lat"]), float(home["lon"])
        alt = home.get("alt_amsl")
        if alt is None:
            alt = home.get("home_alt_m")
        src = "профиль"
    elif st.home_valid and (st.home_lat != 0.0 or st.home_lon != 0.0):
        h_lat, h_lon = float(st.home_lat), float(st.home_lon)
        alt = float(st.home_alt_m)
        src = "HOME_POSITION"
    else:
        raise MavMissionError(
            "HOME не задан: укажите базовую локацию дрона в профиле "
            "(вкладка «Дроны») или дождитесь HOME_POSITION от дрона")
    alt_warn = False
    if alt is None or alt == "":
        if st.home_valid and st.home_alt_m:
            alt = float(st.home_alt_m)
        else:
            alt = 0.0
            alt_warn = True
    return {"lat": float(h_lat), "lon": float(h_lon), "alt_amsl": float(alt),
            "alt_warn": alt_warn, "source": src}


# ---------- низкоуровневые помощники ----------

def _target(link: Any) -> tuple[int, int]:
    ts = int(link.target_system)
    tc = int(getattr(link, "target_component", 1) or 1)
    return ts, tc


def _drain(q: "queue.Queue"):
    try:
        while True:
            q.get_nowait()
    except queue.Empty:
        pass


def _send_item(link: Any, item: dict, as_int: bool = True):
    ts, tc = _target(link)
    if as_int:
        link.send_message(
            "mission_item_int_send", ts, tc, int(item["seq"]), int(item["frame"]),
            int(item["command"]), int(item.get("current", 0)),
            int(item.get("autocontinue", 1)),
            float(item.get("param1", 0.0)), float(item.get("param2", 0.0)),
            float(item.get("param3", 0.0)), float(item.get("param4", 0.0)),
            int(item.get("x", 0)), int(item.get("y", 0)), float(item.get("z", 0.0)))
    else:
        link.send_message(
            "mission_item_send", ts, tc, int(item["seq"]), int(item["frame"]),
            int(item["command"]), int(item.get("current", 0)),
            int(item.get("autocontinue", 1)),
            float(item.get("param1", 0.0)), float(item.get("param2", 0.0)),
            float(item.get("param3", 0.0)), float(item.get("param4", 0.0)),
            float(item.get("x", 0)) / 1e7, float(item.get("y", 0)) / 1e7,
            float(item.get("z", 0.0)))


# ---------- загрузка ----------

def upload_mission(link: Any, waypoints: Iterable[Waypoint],
                   home: Optional[dict] = None, timeout: float = 15.0,
                   progress_cb: Optional[Callable[[int, int], None]] = None) -> int:
    """Загружает миссию в полётник (HOME = seq 0). Возвращает число элементов."""
    wps = list(waypoints or [])
    h = resolve_home(link, home)
    items = [home_to_item(h)] + [waypoint_to_item(w, i + 1) for i, w in enumerate(wps)]
    count = len(items)
    ts, tc = _target(link)
    q = link.subscribe({"MISSION_REQUEST_INT", "MISSION_REQUEST", "MISSION_ACK"})
    try:
        _drain(q)
        if progress_cb:
            try:
                progress_cb(0, count)
            except Exception:  # noqa: BLE001
                pass
        link.send_message("mission_count_send", ts, tc, count)
        deadline = time.time() + max(1.0, timeout)
        next_count_resend = time.time() + max(1.0, timeout * 0.4)
        last_req_seq = None
        last_req_time = 0.0
        while time.time() < deadline:
            try:
                msg = q.get(timeout=0.1)
            except queue.Empty:
                now = time.time()
                if last_req_seq is None and now >= next_count_resend:
                    # MISSION_COUNT потерялся — повторяем
                    try:
                        link.send_message("mission_count_send", ts, tc, count)
                    except Exception:  # noqa: BLE001
                        pass
                    next_count_resend = now + max(1.0, timeout * 0.4)
                continue
            mtype = msg.get_type()
            if mtype in ("MISSION_REQUEST_INT", "MISSION_REQUEST"):
                seq = int(msg.seq)
                if seq < 0 or seq >= count:
                    link.send_message("mission_ack_send", ts, tc,
                                      int(mavutil.mavlink.MAV_MISSION_INVALID_SEQUENCE))
                    raise MavMissionError(f"дрон запросил несуществующий элемент {seq}")
                _send_item(link, items[seq], as_int=(mtype == "MISSION_REQUEST_INT"))
                last_req_seq = seq
                last_req_time = time.time()
                if progress_cb:
                    try:
                        progress_cb(min(count, seq + 1), count)
                    except Exception:  # noqa: BLE001
                        pass
            elif mtype == "MISSION_ACK":
                res = int(msg.type)
                if res == MISSION_ACCEPTED:
                    if progress_cb:
                        try:
                            progress_cb(count, count)
                        except Exception:  # noqa: BLE001
                            pass
                    return count
                raise MavMissionError(
                    f"дрон отклонил миссию: {MISSION_RESULT_TEXT.get(res, f'код {res}')}")
        raise MavMissionError(
            f"таймаут загрузки миссии: дрон не подтвердил {count} элем(ент/ента/ентов) за {timeout:.0f} с")
    finally:
        link.unsubscribe(q)


# ---------- выгрузка ----------

def download_mission(link: Any, timeout: float = 10.0,
                     progress_cb: Optional[Callable[[int, int], None]] = None) -> DownloadedMission:
    """Скачивает миссию из полётника. HOME (seq 0) возвращается отдельно."""
    ts, tc = _target(link)
    q = link.subscribe({"MISSION_COUNT", "MISSION_ITEM_INT", "MISSION_ITEM", "MISSION_ACK"})
    try:
        _drain(q)
        link.send_message("mission_request_list_send", ts, tc)
        deadline = time.time() + max(1.0, timeout)
        count: Optional[int] = None
        last_list = time.time()
        while count is None:
            if time.time() >= deadline:
                raise MavMissionError("таймаут: дрон не ответил на запрос списка миссий")
            try:
                msg = q.get(timeout=0.1)
            except queue.Empty:
                if time.time() - last_list > 1.5:
                    try:
                        link.send_message("mission_request_list_send", ts, tc)
                    except Exception:  # noqa: BLE001
                        pass
                    last_list = time.time()
                continue
            mt = msg.get_type()
            if mt == "MISSION_COUNT":
                count = int(msg.count)
            elif mt == "MISSION_ACK":
                if int(msg.type) != MISSION_ACCEPTED:
                    raise MavMissionError(
                        f"дрон отклонил запрос миссии: "
                        f"{MISSION_RESULT_TEXT.get(int(msg.type), int(msg.type))}")
        if count == 0:
            return DownloadedMission()
        if count > 700:
            raise MavMissionError(f"полётник вернул подозрительное число элементов: {count}")

        received: dict[int, dict] = {}
        next_send: dict[int, float] = {}

        def request(seq: int):
            try:
                link.send_message("mission_request_int_send", ts, tc, int(seq))
            except Exception:  # noqa: BLE001
                pass
            next_send[seq] = time.time() + 1.0

        request(0)
        while len(received) < count:
            now = time.time()
            if now >= deadline:
                raise MavMissionError(
                    f"таймаут скачивания миссии: получено {len(received)} из {count} элем(ентов)")
            # повторные запросы потерянных элементов
            for seq in list(next_send.keys()):
                if seq not in received and now >= next_send[seq]:
                    request(seq)
            try:
                msg = q.get(timeout=0.05)
            except queue.Empty:
                continue
            mt = msg.get_type()
            if mt == "MISSION_ACK":
                res = int(msg.type)
                if res != MISSION_ACCEPTED and len(received) < count:
                    raise MavMissionError(
                        f"дрон прервал выгрузку: {MISSION_RESULT_TEXT.get(res, res)}")
                continue
            if mt not in ("MISSION_ITEM_INT", "MISSION_ITEM"):
                continue
            seq = int(msg.seq)
            if seq < 0 or seq >= count:
                continue
            if mt == "MISSION_ITEM_INT":
                xi, yi = int(msg.x), int(msg.y)
            else:
                xi, yi = int(round(float(msg.x) * 1e7)), int(round(float(msg.y) * 1e7))
            item = {
                "seq": seq, "frame": int(msg.frame), "command": int(msg.command),
                "current": int(msg.current), "autocontinue": int(msg.autocontinue),
                "param1": float(msg.param1), "param2": float(msg.param2),
                "param3": float(msg.param3), "param4": float(msg.param4),
                "x": xi, "y": yi, "z": float(msg.z),
            }
            if seq not in received:
                received[seq] = item
                if progress_cb:
                    try:
                        progress_cb(len(received), count)
                    except Exception:  # noqa: BLE001
                        pass
                # сразу запрашиваем следующий недостающий (если ещё не запрошен)
                for s in range(count):
                    if s not in received and s not in next_send:
                        request(s)
                        break
            else:
                received[seq] = item
        try:
            link.send_message("mission_ack_send", ts, tc, MISSION_ACCEPTED)
        except Exception:  # noqa: BLE001
            pass

        home: Optional[dict] = None
        first = received.get(0)
        if first is not None:
            home = {"lat": first["x"] / 1e7, "lon": first["y"] / 1e7,
                    "alt_amsl": float(first["z"]),
                    "command": first["command"]}
            # HOME всегда представлен в модели как координаты; если seq 0 — не
            # WAYPOINT, всё равно считаем его HOME (конвенция ArduPilot)
        wps: list[Waypoint] = []
        skipped: list[dict] = []
        for seq in range(1, count):
            item = received[seq]
            wp = item_to_waypoint(item, seq, home=home, index=len(wps))
            if wp is None:
                skipped.append({"seq": seq, "command": int(item["command"])})
            else:
                wps.append(wp)
        return DownloadedMission(home=home, waypoints=wps, skipped=skipped)
    finally:
        link.unsubscribe(q)


# ---------- очистка / текущий элемент ----------

def clear_mission(link: Any, timeout: float = 5.0) -> None:
    """Очищает миссию в полётнике (MISSION_CLEAR_ALL)."""
    ts, tc = _target(link)
    q = link.subscribe({"MISSION_ACK"})
    try:
        _drain(q)
        link.send_message("mission_clear_all_send", ts, tc)
        deadline = time.time() + max(0.5, timeout)
        while time.time() < deadline:
            try:
                msg = q.get(timeout=0.1)
            except queue.Empty:
                continue
            if msg.get_type() == "MISSION_ACK":
                res = int(msg.type)
                if res == MISSION_ACCEPTED:
                    return
                raise MavMissionError(
                    f"дрон отклонил очистку миссии: {MISSION_RESULT_TEXT.get(res, res)}")
        raise MavMissionError("таймаут очистки миссии")
    finally:
        link.unsubscribe(q)


def set_current_mission_item(link: Any, seq: int, timeout: float = 5.0) -> None:
    """Назначает текущий элемент миссии (MISSION_SET_CURRENT) и ждёт MISSION_CURRENT."""
    ts, tc = _target(link)
    q = link.subscribe({"MISSION_CURRENT"})
    try:
        _drain(q)
        link.send_message("mission_set_current_send", ts, tc, int(seq))
        deadline = time.time() + max(0.5, timeout)
        last_send = time.time()
        while time.time() < deadline:
            try:
                msg = q.get(timeout=0.1)
            except queue.Empty:
                if time.time() - last_send > 1.0:
                    try:
                        link.send_message("mission_set_current_send", ts, tc, int(seq))
                    except Exception:  # noqa: BLE001
                        pass
                    last_send = time.time()
                continue
            if msg.get_type() == "MISSION_CURRENT" and int(msg.seq) == int(seq):
                return
        raise MavMissionError(f"дрон не подтвердил текущий элемент миссии {seq}")
    finally:
        link.unsubscribe(q)


# ---------- сверка ----------

def _compare_waypoint(exp: Waypoint, got: Waypoint) -> list[str]:
    errs: list[str] = []
    if exp.type != got.type:
        errs.append(f"тип: ожидался {exp.type}, в полётнике {got.type}")
        return errs
    if exp.type in ("WAYPOINT", "LOITER"):
        if abs(exp.lat - got.lat) > 1e-5 or abs(exp.lon - got.lon) > 1e-5:
            errs.append(f"координаты: ожидались ({exp.lat:.6f}, {exp.lon:.6f}), "
                        f"в полётнике ({got.lat:.6f}, {got.lon:.6f})")
        if abs(exp.alt - got.alt) > 0.1 + 1e-9:
            errs.append(f"высота: ожидалась {exp.alt:.1f} м, в полётнике {got.alt:.1f} м")
    if exp.type == "TAKEOFF" and abs(exp.alt - got.alt) > 0.1 + 1e-9:
        errs.append(f"высота взлёта: ожидалась {exp.alt:.1f} м, в полётнике {got.alt:.1f} м")
    if exp.type == "LOITER" and abs(exp.param - got.param) > 0.1 + 1e-9:
        errs.append(f"время зависания: ожидалось {exp.param:.1f} с, в полётнике {got.param:.1f} с")
    return errs


def verify_mission(link: Any, expected: Iterable[Waypoint],
                   timeout: float = 10.0) -> list[str]:
    """Скачивает миссию и сверяет с ожидаемой. Возвращает список расхождений."""
    exp = list(expected or [])
    try:
        dl = download_mission(link, timeout=timeout)
    except MavMissionError as e:
        return [str(e)]
    errs: list[str] = []
    got = dl.waypoints
    if len(got) != len(exp):
        errs.append(f"число точек: ожидалось {len(exp)}, в полётнике {len(got)}")
    for i in range(min(len(exp), len(got))):
        for e in _compare_waypoint(exp[i], got[i]):
            errs.append(f"№{i + 1}: {e}")
    if dl.skipped:
        cmds = ", ".join(f"#{s['seq']}={s['command']}" for s in dl.skipped)
        errs.append(f"незнакомые команды в полётнике: {cmds}")
    return errs


# ---------- фильтрация по привязке ----------

def waypoints_for_drone(mission: Any, drone_name: str) -> list[Waypoint]:
    """Точки задания, назначенные дрону: пустой список привязки = всем."""
    wps = mission.waypoints if isinstance(mission, Mission) else list(mission or [])
    return [w for w in wps if (not w.drones) or (drone_name in w.drones)]
