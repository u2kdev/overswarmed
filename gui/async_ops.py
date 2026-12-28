"""
async_ops.py — выполнение блокирующих операций вне GUI-потока.

run_async(fn, on_done, on_error, on_finally) запускает fn в фоновом потоке
и доставляет результат в поток GUI через Qt-сигналы (Relay живёт в GUI-потоке,
поэтому вызов слотов из рабочего потока ставится в очередь событий Qt).
"""

from __future__ import annotations

import threading
import traceback
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, Signal, Slot

_ACTIVE: set["_Relay"] = set()


class _Relay(QObject):
    ok = Signal(object)
    err = Signal(str)

    def __init__(self, on_done: Optional[Callable[[Any], None]],
                 on_error: Optional[Callable[[str], None]],
                 on_finally: Optional[Callable[[], None]]):
        super().__init__()
        self._on_done = on_done
        self._on_error = on_error
        self._on_finally = on_finally
        self.ok.connect(self._deliver_ok)
        self.err.connect(self._deliver_err)

    @Slot(object)
    def _deliver_ok(self, value: Any):
        try:
            if self._on_done is not None:
                self._on_done(value)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        finally:
            self._finish()

    @Slot(str)
    def _deliver_err(self, msg: str):
        try:
            if self._on_error is not None:
                self._on_error(msg)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        finally:
            self._finish()

    def _finish(self):
        try:
            if self._on_finally is not None:
                self._on_finally()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        _ACTIVE.discard(self)
        self.deleteLater()


def run_async(fn: Callable[[], Any],
              on_done: Optional[Callable[[Any], None]] = None,
              on_error: Optional[Callable[[str], None]] = None,
              on_finally: Optional[Callable[[], None]] = None) -> None:
    """Запускает fn() в фоне; колбэки вызываются в GUI-потоке."""
    relay = _Relay(on_done, on_error, on_finally)
    _ACTIVE.add(relay)

    def worker():
        try:
            result = fn()
        except Exception as e:  # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            try:
                relay.err.emit(msg)
            except RuntimeError:
                _ACTIVE.discard(relay)
        else:
            try:
                relay.ok.emit(result)
            except RuntimeError:
                _ACTIVE.discard(relay)

    threading.Thread(target=worker, daemon=True, name="gui-async").start()
