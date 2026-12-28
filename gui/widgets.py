"""
widgets.py — переиспользуемые виджеты интерфейса «Graphite» (стиль OpenCode).

Принципы: плоские поверхности, 1 px рамки, без градиентов и «стекла»,
без эмодзи и чекбоксов (выбор — сегменты и пилюли-чипы), векторные иконки.

make_button   — фабрика кнопок (primary/secondary/danger/dangerghost/success/
                warn/ghost/icon/estop/chip/chipaccent);
SectionLabel / SectionHeader — заголовки секций;
SegmentedTabs — верхние вкладки/переключатели с иконками;
Segmented     — сегментированный выбор значения (GUIDED/AUTO, Вкл/Выкл …);
SelectChip    — пилюля-переключатель (без галочки);
StatusPill    — пилюля статуса (точка + текст);
BatteryBar, RingGauge, Metric, DroneAvatar, DroneCard;
AttitudeIndicator — мини-авиагоризонт;
ToastStack    — всплывающие уведомления в правом верхнем углу окна;
make_spin / make_combo / clear_layout — мелкие помощники.
"""

from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import Qt, QSize, Signal, QRectF, QPointF, QRect, QPoint, QTimer
from PySide6.QtGui import QPainter, QColor, QBrush, QPen, QPainterPath, QPolygonF
from PySide6.QtWidgets import (
    QFrame, QWidget, QLabel, QVBoxLayout, QHBoxLayout, QSizePolicy, QPushButton,
    QButtonGroup, QDoubleSpinBox, QSpinBox, QComboBox, QLayout,
)

from gui import theme as T
from gui import icons


# ---------- помощники ----------

def clear_layout(lay: QLayout):
    """Удаляет все элементы layout'а (виджеты и вложенные layout'ы)."""
    while lay.count():
        item = lay.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        else:
            sub = item.layout()
            if sub is not None:
                clear_layout(sub)


def make_spin(value: float = 0.0, lo: float = 0.0, hi: float = 100.0,
              step: float = 1.0, decimals: int = 1, suffix: str = "",
              width: Optional[int] = None) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(decimals)
    s.setSingleStep(step)
    s.setValue(value)
    if suffix:
        s.setSuffix(suffix)
    s.setFont(T.mono_font(11, 500))
    if width:
        s.setFixedWidth(width)
    s.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
    return s


def make_int_spin(value: int = 0, lo: int = 0, hi: int = 100, step: int = 1,
                  suffix: str = "", width: Optional[int] = None) -> QSpinBox:
    s = QSpinBox()
    s.setRange(lo, hi)
    s.setSingleStep(step)
    s.setValue(value)
    if suffix:
        s.setSuffix(suffix)
    s.setFont(T.mono_font(11, 500))
    if width:
        s.setFixedWidth(width)
    s.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
    return s


def make_combo(items, width: Optional[int] = None) -> QComboBox:
    """items — список строк или (value, label)."""
    c = QComboBox()
    for it in items:
        if isinstance(it, (tuple, list)):
            c.addItem(str(it[1]), it[0])
        else:
            c.addItem(str(it), it)
    if width:
        c.setFixedWidth(width)
    return c


# ---------- кнопки ----------

_KIND_OBJECT = {
    "primary": "Primary",
    "secondary": "Secondary",
    "success": "Success",
    "danger": "Danger",
    "dangerghost": "DangerGhost",
    "warn": "Warn",
    "ghost": "Ghost",
    "icon": "IconBtn",
    "estop": "Estop",
    "chip": "Chip",
    "chipaccent": "ChipAccent",
}


def make_button(text: str = "", icon: Optional[str] = None, kind: Optional[str] = None,
                small: bool = False, icon_color: Optional[str] = None,
                tooltip: Optional[str] = None, icon_size: int = 15,
                checkable: bool = False, parent=None) -> QPushButton:
    """Кнопка в едином стиле Graphite."""
    b = QPushButton(text, parent)
    obj = _KIND_OBJECT.get(kind or "", "")
    if obj:
        b.setObjectName(obj)
    elif small:
        b.setObjectName("Small")
    if icon:
        if icon_color:
            col = icon_color
        elif kind == "primary":
            col = T.PRIMARY_FG
        elif kind == "danger":
            col = "#FFFFFF"
        elif kind == "dangerghost":
            col = "#FF6B6F"
        elif kind == "success":
            col = T.OK
        elif kind == "warn":
            col = T.WARN
        elif kind == "icon":
            col = T.TEXT_2
        else:
            col = T.TEXT_1
        b.setIcon(icons.get_icon(icon, col, icon_size))
        b.setIconSize(QSize(icon_size, icon_size))
    if kind == "icon" and not text:
        b.setFixedSize(30, 30)
    b.setToolTip(tooltip or "")
    b.setCheckable(checkable)
    b.setCursor(Qt.PointingHandCursor)
    b.setFocusPolicy(Qt.NoFocus)
    return b


