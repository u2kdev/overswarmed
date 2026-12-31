"""
test_task_allocator.py — проверки распределения целей (без полётов).

Проверяет:
  • чистый учёт расстояния при battery_weight=0;
  • влияние заряда батареи (низкий заряд → выше стоимость, штраф ×2);
  • приоритет целей: приоритетные распределяются первыми и получают
    лучшего дрона, исходные кортежи целей сохраняются;
  • strategy="nearest";
  • пустые входы / дроны без GPS-fix;
  • MissionRunner принимает цели из 2 и 3 элементов.

Запуск:
    python tools/test_task_allocator.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.task_allocator import TaskAllocator, MissionRunner, _dist_m


DEG = 0.0001  # 1e-4 градуса широты ≈ 11.1 м


class FakeState:
    def __init__(self, lat, lon, battery=100.0, fix=3):
        self._s = {
            "lat": lat, "lon": lon, "battery_remaining": battery,
            "gps_fix_type": fix,
        }

    def snapshot(self):
        return dict(self._s)


class FakeLink:
    def __init__(self, name, lat, lon, battery=100.0, fix=3):
        self.name = name
        self.state = FakeState(lat, lon, battery, fix)


class FakeSwarm:
    def __init__(self, links):
        self._links = {l.name: l for l in links}

    def connected_drones(self):
        return list(self._links.values())

    def get(self, name):
        return self._links.get(name)


def test_distance_only():
    # droneA и droneB в одной точке; battery_weight=0 → чистое расстояние,
    # цели подряд уходят ближайшему (A — первый по сортировке при равенстве).
    sw = FakeSwarm([
        FakeLink("A", 50.0, 30.0, battery=100.0),
        FakeLink("B", 50.0, 30.0, battery=10.0),
    ])
    al = TaskAllocator(sw, battery_weight=0.0)
    t1 = (50.0 + DEG, 30.0)            # ~11.1 м севернее
    res = al.assign([t1], "balanced")
    assert res["A"] == [t1] and res["B"] == [], res
    # следующая цель рядом с A (A уже сместился на t1) — тоже A
    t2 = (50.0 + 2 * DEG, 30.0)
    res2 = al.assign([t2, t1], "balanced")
    assert res2["A"] == [t2, t1], res2
    print("аллокатор: только расстояние (battery_weight=0): OK")


def test_battery_weight():
    # A ровно в HOME с полным зарядом; B в 2 м с 50% зарядом.
    # С весом батареи цель в 15 м от A дешевле отдать A.
    sw = FakeSwarm([
        FakeLink("A", 50.0, 30.0, battery=100.0),
        FakeLink("B", 50.0 + 2.0 / 111_320.0, 30.0, battery=50.0),
    ])
    target = (50.0 + 15.0 / 111_320.0, 30.0)
    # battery_weight=0: ближе B (13 м против 15 м)
    res0 = TaskAllocator(sw, battery_weight=0.0).assign([target], "balanced")
    assert res0["B"] == [target], res0
    # с весом: A — стоимость 15*(1+0) = 15; B — 13*(1+0.5) = 19.5
    res1 = TaskAllocator(sw, battery_weight=1.0).assign([target], "balanced")
    assert res1["A"] == [target], res1
    # низкий заряд (<20%) при наличии «хорошего» дрона — штраф ×2:
    # B 13 м * (1 + 2*(1-0.1)) = 36.4 против A 15
    scoreA = TaskAllocator(sw)._score(15.0, 100.0, True)
    scoreB = TaskAllocator(sw)._score(13.0, 10.0, True)
    assert scoreA == 15.0 and scoreB > 30.0, (scoreA, scoreB)
    # если хороших дронов нет (any_good=False) — двойного штрафа нет
    assert TaskAllocator(sw)._score(13.0, 10.0, False) < 30.0
    # низкий заряд при weight=0: штраф всё равно уводит цель к A
    sw_low = FakeSwarm([
        FakeLink("A", 50.0, 30.0, battery=100.0),
        FakeLink("B", 50.0 + 2.0 / 111_320.0, 30.0, battery=10.0),
    ])
    res_low = TaskAllocator(sw_low, battery_weight=0.0).assign([target], "balanced")
    assert res_low["A"] == [target], res_low
    # неизвестный заряд (-1) считается 100% — без штрафа
    sw2 = FakeSwarm([
        FakeLink("X", 50.0, 30.0, battery=-1.0),
        FakeLink("Y", 50.0 + 0.0005, 30.0, battery=100.0),
    ])
    info = TaskAllocator(sw2)._drone_info()
    assert info["X"]["battery"] == 100.0, info
    # значение вне 0..100 обрезается
    sw3 = FakeSwarm([FakeLink("Z", 50.0, 30.0, battery=250.0)])
    assert TaskAllocator(sw3)._drone_info()["Z"]["battery"] == 100.0
    print("аллокатор: вес батареи и штраф низкого заряда: OK")


def test_priority():
    sw = FakeSwarm([
        FakeLink("A", 50.0, 30.0, battery=100.0),
        FakeLink("B", 50.0, 30.0 + 4 * DEG, battery=100.0),
    ])
    # Две цели: одна ближе к A, другая ближе к B, но приоритет у «дальней от A».
    near_a = (50.0, 30.0 + 2 * DEG, 1.0)
    near_b = (50.0, 30.0 + 6 * DEG, 5.0)
    al = TaskAllocator(sw, battery_weight=0.5)
    res = al.assign([near_a, near_b], "balanced")
    # приоритетная near_b назначена первой и ушла B (она ближе),
    # near_a — A
    assert res["B"] == [near_b], res
    assert res["A"] == [near_a], res
    # исходные кортежи (с третьим элементом) сохранены как есть
    assert res["B"][0] is near_b and res["A"][0] is near_a
    # равный приоритет — устойчивый порядок (как во входном списке)
    t_a = (50.0 + DEG, 30.0, 1.0)
    t_b = (50.0 - DEG, 30.0, 1.0)
    sw_eq = FakeSwarm([
        FakeLink("A", 50.0, 30.0, battery=100.0),
        FakeLink("B", 50.0 + 10 * DEG, 30.0, battery=100.0),
    ])
    res_eq = TaskAllocator(sw_eq).assign([t_a, t_b], "balanced")
    assert res_eq["A"] == [t_a, t_b], res_eq
    # приоритет по умолчанию = 1, отрицательный обрезается до 0
    res_def = TaskAllocator(sw).assign([(50.0 + 2 * DEG, 30.0)], "balanced")
    assert sum(len(v) for v in res_def.values()) == 1
    res_neg = TaskAllocator(sw).assign(
        [(50.0, 30.0 + 2 * DEG, -5), (50.0, 30.0 + 6 * DEG, 2)], "balanced")
    assert sum(len(v) for v in res_neg.values()) == 2
    print("аллокатор: приоритет и устойчивость: OK")


def test_nearest_and_edges():
    sw = FakeSwarm([
        FakeLink("A", 50.0, 30.0),
        FakeLink("B", 50.0 + 0.01, 30.0),
    ])
    t1 = (50.0 + 0.00001, 30.0)
    t2 = (50.0 + 0.00999, 30.0)
    res = TaskAllocator(sw).assign([t1, t2], "nearest")
    assert res["A"] == [t1] and res["B"] == [t2], res
    # пустые цели / нет дронов
    assert TaskAllocator(sw).assign([], "balanced") == {"A": [], "B": []}
    sw_none = FakeSwarm([])
    assert TaskAllocator(sw_none).assign([t1], "balanced") == {}
    # без GPS-fix дрон не участвует
    sw_fix = FakeSwarm([
        FakeLink("A", 50.0, 30.0, fix=1),
        FakeLink("B", 50.0 + 0.002, 30.0, fix=3),
    ])
    res_fix = TaskAllocator(sw_fix).assign([(50.0 + 0.001, 30.0)], "balanced")
    assert list(res_fix.keys()) == ["B"], res_fix
    print("аллокатор: nearest, пустые входы, GPS-fix: OK")


def test_mission_runner_tuples():
    sw = FakeSwarm([])
    mr = MissionRunner(sw, {"A": [(50.0, 30.0, 3.0), (50.1, 30.1)]})
    assert mr.assignments["A"][0] == (50.0, 30.0, 3.0)
    assert not mr.is_done()
    # проверка, что _dist_m работает в метрах (2e-4° широты ≈ 22.3 м)
    d = _dist_m(50.0, 30.0, 50.0002, 30.0)
    assert 21.0 < d < 23.0, d
    # пустые назначения — is_done() False, start/stop не падают
    mr.start()
    mr.stop()
    print("MissionRunner: кортежи (lat, lon, priority): OK")


def main():
    test_distance_only()
    test_battery_weight()
    test_priority()
    test_nearest_and_edges()
    test_mission_runner_tuples()
    print("\n=== task_allocator: все проверки пройдены ===")


if __name__ == "__main__":
    main()
