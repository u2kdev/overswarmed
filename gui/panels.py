"""
panels.py — плоские поверхности «Graphite» (вместо стеклянных панелей AERIS).

Background — нейтральный графитовый фон окна (без градиентов и пятен);
Panel      — основной док / панель: BG_1, 1 px рамка, радиус 10;
Card       — вложенная карточка: BG_2, 1 px рамка, радиус 8;
Bar        — узкая плавающая плашка (быстрый док на карте);
Divider    — разделитель 1 px; Field — подпись + контрол; hline()/vline().
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QPainter, QColor, QPen
from PySide6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QHBoxLayout, QLabel, QSizePolicy,
)

from gui import theme as T


class Background(QWidget):
    """Корневой виджет окна: ровный графитовый фон."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Root")
        self.setAttribute(Qt.WA_StyledBackground, False)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(T.BG_0))
        p.end()


# совместимость со старым именем
AppBackground = Background


class _FlatBase(QFrame):
    def __init__(self, parent=None, *, radius: int = T.RADIUS_PANEL,
                 fill: str = T.BG_1, border: str = T.BORDER,
                 margins=(14, 14, 14, 14), spacing: int = 10,
                 accent: Optional[str] = None, **_ignored):
        super().__init__(parent)
        self._radius = float(radius)
        self._fill = QColor(fill)
        self._border = QColor(border)
        self._accent = QColor(accent) if accent else None
        self.setAttribute(Qt.WA_StyledBackground, False)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(*margins)
        self._lay.setSpacing(spacing)

    def body(self) -> QVBoxLayout:
        return self._lay

    def add(self, w):
        self._lay.addWidget(w)
        return w

    def add_layout(self, l):
        self._lay.addLayout(l)
        return l

    def set_accent(self, color: Optional[str], alpha: Optional[float] = None):
        self._accent = QColor(color) if color else None
        self.update()

    def set_fill(self, color: str):
        self._fill = QColor(color)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setBrush(self._fill)
        if self._accent is not None:
            p.setPen(QPen(self._accent, 1.0))
        else:
            p.setPen(QPen(self._border, 1.0))
        p.drawRoundedRect(r, self._radius, self._radius)
        p.end()


class Panel(_FlatBase):
    """Основная панель-док: BG_1 + рамка BORDER + радиус 10."""

    def __init__(self, parent=None, *, radius: int = T.RADIUS_PANEL,
                 margins=(14, 14, 14, 14), spacing: int = 10,
                 accent: Optional[str] = None, fill: str = T.BG_1,
                 border: str = T.BORDER, **_ignored):
        super().__init__(parent, radius=radius, fill=fill, border=border,
                         margins=margins, spacing=spacing, accent=accent)


class Card(_FlatBase):
    """Вложенная карточка: BG_2 + рамка BORDER + радиус 8."""

    def __init__(self, parent=None, *, radius: int = T.RADIUS_CARD,
                 margins=(12, 10, 12, 10), spacing: int = 8,
                 accent: Optional[str] = None, fill: str = T.BG_2,
                 border: str = T.BORDER, **_ignored):
        super().__init__(parent, radius=radius, fill=fill, border=border,
                         margins=margins, spacing=spacing, accent=accent)


class Bar(_FlatBase):
    """Плавающая плашка (док быстрых действий на карте)."""

    def __init__(self, parent=None, *, radius: int = 10,
                 margins=(10, 8, 10, 8), spacing: int = 8, **_ignored):
        super().__init__(parent, radius=radius, fill="#18181B", border=T.BORDER_STRONG,
                         margins=margins, spacing=spacing)


class Divider(QFrame):
    """Тонкий разделитель 1 px."""

    def __init__(self, horizontal: bool = True, parent=None):
        super().__init__(parent)
        if horizontal:
            self.setFixedHeight(1)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        else:
            self.setFixedWidth(1)
            self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self.setStyleSheet(f"background: {T.BORDER}; border: none;")


def hline() -> QFrame:
    return Divider(True)


def vline() -> QFrame:
    return Divider(False)


class Field(QWidget):
    """Подпись поля + контрол в столбик."""

    def __init__(self, label: str, widget: QWidget, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.label = QLabel(label)
        self.label.setObjectName("FieldLabel")
        lay.addWidget(self.label)
        lay.addWidget(widget)
        self.widget = widget
