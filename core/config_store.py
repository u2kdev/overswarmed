"""
config_store.py — загрузка, валидация и атомарное сохранение swarm.yaml.

Схема расширена секциями station / defaults / safety и полями дрона
(role, home, home_alt_m, home_label). Все новые поля необязательны —
при загрузке подставляются значения по умолчанию.

Сохранение атомарное (temp + os.replace) и сохраняет шапку-комментарий
исходного файла (ведущие строки # и пустые до первого ключа) дословно.
"""

from __future__ import annotations

import copy
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Optional

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config" / "swarm.yaml"

FAILSAFE_ACTIONS = ("loiter", "rtl", "land")
ROLES = ("leader", "follower")
FORMATIONS = ("line", "wedge", "circle", "column", "grid")
TILE_PROVIDERS = ("Esri — спутник", "Google — спутник", "Google — гибрид", "OSM — карта")

DEFAULTS: dict[str, Any] = {
    "station": {
        "home_lat": 50.0,
        "home_lon": 30.0,
        "tile_provider": "Esri — спутник",
    },
    "defaults": {
        "takeoff_altitude_m": 10.0,
        "cruise_speed_mps": 3.0,
        "formation": "wedge",
        "spacing_m": 3.0,
        "rtl_altitude_m": 25.0,
    },
    "safety": {
        "require_confirm": True,
        "battery_warn_pct": 30.0,
        "battery_critical_pct": 20.0,
        "failsafe_action": "rtl",
        "emergency_action": "loiter",
        "link_lost_grace_s": 2.0,
        "gps_loss_grace_s": 3.0,
        "gps_min_sats": 6,
        "geofence_enabled": False,
        "geofence_radius_m": 300.0,
    },
}


class ConfigError(Exception):
    """Ошибка чтения/валидации конфигурации (текст — для оператора)."""


_ENDPOINT_RE = re.compile(r"^(tcp|udpin|udpout|udp):([^:\s]+):(\d+)$", re.I)
_SERIAL_RE = re.compile(r"^(COM\d+|/dev/[A-Za-z0-9_./-]+):(\d+)$", re.I)


def parse_endpoint(connection: str) -> dict:
    """Разбирает строку подключения. Бросает ConfigError при ошибке.

    Возвращает {"scheme": tcp|udpin|udpout|udp|serial, "raw": ...,
    "host": ..., "port": ..., "baud": ...}.
    """
    c = str(connection or "").strip()
    m = _ENDPOINT_RE.match(c)
    if m:
        scheme = m.group(1).lower()
        port = int(m.group(3))
        if not (1 <= port <= 65535):
            raise ConfigError(f"Некорректный порт в строке подключения «{c}»")
        return {"scheme": scheme, "raw": c, "host": m.group(2), "port": port, "baud": None}
    m = _SERIAL_RE.match(c)
    if m:
        baud = int(m.group(2))
        if baud < 1200 or baud > 4_000_000:
            raise ConfigError(f"Некорректная скорость порта в «{c}»")
        return {"scheme": "serial", "raw": c, "host": m.group(1), "port": None, "baud": baud}
    raise ConfigError(
        f"Строка подключения «{c}» не распознана. Ожидается tcp:host:port, "
        "udpin:host:port, udpout:host:port, udp:host:port или COMx:baud.")


def is_serial_endpoint(connection: str) -> bool:
    try:
        return parse_endpoint(connection)["scheme"] == "serial"
    except ConfigError:
        return False


def format_endpoint(scheme: str, host: str = "", port: Any = None, baud: Any = None) -> str:
    """Собирает строку подключения из полей формы настройки."""
    scheme = (scheme or "tcp").lower()
    if scheme == "serial":
        return f"{str(host).strip()}:{int(baud or 57600)}"
    if scheme == "udp":
        scheme = "udpin"
    return f"{scheme}:{str(host).strip()}:{int(port or 0)}"


def default_config() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    cfg["drones"] = []
    return cfg


