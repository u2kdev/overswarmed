"""
mav_params.py — протокол параметров ArduPilot по MAVLink + файлы .param.

  download_params(link)  — PARAM_REQUEST_LIST, сбор до param_count;
  read_param(link, name) — PARAM_REQUEST_READ по имени;
  set_param(link, name, value) — PARAM_SET с подтверждением по эху PARAM_VALUE;
  save_param_file / load_param_file — формат Mission Planner «ИМЯ,ЗНАЧЕНИЕ»;
  diff_params(current, target) — список изменённых параметров.
"""

from __future__ import annotations

import queue
import time
from pathlib import Path
from typing import Any, Callable, Optional

from pymavlink import mavutil

PARAM_TYPE_REAL32 = int(mavutil.mavlink.MAV_PARAM_TYPE_REAL32)


class MavParamError(Exception):
    """Ошибка работы с параметрами (текст — для оператора)."""


def _target(link: Any) -> tuple[int, int]:
    return int(link.target_system), int(getattr(link, "target_component", 1) or 1)


def _param_id(msg) -> str:
    raw = getattr(msg, "param_id", "")
    if isinstance(raw, bytes):
        raw = raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore")
    return str(raw).split("\x00", 1)[0]


def _drain(q: "queue.Queue"):
    try:
        while True:
            q.get_nowait()
    except queue.Empty:
        pass


def _values_equal(a: float, b: float) -> bool:
    return abs(a - b) <= max(1e-4, abs(b) * 0.001)


def download_params(link: Any, timeout: float = 20.0,
                    progress_cb: Optional[Callable[[int, int], None]] = None) -> dict[str, float]:
    """Скачивает все параметры дрона. Возвращает {имя: значение}.

    Сбор идёт до param_count из PARAM_VALUE; по таймауту возвращается то, что
    успело прийти (если не пришло ничего — MavParamError).
    """
    ts, tc = _target(link)
    q = link.subscribe({"PARAM_VALUE"})
    params: dict[str, float] = {}
    try:
        _drain(q)
        link.send_message("param_request_list_send", ts, tc)
        deadline = time.time() + max(0.5, timeout)
        count: Optional[int] = None
        last_resend = time.time()
        while time.time() < deadline:
            try:
                msg = q.get(timeout=0.1)
            except queue.Empty:
                now = time.time()
                if not params and now - last_resend > 1.5:
                    try:
                        link.send_message("param_request_list_send", ts, tc)
                    except Exception:  # noqa: BLE001
                        pass
                    last_resend = now
                continue
            if msg.get_type() != "PARAM_VALUE":
                continue
            name = _param_id(msg)
            if not name:
                continue
            params[name] = float(msg.param_value)
            try:
                total = int(msg.param_count)
            except Exception:  # noqa: BLE001
                total = len(params)
            if total > 0:
                count = total
            if progress_cb:
                try:
                    progress_cb(len(params), count or len(params))
                except Exception:  # noqa: BLE001
                    pass
            if count is not None and len(params) >= count:
                break
        if not params:
            raise MavParamError(f"дрон не прислал параметры за {timeout:.0f} с")
        return params
    finally:
        link.unsubscribe(q)


def read_param(link: Any, name: str, timeout: float = 3.0) -> float:
    """Читает один параметр по имени."""
    name = str(name).strip()
    ts, tc = _target(link)
    q = link.subscribe({"PARAM_VALUE"})
    try:
        _drain(q)
        deadline = time.time() + max(0.3, timeout)
        last_send = 0.0
        while time.time() < deadline:
            now = time.time()
            if now - last_send >= 0.8:
                try:
                    link.send_message("param_request_read_send", ts, tc,
                                      name.encode("ascii", errors="ignore")[:16], -1)
                except Exception:  # noqa: BLE001
                    pass
                last_send = now
            try:
                msg = q.get(timeout=0.1)
            except queue.Empty:
                continue
            if msg.get_type() == "PARAM_VALUE" and _param_id(msg) == name:
                return float(msg.param_value)
        raise MavParamError(f"параметр {name} не получен (таймаут {timeout:.1f} с)")
    finally:
        link.unsubscribe(q)


