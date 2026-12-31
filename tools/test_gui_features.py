"""
test_gui_features.py — offscreen-проверки UX-прохода и возможностей этапа B
в GUI: привязки, квадрат, сохранение задания, инспектор приоритета,
распределение целей, профиль + сохранение конфигурации, запуск
миссии/потока (с заглушками исполнителей), новые узлы потока, журналы
сессий, справка/настройки/меню, отсутствие QCheckBox.

Запуск:
    python tools/test_gui_features.py
"""

from __future__ import annotations

import copy
import csv
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QLineEdit, QAbstractSpinBox,
)
from PySide6.QtCore import Qt

from gui import theme
from gui import help_dialog
from gui.logs_dialog import LogsDialog, export_events
from gui.settings_dialog import AppSettingsDialog
from gui.main_window import MainWindow
from gui.widgets import SelectChip
from core.mission import Mission
from core.flow_engine import create_graph, add_node
from core.config_store import load_config


# ---------- заглушки ----------

class FakeState:
    def __init__(self, lat, lon, battery):
        self._s = {"lat": lat, "lon": lon, "battery_remaining": battery,
                   "gps_fix_type": 3}

    def snapshot(self):
        return dict(self._s)


class FakeLink:
    def __init__(self, name, lat, lon, battery):
        self.name = name
        self.state = FakeState(lat, lon, battery)


class FakeSwarm:
    def __init__(self, links):
        self.links = links

    def connected_drones(self):
        return list(self.links)


class DummyRunner:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.running = False
        self.started = False

    def start(self):
        self.started = True
        self.running = True

    def stop(self):
        self.running = False


def _layout_children(layout, cls) -> list:
    """Виджеты класса cls внутри виджетов, добавленных в layout (Field и т.п.)."""
    out = []
    for i in range(layout.count()):
        w = layout.itemAt(i).widget()
        if w is None:
            continue
        if isinstance(w, cls):
            out.append(w)
        out.extend(w.findChildren(cls))
    return out