def _num(v: Any, default: float) -> float:
    if v is None or v == "":
        return float(default)
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def normalize_config(raw: Optional[dict]) -> dict:
    """Подставляет умолчания и приводит типы. Не валидирует."""
    raw = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    cfg = default_config()

    st = raw.get("station") if isinstance(raw.get("station"), dict) else {}
    for k, dv in DEFAULTS["station"].items():
        v = st.get(k, dv)
        cfg["station"][k] = _num(v, dv) if isinstance(dv, (int, float)) else (str(v) if v else dv)

    df = raw.get("defaults") if isinstance(raw.get("defaults"), dict) else {}
    for k, dv in DEFAULTS["defaults"].items():
        v = df.get(k, dv)
        if isinstance(dv, (int, float)) and k != "formation":
            cfg["defaults"][k] = _num(v, dv)
        else:
            cfg["defaults"][k] = str(v) if v not in (None, "") else dv

    sf = raw.get("safety") if isinstance(raw.get("safety"), dict) else {}
    for k, dv in DEFAULTS["safety"].items():
        v = sf.get(k, dv)
        if k in ("require_confirm", "geofence_enabled"):
            if isinstance(v, str):
                cfg["safety"][k] = v.strip().lower() in ("1", "true", "yes", "да", "on")
            else:
                cfg["safety"][k] = bool(v)
        elif k in ("failsafe_action", "emergency_action"):
            cfg["safety"][k] = str(v).strip().lower() if v else dv
        elif k == "gps_min_sats":
            try:
                cfg["safety"][k] = int(float(v))
            except (TypeError, ValueError):
                cfg["safety"][k] = int(dv)
        else:
            cfg["safety"][k] = _num(v, dv)

    drones_raw = raw.get("drones") if isinstance(raw.get("drones"), list) else []
    drones: list[dict] = []
    leader_assigned = False
    for i, d in enumerate(drones_raw):
        if not isinstance(d, dict):
            continue
        dn = {
            "name": str(d.get("name", f"drone{i + 1}")).strip(),
            "sysid": d.get("sysid", i + 1),
            "connection": str(d.get("connection", "")).strip(),
        }
        role = str(d.get("role", "") or "").strip().lower()
        if role not in ROLES:
            if not leader_assigned and (d.get("role") in (None, "")):
                role = "leader"
            elif d.get("role") in (None, ""):
                role = "follower"
            else:
                role = role or "follower"
        if role == "leader":
            if leader_assigned:
                role = "follower"
            else:
                leader_assigned = True
        dn["role"] = role
        home = d.get("home")
        if isinstance(home, (list, tuple)) and len(home) >= 2:
            try:
                dn["home"] = [float(home[0]), float(home[1])]
            except (TypeError, ValueError):
                dn["home"] = None
        else:
            dn["home"] = None
        ha = d.get("home_alt_m")
        dn["home_alt_m"] = None if ha in (None, "") else _num(ha, 0.0)
        dn["home_label"] = str(d.get("home_label", "") or "")
        try:
            dn["sysid"] = int(dn["sysid"])
        except (TypeError, ValueError):
            pass
        drones.append(dn)
    if drones and not any(d.get("role") == "leader" for d in drones):
        drones[0]["role"] = "leader"
    cfg["drones"] = drones
    return cfg


