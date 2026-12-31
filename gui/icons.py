"""
icons.py — премиальный набор векторных иконок (без внешних ассетов).

Каждая иконка рисуется QPainter'ом в координатной сетке 24×24 штрихами
со скруглёнными концами (стиль SF Symbols / Lucide). Благодаря этому
иконки одинаково чёткие в любом размере и не зависят от системных
шрифтов-символов (никаких «квадратов»).
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Optional

from PySide6.QtCore import Qt, QRectF, QPointF
from PySide6.QtGui import (
    QPainter, QPen, QColor, QPixmap, QIcon, QPainterPath, QPolygonF,
)


def _pts(*pairs) -> QPolygonF:
    return QPolygonF([QPointF(x, y) for x, y in pairs])


def _star(cx=12.0, cy=12.0, r_out=9.0, r_in=4.0, n=5) -> QPolygonF:
    pts = []
    for i in range(n * 2):
        ang = -math.pi / 2 + i * math.pi / n
        r = r_out if i % 2 == 0 else r_in
        pts.append(QPointF(cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return QPolygonF(pts)


def _fill(p: QPainter, color: QColor):
    p.setPen(Qt.NoPen)
    p.setBrush(color)


def _stroke(p: QPainter, color: QColor, w: float = 1.8):
    pen = QPen(color, w)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)


def _draw_icon(p: QPainter, name: str, color: QColor):
    """Рисует иконку в квадрате 24×24 (координаты уже масштабированы)."""
    if name == "drone":
        _fill(p, color)
        p.drawEllipse(QPointF(12, 12), 2.6, 2.6)
        _stroke(p, color, 1.9)
        for (dx, dy) in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            p.drawLine(QPointF(12, 12), QPointF(12 + dx * 5.2, 12 + dy * 5.2))
        _stroke(p, color, 1.7)
        for (x, y) in ((5, 5), (19, 5), (5, 19), (19, 19)):
            p.drawEllipse(QPointF(x, y), 3.1, 1.25)
        return

    if name == "fleet":
        _stroke(p, color, 1.7)
        p.drawLine(QPointF(7, 7), QPointF(17, 7))
        p.drawLine(QPointF(7, 7), QPointF(12, 18))
        p.drawLine(QPointF(17, 7), QPointF(12, 18))
        _fill(p, color)
        p.drawEllipse(QPointF(7, 7), 2.6, 2.6)
        p.drawEllipse(QPointF(17, 7), 2.6, 2.6)
        p.drawEllipse(QPointF(12, 18), 2.6, 2.6)
        return

    if name == "map":
        _stroke(p, color)
        p.drawPolygon(_pts((3, 6.5), (9, 4.2), (15, 6.5), (21, 4.2),
                           (21, 17.5), (15, 19.8), (9, 17.5), (3, 19.8)))
        p.drawLine(QPointF(9, 4.2), QPointF(9, 17.5))
        p.drawLine(QPointF(15, 6.5), QPointF(15, 19.8))
        return

    if name == "mission":
        _stroke(p, color)
        # маршрут (пунктир)
        pen = p.pen(); pen.setDashPattern([1.6, 2.2]); pen.setWidthF(1.7)
        p.setPen(pen)
        path = QPainterPath(QPointF(6.5, 17.5))
        path.cubicTo(13, 17.5, 8, 9.5, 14.5, 9.5)
        p.drawPath(path)
        _stroke(p, color)
        p.drawEllipse(QPointF(5.5, 18), 2.3, 2.3)
        # пин
        pin = QPainterPath(QPointF(16.5, 21))
        pin.cubicTo(12.5, 15.6, 11.2, 13.5, 11.2, 11)
        pin.arcTo(QRectF(11.2, 5.8, 10.6, 10.6), 180, -180)
        pin.cubicTo(23, 13.5, 20.5, 15.6, 16.5, 21)
        p.setBrush(color)
        p.drawPath(pin)
        return

    if name == "setup":
        _stroke(p, color)
        for y in (6, 12, 18):
            p.drawLine(QPointF(3.5, y), QPointF(20.5, y))
        _fill(p, color)
        p.setPen(QPen(QColor("#0A101B"), 1.4))
        p.drawEllipse(QPointF(9, 6), 2.5, 2.5)
        p.drawEllipse(QPointF(15.5, 12), 2.5, 2.5)
        p.drawEllipse(QPointF(7.5, 18), 2.5, 2.5)
        return

    if name == "flow":
        _stroke(p, color)
        p.drawRoundedRect(QRectF(3, 4, 7.5, 5.5), 2, 2)
        p.drawRoundedRect(QRectF(13.5, 14.5, 7.5, 5.5), 2, 2)
        path = QPainterPath(QPointF(10.5, 6.75))
        path.cubicTo(14.5, 6.75, 12.5, 17.25, 13.5, 17.25)
        pen = p.pen(); pen.setWidthF(1.7)
        p.setPen(pen)
        p.drawPath(path)
        _fill(p, color)
        p.drawEllipse(QPointF(10.5, 6.75), 1.6, 1.6)
        p.drawEllipse(QPointF(13.5, 17.25), 1.6, 1.6)
        return

    if name == "play":
        _fill(p, color)
        p.setPen(QPen(color, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolygon(_pts((8, 5), (19, 12), (8, 19)))
        return

    if name == "stop":
        _fill(p, color)
        p.drawRoundedRect(QRectF(7, 7, 10, 10), 2, 2)
        return

    if name == "takeoff":
        _stroke(p, color)
        p.drawLine(QPointF(12, 19), QPointF(12, 5.5))
        p.drawPolyline(_pts((6.5, 11), (12, 5.5), (17.5, 11)))
        p.drawLine(QPointF(5, 21), QPointF(19, 21))
        return

    if name == "land":
        _stroke(p, color)
        p.drawLine(QPointF(12, 4), QPointF(12, 17.5))
        p.drawPolyline(_pts((6.5, 12), (12, 17.5), (17.5, 12)))
        p.drawLine(QPointF(5, 21), QPointF(19, 21))
        return

    if name == "rtl":
        _stroke(p, color)
        p.drawPolyline(_pts((3, 11.5), (12, 4), (21, 11.5)))
        p.drawPolyline(_pts((5.5, 10), (5.5, 20), (18.5, 20), (18.5, 10)))
        p.drawRect(QRectF(10, 14.5, 4, 5.5))
        return

    if name == "arm":
        _stroke(p, color)
        path = QPainterPath(QPointF(12, 3))
        path.lineTo(20, 6)
        path.lineTo(20, 12)
        path.cubicTo(20, 16.5, 16.5, 19.5, 12, 21.3)
        path.cubicTo(7.5, 19.5, 4, 16.5, 4, 12)
        path.lineTo(4, 6)
        path.closeSubpath()
        p.drawPath(path)
        p.drawPolyline(_pts((8.4, 12), (11, 14.6), (15.8, 9.4)))
        return

    if name == "disarm":
        _stroke(p, color)
        p.drawRoundedRect(QRectF(5, 11, 14, 9.5), 2.2, 2.2)
        p.drawArc(QRectF(8, 3.5, 8, 11), 0, 180 * 16)
        p.drawLine(QPointF(8, 9), QPointF(8, 11))
        p.drawLine(QPointF(16, 9), QPointF(16, 11))
        p.drawEllipse(QPointF(12, 15.8), 1.4, 1.4)
        return

    if name == "link":
        _stroke(p, color)
        p.drawEllipse(QPointF(7, 12), 3.6, 3.6)
        p.drawEllipse(QPointF(17, 12), 3.6, 3.6)
        p.drawLine(QPointF(10.6, 12), QPointF(13.4, 12))
        return

    if name == "layers":
        _stroke(p, color)
        p.drawPolygon(_pts((12, 3), (21, 8), (12, 13), (3, 8)))
        p.drawPolyline(_pts((3, 12.2), (12, 17.2), (21, 12.2)))
        p.drawPolyline(_pts((3, 16.4), (12, 21.4), (21, 16.4)))
        return

    if name == "plus":
        _stroke(p, color, 2.0)
        p.drawLine(QPointF(12, 5), QPointF(12, 19))
        p.drawLine(QPointF(5, 12), QPointF(19, 12))
        return

    if name == "minus":
        _stroke(p, color, 2.0)
        p.drawLine(QPointF(5, 12), QPointF(19, 12))
        return

    if name == "trash":
        _stroke(p, color)
        p.drawLine(QPointF(4, 7), QPointF(20, 7))
        p.drawPolyline(_pts((9, 7), (9, 4.5), (15, 4.5), (15, 7)))
        p.drawPolyline(_pts((6, 7), (7.2, 20), (16.8, 20), (18, 7)))
        p.drawLine(QPointF(10, 10.6), QPointF(10, 16.8))
        p.drawLine(QPointF(14, 10.6), QPointF(14, 16.8))
        return

    if name == "save":
        _stroke(p, color)
        p.drawRoundedRect(QRectF(4, 4, 16, 16), 2.4, 2.4)
        p.drawPolyline(_pts((8, 4), (8, 9), (15, 9), (15, 4)))
        p.drawRect(QRectF(7.5, 13, 9, 7))
        return

    if name == "folder":
        _stroke(p, color)
        p.drawPolygon(_pts((3, 7), (9, 7), (11, 9.2), (21, 9.2),
                           (21, 19.5), (3, 19.5)))
        return

    if name == "fit":
        _stroke(p, color)
        p.drawPolyline(_pts((4, 9), (4, 4), (9, 4)))
        p.drawPolyline(_pts((15, 4), (20, 4), (20, 9)))
        p.drawPolyline(_pts((20, 15), (20, 20), (15, 20)))
        p.drawPolyline(_pts((9, 20), (4, 20), (4, 15)))
        p.drawEllipse(QPointF(12, 12), 2.2, 2.2)
        return

    if name in ("target", "crosshair"):
        _stroke(p, color)
        p.drawEllipse(QPointF(12, 12), 6.8, 6.8)
        p.drawEllipse(QPointF(12, 12), 2.0, 2.0)
        p.drawLine(QPointF(12, 2), QPointF(12, 6))
        p.drawLine(QPointF(12, 18), QPointF(12, 22))
        p.drawLine(QPointF(2, 12), QPointF(6, 12))
        p.drawLine(QPointF(18, 12), QPointF(22, 12))
        return

    if name == "pin":
        _stroke(p, color)
        path = QPainterPath(QPointF(12, 21.5))
        path.cubicTo(7, 15.5, 5, 13, 5, 9.8)
        path.arcTo(QRectF(5, 2.8, 14, 14), 180, -180)
        path.cubicTo(19, 13, 17, 15.5, 12, 21.5)
        p.drawPath(path)
        p.drawEllipse(QPointF(12, 9.8), 2.4, 2.4)
        return

    if name == "clock":
        _stroke(p, color)
        p.drawEllipse(QPointF(12, 12), 8.4, 8.4)
        p.drawPolyline(_pts((12, 7), (12, 12), (15.5, 14.2)))
        return

    if name == "chevron-down":
        _stroke(p, color, 2.0)
        p.drawPolyline(_pts((6, 9), (12, 15), (18, 9)))
        return

    if name == "chevron-right":
        _stroke(p, color, 2.0)
        p.drawPolyline(_pts((9, 6), (15, 12), (9, 18)))
        return

    if name == "arrow-up":
        _stroke(p, color, 2.0)
        p.drawLine(QPointF(12, 19), QPointF(12, 5))
        p.drawPolyline(_pts((6, 11), (12, 5), (18, 11)))
        return

    if name == "arrow-down":
        _stroke(p, color, 2.0)
        p.drawLine(QPointF(12, 5), QPointF(12, 19))
        p.drawPolyline(_pts((6, 13), (12, 19), (18, 13)))
        return

    if name == "check":
        _stroke(p, color, 2.2)
        p.drawPolyline(_pts((5, 12.6), (10, 17.6), (19, 7)))
        return

    if name == "close":
        _stroke(p, color, 2.0)
        p.drawLine(QPointF(6, 6), QPointF(18, 18))
        p.drawLine(QPointF(18, 6), QPointF(6, 18))
        return

    if name == "refresh":
        _stroke(p, color)
        p.drawArc(QRectF(4, 4, 16, 16), 40 * 16, 285 * 16)
        _fill(p, color)
        p.setPen(QPen(color, 1.4, Qt.SolidLine, Qt.RoundCap))
        p.drawPolygon(_pts((19.2, 3.2), (19.6, 10.2), (13.4, 7.2)))
        return

    if name == "orbit":
        _stroke(p, color)
        p.save()
        p.translate(12, 12)
        p.rotate(-24)
        p.drawEllipse(QPointF(0, 0), 9, 4.2)
        p.restore()
        _fill(p, color)
        p.drawEllipse(QPointF(12, 12), 2.3, 2.3)
        p.drawEllipse(QPointF(20.2, 8.4), 1.9, 1.9)
        return

    if name == "flock":
        _stroke(p, color, 1.9)
        for (cx, cy, s) in ((6.5, 8, 1.0), (15.5, 6.5, 0.9), (11.5, 15.5, 1.05), (18.5, 14, 0.75)):
            p.drawPolyline(_pts((cx - 3.2 * s, cy), (cx, cy - 2.6 * s), (cx + 3.2 * s, cy)))
        return

    if name == "grid":
        _stroke(p, color)
        for (x, y) in ((4, 4), (13.5, 4), (4, 13.5), (13.5, 13.5)):
            p.drawRoundedRect(QRectF(x, y, 6.5, 6.5), 1.8, 1.8)
        return

    if name == "bolt":
        _fill(p, color)
        p.setPen(QPen(color, 1.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolygon(_pts((13.2, 2.2), (4.8, 13.4), (10.6, 13.4),
                           (9.8, 21.8), (19.2, 10.2), (13.0, 10.2)))
        return

    if name == "edit":
        _stroke(p, color)
        p.drawPolygon(_pts((4, 20), (5, 15.8), (16.2, 4.6), (19.4, 7.8), (8.2, 19)))
        p.drawLine(QPointF(14.2, 6.6), QPointF(17.4, 9.8))
        return

    if name == "copy":
        _stroke(p, color)
        p.drawRoundedRect(QRectF(8, 8, 12, 12), 2.2, 2.2)
        p.drawPolyline(_pts((16, 8), (16, 4), (4, 4), (4, 16), (8, 16)))
        return

    if name == "star":
        _fill(p, color)
        p.setPen(QPen(color, 1.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolygon(_star())
        return

    if name == "signal":
        _fill(p, color)
        p.drawEllipse(QPointF(12, 18.4), 1.6, 1.6)
        _stroke(p, color, 1.9)
        p.drawArc(QRectF(8.4, 14.8, 7.2, 7.2), 45 * 16, 90 * 16)
        p.drawArc(QRectF(5.2, 11.6, 13.6, 13.6), 45 * 16, 90 * 16)
        p.drawArc(QRectF(2.0, 8.4, 20.0, 20.0), 45 * 16, 90 * 16)
        return

    if name == "satellite":
        _stroke(p, color)
        p.drawEllipse(QPointF(12, 12), 2.4, 2.4)
        for (x, y) in ((3.2, 3.2), (16.8, 3.2), (3.2, 16.8), (16.8, 16.8)):
            p.drawRoundedRect(QRectF(x, y, 4, 4), 1, 1)
            p.drawLine(QPointF(x + (3.6 if x < 12 else 0.4), y + (3.6 if y < 12 else 0.4)),
                       QPointF(12 + (1.2 if x < 12 else -1.2), 12 + (1.2 if y < 12 else -1.2)))
        return

    if name == "battery":
        _stroke(p, color)
        p.drawRoundedRect(QRectF(2.5, 8, 16, 8), 2.4, 2.4)
        p.drawLine(QPointF(21, 10.5), QPointF(21, 13.5))
        _fill(p, color)
        p.drawRoundedRect(QRectF(5, 10.2, 8, 3.6), 1.2, 1.2)
        return

    if name == "settings":
        _stroke(p, color)
        p.drawEllipse(QPointF(12, 12), 3.0, 3.0)
        for i in range(8):
            ang = i * math.pi / 4
            x1, y1 = 12 + 5.6 * math.cos(ang), 12 + 5.6 * math.sin(ang)
            x2, y2 = 12 + 8.2 * math.cos(ang), 12 + 8.2 * math.sin(ang)
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        return

    if name == "leader":
        _stroke(p, color)
        p.drawPolygon(_star(12, 12, 8.6, 3.8))
        return

    if name == "position":
        _stroke(p, color)
        p.drawEllipse(QPointF(12, 12), 8.2, 8.2)
        p.drawLine(QPointF(12, 1.8), QPointF(12, 7.2))
        _fill(p, color)
        p.drawEllipse(QPointF(12, 12), 3.0, 3.0)
        return

    if name == "upload":
        _stroke(p, color)
        p.drawLine(QPointF(12, 16), QPointF(12, 3.6))
        p.drawPolyline(_pts((7.2, 8.2), (12, 3.4), (16.8, 8.2)))
        p.drawPolyline(_pts((4, 15.5), (4, 20), (20, 20), (20, 15.5)))
        return

    if name == "download":
        _stroke(p, color)
        p.drawLine(QPointF(12, 3.6), QPointF(12, 16))
        p.drawPolyline(_pts((7.2, 11.2), (12, 16), (16.8, 11.2)))
        p.drawPolyline(_pts((4, 15.5), (4, 20), (20, 20), (20, 15.5)))
        return

    if name == "sliders":
        _stroke(p, color)
        for y, x in ((6.5, 9.0), (12.0, 15.0), (17.5, 7.0)):
            p.drawLine(QPointF(3, y), QPointF(x - 2.2, y))
            p.drawLine(QPointF(x + 2.2, y), QPointF(21, y))
        _fill(p, color)
        for y, x in ((6.5, 9.0), (12.0, 15.0), (17.5, 7.0)):
            p.drawEllipse(QPointF(x, y), 2.5, 2.5)
        return

    if name == "shield":
        _stroke(p, color)
        p.drawPolygon(_pts((12, 2.8), (19.5, 5.8), (19.5, 11.6), (17.2, 16.2),
                           (12, 20.8), (6.8, 16.2), (4.5, 11.6), (4.5, 5.8)))
        return

    if name == "alert":
        _stroke(p, color)
        p.drawPolygon(_pts((12, 3.2), (21.2, 19.2), (2.8, 19.2)))
        p.drawLine(QPointF(12, 9.2), QPointF(12, 13.8))
        _fill(p, color)
        p.drawEllipse(QPointF(12, 16.6), 1.15, 1.15)
        return

    if name == "search":
        _stroke(p, color)
        p.drawEllipse(QPointF(10.6, 10.6), 6.4, 6.4)
        p.drawLine(QPointF(15.5, 15.5), QPointF(20.6, 20.6))
        return

    if name == "cursor":
        _stroke(p, color)
        p.drawPolygon(_pts((5.2, 3.6), (5.2, 18.2), (9.2, 14.4), (12.0, 20.4),
                           (14.6, 19.2), (11.9, 13.3), (17.3, 12.9)))
        return

    if name == "record":
        _fill(p, color)
        p.drawEllipse(QPointF(12, 12), 5.2, 5.2)
        return

    if name == "target":
        _stroke(p, color)
        p.drawEllipse(QPointF(12, 12), 8.0, 8.0)
        p.drawLine(QPointF(12, 1.8), QPointF(12, 5.6))
        p.drawLine(QPointF(12, 18.4), QPointF(12, 22.2))
        p.drawLine(QPointF(1.8, 12), QPointF(5.6, 12))
        p.drawLine(QPointF(18.4, 12), QPointF(22.2, 12))
        _fill(p, color)
        p.drawEllipse(QPointF(12, 12), 1.8, 1.8)
        return

    if name == "wifi":
        _stroke(p, color, 1.9)
        _fill(p, color)
        p.drawEllipse(QPointF(12, 18.6), 1.5, 1.5)
        p.drawArc(QRectF(8.6, 15.2, 6.8, 6.8), 45 * 16, 90 * 16)
        p.drawArc(QRectF(5.2, 11.8, 13.6, 13.6), 45 * 16, 90 * 16)
        p.drawArc(QRectF(1.8, 8.4, 20.4, 20.4), 45 * 16, 90 * 16)
        return

    if name == "help":
        _stroke(p, color)
        p.drawEllipse(QPointF(12, 12), 9.0, 9.0)
        path = QPainterPath()
        path.moveTo(9.1, 9.5)
        path.cubicTo(9.3, 6.3, 14.9, 6.2, 14.9, 9.5)
        path.cubicTo(14.9, 11.4, 12.0, 11.6, 12.0, 13.9)
        p.drawPath(path)
        _fill(p, color)
        p.drawEllipse(QPointF(12, 17.1), 1.05, 1.05)
        return

    # fallback: точка
    _fill(p, color)
    p.drawEllipse(QPointF(12, 12), 3, 3)


def paint_icon(p: QPainter, name: str, rect: QRectF, color, width: Optional[float] = None):
    """Рисует иконку в произвольный прямоугольник (для paintEvent)."""
    col = QColor(color) if not isinstance(color, QColor) else color
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.translate(rect.topLeft())
    scale = min(rect.width(), rect.height()) / 24.0
    p.scale(scale, scale)
    if width is not None:
        p.scale(width, width)
    _draw_icon(p, name, col)
    p.restore()


@lru_cache(maxsize=512)
def get_pixmap(name: str, color: str = "#F4F4F6", size: int = 18, dpr: float = 2.0) -> QPixmap:
    px = int(size * dpr)
    pm = QPixmap(px, px)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    paint_icon(p, name, QRectF(0, 0, px, px), QColor(color))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def get_icon(name: str, color: str = "#F4F4F6", size: int = 18) -> QIcon:
    return QIcon(get_pixmap(name, color, size))
