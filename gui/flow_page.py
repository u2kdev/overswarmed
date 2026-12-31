"""
flow_page.py — вкладка «Поток»: визуальный граф узлов + исполнитель.

Слева: палитра узлов по категориям (Источники / Действия / Утилиты), кнопки
«Демо», «Открыть…» / «Сохранить…» (missions/flows/*.json).
В центре: холст QGraphicsView с точечной сеткой:
  • узлы со скруглением 9 px, шапкой (иконка + цветная точка типа) и портами-
    кружками («Дроны» — нейтральный/белый, «Точка» — синий);
  • строки параметров с полями-значениями;
  • связи — кубические Безье (серые; активная/выбранная — белые);
  • перетаскивание узлов, панорама средней кнопкой/пробелом, зум колесом
    0.5–1.6, Delete удаляет узел, перетаскивание от выходного порта ко входу
    с проверкой типов/дублей/циклов (подсветка допустимых портов).
Справа: инспектор выбранного узла (описание, параметры, удалить) и панель
выполнения: «Запустить», «Стоп», статус, прогресс, журнал.
Во время выполнения узлы подсвечиваются: выполняется — белая рамка,
готов — зелёная точка, ошибка — красная.
"""

from __future__ import annotations

import html
import json
import sys
import time
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, Signal, QPointF, QRectF, QTimer
from PySide6.QtGui import QPainter, QColor, QPen, QPainterPath
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QScrollArea, QFrame,
    QGraphicsView, QGraphicsScene, QProgressBar, QTextEdit, QFileDialog, QSizePolicy,
    QLineEdit,
)

from gui import theme as T
from gui import icons
from gui import dialogs
from gui.panels import Card, Divider, Field, Panel
from gui.widgets import (
    clear_layout, make_spin, make_combo, make_button, SectionHeader, SectionLabel,
    SelectChip, FlowLayout,
)
from core.flow_engine import (
    FLOW_NODE_SPECS, BEHAVIOR_OPTIONS, FORMATION_OPTIONS, CONDITION_OPTIONS,
    PORT_COLORS, create_graph, add_node, get_node, remove_node, add_edge,
    would_cycle, topo_order, demo_graph, FlowExecutor, FlowError,
)

FLOWS_DIR = ROOT / "missions" / "flows"

NODE_W = 196.0
HEADER_H = 34.0
PORT_ROW_H = 22.0
PORT_R = 5.5
PARAM_ROW_H = 24.0
PAD_BOTTOM = 10.0
GRID_STEP = 24
ZOOM_MIN, ZOOM_MAX = 0.5, 1.6

PARAM_LABELS = {
    "lat": "Широта", "lon": "Долгота", "alt": "Высота, м",
    "timeout": "Таймаут, с", "seconds": "Секунды",
    "duration": "Длительность, с", "radius": "Радиус, м",
    "behavior": "Поведение", "drones": "Дроны",
    "formation": "Формация", "spacing": "Дистанция, м",
    "alt_step": "Шаг высоты, м", "mission": "Файл задания",
    "condition": "Условие", "value": "Значение",
}

# param -> (lo, hi, step, decimals, suffix)
PARAM_SPECS = {
    "lat": (-90.0, 90.0, 0.0001, 6, ""),
    "lon": (-180.0, 180.0, 0.0001, 6, ""),
    "alt": (1.0, 500.0, 1.0, 0, " м"),
    "timeout": (1.0, 600.0, 1.0, 0, " с"),
    "seconds": (0.5, 3600.0, 1.0, 1, " с"),
    "duration": (1.0, 3600.0, 1.0, 0, " с"),
    "radius": (1.0, 500.0, 1.0, 0, " м"),
    "spacing": (1.0, 50.0, 0.5, 1, " м"),
    "alt_step": (0.0, 20.0, 0.5, 1, " м"),
    "value": (0.0, 500.0, 1.0, 0, ""),
}

_CATEGORY_TITLES = (("source", "Источники"), ("action", "Действия"),
                    ("utility", "Утилиты"))


def _ptype(spec: dict, direction: str, port: str) -> Optional[str]:
    for name, _label in spec[direction]:
        if name == port:
            return name
    return None


def node_height(node: dict) -> float:
    spec = FLOW_NODE_SPECS.get(node.get("type", ""))
    if spec is None:
        return HEADER_H + 20
    port_rows = max(len(spec["inputs"]), len(spec["outputs"]), 1)
    params = node.get("params") or {}
    h = HEADER_H + port_rows * PORT_ROW_H
    if params:
        h += 6 + len(params) * PARAM_ROW_H
    return h + PAD_BOTTOM


def port_center(node: dict, direction: str, port_name: str) -> Optional[QPointF]:
    spec = FLOW_NODE_SPECS.get(node.get("type", ""))
    if spec is None:
        return None
    ports = spec["inputs"] if direction == "in" else spec["outputs"]
    for i, (name, _label) in enumerate(ports):
        if name == port_name:
            x = float(node["x"]) + (0.0 if direction == "in" else NODE_W)
            y = float(node["y"]) + HEADER_H + PORT_ROW_H * (i + 0.5)
            return QPointF(x, y)
    return None


def _fmt_param(v) -> str:
    if isinstance(v, (list, tuple)):
        return "все подключённые" if not v else f"выбрано: {len(v)}"
    if isinstance(v, bool):
        return "вкл" if v else "выкл"
    if isinstance(v, float):
        if abs(v - round(v)) < 1e-9:
            return str(int(round(v)))
        return f"{v:.4f}".rstrip("0").rstrip(".")
    return str(v)


# ---------- холст ----------