def validate_config(cfg: dict) -> list[str]:
    """Возвращает список понятных ошибок (пусто = конфиг корректен)."""
    errors: list[str] = []
    if not isinstance(cfg, dict):
        return ["Конфигурация должна быть словарём YAML"]

    st = cfg.get("station", {})
    lat, lon = st.get("home_lat", 0.0), st.get("home_lon", 0.0)
    if not (-90.0 <= lat <= 90.0):
        errors.append("Станция: широта HOME должна быть в диапазоне −90…90°")
    if not (-180.0 <= lon <= 180.0):
        errors.append("Станция: долгота HOME должна быть в диапазоне −180…180°")
    if str(st.get("tile_provider", "")) not in TILE_PROVIDERS:
        errors.append("Станция: неизвестный провайдер тайлов (доступны: "
                      + ", ".join(TILE_PROVIDERS) + ")")

    df = cfg.get("defaults", {})
    if not (1.0 <= df.get("takeoff_altitude_m", 0) <= 500.0):
        errors.append("Параметры: высота взлёта должна быть в диапазоне 1…500 м")
    if not (0.5 <= df.get("cruise_speed_mps", 0) <= 50.0):
        errors.append("Параметры: крейсерская скорость должна быть в диапазоне 0.5…50 м/с")
    if str(df.get("formation", "")) not in FORMATIONS:
        errors.append("Параметры: неизвестная формация (доступны: " + ", ".join(FORMATIONS) + ")")
    if not (0.5 <= df.get("spacing_m", 0) <= 100.0):
        errors.append("Параметры: дистанция в строю должна быть в диапазоне 0.5…100 м")
    if not (1.0 <= df.get("rtl_altitude_m", 0) <= 500.0):
        errors.append("Параметры: высота RTL должна быть в диапазоне 1…500 м")

    sf = cfg.get("safety", {})
    warn = sf.get("battery_warn_pct", 30.0)
    crit = sf.get("battery_critical_pct", 20.0)
    if not (0.0 <= crit < warn <= 100.0):
        errors.append("Безопасность: критический заряд должен быть меньше предупреждающего "
                      "(0…100%)")
    if sf.get("failsafe_action") not in FAILSAFE_ACTIONS:
        errors.append("Безопасность: действие failsafe должно быть loiter, rtl или land")
    if sf.get("emergency_action") not in FAILSAFE_ACTIONS:
        errors.append("Безопасность: действие E-STOP должно быть loiter, rtl или land")
    if not (0.0 <= sf.get("link_lost_grace_s", 0) <= 120.0):
        errors.append("Безопасность: пауза потери связи должна быть 0…120 с")
    if not (0.0 <= sf.get("gps_loss_grace_s", 0) <= 120.0):
        errors.append("Безопасность: пауза потери GPS должна быть 0…120 с")
    if not (3 <= int(sf.get("gps_min_sats", 6)) <= 50):
        errors.append("Безопасность: минимум спутников должен быть 3…50")
    if not (10.0 <= sf.get("geofence_radius_m", 300.0) <= 100_000.0):
        errors.append("Безопасность: радиус геозоны должен быть 10…100000 м")

    drones = cfg.get("drones", [])
    if not isinstance(drones, list):
        errors.append("Дроны: раздел drones должен быть списком")
        drones = []
    names: set[str] = set()
    sysids: set[int] = set()
    leaders = 0
    for i, d in enumerate(drones):
        label = f"Дрон №{i + 1}"
        name = str(d.get("name", "") or "").strip()
        if not name:
            errors.append(f"{label}: не задано имя")
        elif not re.match(r"^[A-Za-zА-Яа-яЁё0-9_\- ]+$", name):
            errors.append(f"{label}: имя «{name}» содержит недопустимые символы")
        elif name in names:
            errors.append(f"Дрон «{name}»: имя встречается дважды")
        names.add(name or label)
        sysid = d.get("sysid")
        if not isinstance(sysid, int) or isinstance(sysid, bool) or not (1 <= sysid <= 255):
            errors.append(f"Дрон «{name or label}»: sysid должен быть целым числом 1…255")
        elif sysid in sysids:
            errors.append(f"Дрон «{name or label}»: sysid {sysid} уже занят")
        else:
            sysids.add(sysid)
        try:
            ep = parse_endpoint(str(d.get("connection", "")))
            if ep["scheme"] in ("tcp", "udpin", "udpout", "udp") and not ep["host"]:
                raise ConfigError("нет адреса")
        except ConfigError as e:
            errors.append(f"Дрон «{name or label}»: {e}")
        if d.get("role") not in ROLES:
            errors.append(f"Дрон «{name or label}»: роль должна быть leader или follower")
        elif d.get("role") == "leader":
            leaders += 1
        home = d.get("home")
        if home is not None:
            if (not isinstance(home, (list, tuple)) or len(home) != 2
                    or not (-90 <= float(home[0]) <= 90) or not (-180 <= float(home[1]) <= 180)):
                errors.append(f"Дрон «{name or label}»: базовая локация должна быть [широта, долгота]")
        ha = d.get("home_alt_m")
        if ha is not None and not (-500.0 <= float(ha) <= 9000.0):
            errors.append(f"Дрон «{name or label}»: высота базы должна быть в диапазоне −500…9000 м")
    if leaders > 1:
        errors.append("Дроны: лидер (role: leader) может быть только один")
    return errors