# ---------- заголовки ----------

class SectionLabel(QLabel):
    def __init__(self, text: str, parent=None):
        super().__init__(text.upper(), parent)
        self.setObjectName("SectionLabel")


class SectionHeader(QWidget):
    """Строка заголовка секции: «ДРОНЫ» + подсказка/счётчик справа."""

    def __init__(self, text: str, hint: str = "", parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.label = SectionLabel(text)
        lay.addWidget(self.label)
        lay.addStretch()
        self.hint = QLabel(hint)
        self.hint.setObjectName("SectionHint")
        lay.addWidget(self.hint)

    def set_hint(self, text: str):
        self.hint.setText(text)


# ---------- сегментированные переключатели ----------

class FlowLayout(QLayout):
    """Раскладка «в строку с переносом» (для чипов привязки и т.п.)."""

    def __init__(self, parent=None, margin: int = 0, spacing: int = 6):
        super().__init__(parent)
        self._items: list = []
        self.setContentsMargins(margin, margin, margin, margin)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        if 0 <= i < len(self._items):
            return self._items[i]
        return None

    def takeAt(self, i):
        if 0 <= i < len(self._items):
            return self._items.pop(i)
        return None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for it in self._items:
            size = size.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect, test_only):
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = eff.x(), eff.y(), 0
        sp = self.spacing()
        for it in self._items:
            w = it.widget()
            if w is not None and w.isHidden():
                continue
            hint = it.sizeHint()
            next_x = x + hint.width() + sp
            if next_x - sp > eff.right() and line_h > 0:
                x = eff.x()
                y += line_h + sp
                next_x = x + hint.width() + sp
                line_h = 0
            if not test_only:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y() + m.bottom()


class SegmentedTabs(QFrame):
    """Сегментированный переключатель (вкладки, режимы). Иконки + текст."""

    changed = Signal(int)

    def __init__(self, items: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: list[QPushButton] = []
        self._items = items
        for i, (icon_name, text) in enumerate(items):
            b = QPushButton(text)
            b.setObjectName("TabBtn")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setIconSize(QSize(15, 15))
            self._group.addButton(b, i)
            b.toggled.connect(self._on_toggled)
            lay.addWidget(b)
            self._buttons.append(b)
            self._refresh_icon(b, i, False)
        if self._buttons:
            self._buttons[0].setChecked(True)

    def _refresh_icon(self, b: QPushButton, i: int, checked: bool):
        icon_name = self._items[i][0]
        if icon_name:
            col = T.PRIMARY_FG if checked else T.TEXT_3
            b.setIcon(icons.get_icon(icon_name, col, 15))

    def _on_toggled(self, checked: bool):
        btn = self.sender()
        if isinstance(btn, QPushButton):
            try:
                i = self._buttons.index(btn)
            except ValueError:
                return
            self._refresh_icon(btn, i, checked)
            if checked:
                self.changed.emit(i)

    def set_current(self, index: int):
        if 0 <= index < len(self._buttons):
            self._buttons[index].setChecked(True)

    def current(self) -> int:
        for i, b in enumerate(self._buttons):
            if b.isChecked():
                return i
        return 0

    def button(self, index: int) -> QPushButton:
        return self._buttons[index]


class Segmented(QFrame):
    """Сегментированный выбор одного значения из 2–4 вариантов.

    items — список строк или (value, label). changed(str) отдаёт value.
    """

    changed = Signal(str)

    def __init__(self, items, value=None, parent=None):
        super().__init__(parent)
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._values: list[str] = []
        self._buttons: list[QPushButton] = []
        for it in items:
            if isinstance(it, (tuple, list)):
                val, label = str(it[0]), str(it[1])
            else:
                val = label = str(it)
            b = QPushButton(label)
            b.setObjectName("SegBtn")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            self._group.addButton(b, len(self._buttons))
            b.clicked.connect(self._on_clicked)
            lay.addWidget(b)
            self._values.append(val)
            self._buttons.append(b)
        target = value if value is not None else (self._values[0] if self._values else None)
        self._set_checked(target)

    def _set_checked(self, value):
        for v, b in zip(self._values, self._buttons):
            if v == str(value):
                b.setChecked(True)
                return

    def _on_clicked(self):
        btn = self.sender()
        if isinstance(btn, QPushButton):
            try:
                i = self._buttons.index(btn)
            except ValueError:
                return
            self.changed.emit(self._values[i])

    def value(self) -> str:
        for v, b in zip(self._values, self._buttons):
            if b.isChecked():
                return v
        return self._values[0] if self._values else ""

    def set_value(self, value: str, emit: bool = False):
        self._set_checked(value)
        if emit:
            self.changed.emit(self.value())

    def buttons(self):
        return list(self._buttons)


class SelectChip(QPushButton):
    """Пилюля-переключатель без галочки: выбран = залита белым/акцентом."""

    def __init__(self, text: str, value: Optional[str] = None, accent: bool = True,
                 parent=None):
        super().__init__(text, parent)
        self.value = value if value is not None else text
        self.setObjectName("ChipAccent" if accent else "Chip")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)