def set_param(link: Any, name: str, value: float, timeout: float = 2.0,
              retries: int = 2) -> bool:
    """Записывает параметр. Подтверждение — эхо PARAM_VALUE с новым значением.

    Бросает MavParamError, если дрон отклонил запись (эхо со старым значением)
    или не ответил.
    """
    name = str(name).strip()
    value = float(value)
    ts, tc = _target(link)
    q = link.subscribe({"PARAM_VALUE"})
    try:
        _drain(q)
        last_echo: Optional[float] = None
        attempts = 1 + max(0, int(retries))
        for attempt in range(attempts):
            link.send_message("param_set_send", ts, tc,
                              name.encode("ascii", errors="ignore")[:16],
                              value, PARAM_TYPE_REAL32)
            deadline = time.time() + max(0.3, timeout)
            while time.time() < deadline:
                try:
                    msg = q.get(timeout=0.1)
                except queue.Empty:
                    continue
                if msg.get_type() != "PARAM_VALUE" or _param_id(msg) != name:
                    continue
                echo = float(msg.param_value)
                if _values_equal(echo, value):
                    return True
                last_echo = echo
                break
        if last_echo is not None:
            raise MavParamError(
                f"параметр {name} не принят: дрон оставил значение {last_echo:g} "
                f"(запрошено {value:g})")
        raise MavParamError(f"параметр {name}: нет подтверждения записи (таймаут)")
    finally:
        link.unsubscribe(q)


# ---------- файлы .param (формат Mission Planner) ----------

def save_param_file(path: str | Path, params: dict[str, float],
                    header: Optional[str] = None) -> None:
    """Сохраняет параметры в текстовый файл «ИМЯ,ЗНАЧЕНИЕ» (построчно)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    lines.append("# Параметры ArduPilot (формат Mission Planner: ИМЯ,ЗНАЧЕНИЕ)")
    if header:
        for h in str(header).splitlines():
            lines.append("# " + h if not h.startswith("#") else h)
    for name in sorted(params.keys()):
        try:
            v = float(params[name])
        except (TypeError, ValueError):
            continue
        txt = f"{v:.6f}".rstrip("0").rstrip(".")
        if txt in ("", "-0"):
            txt = "0"
        lines.append(f"{str(name).strip()},{txt}")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_param_file(path: str | Path) -> dict[str, float]:
    """Читает файл «ИМЯ,ЗНАЧЕНИЕ»; комментарии # и пустые строки пропускаются."""
    p = Path(path)
    if not p.is_file():
        raise MavParamError(f"файл параметров не найден: {p}")
    params: dict[str, float] = {}
    try:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as e:
        raise MavParamError(f"не удалось прочитать файл: {e}") from e
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "," in line:
            name, _, val = line.partition(",")
        else:
            parts = line.split(None, 1)
            if len(parts) != 2:
                raise MavParamError(f"строка {lineno}: ожидается «ИМЯ,ЗНАЧЕНИЕ»")
            name, val = parts
        name = name.strip()
        val = val.split("#", 1)[0].strip()
        if not name:
            raise MavParamError(f"строка {lineno}: пустое имя параметра")
        try:
            params[name] = float(val)
        except ValueError as e:
            raise MavParamError(
                f"строка {lineno}: значение «{val}» параметра {name} — не число") from e
    return params


def diff_params(current: dict[str, float],
                target: dict[str, float]) -> list[dict]:
    """Список изменённых параметров: [{name, current, target}]."""
    out: list[dict] = []
    for name in sorted(target.keys()):
        tv = float(target[name])
        cv = current.get(name)
        if cv is None:
            out.append({"name": name, "current": None, "target": tv})
        elif not _values_equal(float(cv), tv):
            out.append({"name": name, "current": float(cv), "target": tv})
    return out