def _menu_texts(win) -> list[str]:
    out = []
    for act in win.menu_bar.actions():
        m = act.menu()
        if m is None:
            continue
        for a in m.actions():
            t = a.text().replace("&", "")
            if t:
                out.append(t)
            sub = a.menu()
            if sub is not None:
                for sa in sub.actions():
                    st = sa.text().replace("&", "")
                    if st:
                        out.append(st)
    return out


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    theme.qapp_fonts(app)
    app.setStyleSheet(theme.stylesheet())

    win = MainWindow()
    win.show()
    try:
        # ---------- меню / справка / настройки ----------
        texts = _menu_texts(win)
        for need in ("Настройки приложения…", "Журналы сессий…",
                     "Как пользоваться станцией", "Горячие клавиши",
                     "О программе"):
            assert any(need in t for t in texts), (need, texts)
        assert callable(win.open_logs) and callable(win.open_settings)
        assert callable(win.open_help) and callable(win.open_shortcuts)
        print("меню: «Журналы сессий», настройки, справка связаны: OK")

        for maker, title in (
            (help_dialog.make_quick_start, "Как пользоваться станцией"),
            (help_dialog.make_shortcuts, "Горячие клавиши"),
            (help_dialog.make_about, "О программе"),
        ):
            dlg = maker(win)
            assert dlg.windowTitle() == title, (dlg.windowTitle(), title)
            assert not dlg.findChildren(QCheckBox)
            dlg.close()
            dlg.deleteLater()
        dlg_set = AppSettingsDialog(win, win.app_settings)
        assert dlg_set.values()["ui"]["start_tab"] in ("map", "mission", "drones", "flow")
        assert not dlg_set.findChildren(QCheckBox)
        dlg_set.close()
        dlg_set.deleteLater()
        print("справка и настройки приложения (диалоги + Graphite): OK")

        # ---------- вкладки ----------
        for i in range(4):
            win.tabs.set_current(i)
            assert win.tabs.current() == i
        win.tabs.set_current(0)
        print("переключение вкладок: OK")

        mp = win.mission_page
        mp.mission.waypoints.clear()
        mp.selected_id = None
        mp.rebuild_list()
        mp.sync_map()

        # ---------- точка, привязка чипами, приоритет ----------
        wp = mp.add_point_at(50.002, 30.002)
        mp._fill_inspector()
        assert mp.spin_priority.isEnabled() and mp.spin_priority.value() == 1.0
        chips = {c.text(): c for c in mp.insp.findChildren(SelectChip)}
        assert set(chips.keys()) == {"drone1", "drone2", "drone3"}, chips
        chips["drone2"].setChecked(True)
        assert wp.drones == ["drone2"], wp.drones
        assert "drone2" in mp.bind_hint.text()
        chips["drone2"].setChecked(False)
        assert wp.drones == []
        print("привязка точки чипами-пилюлями: OK")

        mp.spin_priority.setValue(7.0)
        assert wp.priority == 7.0, wp.priority
        idx_loiter = mp.combo_type.findData("LOITER")
        assert idx_loiter >= 0
        mp.combo_type.setCurrentIndex(idx_loiter)
        assert wp.type == "LOITER"
        mp._fill_inspector()
        assert not mp.spin_priority.isEnabled(), "приоритет только для WAYPOINT"
        mp.combo_type.setCurrentIndex(mp.combo_type.findData("WAYPOINT"))
        assert wp.type == "WAYPOINT"
        mp._fill_inspector()
        assert mp.spin_priority.isEnabled()
        print("инспектор: приоритет (1–10) и включение только для WAYPOINT: OK")

        # ---------- квадрат ----------
        mp.select(wp.id)
        n0 = len(mp.mission.waypoints)
        mp._add_square()
        sq = mp.mission.waypoints[n0:]
        assert len(sq) == 6, [w.type for w in sq]
        assert [w.type for w in sq] == ["TAKEOFF"] + ["WAYPOINT"] * 4 + ["RTL"]
        print("квадрат 40×40 м вокруг выбранной точки: OK")

        # ---------- сохранение / загрузка задания с приоритетом ----------
        with tempfile.TemporaryDirectory() as td:
            mpath = Path(td) / "mission.json"
            assert mp.save_to_file(mpath)
            loaded = Mission.load(mpath)
            assert len(loaded.waypoints) == len(mp.mission.waypoints)
            lw = [w for w in loaded.waypoints if w.id == wp.id][0]
            assert lw.priority == 7.0, lw.priority
            assert lw.drones == []
        print("сохранение задания с приоритетом и привязками: OK")

        # ---------- распределение целей (фейковый рой с батареями) ----------
        real_swarm = win.swarm
        mp.mission.waypoints.clear()
        mp.selected_id = None
        mp.rebuild_list()
        mp.sync_map()
        w_high = mp.mission.add(50.0004, 30.0, 10.0, name="Высокий",
                                priority=9.0)
        w_low = mp.mission.add(50.0002, 30.0, 10.0, name="Низкий", priority=1.0)
        w_east = mp.mission.add(50.0, 30.0022, 10.0, name="Восток", priority=1.0)
        mp.rebuild_list()
        fake = FakeSwarm([
            FakeLink("drone1", 50.0, 30.0, 100.0),
            FakeLink("drone2", 50.0, 30.0, 10.0),     # низкий заряд
            FakeLink("drone3", 50.0, 30.002, 90.0),
        ])
        win.swarm = fake
        try:
            mp._allocate_points()
        finally:
            win.swarm = real_swarm
        # приоритетная цель ушла не разряженному drone1; восточная — drone3;
        # drone2 с низким зарядом не получил ни одной цели
        assert w_high.drones == ["drone1"], w_high.drones
        assert w_east.drones == ["drone3"], w_east.drones
        assert w_low.drones == ["drone1"], w_low.drones
        print("распределение целей: приоритет + заряд + позиция: OK")

        # ---------- профиль: правка + сохранение во временный конфиг ----------
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "swarm.yaml"
            win.config_path = cfg_path
            sp = win.setup_page
            sp.draft = copy.deepcopy(win.cfg)
            sp.spin_takeoff.setValue(16.0)
            assert sp.save_and_apply(), sp.err_lbl.text()
            saved_cfg = load_config(cfg_path)
            assert abs(saved_cfg["defaults"]["takeoff_altitude_m"] - 16.0) < 1e-6
            assert sp.draft["defaults"]["takeoff_altitude_m"] == 16.0
        print("профиль: правка формы → сохранение конфигурации: OK")

        # ---------- запуск миссии: пусто / нет дронов / успешный путь ----------
        mp.mission.waypoints.clear()
        mp.rebuild_list()
        mp._run()
        assert mp.runner is None, "пустая миссия не должна запускаться"
        mp.add_point_at(50.001, 30.001)
        with patch.object(real_swarm, "connected_drones", return_value=[]):
            mp._run()
        assert mp.runner is None

        class FakeConnected:
            pass

        with patch.object(real_swarm, "connected_drones",
                          return_value=[FakeConnected()]), \
                patch.object(win, "confirm_action", return_value=True), \
                patch("gui.mission_page.RouteRunner", DummyRunner):
            mp._run()
            assert isinstance(mp.runner, DummyRunner), mp.runner
            assert mp.runner.started is True
            assert mp.runner.kwargs["execution"] == mp.seg_exec.value()
            assert mp.runner.kwargs["arbiter"] is win.arbiter
            assert mp.runner.kwargs["home_provider"] == mp.home_for_drone
            assert mp.runner.args[0] is real_swarm
            snap = mp.runner.args[1]
            assert snap is not mp.mission and len(snap.waypoints) == 1
            mp.runner = None
        mp._update_run_buttons()
        print("запуск миссии: защиты + передача аргументов RouteRunner: OK")

        # ---------- запуск потока: новые узлы, редакторы, успешный путь ----------
        fp = win.flow_page
        g = create_graph()
        n_wait = add_node(g, "wait")
        n_form = add_node(g, "formation")
        n_miss = add_node(g, "mission")
        fp.graph = g
        fp.canvas.set_graph(g)

        # wait: комбо условия + два спина
        fp._on_node_selected(n_wait["id"])
        cbs = _layout_children(fp.params_holder, QComboBox)
        assert any(cb.findData("altitude") >= 0 for cb in cbs), \
            [cb.count() for cb in cbs]
        assert len(_layout_children(fp.params_holder, QAbstractSpinBox)) == 2
        cond_cb = [cb for cb in cbs if cb.findData("altitude") >= 0][0]
        cond_cb.setCurrentIndex(cond_cb.findData("battery"))
        assert n_wait["params"]["condition"] == "battery", n_wait["params"]

        # formation: комбо формации + 4 спина
        fp._on_node_selected(n_form["id"])
        cbs = _layout_children(fp.params_holder, QComboBox)
        form_cb = [cb for cb in cbs if cb.findData("wedge") >= 0]
        assert form_cb, "нет комбобокса формации"
        assert len(_layout_children(fp.params_holder, QAbstractSpinBox)) == 4
        form_cb[0].setCurrentIndex(form_cb[0].findData("circle"))
        assert n_form["params"]["formation"] == "circle", n_form["params"]

        # mission: QLineEdit имени файла
        fp._on_node_selected(n_miss["id"])
        edits = _layout_children(fp.params_holder, QLineEdit)
        assert len(edits) == 1, edits
        assert "задание" in edits[0].placeholderText()
        assert "missions" in edits[0].toolTip()
        edits[0].setText("square.json")
        edits[0].editingFinished.emit()
        assert n_miss["params"]["mission"] == "square.json", n_miss["params"]
        print("поток: редакторы параметров wait / formation / mission: OK")

        # запуск с заглушкой FlowExecutor
        with patch.object(real_swarm, "connected_drones",
                          return_value=[FakeConnected()]), \
                patch.object(win, "confirm_action", return_value=True), \
                patch("gui.flow_page.FlowExecutor", DummyRunner):
            fp._run()
            assert isinstance(fp.executor, DummyRunner), fp.executor
            assert fp.executor.started is True
            kw = fp.executor.kwargs
            assert kw["arbiter"] is win.arbiter
            assert kw["mission_provider"]() is mp.mission
            assert kw["missions_dir"] == ROOT / "missions"
            assert kw["home_provider"] == mp.home_for_drone
            assert fp.canvas.locked is True
            fp.executor = None
        fp._update_run_buttons()
        assert fp.canvas.locked is False
        print("запуск потока: защиты + провайдеры миссии/HOME: OK")

        # ---------- журналы сессий: список и экспорт ----------
        with tempfile.TemporaryDirectory() as td:
            logs = Path(td)
            s1 = logs / "session_20261228_120000"
            s1.mkdir()
            events = [
                {"t": 1700000000.0, "kind": "session_start", "text": "старт"},
                {"t": 1700000001.0, "kind": "mission_start", "text": "миссия",
                 "extra": {"a": 1}},
            ]
            (s1 / "events.jsonl").write_text(
                "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n",
                encoding="utf-8")
            (s1 / "telemetry.jsonl").write_text('{"t":1}\n{"t":2}\n', encoding="utf-8")
            s2 = logs / "session_20261228_110000"
            s2.mkdir()
            (s2 / "events.jsonl").write_text(
                json.dumps({"t": 1699999000.0, "kind": "x", "text": "y"}) + "\n",
                encoding="utf-8")

            dlg = LogsDialog(win, logs_dir=logs)
            cards = dlg.findChildren(type(dlg.card), "LogSessionCard")
            assert len(cards) == 2, len(cards)
            assert "Сессий: 2" in dlg.summary.text(), dlg.summary.text()
            assert "событий: 3" in dlg.summary.text(), dlg.summary.text()
            assert not dlg.findChildren(QCheckBox)
            dlg.close()
            dlg.deleteLater()

            out_json = Path(td) / "out.json"
            assert export_events(s1, out_json) == 2
            data = json.loads(out_json.read_text(encoding="utf-8"))
            assert len(data) == 2 and data[1]["kind"] == "mission_start"
            out_csv = Path(td) / "out.csv"
            assert export_events(s1, out_csv) == 2
            with open(out_csv, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
            assert rows[0][:4] == ["time", "unix_time", "kind", "text"], rows[0]
            assert len(rows) == 3, rows
            assert any("mission_start" in r for r in rows[1:]), rows

            # пустая папка — диалог не падает и показывает подсказку
            empty = logs / "empty_logs"
            empty.mkdir()
            dlg2 = LogsDialog(win, logs_dir=empty)
            assert "Сессий: 0" in dlg2.summary.text(), dlg2.summary.text()
            dlg2.close()
            dlg2.deleteLater()
        print("журналы сессий: карточки, сводка, экспорт JSON/CSV: OK")

        # ---------- правило Graphite: ни одного QCheckBox ----------
        assert not win.findChildren(QCheckBox)
        print("QCheckBox отсутствует во всём окне: OK")

    finally:
        win.close()

    print("\n=== GUI-возможности: все проверки пройдены ===")


if __name__ == "__main__":
    main()