class FlowCanvas(QGraphicsView):
    """Холст графа: отрисовка узлов/связей и вся интерактивность."""

    nodeSelected = Signal(str)
    graphChanged = Signal()
    message = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        scene = QGraphicsScene()
        scene.setSceneRect(-600, -400, 3000, 1800)
        self.setScene(scene)
        self.setRenderHint(QPainter.Antialiasing, True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(420, 320)
        self.setStyleSheet(
            f"QGraphicsView {{ background: {T.BG_0}; border: 1px solid {T.BORDER};"
            f" border-radius: 10px; }}")

        self.graph: dict = create_graph()
        self.locked = False            # блокировка правок во время выполнения
        self._selected: Optional[str] = None
        self._hover_port: Optional[tuple] = None
        self._link_from: Optional[tuple] = None   # (node_id, port)
        self._link_pos: Optional[QPointF] = None
        self._drag_node: Optional[str] = None
        self._drag_off = QPointF(0, 0)
        self._pan = False
        self._pan_last = QPointF(0, 0)
        self._space = False
        self._zoom = 1.0
        self._node_states: dict[str, str] = {}

    # ---------- граф ----------

    def set_graph(self, graph: dict):
        g = graph if isinstance(graph, dict) else create_graph()
        g.setdefault("nodes", [])
        g.setdefault("edges", [])
        self.graph = g
        self._selected = None
        self._node_states = {}
        self._link_from = None
        self._drag_node = None
        self.update()
        self.nodeSelected.emit("")
        self.graphChanged.emit()

    def select(self, node_id: Optional[str]):
        nid = str(node_id) if node_id else None
        if self._selected == nid:
            return
        self._selected = nid
        self.update()
        self.nodeSelected.emit(nid or "")

    def set_node_state(self, node_id: str, status: str):
        if not node_id:
            return
        self._node_states[str(node_id)] = str(status)
        self.update()

    def clear_node_states(self):
        self._node_states = {}
        self.update()

    def fit_content(self):
        nodes = self.graph.get("nodes") or []
        if not nodes:
            self.resetTransform()
            self._zoom = 1.0
            self.centerOn(300, 150)
            return
        rects = [QRectF(float(n["x"]), float(n["y"]), NODE_W, node_height(n))
                 for n in nodes]
        union = rects[0]
        for r in rects[1:]:
            union = union.united(r)
        union = union.adjusted(-50, -50, 50, 50)
        vw, vh = self.viewport().width(), self.viewport().height()
        if vw <= 10 or vh <= 10:
            return
        z = min(vw / max(union.width(), 1.0), vh / max(union.height(), 1.0))
        z = max(ZOOM_MIN, min(1.0, z))
        self._zoom = z
        self.resetTransform()
        self.scale(z, z)
        self.centerOn(union.center())

    # ---------- отрисовка ----------

    def drawBackground(self, painter: QPainter, rect: QRectF):
        painter.fillRect(rect, QColor(T.BG_0))
        painter.setPen(QPen(QColor(255, 255, 255, 20), 1.0))
        x0 = int(rect.left() // GRID_STEP) * GRID_STEP
        y0 = int(rect.top() // GRID_STEP) * GRID_STEP
        for x in range(x0, int(rect.right()) + GRID_STEP, GRID_STEP):
            for y in range(y0, int(rect.bottom()) + GRID_STEP, GRID_STEP):
                painter.drawPoint(QPointF(x, y))

    def drawForeground(self, painter: QPainter, rect: QRectF):
        painter.setRenderHint(QPainter.Antialiasing, True)
        for e in self.graph.get("edges", []):
            self._draw_edge(painter, e)
        if self._link_from and self._link_pos is not None:
            src = get_node(self.graph, self._link_from[0])
            if src is not None:
                p0 = port_center(src, "out", self._link_from[1])
                if p0 is not None:
                    path = QPainterPath(p0)
                    dx = max(40.0, abs(self._link_pos.x() - p0.x()) * 0.5)
                    path.cubicTo(p0.x() + dx, p0.y(),
                                 self._link_pos.x() - dx, self._link_pos.y(),
                                 self._link_pos.x(), self._link_pos.y())
                    painter.setPen(QPen(QColor(T.ACCENT), 1.8, Qt.DashLine))
                    painter.setBrush(Qt.NoBrush)
                    painter.drawPath(path)
        nodes = self.graph.get("nodes", [])
        for n in nodes:
            if n["id"] != self._selected:
                self._draw_node(painter, n)
        for n in nodes:
            if n["id"] == self._selected:
                self._draw_node(painter, n)

    def _draw_edge(self, painter: QPainter, e: dict):
        sn = get_node(self.graph, e.get("src", ""))
        dn = get_node(self.graph, e.get("dst", ""))
        if sn is None or dn is None:
            return
        p0 = port_center(sn, "out", e.get("src_port", ""))
        p1 = port_center(dn, "in", e.get("dst_port", ""))
        if p0 is None or p1 is None:
            return
        hot = bool(self._selected) and (e.get("src") == self._selected
                                        or e.get("dst") == self._selected)
        hot = hot or (self._node_states.get(e.get("src", "")) == "running"
                      or self._node_states.get(e.get("dst", "")) == "running")
        col = QColor(T.TEXT_1) if hot else QColor(T.BORDER_STRONG)
        width = 1.8 if hot else 1.5
        path = QPainterPath(p0)
        dx = max(46.0, abs(p1.x() - p0.x()) * 0.45)
        path.cubicTo(p0.x() + dx, p0.y(), p1.x() - dx, p1.y(), p1.x(), p1.y())
        painter.setPen(QPen(col, width, Qt.SolidLine, Qt.RoundCap))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

    def _connected_ports(self, node_id: str, direction: str) -> set:
        if direction == "in":
            return {e.get("dst_port") for e in self.graph.get("edges", [])
                    if e.get("dst") == node_id}
        return {e.get("src_port") for e in self.graph.get("edges", [])
                if e.get("src") == node_id}

    def _is_valid_target(self, node_id: str, port: str) -> bool:
        if self._link_from is None:
            return False
        src_id, src_port = self._link_from
        sn = get_node(self.graph, src_id)
        dn = get_node(self.graph, node_id)
        if sn is None or dn is None or sn["id"] == dn["id"]:
            return False
        st = _ptype(FLOW_NODE_SPECS[sn["type"]], "outputs", src_port)
        dt = _ptype(FLOW_NODE_SPECS[dn["type"]], "inputs", port)
        if st is None or dt is None or st != dt:
            return False
        for e in self.graph.get("edges", []):
            if e.get("dst") == node_id and e.get("dst_port") == port:
                return False
        if would_cycle(self.graph, src_id, node_id):
            return False
        return True

    def _draw_node(self, painter: QPainter, node: dict):
        spec = FLOW_NODE_SPECS.get(node.get("type", ""))
        if spec is None:
            return
        x, y = float(node["x"]), float(node["y"])
        h = node_height(node)
        rect = QRectF(x, y, NODE_W, h)
        state = self._node_states.get(node["id"])
        selected = node["id"] == self._selected
        running = state == "running"

        painter.setPen(QPen(QColor(T.TEXT_1) if (selected or running)
                            else QColor(T.BORDER_STRONG),
                            1.8 if (selected or running) else 1.0))
        painter.setBrush(QColor(T.BG_2))
        painter.drawRoundedRect(rect, 9, 9)

        painter.setPen(QPen(QColor(T.BORDER), 1.0))
        painter.drawLine(QPointF(x + 1, y + HEADER_H), QPointF(x + NODE_W - 1, y + HEADER_H))

        icons.paint_icon(painter, spec["icon"], QRectF(x + 9, y + 9, 16, 16),
                         QColor(spec["color"]))
        painter.setPen(QColor(T.TEXT_1))
        painter.setFont(T.ui_font(11, 600))
        painter.drawText(QRectF(x + 31, y + 3, NODE_W - 58, HEADER_H - 6),
                         Qt.AlignLeft | Qt.AlignVCenter, spec["title"])

        dot_col = {"done": T.OK, "error": T.DANGER}.get(state, spec["color"])
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(dot_col))
        painter.drawEllipse(QPointF(x + NODE_W - 15, y + HEADER_H / 2), 3.4, 3.4)

        self._draw_ports(painter, node, spec, "in")
        self._draw_ports(painter, node, spec, "out")
        self._draw_params(painter, node)

    def _draw_ports(self, painter: QPainter, node: dict, spec: dict, direction: str):
        ports = spec["inputs"] if direction == "in" else spec["outputs"]
        connected = self._connected_ports(node["id"], direction)
        for name, label in ports:
            c = port_center(node, direction, name)
            if c is None:
                continue
            col = QColor(PORT_COLORS.get(name, "#F4F4F6"))
            linked = name in connected
            valid = self._is_valid_target(node["id"], name)
            hovered = self._hover_port == (node["id"], direction, name)
            r = PORT_R + (1.6 if (hovered or valid) else 0.0)
            if linked:
                painter.setPen(QPen(col, 1.8))
                painter.setBrush(col)
            elif valid or hovered:
                painter.setPen(QPen(QColor(T.ACCENT), 1.8))
                painter.setBrush(QColor(T.BG_3))
            else:
                painter.setPen(QPen(col, 1.4))
                painter.setBrush(QColor(T.BG_0))
            painter.drawEllipse(c, r, r)

            painter.setPen(QColor(T.TEXT_3))
            painter.setFont(T.ui_font(8, 500))
            if direction == "in":
                painter.drawText(QRectF(node["x"] + 13, c.y() - 8, NODE_W - 26, 16),
                                 Qt.AlignLeft | Qt.AlignVCenter, label)
            else:
                painter.drawText(QRectF(node["x"] + 13, c.y() - 8, NODE_W - 26, 16),
                                 Qt.AlignRight | Qt.AlignVCenter, label)

    def _draw_params(self, painter: QPainter, node: dict):
        spec = FLOW_NODE_SPECS.get(node.get("type", ""))
        params = node.get("params") or {}
        if spec is None or not params:
            return
        y = float(node["y"]) + HEADER_H + \
            max(len(spec["inputs"]), len(spec["outputs"]), 1) * PORT_ROW_H + 6
        for pname, pval in params.items():
            label = PARAM_LABELS.get(pname, pname)
            row = QRectF(float(node["x"]) + 8, y + 2, NODE_W - 16, PARAM_ROW_H - 4)
            painter.setPen(QPen(QColor(T.BORDER), 1.0))
            painter.setBrush(QColor(T.BG_3))
            painter.drawRoundedRect(row, 4, 4)
            painter.setPen(QColor(T.TEXT_3))
            painter.setFont(T.ui_font(8, 500))
            painter.drawText(QRectF(row.left() + 6, row.top(), row.width() * 0.5,
                                    row.height()),
                             Qt.AlignLeft | Qt.AlignVCenter, label)
            painter.setPen(QColor(T.TEXT_1))
            painter.setFont(T.mono_font(9, 600))
            painter.drawText(QRectF(row.left() + row.width() * 0.48, row.top(),
                                    row.width() * 0.5 - 6, row.height()),
                             Qt.AlignRight | Qt.AlignVCenter, _fmt_param(pval))
            y += PARAM_ROW_H

    # ---------- hit-test ----------

    def _node_at(self, pt: QPointF) -> Optional[dict]:
        for n in reversed(self.graph.get("nodes", [])):
            if QRectF(float(n["x"]), float(n["y"]), NODE_W, node_height(n)).contains(pt):
                return n
        return None

    def _port_at(self, pt: QPointF, radius: float = 10.0,
                 inputs_only: bool = False) -> Optional[tuple]:
        best, best_d = None, radius
        for n in self.graph.get("nodes", []):
            spec = FLOW_NODE_SPECS.get(n.get("type", ""))
            if spec is None:
                continue
            directions = ("in",) if inputs_only else ("in", "out")
            for direction in directions:
                ports = spec["inputs"] if direction == "in" else spec["outputs"]
                for name, _label in ports:
                    c = port_center(n, direction, name)
                    if c is None:
                        continue
                    d = ((c.x() - pt.x()) ** 2 + (c.y() - pt.y()) ** 2) ** 0.5
                    if d <= best_d:
                        best, best_d = (n["id"], direction, name), d
        return best

    # ---------- мышь ----------

    def mousePressEvent(self, event):
        self.setFocus()
        pos = event.position()
        if event.button() == Qt.MiddleButton or \
                (event.button() == Qt.LeftButton and self._space):
            self._pan = True
            self._pan_last = pos
            self.viewport().setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            pt = self.mapToScene(pos.toPoint())
            port = self._port_at(pt, radius=11.0)
            if port is not None:
                node_id, direction, name = port
                self.select(node_id)
                if direction == "out" and not self.locked:
                    self._link_from = (node_id, name)
                    self._link_pos = pt
                    self.viewport().setCursor(Qt.CrossCursor)
                event.accept()
                return
            node = self._node_at(pt)
            if node is not None:
                self.select(node["id"])
                if not self.locked:
                    self._drag_node = node["id"]
                    self._drag_off = pt - QPointF(float(node["x"]), float(node["y"]))
                event.accept()
                return
            self.select("")
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position()
        pt = self.mapToScene(pos.toPoint())
        if self._pan:
            dx = pos.x() - self._pan_last.x()
            dy = pos.y() - self._pan_last.y()
            self._pan_last = pos
            hbar = self.horizontalScrollBar()
            vbar = self.verticalScrollBar()
            hbar.setValue(hbar.value() - int(dx))
            vbar.setValue(vbar.value() - int(dy))
            event.accept()
            return
        if self._drag_node is not None:
            node = get_node(self.graph, self._drag_node)
            if node is not None:
                node["x"] = float(pt.x() - self._drag_off.x())
                node["y"] = float(pt.y() - self._drag_off.y())
                self.update()
            event.accept()
            return
        if self._link_from is not None:
            self._link_pos = pt
            self._hover_port = self._port_at(pt, radius=15.0, inputs_only=True)
            self.update()
            event.accept()
            return
        hp = self._port_at(pt, radius=9.0)
        if hp != self._hover_port:
            self._hover_port = hp
            self.update()
        if hp is not None:
            self.viewport().setCursor(Qt.PointingHandCursor)
        elif self._space:
            self.viewport().setCursor(Qt.OpenHandCursor)
        else:
            self.viewport().setCursor(Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        pos = event.position()
        if event.button() in (Qt.MiddleButton, Qt.LeftButton) and self._pan:
            self._pan = False
            self.viewport().setCursor(
                Qt.OpenHandCursor if self._space else Qt.ArrowCursor)
            event.accept()
            return
        if event.button() == Qt.LeftButton:
            if self._link_from is not None:
                pt = self.mapToScene(pos.toPoint())
                self._try_connect(pt)
                self._link_from = None
                self._link_pos = None
                self._hover_port = None
                self.viewport().setCursor(Qt.ArrowCursor)
                self.update()
                event.accept()
                return
            if self._drag_node is not None:
                self._drag_node = None
                self.graphChanged.emit()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        factor = 1.12 if delta > 0 else 1.0 / 1.12
        new_zoom = max(ZOOM_MIN, min(ZOOM_MAX, self._zoom * factor))
        if abs(new_zoom - self._zoom) < 1e-6:
            event.accept()
            return
        self._zoom = new_zoom
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.resetTransform()
        self.scale(new_zoom, new_zoom)
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Space:
            self._space = True
            self.viewport().setCursor(Qt.OpenHandCursor)
            event.accept()
            return
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            if self._selected and not self.locked:
                remove_node(self.graph, self._selected)
                self._selected = None
                self.nodeSelected.emit("")
                self.graphChanged.emit()
                self.message.emit("Узел удалён")
                event.accept()
                return
        if event.key() == Qt.Key_Escape:
            if self._link_from is not None:
                self._link_from = None
                self._link_pos = None
                self._hover_port = None
                self.update()
                event.accept()
                return
            if self._selected:
                self.select("")
                event.accept()
                return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key_Space:
            self._space = False
            self.viewport().setCursor(
                Qt.CrossCursor if self._link_from else Qt.ArrowCursor)
            event.accept()
            return
        super().keyReleaseEvent(event)

    def leaveEvent(self, event):
        self._hover_port = None
        self.update()
        super().leaveEvent(event)

    def _try_connect(self, pt: QPointF):
        src_id, src_port = self._link_from
        target = self._port_at(pt, radius=16.0, inputs_only=True)
        if target is None:
            node = self._node_at(pt)
            if node is not None and node["id"] != src_id:
                src = get_node(self.graph, src_id)
                if src is not None:
                    st = _ptype(FLOW_NODE_SPECS[src["type"]], "outputs", src_port)
                    spec = FLOW_NODE_SPECS[node["type"]]
                    for name, _label in spec["inputs"]:
                        if _ptype(spec, "inputs", name) == st:
                            target = (node["id"], "in", name)
                            break
        if target is None:
            return
        dst_id, _dir, dst_port = target
        edge = add_edge(self.graph, src_id, src_port, dst_id, dst_port)
        if edge is None:
            self.message.emit("Связь отклонена: несовместимые типы, вход занят "
                              "или появится цикл")
        else:
            self.message.emit("Связь добавлена")
            self.graphChanged.emit()


# ---------- страница ----------

class FlowPage:
    """Логика и виджеты вкладки «Поток» (палитра, холст, инспектор, запуск)."""

    def __init__(self, win):
        self.win = win
        self.graph: dict = demo_graph()
        self.executor: Optional[FlowExecutor] = None
        self._selected: Optional[str] = None
        self._updating = False
        self._drones: list[str] = []
        self._fitted = False

        self.widget = self._build()
        self.canvas.set_graph(self.graph)
        self._refresh_drones()
        self._update_run_buttons()
        QTimer.singleShot(80, self._fit_once)

    # ---------- построение ----------

    def _build(self) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.left_panel = Panel(margins=(0, 0, 0, 0), radius=10, spacing=0)
        self.left_panel.setFixedWidth(228)
        self.left_panel.body().addWidget(self._build_left())

        self.canvas = FlowCanvas()
        self.canvas.nodeSelected.connect(self._on_node_selected)
        self.canvas.graphChanged.connect(self._on_graph_changed)
        self.canvas.message.connect(self._on_canvas_message)

        self.right_panel = Panel(margins=(0, 0, 0, 0), radius=10, spacing=0)
        self.right_panel.setFixedWidth(330)
        self.right_panel.body().addWidget(self._build_right())

        lay.addWidget(self.left_panel)
        lay.addWidget(self.canvas, 1)
        lay.addWidget(self.right_panel)
        return w

    def _build_left(self) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 10, 12)
        lay.setSpacing(8)

        self.head = SectionHeader("Палитра узлов", "клик — добавить")
        lay.addWidget(self.head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName("Transparent")
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 4, 0)
        cl.setSpacing(5)
        for cat, title in _CATEGORY_TITLES:
            cl.addWidget(SectionLabel(title))
            for ntype, spec in FLOW_NODE_SPECS.items():
                if spec.get("category") != cat:
                    continue
                b = make_button(spec["title"], icon=spec["icon"], kind="secondary",
                                icon_color=spec["color"],
                                tooltip=spec.get("desc", ""))
                b.clicked.connect(lambda _checked=False, t=ntype: self._add_node(t))
                cl.addWidget(b)
        cl.addStretch(1)
        scroll.setWidget(content)
        lay.addWidget(scroll, 1)

        self.btn_demo = make_button("Демо", icon="flow", kind="secondary")
        self.btn_demo.setToolTip("Загрузить демо-поток: Флот → Взлёт → "
                                 "Полёт к точке → Орбита → RTL")
        self.btn_demo.clicked.connect(self._load_demo)
        lay.addWidget(self.btn_demo)

        r = QHBoxLayout()
        r.setSpacing(6)
        self.btn_open = make_button("Открыть…", icon="folder", kind="secondary", small=True)
        self.btn_open.setToolTip("Открыть граф из missions/flows/*.json")
        self.btn_open.clicked.connect(self._open_dialog)
        self.btn_save = make_button("Сохранить…", icon="save", kind="secondary", small=True)
        self.btn_save.setToolTip("Сохранить граф в missions/flows/*.json")
        self.btn_save.clicked.connect(self._save_dialog)
        r.addWidget(self.btn_open, 1)
        r.addWidget(self.btn_save, 1)
        lay.addLayout(r)

        hint = QLabel("Граф — обычный JSON; при запуске узлы выполняются "
                      "в топологическом порядке.")
        hint.setWordWrap(True)
        hint.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        lay.addWidget(hint)
        return w

    def _build_right(self) -> QWidget:
        w = QWidget()
        w.setObjectName("Transparent")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 10, 12)
        lay.setSpacing(8)

        self.insp_head = SectionHeader("Инспектор", "—")
        lay.addWidget(self.insp_head)

        self.insp_hint = QLabel("Выберите узел на холсте, чтобы отредактировать "
                                "его параметры.")
        self.insp_hint.setWordWrap(True)
        self.insp_hint.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 11px; background: transparent; padding: 2px;")
        lay.addWidget(self.insp_hint)

        self.insp_card = Card(margins=(10, 10, 10, 10), spacing=8)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.insp_icon = QLabel()
        self.insp_icon.setFixedSize(20, 20)
        row.addWidget(self.insp_icon, 0, Qt.AlignVCenter)
        self.insp_title = QLabel("")
        self.insp_title.setObjectName("CardTitle")
        row.addWidget(self.insp_title, 1, Qt.AlignVCenter)
        self.insp_card.add_layout(row)
        self.insp_desc = QLabel("")
        self.insp_desc.setWordWrap(True)
        self.insp_desc.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        self.insp_card.add(self.insp_desc)

        self.params_holder = QVBoxLayout()
        self.params_holder.setContentsMargins(0, 0, 0, 0)
        self.params_holder.setSpacing(8)
        self.insp_card.add_layout(self.params_holder)

        self.btn_del_node = make_button("Удалить узел", icon="trash",
                                        kind="dangerghost", small=True)
        self.btn_del_node.clicked.connect(self._delete_selected)
        self.insp_card.add(self.btn_del_node)
        self.insp_card.hide()
        lay.addWidget(self.insp_card)

        lay.addWidget(Divider())

        self.run_head = SectionHeader("Выполнение потока", "готово")
        lay.addWidget(self.run_head)

        rc = Card(margins=(10, 10, 10, 10), spacing=8)
        r = QHBoxLayout()
        r.setSpacing(6)
        self.btn_run = make_button("Запустить", icon="play", kind="primary")
        self.btn_run.setToolTip(
            "Выполнить граф: дроны на земле будут автоматически взведены")
        self.btn_run.clicked.connect(self._run)
        self.btn_stop = make_button("Стоп", icon="stop", kind="secondary")
        self.btn_stop.setToolTip("Остановить поток: дроны перейдут в LOITER")
        self.btn_stop.clicked.connect(self._stop)
        r.addWidget(self.btn_run, 1)
        r.addWidget(self.btn_stop, 1)
        rc.add_layout(r)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(5)
        rc.add(self.bar)

        self.run_status = QLabel("Готово к запуску")
        self.run_status.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 11px; background: transparent;")
        self.run_status.setWordWrap(True)
        rc.add(self.run_status)

        self.logbox = QTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setStyleSheet(
            f"QTextEdit {{ background: #141416; border: 1px solid {T.BORDER};"
            f" border-radius: 8px; padding: 6px; font-family: '{T.FONT_MONO}';"
            " font-size: 10px; }}")
        self.logbox.document().setMaximumBlockCount(400)
        rc.body().addWidget(self.logbox, 1)
        lay.addWidget(rc, 1)
        return w

    # ---------- палитра / граф ----------

    def _add_node(self, ntype: str):
        if self.canvas.locked:
            self.win.toast("Дождитесь окончания выполнения потока", "warn", title="Поток")
            return
        nodes = self.graph.get("nodes", [])
        x = 120.0 + (len(nodes) % 4) * 235.0
        y = 80.0 + ((len(nodes) // 4) % 4) * 165.0
        node = add_node(self.graph, ntype, x, y)
        self.canvas.select(node["id"])
        self.canvas.update()
        self._on_graph_changed()
        self.win.add_log(f"Добавлен узел «{FLOW_NODE_SPECS[ntype]['title']}»", "info")

    def _load_demo(self):
        if self.canvas.locked:
            return
        self.graph = demo_graph()
        self.canvas.set_graph(self.graph)
        self._fit_once()
        self._on_graph_changed()
        self.win.add_log("Загружен демо-поток: Флот → Взлёт → Полёт к точке → "
                         "Орбита → RTL", "info")
        self.win.toast("Демо-поток загружен", "info", title="Поток")

    def _fit_once(self):
        if self.canvas.viewport().width() > 10:
            self.canvas.fit_content()
            self._fitted = True

    def on_tab_shown(self):
        if not self._fitted:
            self._fit_once()
        self._update_run_buttons()

    def _on_canvas_message(self, text: str):
        self.win.add_log(text, "info")

    def _on_graph_changed(self):
        nodes = self.graph.get("nodes", [])
        edges = self.graph.get("edges", [])
        self.head.set_hint(f"{len(nodes)} узлов · {len(edges)} связей")
        self._update_run_buttons()

    # ---------- инспектор ----------

    def _on_node_selected(self, node_id: str):
        self._selected = node_id or None
        self._fill_inspector()

    def _fill_inspector(self):
        node = get_node(self.graph, self._selected) if self._selected else None
        if node is None:
            self.insp_card.hide()
            self.insp_hint.show()
            self.insp_head.set_hint("—")
            return
        spec = FLOW_NODE_SPECS.get(node.get("type", ""))
        if spec is None:
            self.insp_card.hide()
            self.insp_hint.show()
            return
        self.insp_hint.hide()
        self.insp_card.show()
        self.insp_head.set_hint(spec["title"])
        self.insp_icon.setPixmap(icons.get_pixmap(spec["icon"], spec["color"], 18))
        self.insp_title.setText(spec["title"])
        self.insp_desc.setText(spec.get("desc", ""))
        self._fill_params(node)

    def _fill_params(self, node: dict):
        clear_layout(self.params_holder)
        self._updating = True
        try:
            params = node.get("params") or {}
            if not params:
                hint = QLabel("У узла нет параметров")
                hint.setStyleSheet(
                    f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
                self.params_holder.addWidget(hint)
                return
            for pname, pval in params.items():
                label = PARAM_LABELS.get(pname, pname)
                if pname == "behavior":
                    combo = make_combo([(k, v) for k, v in BEHAVIOR_OPTIONS.items()])
                    idx = combo.findData(str(pval))
                    combo.setCurrentIndex(max(0, idx))
                    combo.currentIndexChanged.connect(
                        lambda _i, n=node, p=pname:
                        self._on_param_change(n, p, combo.currentData()))
                    widget: QWidget = combo
                elif pname == "formation":
                    combo = make_combo([(k, v) for k, v in FORMATION_OPTIONS.items()])
                    idx = combo.findData(str(pval))
                    combo.setCurrentIndex(max(0, idx))
                    combo.currentIndexChanged.connect(
                        lambda _i, n=node, p=pname:
                        self._on_param_change(n, p, combo.currentData()))
                    widget = combo
                elif pname == "condition":
                    combo = make_combo([(k, v) for k, v in CONDITION_OPTIONS.items()])
                    idx = combo.findData(str(pval))
                    combo.setCurrentIndex(max(0, idx))
                    combo.currentIndexChanged.connect(
                        lambda _i, n=node, p=pname:
                        self._on_param_change(n, p, combo.currentData()))
                    widget = combo
                elif pname == "mission" or isinstance(pval, str):
                    edit = QLineEdit("" if pval is None else str(pval))
                    if pname == "mission":
                        edit.setPlaceholderText("пусто — текущее задание вкладки «Миссия»")
                        edit.setToolTip("Имя файла из missions/ (например square.json) "
                                        "или пусто — задание с вкладки «Миссия»")
                    else:
                        edit.setText(str(pval))
                    edit.editingFinished.connect(
                        lambda e=edit, n=node, p=pname:
                        self._on_param_change(n, p, e.text().strip()))
                    widget = edit
                elif pname == "drones":
                    widget = self._build_fleet_chips(node)
                else:
                    lo, hi, step, dec, suffix = PARAM_SPECS.get(
                        pname, (0.0, 1_000_000.0, 1.0, 1, ""))
                    try:
                        val = float(pval)
                    except (TypeError, ValueError):
                        val = 0.0
                    spin = make_spin(val, lo, hi, step, dec, suffix)
                    spin.valueChanged.connect(
                        lambda v, n=node, p=pname: self._on_param_change(n, p, float(v)))
                    widget = spin
                self.params_holder.addWidget(Field(label, widget))
        finally:
            self._updating = False

    def _build_fleet_chips(self, node: dict) -> QWidget:
        holder = QWidget()
        holder.setObjectName("Transparent")
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        flow = FlowLayout(spacing=5)
        lay.addLayout(flow)
        selected = list(node.get("params", {}).get("drones") or [])
        if self._drones:
            for n in self._drones:
                chip = SelectChip(n, n, accent=True)
                chip.setChecked(n in selected)
                chip.toggled.connect(
                    lambda checked, name=n, nd=node: self._on_fleet_toggle(nd, name, checked))
                flow.addWidget(chip)
        else:
            hint = QLabel("Дроны настраиваются на вкладке «Дроны»")
            hint.setStyleSheet(
                f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
            lay.addWidget(hint)
        hint2 = QLabel("Пусто — все подключённые дроны")
        hint2.setStyleSheet(
            f"color: {T.TEXT_3}; font-size: 10px; background: transparent;")
        lay.addWidget(hint2)
        return holder

    def _on_param_change(self, node: dict, pname: str, value):
        if self._updating:
            return
        node.setdefault("params", {})[pname] = value
        self.canvas.update()
        self._on_graph_changed()

    def _on_fleet_toggle(self, node: dict, name: str, checked: bool):
        if self._updating:
            return
        cur = list(node.get("params", {}).get("drones") or [])
        if checked and name not in cur:
            cur.append(name)
        elif not checked and name in cur:
            cur.remove(name)
        node.setdefault("params", {})["drones"] = cur
        self.canvas.update()

    def refresh_drones(self):
        """Обновить чипы флота после применения новой конфигурации."""
        names = [str(d.get("name", "")) for d in self.win.cfg.get("drones", [])
                 if isinstance(d, dict) and d.get("name")]
        if names == self._drones:
            return
        self._drones = names
        node = get_node(self.graph, self._selected) if self._selected else None
        if node is not None and node.get("type") == "fleet":
            self._fill_inspector()

    def _refresh_drones(self):
        self._drones = [str(d.get("name", "")) for d in self.win.cfg.get("drones", [])
                        if isinstance(d, dict) and d.get("name")]

    def _delete_selected(self):
        if not self._selected:
            return
        if self.canvas.locked:
            self.win.toast("Дождитесь окончания выполнения потока", "warn", title="Поток")
            return
        node = get_node(self.graph, self._selected)
        remove_node(self.graph, self._selected)
        self.canvas.select("")
        self.canvas.update()
        self._on_graph_changed()
        title = FLOW_NODE_SPECS.get(node["type"], {}).get("title", "узел") if node else "узел"
        self.win.add_log(f"Узел «{title}» удалён", "info")

    # ---------- файл графа ----------

    def _open_dialog(self):
        FLOWS_DIR.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getOpenFileName(
            self.widget, "Открыть поток", str(FLOWS_DIR),
            "Поток (*.json);;Все файлы (*)")
        if path:
            self.load_from_file(path)

    def load_from_file(self, path) -> bool:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(data, dict) or "nodes" not in data:
                raise ValueError("ожидался объект с ключом «nodes»")
            graph = {"nodes": list(data.get("nodes") or []),
                     "edges": list(data.get("edges") or [])}
            for n in graph["nodes"]:
                if not isinstance(n, dict) or n.get("type") not in FLOW_NODE_SPECS:
                    raise ValueError(f"неизвестный тип узла: {n.get('type')!r}")
                n.setdefault("params", {})
                n["x"] = float(n.get("x", 0))
                n["y"] = float(n.get("y", 0))
        except Exception as e:  # noqa: BLE001
            dialogs.show_error(self.win, "Открытие потока",
                               f"Не удалось загрузить граф: {e}", str(path))
            return False
        if self.canvas.locked:
            self.win.toast("Дождитесь окончания выполнения потока", "warn", title="Поток")
            return False
        self.graph = graph
        self.canvas.set_graph(self.graph)
        self._fit_once()
        self._on_graph_changed()
        self.win.add_log(f"Поток загружен: {Path(path).name}", "ok")
        self.win.toast(f"Загружено: {Path(path).name}", "ok", title="Поток")
        try:
            self.win.logger.log_event("flow_open", text=str(path))
        except Exception:  # noqa: BLE001
            pass
        return True

    def _save_dialog(self):
        FLOWS_DIR.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(
            self.widget, "Сохранить поток", str(FLOWS_DIR / "flow.json"),
            "Поток (*.json);;Все файлы (*)")
        if path:
            self.save_to_file(path)

    def save_to_file(self, path) -> bool:
        try:
            Path(path).write_text(
                json.dumps(self.graph, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            dialogs.show_error(self.win, "Сохранение потока",
                               f"Не удалось сохранить граф: {e}", str(path))
            return False
        self.win.add_log(f"Поток сохранён: {Path(path).name}", "ok")
        self.win.toast(f"Сохранено: {Path(path).name}", "ok", title="Поток")
        try:
            self.win.logger.log_event("flow_save", text=str(path))
        except Exception:  # noqa: BLE001
            pass
        return True

    # ---------- журнал ----------

    def _log(self, text: str, level: str = "info"):
        colors = {"info": T.TEXT_2, "ok": T.OK, "warn": T.WARN,
                  "error": T.DANGER, "accent": T.ACCENT}
        col = colors.get(level, T.TEXT_2)
        ts = time.strftime("%H:%M:%S")
        safe = html.escape(str(text))
        self.logbox.append(
            f"<span style='color:{T.TEXT_4}'>{ts}</span> "
            f"<span style='color:{col}'>{safe}</span>")
        sb = self.logbox.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _clear_log(self):
        self.logbox.clear()

    # ---------- выполнение ----------

    def _update_run_buttons(self):
        running = self.executor is not None and self.executor.running
        self.canvas.locked = bool(running)
        has_nodes = bool(self.graph.get("nodes"))
        self.btn_run.setEnabled(has_nodes and not running)
        self.btn_stop.setEnabled(running)
        for b in (self.btn_demo, self.btn_open, self.btn_save):
            b.setEnabled(not running)
        if not running:
            self.run_head.set_hint("готово" if not has_nodes else
                                   f"{len(self.graph.get('nodes', []))} узлов")

    def _run(self):
        win = self.win
        if self.executor is not None and self.executor.running:
            win.toast("Поток уже выполняется", "warn", title="Поток")
            return
        if not self.graph.get("nodes"):
            win.toast("Граф пуст — добавьте узлы", "warn", title="Поток")
            return
        if not win.swarm.connected_drones():
            win.toast("Нет подключённых дронов — нажмите «Подключить»", "warn",
                      title="Поток")
            return
        _order, err = topo_order(self.graph)
        if err:
            dialogs.show_error(self.win, "Поток",
                               "Граф содержит цикл или ошибку структуры", err)
            return
        if not win.confirm_action(
                "Запуск потока",
                "Запустить поток? Дроны на земле будут автоматически вооружены "
                "и взлетены.",
                ok_text="Запустить"):
            return
        self.canvas.clear_node_states()
        self._clear_log()
        self.bar.setValue(0)
        executor = FlowExecutor(
            win.swarm, self.graph,
            on_event=lambda kind, payload: win.post_event("flow:" + kind, payload),
            arbiter=win.arbiter,
            mission_provider=lambda: win.mission_page.mission,
            missions_dir=ROOT / "missions",
            home_provider=win.mission_page.home_for_drone)
        self.executor = executor
        self.canvas.locked = True
        executor.start()
        win.add_log("Поток запущен", "accent")
        try:
            win.logger.log_event("flow_start",
                                 text=f"{len(self.graph.get('nodes', []))} узлов")
        except Exception:  # noqa: BLE001
            pass
        self._update_run_buttons()

    def _stop(self):
        ex = self.executor
        if ex is not None and ex.running:
            ex.stop()
            self.win.add_log("Остановка потока: дроны перейдут в LOITER", "warn")
            self._update_run_buttons()

    def refresh_state(self, states: dict):
        """Лёгкое обновление из таймера окна."""
        if self.executor is not None and not self.executor.running:
            self._update_run_buttons()

    # ---------- события исполнителя (GUI-поток) ----------

    def on_runner_event(self, kind: str, payload):
        payload = payload if isinstance(payload, dict) else {}
        if kind == "log":
            text = str(payload.get("text", ""))
            level = str(payload.get("level", "info"))
            self._log(text, level)
            if level == "error":
                self.win.add_log("Поток: " + text, "error")
        elif kind == "node":
            nid = str(payload.get("id", "") or "")
            status = str(payload.get("status", "") or "")
            if nid:
                self.canvas.set_node_state(nid, status)
        elif kind == "state":
            self._on_state(payload)

    def _on_state(self, state: dict):
        status = str(state.get("status", "idle") or "idle")
        try:
            total = int(state.get("total") or 0)
            done = int(state.get("done") or 0)
        except (TypeError, ValueError):
            total, done = 0, 0
        text = str(state.get("text", "") or status)
        if total > 0:
            self.bar.setValue(int(100 * min(total, done) / total))
        else:
            self.bar.setValue(0)
        colors = {"running": T.ACCENT, "done": T.OK, "error": T.DANGER,
                  "stopped": T.WARN, "aborted": T.WARN, "idle": T.TEXT_3}
        col = colors.get(status, T.TEXT_2)
        self.run_status.setText(text)
        self.run_status.setStyleSheet(
            f"color: {col}; font-size: 11px; background: transparent;")
        if status in ("done", "error", "stopped", "aborted"):
            ex = self.executor
            if ex is not None and not ex.running:
                self.executor = None
                self._log(f"Статус: {text}", "info" if status == "done" else "warn")
        self._update_run_buttons()

    def shutdown(self):
        ex = self.executor
        if ex is not None:
            try:
                ex.stop()
            except Exception:  # noqa: BLE001
                pass
            self.executor = None