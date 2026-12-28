"""
automation.py — арбитр автоматических сценариев (миссия / поток / поведение).

В каждый момент активен не более одного сценария. Запуск нового сценария
отменяет предыдущий: раннеры проверяют `arbiter.is_owner(self)` (или
`should_stop(self)`) перед каждой отправкой команды и больше не шлют `goto`.

Failsafe, E-STOP и ручные команды сначала вызывают `abort()`, затем
отправляют своё действие (LOITER / RTL / LAND). После срабатывания failsafe
автоматика не возобновляется — нужен явный перезапуск оператором.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional


class AutomationArbiter:
    """Единственный владелец автоматики. Потокобезопасен."""

    def __init__(self, on_event: Optional[Callable[[str, dict], None]] = None):
        self.on_event = on_event
        self._lock = threading.RLock()
        self._kind: Optional[str] = None
        self._runner: Any = None
        self._since: float = 0.0

    # ---------- состояние ----------

    @property
    def kind(self) -> Optional[str]:
        with self._lock:
            return self._kind

    @property
    def runner(self) -> Any:
        with self._lock:
            return self._runner

    @property
    def active(self) -> bool:
        with self._lock:
            return self._runner is not None

    def is_owner(self, runner: Any) -> bool:
        with self._lock:
            return self._runner is runner

    def should_stop(self, runner: Any) -> bool:
        """Должен ли раннер прекратить слать команды."""
        with self._lock:
            return self._runner is not runner

    # ---------- управление ----------

    def claim(self, kind: str, runner: Any) -> None:
        """Назначает runner владельцем, отменив предыдущий сценарий."""
        with self._lock:
            prev = self._runner
            prev_kind = self._kind
        if prev is not None and prev is not runner:
            self._emit("abort", reason="preempt", kind=prev_kind)
            self._stop_runner(prev, wait=0.4)
        with self._lock:
            self._kind = kind
            self._runner = runner
            self._since = time.time()
        self._emit("start", kind=kind)

    def release(self, runner: Any) -> None:
        """Освобождает арбитра, если владелец — runner."""
        with self._lock:
            if self._runner is runner:
                self._runner = None
                self._kind = None

    def abort(self, reason: str = "abort", wait: float = 0.3) -> bool:
        """Отменяет активный сценарий. Возвращает True, если что-то отменено."""
        with self._lock:
            runner = self._runner
            kind = self._kind
            self._runner = None
            self._kind = None
        if runner is None:
            return False
        self._emit("abort", reason=reason, kind=kind)
        self._stop_runner(runner, wait=wait)
        return True

    def _stop_runner(self, runner: Any, wait: float = 0.3):
        try:
            stopper = getattr(runner, "stop", None)
            if callable(stopper):
                stopper()
        except Exception:
            pass
        try:
            waiter = getattr(runner, "wait", None)
            if callable(waiter) and wait > 0:
                waiter(timeout=wait)
        except Exception:
            pass

    def _emit(self, event: str, **payload):
        if self.on_event:
            try:
                self.on_event(event, payload)
            except Exception:
                pass
