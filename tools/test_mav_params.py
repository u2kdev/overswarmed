"""
test_mav_params.py — параметры ArduPilot по MAVLink (core/mav_params.py).

Часть 1 (без симулятора):
  • файлы .param: сохранение/чтение, комментарии, шапка, BOM, пробельный
    формат, ошибки в строках;
  • diff_params: изменённые/новые/неизменившиеся с допуском.

Часть 2 (живой симулятор):
  • download_params (сбор до param_count, прогресс);
  • read_param существующего и несуществующего параметра;
  • set_param: обычный параметр принимается и читается обратно;
  • read-only параметр VEHICLE_VERSION → MavParamError, значение не меняется;
  • неизвестный параметр → MavParamError (нет подтверждения);
  • отдельный симулятор с --fault param_reject:0 → запись отклоняется.

Запуск:
    python simulator/fake_drone.py -n 3 --home 50.0 30.0
    python tools/test_mav_params.py
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.mav_params import (  # noqa: E402
    MavParamError, diff_params, download_params, load_param_file, read_param,
    save_param_file, set_param,
)
from core.swarm_manager import SwarmManager  # noqa: E402


# ---------- unit ----------

def test_param_files():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "sub" / "drone.params"
        params = {
            "RTL_ALT": 1500.0, "WPNAV_SPEED": 450.5, "FS_THR_ENABLE": 1.0,
            "BATT_LOW_VOLT": 10.5, "NEG": -2.25, "ZERO": -0.0,
        }
        save_param_file(p, params, header="Борт drone1\n# своя строка")
        assert p.is_file()
        text = p.read_text(encoding="utf-8")
        lines = text.splitlines()
        assert lines[0].startswith("# Параметры ArduPilot")
        assert "# Борт drone1" in lines and "# своя строка" in lines
        assert lines[-1] == "ZERO,0", lines[-1]
        assert any(l.startswith("BATT_LOW_VOLT,10.5") for l in lines)
        assert any(l.startswith("NEG,-2.25") for l in lines)
        # сортировка по имени
        data_lines = [l for l in lines if l and not l.startswith("#")]
        names = [l.split(",")[0] for l in data_lines]
        assert names == sorted(names), names

        back = load_param_file(p)
        assert set(back.keys()) == set(params.keys())
        for k, v in params.items():
            assert abs(back[k] - v) < 1e-6, (k, back[k], v)

        # BOM, пробельный формат, комментарии в строке и пустые строки
        p2 = Path(td) / "mp.param"
        p2.write_text(
            "\ufeff# Mission Planner\n\n"
            "RTL_ALT 1200\n"
            "WPNAV_SPEED,600 # комментарий\n"
            "  ARMING_CHECK , 0  \n"
            "FS_THR_ENABLE,1\n",
            encoding="utf-8")
        got = load_param_file(p2)
        assert got == {"RTL_ALT": 1200.0, "WPNAV_SPEED": 600.0,
                       "ARMING_CHECK": 0.0, "FS_THR_ENABLE": 1.0}, got

        # ошибки
        try:
            load_param_file(Path(td) / "missing.param")
        except MavParamError as e:
            assert "не найден" in str(e)
        else:
            raise AssertionError("ожидалась ошибка отсутствующего файла")

        bad = Path(td) / "bad.param"
        for content, frag in (
            ("RTL_ALT,abc\n", "не число"),
            ("RTL_ALT\n", "ожидается"),
            (",1500\n", "пустое имя"),
            ("RTL_ALT,1500\nBADLINE\n", "строка 2"),
        ):
            bad.write_text(content, encoding="utf-8")
            try:
                load_param_file(bad)
            except MavParamError as e:
                assert frag in str(e), (content, str(e))
            else:
                raise AssertionError(f"ожидалась ошибка для {content!r}")

        # save пропускает нечисловые значения и не падает на пустом словаре
        p3 = Path(td) / "skip.param"
        save_param_file(p3, {"OK": 5.0, "BAD": "x", "NONE": None})
        txt = p3.read_text(encoding="utf-8")
        assert "OK,5" in txt and "BAD" not in txt and "NONE" not in txt
        save_param_file(p3, {})
        assert load_param_file(p3) == {}
        print("файлы .param (save/load/BOM/ошибки): OK")


def test_diff():
    cur = {"A": 100.0, "B": 200.0, "C": 5.0, "D": 10.0, "E": 0.00001}
    target = {"A": 100.0, "B": 200.5, "C": 5.00001, "D": 11.0, "E": 0.0,
              "NEW": 7.0}
    diff = diff_params(cur, target)
    names = [d["name"] for d in diff]
    assert names == ["B", "D", "NEW"], diff
    by = {d["name"]: d for d in diff}
    assert by["B"] == {"name": "B", "current": 200.0, "target": 200.5}
    assert by["D"] == {"name": "D", "current": 10.0, "target": 11.0}
    assert by["NEW"] == {"name": "NEW", "current": None, "target": 7.0}
    assert diff_params(cur, dict(cur)) == []
    assert diff_params({}, {"X": 1.0}) == [
        {"name": "X", "current": None, "target": 1.0}]
    print("diff_params (допуск, новые, изменённые): OK")


# ---------- live ----------

def _connect(cfg: dict, timeout: float = 6.0) -> SwarmManager:
    swarm = SwarmManager(cfg)
    res = swarm.connect_all(timeout=timeout)
    ok = sum(1 for v in res.values() if v)
    if ok == 0:
        swarm.close_all()
        return None
    return swarm


def test_live_params():
    cfg = yaml.safe_load((ROOT / "config" / "swarm.yaml").read_text(encoding="utf-8"))
    swarm = _connect(cfg)
    if swarm is None:
        print("!! live: симулятор недоступен — живая часть пропущена")
        return
    link = swarm.get("drone1") or swarm.connected_drones()[0]
    try:
        # 1) полная выгрузка
        prog = []
        params = download_params(link, timeout=8.0,
                                 progress_cb=lambda a, b: prog.append((a, b)))
        assert len(params) >= 10, params
        for k in ("RTL_ALT", "WPNAV_SPEED", "VEHICLE_VERSION"):
            assert k in params, k
        assert abs(params["RTL_ALT"] - 1500.0) < 1e-3
        assert abs(params["VEHICLE_VERSION"] - 450.0) < 1e-3
        assert prog and prog[-1][0] == len(params) == prog[-1][1], \
            (prog[-1] if prog else None, len(params))

        # 2) чтение одного параметра
        v = read_param(link, "RTL_ALT", timeout=2.0)
        assert abs(v - 1500.0) < 1e-3, v
        try:
            read_param(link, "NO_SUCH_PARAM", timeout=0.4)
        except MavParamError as e:
            assert "не получен" in str(e), e
        else:
            raise AssertionError("несуществующий параметр должен дать таймаут")

        # 3) запись обычного параметра и чтение обратно
        assert set_param(link, "WPNAV_SPEED", 450.0, timeout=2.0)
        assert abs(read_param(link, "WPNAV_SPEED", timeout=2.0) - 450.0) < 1e-3
        assert abs(download_params(link, timeout=8.0)["WPNAV_SPEED"] - 450.0) < 1e-3
        assert set_param(link, "WPNAV_SPEED", 300.0, timeout=2.0)

        # 4) read-only параметр: дрон шлёт эхо со старым значением
        try:
            set_param(link, "VEHICLE_VERSION", 999.0, timeout=1.0, retries=0)
        except MavParamError as e:
            assert "не принят" in str(e) and "450" in str(e) and "999" in str(e), e
        else:
            raise AssertionError("read-only параметр не должен записываться")
        assert abs(read_param(link, "VEHICLE_VERSION", timeout=2.0) - 450.0) < 1e-3

        # 5) неизвестный параметр: дрон молчит → нет подтверждения
        try:
            set_param(link, "NO_SUCH_PARAM", 1.0, timeout=0.3, retries=0)
        except MavParamError as e:
            assert "нет подтверждения" in str(e), e
        else:
            raise AssertionError("неизвестный параметр не должен записываться")
        print(f"live: download {len(params)} параметров, read/set, read-only, "
              f"неизвестный: OK")
    finally:
        swarm.close_all()


def test_live_param_reject_fault():
    """Отдельный симулятор с --fault param_reject:0:60 — любой set отклоняется."""
    port = 14651
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "simulator" / "fake_drone.py"),
         "-n", "1", "--base-port", str(port), "--base-sysid", "11",
         "--fault", "param_reject:0:60"],
        cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    swarm = None
    try:
        time.sleep(2.0)
        cfg = {
            "drones": [{"name": "drone1", "sysid": 11,
                        "connection": f"tcp:127.0.0.1:{port}"}],
            "station": {"home_lat": 50.0, "home_lon": 30.0},
        }
        swarm = _connect(cfg, timeout=5.0)
        if swarm is None:
            raise AssertionError("симулятор с --fault param_reject не поднялся")
        link = swarm.get("drone1")
        assert link is not None
        # чтение работает
        v = read_param(link, "RTL_ALT", timeout=2.0)
        assert abs(v - 1500.0) < 1e-3, v
        # запись отклоняется, хотя параметр не read-only
        try:
            set_param(link, "RTL_ALT", 900.0, timeout=1.0, retries=0)
        except MavParamError as e:
            assert "не принят" in str(e) and "1500" in str(e), e
        else:
            raise AssertionError("param_reject: запись должна быть отклонена")
        assert abs(read_param(link, "RTL_ALT", timeout=2.0) - 1500.0) < 1e-3
        print("live: --fault param_reject: запись отклонена, значение сохранено: OK")
    finally:
        if swarm is not None:
            swarm.close_all()
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()


def main():
    test_param_files()
    test_diff()
    test_live_params()
    test_live_param_reject_fault()
    print("\n=== mav_params: все проверки пройдены ===")


if __name__ == "__main__":
    main()
