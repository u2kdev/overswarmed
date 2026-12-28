"""
formation.py — Геометрия формирований роя.

Каждая функция возвращает список смещений (dx, dy) в метрах
относительно ведущего дрона (leader). Дрон-ведущий — это точка отсчёта;
остальные строятся вокруг него.

В реале смещения конвертируются в широту/долготу через
_geodetic_offset() и рассылаются дронам как цели goto/poshold.
"""

from __future__ import annotations

import math
from typing import List, Tuple

Offset = Tuple[float, float]  # (восток_м, север_м)


def line(n: int, spacing_m: float = 3.0) -> List[Offset]:
    """Линия (шеренга): дроны в ряд по перпендикуляре к курсу."""
    return [(0.0, i * spacing_m) for i in range(n)]


def wedge(n: int, spacing_m: float = 3.0) -> List[Offset]:
    """Клин (V-образная формация): leader в вершине, симметричные ветви."""
    offsets: List[Offset] = [(0.0, 0.0)]
    for i in range(1, n):
        side = 1 if i % 2 == 1 else -1       # чередуем лево/право
        rank = (i + 1) // 2                  # 1,1,2,2,3,3... — ранг вдоль ветви
        offsets.append((side * rank * spacing_m, -rank * spacing_m))
    return offsets[:n]


def circle(n: int, spacing_m: float = 5.0, radius_m: float = None,
           **kwargs) -> List[Offset]:
    """Круг: дроны равноудалены по окружности.

    Единый интерфейс контура: spacing_m используется как радиус.
    radius_m - обратно совместимый псевдоним.
    """
    r = radius_m if radius_m is not None else spacing_m
    offsets: List[Offset] = []
    for i in range(n):
        ang = 2 * math.pi * i / n
        offsets.append((r * math.cos(ang), r * math.sin(ang)))
    return offsets


def column(n: int, spacing_m: float = 3.0) -> List[Offset]:
    """Колонна: дроны один за другим вдоль курса."""
    return [(0.0, -i * spacing_m) for i in range(n)]


def grid(n: int, spacing_m: float = 4.0, cols: int = None,
         **kwargs) -> List[Offset]:
    """Решётка из n дронов; число столбцов авто (ceil(sqrt(n))) или задано."""
    c = cols if cols else max(1, int(math.ceil(math.sqrt(n))))
    offsets: List[Offset] = []
    for i in range(n):
        row = i // c
        col = i % c
        offsets.append((col * spacing_m, -row * spacing_m))
    return offsets


# ---------- геодезические утилиты ----------

def geodetic_offset(lat: float, lon: float,
                    east_m: float, north_m: float) -> Tuple[float, float]:
    """
    Переводит локальное смещение (восток, север) в метрах
    в широту/долготу ( градусы ).
    Приближение плоской Земли — достаточно для роя в пределах ~км.
    """
    d_lat = north_m / 111_320.0
    d_lon = east_m / (111_320.0 * math.cos(math.radians(lat)))
    return lat + d_lat, lon + d_lon


# Английские и русские имена формаций (алиасы на одни и те же функции)
FORMATIONS = {
    "line": line,       "линия": line,
    "wedge": wedge,     "клин": wedge,
    "circle": circle,   "круг": circle,
    "column": column,   "колонна": column,
    "grid": grid,       "сетка": grid, "решетка": grid,
}


def apply_formation(leader_lat: float, leader_lon: float,
                    name: str, n: int, **kwargs) -> List[Tuple[float, float]]:
    """
    Возвращает список целей (lat, lon) для всех дроновформации,
    где первый элемент — позиция ведущего (он летит к своей точке).
    """
    fn = FORMATIONS.get(name)
    if fn is None:
        raise ValueError(f"Неизвестное формирование: {name}")
    offsets = fn(n, **kwargs)
    targets = []
    for (east, north) in offsets:
        targets.append(geodetic_offset(leader_lat, leader_lon, east, north))
    return targets