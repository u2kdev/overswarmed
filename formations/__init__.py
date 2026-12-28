"""Алгоритмы формирований роя."""
from .formation import (
    line, wedge, circle, column, grid,
    apply_formation, geodetic_offset, FORMATIONS,
)

__all__ = ["line", "wedge", "circle", "column", "grid",
           "apply_formation", "geodetic_offset", "FORMATIONS"]