def load_config(path: str | Path | None = None) -> dict:
    """Читает YAML, подставляет умолчания и валидирует. Бросает ConfigError."""
    p = Path(path) if path else DEFAULT_CONFIG_PATH
    if not p.is_file():
        raise ConfigError(f"Файл конфигурации не найден: {p}")
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"Ошибка синтаксиса YAML: {e}") from e
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError("Корень файла конфигурации должен быть словарём")
    cfg = normalize_config(raw)
    errs = validate_config(cfg)
    if errs:
        raise ConfigError("Конфигурация содержит ошибки:\n• " + "\n• ".join(errs))
    return cfg


def read_header(path: str | Path) -> str:
    """Шапка файла: ведущие пустые строки и комментарии # до первого ключа."""
    p = Path(path)
    if not p.is_file():
        return ""
    lines: list[str] = []
    for line in p.read_text(encoding="utf-8").splitlines(keepends=True):
        st = line.strip()
        if st == "" or st.startswith("#"):
            lines.append(line)
        else:
            break
    return "".join(lines)


def config_to_yaml(cfg: dict, header: str = "") -> str:
    """Сериализует конфиг в YAML с шапкой-комментарием."""
    data = {
        "station": {
            "home_lat": float(cfg["station"]["home_lat"]),
            "home_lon": float(cfg["station"]["home_lon"]),
            "tile_provider": str(cfg["station"]["tile_provider"]),
        },
        "defaults": {
            "takeoff_altitude_m": float(cfg["defaults"]["takeoff_altitude_m"]),
            "cruise_speed_mps": float(cfg["defaults"]["cruise_speed_mps"]),
            "formation": str(cfg["defaults"]["formation"]),
            "spacing_m": float(cfg["defaults"]["spacing_m"]),
            "rtl_altitude_m": float(cfg["defaults"]["rtl_altitude_m"]),
        },
        "safety": dict(cfg["safety"]),
        "drones": [],
    }
    data["safety"]["require_confirm"] = bool(data["safety"]["require_confirm"])
    data["safety"]["gps_min_sats"] = int(data["safety"]["gps_min_sats"])
    for k in ("battery_warn_pct", "battery_critical_pct", "link_lost_grace_s",
              "gps_loss_grace_s", "geofence_radius_m"):
        data["safety"][k] = float(data["safety"][k])
    data["safety"]["geofence_enabled"] = bool(data["safety"]["geofence_enabled"])

    for d in cfg.get("drones", []):
        item: dict[str, Any] = {
            "name": str(d["name"]),
            "sysid": int(d["sysid"]),
            "connection": str(d["connection"]),
            "role": str(d.get("role", "follower")),
        }
        if d.get("home") is not None:
            item["home"] = [float(d["home"][0]), float(d["home"][1])]
        if d.get("home_alt_m") is not None:
            item["home_alt_m"] = float(d["home_alt_m"])
        if d.get("home_label"):
            item["home_label"] = str(d["home_label"])
        data["drones"].append(item)

    body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False,
                          default_flow_style=False, width=110)
    if header:
        if not header.endswith("\n"):
            header += "\n"
        if not header.endswith("\n\n"):
            header += "\n"
        return header + body
    return body


def save_config(path: str | Path, cfg: dict, keep_header: bool = True) -> None:
    """Атомарная запись конфига. Валидирует перед записью. Бросает ConfigError."""
    p = Path(path)
    errs = validate_config(cfg)
    if errs:
        raise ConfigError("Конфигурация содержит ошибки:\n• " + "\n• ".join(errs))
    header = read_header(p) if keep_header else ""
    text = config_to_yaml(cfg, header)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def save_config_text(cfg: dict, header: str = "") -> str:
    """Текст YAML без записи на диск (для предпросмотра/экспорта)."""
    return config_to_yaml(cfg, header)
