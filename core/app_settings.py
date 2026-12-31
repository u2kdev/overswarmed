"""
app_settings.py — пользовательские настройки приложения (config/app.yaml).

Это личные предпочтения оператора (стартовая вкладка, подсказки, легенда
карты, автоподключение, автозапись), они не относятся к безопасности и
конфигурации дронов — те живут в swarm.yaml (core/config_store.py).

Файл создаётся при первом сохранении настроек из GUI. Отсутствие файла или
ошибка чтения не считаются фатальными: подставляются значения по умолчанию.
"""

from __future__ import annotations

import copy
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_APP_SETTINGS_PATH = ROOT / "config" / "app.yaml"

TAB_IDS = ("map", "mission", "drone", "flow")
TAB_LABELS = {
    "map": "Центр",
    "mission": "Миссия",
    "drone": "Дроны",
    "flow": "Поток",
}
_TAB_ALIASES = {v.lower(): k for k, v in TAB_LABELS.items()}

APP_DEFAULTS: dict[str, dict[str, Any]] = {
    "ui": {
        "start_tab": "map",
        "show_hints": True,
        "toasts": True,
        "confirm_exit": True,
    },
    "map": {
        "show_legend": True,
        "show_trails": True,
        "auto_fit": True,
    },
    "connection": {
        "autoconnect": False,
        "auto_record": True,
    },
}

_HEADER = "# overswarmed — пользовательские настройки приложения (создаётся автоматически)\n"
_BOOL_KEYS = {
    "show_hints", "toasts", "confirm_exit",
    "show_legend", "show_trails", "auto_fit",
    "autoconnect", "auto_record",
}


def app_defaults() -> dict:
    """Копия значений по умолчанию."""
    return copy.deepcopy(APP_DEFAULTS)


def _as_bool(v: Any, default: bool) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "да", "on", "вкл"):
            return True
        if s in ("0", "false", "no", "нет", "off", "выкл", ""):
            return False
    return bool(default)


def normalize_app_settings(raw: Optional[dict]) -> dict:
    """Подставляет умолчания и приводит типы. Никогда не бросает исключений."""
    raw = raw if isinstance(raw, dict) else {}
    out = app_defaults()

    for section, defaults in APP_DEFAULTS.items():
        src = raw.get(section)
        src = src if isinstance(src, dict) else {}
        for key, dv in defaults.items():
            v = src.get(key, dv)
            if key in _BOOL_KEYS:
                out[section][key] = _as_bool(v, bool(dv))
            elif key == "start_tab":
                s = str(v or "").strip().lower()
                s = _TAB_ALIASES.get(s, s)
                out[section][key] = s if s in TAB_IDS else dv
            else:
                out[section][key] = v if v is not None else dv
    return out


def load_app_settings(path: str | Path | None = None) -> dict:
    """Читает config/app.yaml. При любой ошибке возвращает умолчания."""
    p = Path(path) if path is not None else DEFAULT_APP_SETTINGS_PATH
    try:
        if not p.exists():
            return app_defaults()
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
        return normalize_app_settings(raw if isinstance(raw, dict) else {})
    except Exception:  # noqa: BLE001
        return app_defaults()


def save_app_settings(settings: dict, path: str | Path | None = None) -> Path:
    """Атомарно сохраняет настройки (temp + os.replace). Возвращает путь."""
    p = Path(path) if path is not None else DEFAULT_APP_SETTINGS_PATH
    data = normalize_app_settings(settings)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)
    text = _HEADER + body
    fd, tmp = tempfile.mkstemp(prefix=".app_", suffix=".yaml", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return p
