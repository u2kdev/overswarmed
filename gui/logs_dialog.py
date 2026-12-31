"""
logs_dialog.py — «Журналы сессий»: сводка сессий и экспорт событий.

Список сессий из logs/session_* (новые сверху): дата, число событий и
телеметрий. Для каждой сессии — «Открыть папку» и «Экспорт событий…»
(JSON или CSV). Экспорт не меняет исходные файлы сессии.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget, QFileDialog,
)

from core.blackbox import TelemetryLogger
from gui import theme as T
from gui import dialogs
from gui.dialogs import _BaseDialog
from gui.widgets import make_button

ROOT = Path(__file__).resolve().parent.parent
LOGS_DIR = ROOT / "logs"
MAX_ROWS = 30


def _fmt_time(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%d.%m.%Y %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return "—"


def export_events(session: str | Path, dest: str | Path) -> int:
    """Экспортирует events.jsonl сессии в JSON или CSV (по расширению dest).

    Возвращает число выгруженных событий.
    """
    events = TelemetryLogger.read_events(session, limit=0)
    dest_p = Path(dest)
    dest_p.parent.mkdir(parents=True, exist_ok=True)
    if dest_p.suffix.lower() == ".csv":
        extra_keys: list[str] = []
        for ev in events:
            for k in ev.keys():
                if k not in ("t", "kind", "text") and k not in extra_keys:
                    extra_keys.append(k)
        with open(dest_p, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time", "unix_time", "kind", "text", *extra_keys])
            for ev in events:
                row = [
                    _fmt_time(ev.get("t", 0)),
                    ev.get("t", ""),
                    ev.get("kind", ""),
                    ev.get("text", ""),
                ]
                for k in extra_keys:
                    v = ev.get(k, "")
                    row.append(json.dumps(v, ensure_ascii=False)
                               if isinstance(v, (dict, list)) else v)
                w.writerow(row)
    else:
        dest_p.write_text(json.dumps(events, ensure_ascii=False, indent=2),
                          encoding="utf-8")
    return len(events)


class LogsDialog(_BaseDialog):
    """Модальный диалог «Журналы сессий» с экспортом событий."""

    def __init__(self, parent=None, logs_dir: Optional[Path] = None):
        super().__init__(parent, "Журналы сессий", width=620, accent=T.ACCENT)
        self.logs_dir = Path(logs_dir) if logs_dir is not None else LOGS_DIR
        self.set_text(
            "Сводка сессий записи телеметрии и событий. "
            "Файлы лежат в <b>logs/session_*</b>; экспорт сохраняет события "
            "выбранной сессии в JSON или CSV.")

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFixedHeight(400)
        self.scroll.setStyleSheet(
            f"QScrollArea {{ background: transparent; border: none; }}"
            f" QScrollBar:vertical {{ width: 8px; background: transparent; }}"
            f" QScrollBar::handle:vertical {{ background: {T.BORDER_STRONG};"
            f" border-radius: 4px; min-height: 24px; }}")
        self.content = QWidget()
        self.content.setObjectName("Transparent")
        self.rows = QVBoxLayout(self.content)
        self.rows.setContentsMargins(0, 0, 6, 0)
        self.rows.setSpacing(6)
        self.scroll.setWidget(self.content)
        self.extra.addWidget(self.scroll)

        self.summary = QLabel("")
        self.summary.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        self.extra.addWidget(self.summary)

        btn_refresh = make_button("Обновить", icon="refresh", kind="secondary")
        btn_refresh.clicked.connect(self.reload)
        btn_close = make_button("Закрыть", kind="primary")
        btn_close.clicked.connect(self.accept)
        btn_close.setDefault(True)
        self.footer.addWidget(btn_refresh)
        self.footer.addWidget(btn_close)

        self.reload()

    # ---------- список ----------

    def _clear(self):
        while self.rows.count():
            item = self.rows.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def reload(self):
        self._clear()
        sessions = TelemetryLogger.list_sessions(self.logs_dir)[:MAX_ROWS]
        if not sessions:
            hint = QLabel(
                "Сессий пока нет.\n\nВключите запись кнопкой «Запись» в верхней "
                "панели или настройкой «Автозапись при подключении» "
                "(Файл → Настройки приложения).")
            hint.setWordWrap(True)
            hint.setStyleSheet(
                f"color: {T.TEXT_3}; font-size: 12px; background: transparent;"
                " padding: 18px 4px;")
            self.rows.addWidget(hint)
        for s in sessions:
            self.rows.addWidget(self._session_card(s))
        self.rows.addStretch(1)
        total_ev = sum(int(s.get("events", 0)) for s in sessions)
        self.summary.setText(
            f"Сессий: {len(sessions)} (показаны последние {MAX_ROWS}) · "
            f"событий: {total_ev} · папка: {self.logs_dir}")

    def _session_card(self, s: dict) -> QFrame:
        card = QFrame()
        card.setObjectName("LogSessionCard")
        card.setStyleSheet(
            f"QFrame#LogSessionCard {{ background: {T.BG_2};"
            f" border: 1px solid {T.BORDER}; border-radius: 8px; }}")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(8)

        col = QVBoxLayout()
        col.setSpacing(2)
        title = QLabel(str(s.get("name", "")))
        title.setStyleSheet(
            f"color: {T.TEXT_1}; font-size: 12px; font-weight: 600;"
            " background: transparent;")
        col.addWidget(title)
        meta = QLabel(
            f"{_fmt_time(s.get('mtime', 0))} · событий: {s.get('events', 0)} · "
            f"телеметрия: {s.get('telemetry', 0)} строк")
        meta.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        col.addWidget(meta)
        lay.addLayout(col, 1)

        btn_open = make_button("Папка", icon="folder", kind="secondary", small=True,
                               tooltip="Открыть папку сессии в проводнике")
        btn_open.clicked.connect(
            lambda _c=False, p=str(s.get("path", "")):
            QDesktopServices.openUrl(QUrl.fromLocalFile(p)))
        btn_export = make_button("Экспорт…", icon="download", kind="secondary",
                                 small=True,
                                 tooltip="Экспортировать события сессии в JSON или CSV")
        btn_export.clicked.connect(lambda _c=False, sess=s: self._export(sess))
        lay.addWidget(btn_open)
        lay.addWidget(btn_export)
        return card

    # ---------- экспорт ----------

    def _export(self, session: dict):
        default = Path(session.get("path", str(self.logs_dir))) / (
            f"{session.get('name', 'session')}_events.json")
        path, _ = QFileDialog.getSaveFileName(
            self, "Экспорт событий", str(default),
            "JSON (*.json);;CSV (*.csv)")
        if not path:
            return
        if not Path(path).suffix:
            path += ".json"
        try:
            n = export_events(session.get("path", ""), path)
        except Exception as e:  # noqa: BLE001
            dialogs.show_error(self, "Экспорт событий",
                               "Не удалось сохранить файл", str(e))
            return
        dialogs.show_info(self, "Экспорт событий",
                          f"Событий выгружено: {n}", str(path))


def make_logs_dialog(parent, logs_dir: Optional[Path] = None) -> LogsDialog:
    return LogsDialog(parent, logs_dir=logs_dir)


def show_logs(parent, logs_dir: Optional[Path] = None):
    dlg = make_logs_dialog(parent, logs_dir)
    dlg.exec()
    return dlg