# ---------- пилюля статуса ----------

class _Dot(QWidget):
    def __init__(self, color: str = T.TEXT_3, size: int = 8, parent=None):
        super().__init__(parent)
        self._color = QColor(color)
        self.setFixedSize(size, size)

    def set_color(self, color: str):
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(self._color)
        p.drawEllipse(QRectF(0, 0, self.width(), self.height()))
        p.end()


class StatusPill(QFrame):
    """Пилюля статуса: точка цвета + текст. Без свечения и градиентов."""

    def __init__(self, icon: str = "link", text: str = "", color: str = T.TEXT_3, parent=None):
        super().__init__(parent)
        self.setObjectName("Pill")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 4, 11, 4)
        lay.setSpacing(6)
        self._dot = _Dot(color, 7)
        lay.addWidget(self._dot)
        self._icon = QLabel()
        self._icon.setFixedSize(14, 14)
        self._icon.hide()
        lay.addWidget(self._icon)
        self.text = QLabel(text)
        self.text.setObjectName("PillText")
        lay.addWidget(self.text)
        self._color = color
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.set_status(text, color, icon)

    def set_status(self, text: str, color: str, icon: Optional[str] = None):
        self._color = color
        self.text.setText(text)
        self._dot.set_color(color)
        if icon:
            self._icon.setPixmap(icons.get_pixmap(icon, color, 14))
        # цвет текста: нейтральный, если статус не задан явно
        self.text.setStyleSheet(
            f"color: {color if color != T.TEXT_3 else T.TEXT_2}; font-size: 11px; font-weight: 600;")


# ---------- индикаторы ----------

