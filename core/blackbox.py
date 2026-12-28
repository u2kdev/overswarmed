"""
blackbox.py — журналы сессии: телеметрия (1 Гц) и события в JSONL.

На сессию создаётся каталог logs/session_YYYYmmdd_HHMMSS/:
  telemetry.jsonl — снимки телеметрии всех дронов раз в секунду;
  events.jsonl    — команды, подтверждения, failsafe, переходы сценариев, ошибки.

Ротация: хранятся последние `keep` (по умолчанию 50) сессий.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

TELEMETRY_FIELDS = (
    "connected", "armed", "flight_mode", "lat", "lon", "alt_m", "altitude_amsl_m",
    "heading_deg", "groundspeed_mps", "battery_remaining", "battery_v",
    "battery_current_a", "gps_fix_type", "satellites", "roll_deg", "pitch_deg",
    "ekf_ok", "mission_current_seq", "rc_rssi", "radio_rssi", "home_valid",
)


class TelemetryLogger:
    """Пишет телеметрию и события сессии в JSONL. Потокобезопасен."""

    def __init__(self, swarm: Any = None, root: str | Path = "logs",
                 enabled: bool = True, period: float = 1.0, keep: int = 50):
        self.swarm = swarm
        self.root = Path(root)
        self.period = max(0.1, float(period))
        self.keep = int(keep)

        self._lock = threading.RLock()
        self._active = False
        self._enabled_default = bool(enabled)
        self.session_dir: Optional[Path] = None
        self._telemetry_f = None
        self._events_f = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._pending_events: list[dict] = []
        self._tick_count = 0

    # ---------- состояние ----------

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._active

    def set_swarm(self, swarm: Any):
        with self._lock:
            self.swarm = swarm

    # ---------- сессия ----------

    def _make_session_dir(self) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = self.root / f"session_{stamp}"
        d = base
        n = 2
        while d.exists():
            d = Path(str(base) + f"_{n}")
            n += 1
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _rotate(self):
        try:
            sessions = sorted([p for p in self.root.glob("session_*") if p.is_dir()],
                              key=lambda p: (p.name, p.stat().st_mtime))
            if self.session_dir is not None and self.session_dir in sessions:
                sessions.remove(self.session_dir)
            while len(sessions) >= self.keep:
                old = sessions.pop(0)
                shutil.rmtree(old, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass

    def start(self, swarm: Any = None) -> Optional[Path]:
        """Начинает новую сессию записи. Возвращает каталог сессии."""
        with self._lock:
            if swarm is not None:
                self.swarm = swarm
            if self._active:
                return self.session_dir
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                d = self._make_session_dir()
                self.session_dir = d
                self._telemetry_f = open(d / "telemetry.jsonl", "a", encoding="utf-8")
                self._events_f = open(d / "events.jsonl", "a", encoding="utf-8")
            except OSError:
                self.session_dir = None
                self._telemetry_f = None
                self._events_f = None
                self._active = False
                return None
            self._active = True
            self._stop.clear()
            self._tick_count = 0
            t = threading.Thread(target=self._loop, daemon=True, name="telemetry-logger")
            self._thread = t
            pending, self._pending_events = self._pending_events, []
            f_ev = self._events_f
        self._rotate()
        t.start()
        for ev in pending:
            self._write_event(ev)
        self.log_event("session_start", text=f"Запись начата: {self.session_dir}")
        _ = f_ev
        return self.session_dir

    def stop(self):
        """Останавливает запись (сессия остаётся на диске)."""
        with self._lock:
            if not self._active:
                return
            self._active = False
            self._stop.set()
            t, self._thread = self._thread, None
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._write_event({"t": time.time(), "kind": "session_stop",
                           "text": "Запись остановлена"})
        with self._lock:
            for f in (self._telemetry_f, self._events_f):
                if f is not None:
                    try:
                        f.flush()
                        f.close()
                    except OSError:
                        pass
            self._telemetry_f = None
            self._events_f = None

    close = stop

    def toggle(self) -> bool:
        if self.active:
            self.stop()
        else:
            self.start()
        return self.active

    # ---------- запись ----------

    def _loop(self):
        while not self._stop.is_set():
            self._tick_count += 1
            try:
                self._write_telemetry_snapshot()
            except Exception:  # noqa: BLE001
                pass
            self._stop.wait(self.period)

    def _write_telemetry_snapshot(self):
        swarm = self.swarm
        if swarm is None:
            return
        states = swarm.all_states()
        drones = {}
        for name, st in states.items():
            row = {k: st.get(k) for k in TELEMETRY_FIELDS if k in st}
            drones[name] = row
        line = {"t": round(time.time(), 3), "drones": drones}
        with self._lock:
            f = self._telemetry_f
            if self._active and f is not None:
                try:
                    f.write(json.dumps(line, ensure_ascii=False) + "\n")
                    if self._tick_count % 5 == 0:
                        f.flush()
                except OSError:
                    pass

    def _write_event(self, ev: dict):
        with self._lock:
            if not self._active:
                self._pending_events.append(ev)
                if len(self._pending_events) > 500:
                    del self._pending_events[:-500]
                return
            f = self._events_f
            if f is None:
                return
            try:
                f.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")
                f.flush()
            except OSError:
                pass

    def log_event(self, kind: str, text: str = "", **fields):
        """Пишет событие в events.jsonl (и копит в буфере, если запись выключена)."""
        ev = {"t": round(time.time(), 3), "kind": str(kind), "text": str(text)}
        ev.update(fields)
        self._write_event(ev)

    # ---------- чтение ----------

    @staticmethod
    def list_sessions(root: str | Path = "logs") -> list[dict]:
        """Список сессий (новые первыми): [{name, path, events, telemetry, mtime}]."""
        r = Path(root)
        out: list[dict] = []
        if not r.is_dir():
            return out
        for p in sorted(r.glob("session_*"), reverse=True):
            if not p.is_dir():
                continue
            ev_f = p / "events.jsonl"
            tm_f = p / "telemetry.jsonl"
            out.append({
                "name": p.name, "path": str(p),
                "events": sum(1 for _ in open(ev_f, encoding="utf-8")) if ev_f.is_file() else 0,
                "telemetry": sum(1 for _ in open(tm_f, encoding="utf-8")) if tm_f.is_file() else 0,
                "mtime": p.stat().st_mtime,
            })
        return out

    @staticmethod
    def read_events(path_or_session: str | Path, limit: int = 1000) -> list[dict]:
        """Читает events.jsonl (последние limit записей)."""
        p = Path(path_or_session)
        if p.is_dir():
            p = p / "events.jsonl"
        if not p.is_file():
            return []
        rows: list[dict] = []
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            return []
        return rows[-limit:] if limit else rows