class BatteryBar(QWidget):
    """Плоский индикатор заряда: серый трек + насыщенная заливка."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._percent = -1.0
        self.setFixedHeight(5)
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_percent(self, p: float):
        self._percent = p
        self.update()

    @staticmethod
    def color_for(p: float) -> str:
        if p > 50:
            return T.OK
        if p > 20:
            return T.WARN
        return T.DANGER

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(0, 0, self.width(), self.height())
        rad = r.height() / 2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T.BG_4))
        p.drawRoundedRect(r, rad, rad)
        if self._percent < 0:
            p.end()
            return
        frac = max(0.03, min(1.0, self._percent / 100.0))
        w = max(r.height(), r.width() * frac)
        p.setBrush(QColor(self.color_for(self._percent)))
        p.drawRoundedRect(QRectF(r.left(), r.top(), w, r.height()), rad, rad)
        p.end()


class RingGauge(QWidget):
    """Круговой индикатор (заряд) с цифрой в центре."""

    def __init__(self, diameter: int = 52, parent=None):
        super().__init__(parent)
        self._value = -1.0
        self.setFixedSize(diameter, diameter)

    def set_value(self, v: float):
        self._value = v
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w = 4.0
        rect = QRectF(w / 2 + 1, w / 2 + 1, self.width() - w - 2, self.height() - w - 2)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(T.BG_4), w, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(rect, 0, 360 * 16)
        if self._value >= 0:
            col = QColor(BatteryBar.color_for(self._value))
            p.setPen(QPen(col, w, Qt.SolidLine, Qt.RoundCap))
            span = int(-360 * 16 * max(0.0, min(1.0, self._value / 100.0)))
            p.drawArc(rect, 90 * 16, span)
            txt = f"{self._value:.0f}"
        else:
            txt = "--"
        p.setPen(QColor(T.TEXT_1))
        p.setFont(T.mono_font(11, 600))
        p.drawText(self.rect(), Qt.AlignCenter, txt)
        p.end()


class Metric(QWidget):
    """Числовая метрика: моно-значение + мелкая подпись."""

    def __init__(self, caption: str, parent=None, value_size: int = 13):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(1)
        self.value = QLabel("--")
        self.value.setFont(T.mono_font(value_size, 600))
        self.value.setStyleSheet(f"color: {T.TEXT_1}; background: transparent;")
        self.cap = QLabel(caption.upper())
        self.cap.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 9px; font-weight: 600; letter-spacing: 0.6px; background: transparent;")
        lay.addWidget(self.value)
        lay.addWidget(self.cap)

    def set_value(self, text: str, color: Optional[str] = None):
        self.value.setText(text)
        self.value.setStyleSheet(f"color: {color or T.TEXT_1}; background: transparent;")


# ---------- аватар дрона ----------

class DroneAvatar(QWidget):
    """Плоский квадратный бейдж со скруглением и силуэтом дрона."""

    def __init__(self, size: int = 30, parent=None):
        super().__init__(parent)
        self._size = size
        self._color = QColor(T.TEXT_3)
        self.setFixedSize(size, size)

    def set_color(self, color: str):
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        bg = QColor(self._color)
        bg.setAlphaF(0.13)
        p.setBrush(bg)
        p.setPen(QPen(QColor(self._color.red(), self._color.green(), self._color.blue(), 80), 1.0))
        p.drawRoundedRect(r, 7, 7)
        pad = self.width() * 0.2
        icons.paint_icon(p, "drone",
                         QRectF(pad, pad, self.width() - 2 * pad, self.height() - 2 * pad),
                         self._color.lighter(112))
        p.end()


# ---------- карточка дрона ----------

class DroneCard(QFrame):
    """Плоская карточка дрона с живой телеметрией. Кликабельна."""

    clicked = Signal(str)

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.drone_name = name
        self._selected = False
        self._leader = False
        self._hover = False
        self._status_color = T.TEXT_3
        self.setMinimumHeight(98)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setAttribute(Qt.WA_StyledBackground, False)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 9, 10, 9)
        outer.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.avatar = DroneAvatar(28)
        head.addWidget(self.avatar)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.name_lbl = QLabel(name)
        self.name_lbl.setStyleSheet(f"color: {T.TEXT_1}; font-size: 13px; font-weight: 600; background: transparent;")
        col.addWidget(self.name_lbl)
        self.sub_lbl = QLabel("sysid —")
        self.sub_lbl.setStyleSheet(f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        col.addWidget(self.sub_lbl)
        head.addLayout(col)
        head.addStretch()
        self.leader_badge = QLabel("ЛИДЕР")
        self.leader_badge.setStyleSheet(
            f"color: {T.TEXT_1}; background: transparent; border: 1px solid {T.BORDER_STRONG};"
            f"border-radius: 4px; padding: 1px 5px; font-size: 9px; font-weight: 700; letter-spacing: 0.6px;")
        self.leader_badge.hide()
        head.addWidget(self.leader_badge)
        self.mode_lbl = QLabel("—")
        self.mode_lbl.setStyleSheet(self._badge_style(T.TEXT_2))
        head.addWidget(self.mode_lbl)
        outer.addLayout(head)

        row2 = QHBoxLayout()
        row2.setSpacing(7)
        self.arm_lbl = QLabel("ОФЛАЙН")
        self.arm_lbl.setStyleSheet(f"color: {T.TEXT_3}; font-size: 10px; font-weight: 700; letter-spacing: 0.5px; background: transparent;")
        row2.addWidget(self.arm_lbl)
        row2.addStretch()
        self.bat_bar = BatteryBar()
        self.bat_bar.setFixedWidth(70)
        row2.addWidget(self.bat_bar)
        self.bat_lbl = QLabel("--")
        self.bat_lbl.setFont(T.mono_font(10, 600))
        self.bat_lbl.setStyleSheet(f"color: {T.TEXT_2}; background: transparent;")
        self.bat_lbl.setFixedWidth(32)
        self.bat_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row2.addWidget(self.bat_lbl)
        outer.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(10)
        self.m_alt = Metric("Высота", value_size=12)
        self.m_spd = Metric("Скорость", value_size=12)
        self.m_sat = Metric("Спутн", value_size=12)
        self.m_gps = Metric("GPS", value_size=12)
        for m in (self.m_alt, self.m_spd, self.m_sat, self.m_gps):
            row3.addWidget(m)
        outer.addLayout(row3)

        self.coord_lbl = QLabel("—")
        self.coord_lbl.setFont(T.mono_font(9, 500))
        self.coord_lbl.setStyleSheet(f"color: {T.TEXT_3}; background: transparent;")
        outer.addWidget(self.coord_lbl)
        self.set_state({})

    @staticmethod
    def _badge_style(color: str) -> str:
        return (f"color: {color}; background: {T.BG_3};"
                f"border: 1px solid {T.BORDER}; border-radius: 4px;"
                f"padding: 1px 6px; font-size: 10px; font-weight: 600;")

    def enterEvent(self, event):
        self._hover = True
        self.update()

    def leaveEvent(self, event):
        self._hover = False
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.drone_name)
        super().mouseReleaseEvent(event)

    def set_selected(self, sel: bool):
        if self._selected != sel:
            self._selected = sel
            self.update()

    def set_leader(self, is_leader: bool):
        self._leader = is_leader
        self.leader_badge.setVisible(is_leader)
        self.update()

    def _set_arm_text(self, text: str, color: str):
        self.arm_lbl.setText(text)
        self.arm_lbl.setStyleSheet(
            f"color: {color}; font-size: 10px; font-weight: 700; letter-spacing: 0.5px; background: transparent;")

    def set_state(self, s: dict):
        connected = s.get("connected", False)
        armed = s.get("armed", False)
        mode = s.get("flight_mode", "—") if connected else "—"

        if not s or not connected:
            status = T.TEXT_3
        elif armed:
            status = T.OK
        else:
            status = T.WARN
        self._status_color = status
        self.avatar.set_color(status)

        self.mode_lbl.setText(mode)
        mode_color = T.TEXT_2
        if connected:
            if mode in ("GUIDED", "AUTO", "POSHOLD", "LOITER"):
                mode_color = T.ACCENT
            elif mode in ("RTL", "LAND"):
                mode_color = T.WARN
        self.mode_lbl.setStyleSheet(self._badge_style(mode_color))

        if not connected:
            self._set_arm_text("ОФЛАЙН", T.TEXT_3)
        elif armed:
            self._set_arm_text("ARMED", T.OK)
        else:
            self._set_arm_text("DISARM", T.WARN)

        bat = s.get("battery_remaining", -1)
        if connected and bat is not None and bat >= 0:
            self.bat_bar.set_percent(bat)
            self.bat_lbl.setText(f"{bat:.0f}%")
            self.bat_lbl.setStyleSheet(f"color: {BatteryBar.color_for(bat)}; background: transparent;")
        else:
            self.bat_bar.set_percent(-1)
            self.bat_lbl.setText("--")
            self.bat_lbl.setStyleSheet(f"color: {T.TEXT_3}; background: transparent;")

        sysid = s.get("sysid")
        self.sub_lbl.setText(f"sysid {sysid}" if sysid is not None else "sysid —")

        self.m_alt.set_value(f"{s.get('alt_m', 0):.1f} м" if connected else "--")
        spd = s.get("groundspeed_mps", 0.0)
        self.m_spd.set_value(f"{spd:.1f}" if connected else "--")
        self.m_sat.set_value(str(s.get("satellites", 0)) if connected else "--")
        fix = s.get("gps_fix_type", 0)
        if connected:
            fix_txt = {0: "нет", 1: "нет", 2: "2D", 3: "3D", 4: "RTK", 5: "RTK"}.get(fix, str(fix))
            self.m_gps.set_value(fix_txt, T.OK if fix >= 3 else T.WARN)
        else:
            self.m_gps.set_value("--")

        if connected and fix >= 3:
            lat, lon = s.get("lat", 0.0), s.get("lon", 0.0)
            ns = "N" if lat >= 0 else "S"
            ew = "E" if lon >= 0 else "W"
            self.coord_lbl.setText(f"{abs(lat):.5f}°{ns}  {abs(lon):.5f}°{ew}")
        else:
            self.coord_lbl.setText("нет GPS-фикса" if connected else "нет связи")
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        rad = 8.0
        if self._selected:
            fill, border, bw = QColor("#1E1E21"), QColor(T.TEXT_1), 1.5
        elif self._hover:
            fill, border, bw = QColor("#1F1F22"), QColor(T.BORDER_STRONG), 1.0
        else:
            fill, border, bw = QColor(T.BG_2), QColor(T.BORDER), 1.0
        p.setBrush(fill)
        p.setPen(QPen(border, bw))
        p.drawRoundedRect(r, rad, rad)

        # цветная полоса статуса слева
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(self._status_color))
        p.drawRoundedRect(QRectF(r.left(), r.top() + 10, 3.0, r.height() - 20), 1.5, 1.5)
        p.end()


# ---------- авиагоризонт ----------

class AttitudeIndicator(QWidget):
    """Мини-авиагоризонт: крен, тангаж, курс. Плоская графика."""

    def __init__(self, size: int = 132, parent=None):
        super().__init__(parent)
        self._roll = 0.0
        self._pitch = 0.0
        self._heading = 0.0
        self.setFixedSize(size, size)

    def set_attitude(self, roll_deg: float, pitch_deg: float, heading_deg: float = 0.0):
        self._roll = float(roll_deg or 0.0)
        self._pitch = float(pitch_deg or 0.0)
        self._heading = float(heading_deg or 0.0)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        radius = min(w, h) / 2.0 - 1.0

        clip = QPainterPath()
        clip.addEllipse(QPointF(cx, cy), radius, radius)
        p.save()
        p.setClipPath(clip)
        p.fillRect(self.rect(), QColor("#15171A"))

        # горизонт: поворот по крену, сдвиг по тангажу
        p.translate(cx, cy)
        p.rotate(-self._roll)
        px_per_deg = radius / 34.0
        offset = self._pitch * px_per_deg
        sky = QColor("#1B2634")
        ground = QColor("#2A2118")
        p.fillRect(QRectF(-radius * 2, -radius * 2 + offset, radius * 4, radius * 2), sky)
        p.fillRect(QRectF(-radius * 2, offset, radius * 4, radius * 2), ground)
        p.setPen(QPen(QColor("#D2D2D7"), 1.4))
        p.drawLine(QPointF(-radius * 2, offset), QPointF(radius * 2, offset))

        # лестница тангажа
        pen_minor = QPen(QColor(210, 210, 215, 110), 1.0)
        pen_major = QPen(QColor(230, 230, 235, 190), 1.3)
        fm = T.mono_font(7, 500)
        p.setFont(fm)
        for deg in range(-30, 31, 5):
            if deg == 0:
                continue
            y = offset - deg * px_per_deg
            if abs(y) > radius:
                continue
            major = (deg % 10 == 0)
            p.setPen(pen_major if major else pen_minor)
            half = radius * (0.42 if major else 0.22)
            p.drawLine(QPointF(-half, y), QPointF(half, y))
            if major:
                p.setPen(QColor(230, 230, 235, 200))
                txt = f"{abs(deg)}"
                p.drawText(QRectF(half + 4, y - 6, 24, 12), Qt.AlignLeft | Qt.AlignVCenter, txt)
                p.drawText(QRectF(-half - 28, y - 6, 24, 12), Qt.AlignRight | Qt.AlignVCenter, txt)
        p.restore()

        # неподвижный силуэт аппарата
        p.save()
        p.setClipPath(clip)
        p.setPen(QPen(QColor("#F4F4F6"), 2.2, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx - radius * 0.46, cy), QPointF(cx - radius * 0.16, cy))
        p.drawLine(QPointF(cx + radius * 0.16, cy), QPointF(cx + radius * 0.46, cy))
        p.drawLine(QPointF(cx - radius * 0.16, cy), QPointF(cx - radius * 0.10, cy + 5))
        p.drawLine(QPointF(cx + radius * 0.16, cy), QPointF(cx + radius * 0.10, cy + 5))
        p.setBrush(QColor("#F4F4F6"))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(cx, cy), 2.2, 2.2)
        p.restore()

        # шкала крена (риски) и указатель
        p.save()
        p.translate(cx, cy)
        p.setPen(QPen(QColor(255, 255, 255, 80), 1.2))
        for ang in (-60, -45, -30, -20, -10, 0, 10, 20, 30, 45, 60):
            rad_a = math.radians(ang)
            r0 = radius - (7 if ang in (0, 30, 60) else 4)
            r1 = radius - 1
            p.drawLine(QPointF(r0 * math.sin(rad_a), -r0 * math.cos(rad_a)),
                       QPointF(r1 * math.sin(rad_a), -r1 * math.cos(rad_a)))
        # указатель текущего крена
        p.rotate(self._roll)
        p.setPen(QPen(QColor(T.ACCENT), 2.0))
        p.drawLine(QPointF(0, -radius + 2), QPointF(0, -radius + 11))
        p.restore()

        # рамка + отметка курса
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(T.BORDER_STRONG), 1.5))
        p.drawEllipse(QPointF(cx, cy), radius, radius)
        hdg = int(round(self._heading)) % 360
        p.setPen(QColor(T.TEXT_1))
        p.setFont(T.mono_font(9, 600))
        badge = QRectF(cx - 22, cy + radius - 15, 44, 16)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(17, 17, 19, 220))
        p.drawRoundedRect(badge, 4, 4)
        p.setPen(QColor(T.TEXT_1))
        p.drawText(badge, Qt.AlignCenter, f"{hdg:03d}°")
        p.end()


# ---------- уведомления ----------

class ToastStack(QWidget):
    """Стопка всплывающих уведомлений поверх окна (правый верхний угол)."""

    _COLORS = {"info": T.ACCENT, "ok": T.OK, "warn": T.WARN, "error": T.DANGER,
               "success": T.OK}

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(6)
        self._lay.addStretch()
        self._items: list[QWidget] = []
        self.hide()
        self.raise_()

    def push(self, text: str, level: str = "info", timeout_ms: int = 6000,
             title: Optional[str] = None):
        color = self._COLORS.get(level, T.ACCENT)
        frame = QFrame(self)
        frame.setObjectName("Toast")
        frame.setStyleSheet(
            f"QFrame#Toast {{ background: #1E1E21; border: 1px solid {T.BORDER_STRONG};"
            f" border-left: 3px solid {color}; border-radius: 8px; }}")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(11, 7, 10, 7)
        lay.setSpacing(8)
        lbl = QLabel()
        lbl.setWordWrap(True)
        lbl.setMaximumWidth(330)
        if title:
            lbl.setText(f"<span style='color:{color}; font-weight:700;'>{title}</span><br>"
                        f"<span style='color:{T.TEXT_1};'>{text}</span>")
        else:
            lbl.setText(f"<span style='color:{T.TEXT_1};'>{text}</span>")
        lbl.setStyleSheet("font-size: 11px; background: transparent; border: none;")
        lay.addWidget(lbl, 1)
        self._lay.insertWidget(self._lay.count() - 1, frame)
        self._items.append(frame)
        while len(self._items) > 5:
            old = self._items.pop(0)
            old.setParent(None)
            old.deleteLater()
        frame.adjustSize()
        self.reposition()
        self.show()
        self.raise_()
        QTimer.singleShot(max(1500, timeout_ms), lambda f=frame: self._remove(f))

    def _remove(self, frame):
        if frame in self._items:
            self._items.remove(frame)
            frame.setParent(None)
            frame.deleteLater()
            if not self._items:
                self.hide()
            else:
                self.reposition()

    def reposition(self):
        parent = self.parentWidget()
        if parent is None:
            return
        width = 372
        height = sum(f.sizeHint().height() for f in self._items) + 6 * max(0, len(self._items) - 1) + 12
        self.setGeometry(parent.width() - width - 14, 56, width, height)
        for f in self._items:
            f.setFixedWidth(width)
        self.adjustSize()
