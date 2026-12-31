"""
tile_map.py — карта со спутниковой подложкой (XYZ-тайлы) + оверлей роя.

Проекция Web Mercator (EPSG:3857), как в Google Maps / QGC. Тайлы грузятся
асинхронно (QNetworkAccessManager) с кэшем. Поверх рисуются:
  - трассы и маркеры дронов (треугольник + вектор курса + подписи);
  - линия маршрута и нумерованные пины точек задания (цвет по типу);
  - HOME, масштабная линейка, координаты курсора, легенда, атрибуция.

Взаимодействие: колесо — зум к курсору, перетаскивание — панорама,
клик по дрону/пину — выбор, клик по пустому месту — сигнал mapClicked,
правая кнопка — контекстное меню (сигнал contextRequested), кнопка
«Поставить точку» — сигнал addPointRequested (режим выбора места).

Провайдеры подложки:
  - Esri World Imagery (спутник, бесплатно, без ключа) — по умолчанию;
  - Google снимки / гибрид; OpenStreetMap.
"""

from __future__ import annotations

import math
from typing import Dict, Tuple, Optional

from PySide6.QtWidgets import QWidget, QSizePolicy, QPushButton
from PySide6.QtGui import (
    QPainter, QColor, QPen, QBrush, QFont, QFontMetrics, QPolygonF, QPixmap,
    QRadialGradient, QLinearGradient, QPainterPath,
)
from PySide6.QtCore import Qt, QPointF, QUrl, QRectF, QSize, Signal
from PySide6.QtNetwork import (
    QNetworkAccessManager, QNetworkRequest, QNetworkReply,
)

from gui import theme as T
from gui import icons
from gui.widgets import make_button
from core.mission import WAYPOINT_TYPES

TILE = 256
MIN_ZOOM = 3
MAX_ZOOM = 20
# Онлайн-подложки (Esri/Google) выше этого зума часто отдают плейсхолдеры
# вместо снимков (особенно в сельской местности). Авто-подгонку ограничиваем.
MAX_FIT_ZOOM = 18

PROVIDERS = {
    "Esri — спутник": "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    "Google — спутник": "https://mt1.google.com/vt/lyrs=s&x={x}&y={y}&z={z}",
    "Google — гибрид": "https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}",
    "OSM — карта": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
}

ATTRIBUTION = {
    "Esri — спутник": "© Esri, Maxar, Earthstar Geographics",
    "Google — спутник": "© Google — спутник",
    "Google — гибрид": "© Google — гибрид",
    "OSM — карта": "© OpenStreetMap contributors",
}


# ---------- проекция Web Mercator ----------

def latlon_to_world_px(lat: float, lon: float, z: int) -> Tuple[float, float]:
    lat = max(min(lat, 85.0), -85.0)
    n = TILE * (2 ** z)
    x = (lon + 180.0) / 360.0 * n
    sin_lat = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + sin_lat) / (1 - sin_lat)) / (4 * math.pi)) * n
    return x, y


def world_px_to_latlon(x: float, y: float, z: int) -> Tuple[float, float]:
    n = TILE * (2 ** z)
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return max(min(lat, 85.0), -85.0), lon


def _fmt_latlon(lat: float, lon: float) -> str:
    return (f"{abs(lat):.5f}°{'N' if lat >= 0 else 'S'}  "
            f"{abs(lon):.5f}°{'E' if lon >= 0 else 'W'}")


def _chip(p: QPainter, x: float, y: float, text: str, font: QFont, fg: QColor,
          bg: QColor = QColor(24, 24, 27, 230), pad_x: float = 7, pad_y: float = 3,
          radius: float = 5, border: Optional[QColor] = None) -> float:
    """Рисует текст на скруглённой подложке; возвращает ширину плашки."""
    p.setFont(font)
    fm = QFontMetrics(font)
    w = fm.horizontalAdvance(text) + pad_x * 2
    h = fm.height() + pad_y * 2
    rect = QRectF(x, y, w, h)
    p.setPen(QPen(border, 1.0) if border else Qt.NoPen)
    p.setBrush(QBrush(bg))
    p.drawRoundedRect(rect, radius, radius)
    p.setPen(fg)
    p.drawText(rect, Qt.AlignCenter, text)
    return w


class TileMapWidget(QWidget):
    mapClicked = Signal(float, float)
    waypointClicked = Signal(str)
    droneClicked = Signal(str)
    mouseMoved = Signal(float, float)
    pickCancelled = Signal()
    addPointRequested = Signal()
    contextRequested = Signal(object, float, float)  # (global QPoint, lat, lon)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(480, 420)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.OpenHandCursor)

        self.center_lat, self.center_lon = 50.0, 30.0
        self.zoom = 18
        self.provider_name = "Esri — спутник"

        self._tiles: Dict[Tuple[int, int, int], QPixmap] = {}
        self._pending: set = set()
        # сопоставление URL -> ключ тайла. ВАЖНО: нельзя использовать id(reply) —
        # PySide6 создаёт новые Python-обёртки одного C++ объекта, id не совпадают.
        self._url_to_key: Dict[str, tuple] = {}
        self._last_errors: list = []
        self._tiles_loaded = False
        self._net_failed = False

        # мышь
        self._press_pos: Optional[QPointF] = None
        self._last_pos: Optional[QPointF] = None
        self._dragging = False
        self._mouse_pos: Optional[QPointF] = None

        # оверлей
        self.drones: Dict[str, dict] = {}
        self.targets: Dict[str, Tuple[float, float]] = {}
        self.home: Optional[Tuple[float, float]] = None
        self.leader_name: Optional[str] = None
        self._auto_fitted = False
        self._trails: Dict[str, list] = {}
        self._show_trails = True

        self.waypoints: list[dict] = []
        self.selected_wp: Optional[str] = None
        self.active_wp: Optional[str] = None
        self.selected_drones: set[str] = set()
        self.pick_mode = False
        self.pick_hint = "Кликните по карте — точка будет выбрана, Esc отменит"
        self.base_pins: Dict[str, Tuple[float, float, str]] = {}
        self.home_label = "HOME"
        self.show_bases = True

        # отображение (настраивается в «Настройках приложения»)
        self.show_legend = True
        self.show_hints = True
        self.auto_fit = True
        self.hint_mode = "default"   # "default" | "mission"

        self._nam = QNetworkAccessManager(self)
        self._nam.finished.connect(self._on_tile_finished)

        self._make_buttons()

    # ---------- кнопки-оверлеи ----------

    def _make_buttons(self):
        style = (
            "QPushButton { background: rgba(24,24,27,0.92);"
            " border: 1px solid #2B2B2E; border-radius: 6px; padding: 0px; }"
            "QPushButton:hover { background: #2A2A2D; border: 1px solid #3D3D41; }"
            "QPushButton:pressed { background: #1C1C1F; }"
            "QPushButton:checked { background: #2A2A2D; border: 1px solid #369EFF; }"
        )
        self._btn_style = style

        def mk(icon: str, tip: str, checkable: bool = False) -> QPushButton:
            b = QPushButton(self)
            b.setFixedSize(30, 30)
            b.setStyleSheet(style)
            b.setIcon(icons.get_icon(icon, "#C4C4C6", 15))
            b.setIconSize(QSize(15, 15))
            b.setToolTip(tip)
            b.setCheckable(checkable)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            return b

        self.btn_in = mk("plus", "Приблизить")
        self.btn_in.clicked.connect(lambda: self.set_zoom(self.zoom + 1))
        self.btn_out = mk("minus", "Отдалить")
        self.btn_out.clicked.connect(lambda: self.set_zoom(self.zoom - 1))
        self.btn_fit = mk("fit", "Показать весь рой и маршрут (F)")
        self.btn_fit.clicked.connect(self.fit_to_drones)
        self.btn_trails = mk("layers", "Трассы и маршрут", checkable=True)
        self.btn_trails.setChecked(self._show_trails)
        self.btn_trails.clicked.connect(self._toggle_overlays)

        # явная подписанная кнопка — чтобы было понятно, как поставить метку
        self.btn_add_point = make_button(
            "Поставить точку", icon="pin", kind="primary", parent=self,
            tooltip="Поставить точку на карте (Ctrl+M): кликните по нужному месту, Esc — отмена")
        self.btn_add_point.setFocusPolicy(Qt.NoFocus)
        self.btn_add_point.clicked.connect(self.addPointRequested.emit)

    def _toggle_overlays(self, checked: bool):
        self._show_trails = checked
        self.update()

    def resizeEvent(self, event):
        x = self.width() - 42
        y = 12
        for b in (self.btn_in, self.btn_out, self.btn_fit, self.btn_trails):
            b.move(x, y)
            b.raise_()
            y += 35
        self.btn_add_point.move(12, 12)
        self.btn_add_point.raise_()
        super().resizeEvent(event)

    # ---------- отображение (настройки приложения) ----------

    def set_show_legend(self, on: bool):
        self.show_legend = bool(on)
        self.update()

    def set_show_hints(self, on: bool):
        self.show_hints = bool(on)
        self.update()

    def set_auto_fit(self, on: bool):
        self.auto_fit = bool(on)

    def set_show_trails(self, on: bool):
        self._show_trails = bool(on)
        self.btn_trails.setChecked(self._show_trails)
        self.update()

    def is_show_trails(self) -> bool:
        return bool(self._show_trails)

    def set_hint_mode(self, mode: str):
        self.hint_mode = "mission" if mode == "mission" else "default"
        self.setCursor(self._idle_cursor())
        self.update()

    def _idle_cursor(self):
        if self.pick_mode or self.hint_mode == "mission":
            return Qt.CrossCursor
        return Qt.OpenHandCursor

    def set_base_pins(self, pins: dict):
        """pins: {name: (lat, lon, label)} — базовые локации (станция, дроны)."""
        self.base_pins = dict(pins or {})
        self.update()

    # ---------- публичное API ----------

    def set_provider(self, name: str):
        if name in PROVIDERS and name != self.provider_name:
            self.provider_name = name
            self._tiles.clear()
            self._pending.clear()
            self._tiles_loaded = False
            self._net_failed = False
            self.update()

    def providers(self):
        return list(PROVIDERS.keys())

    def set_home(self, lat: float, lon: float):
        self.home = (lat, lon)
        self.update()

    def set_drones(self, drones: Dict[str, dict],
                   targets: Optional[Dict[str, Tuple[float, float]]] = None,
                   leader_name: Optional[str] = None):
        self.drones = drones
        if targets is not None:
            self.targets = targets
        if leader_name is not None:
            self.leader_name = leader_name
        # авто-подгонка масштаба при первом появлении дронов
        if self.auto_fit and not self._auto_fitted and any(
                s.get("gps_fix_type", 0) >= 3 for s in drones.values()):
            self.fit_to_drones()
            self._auto_fitted = True
        # запись трасс (последние позиции)
        if self._show_trails:
            for name, s in drones.items():
                if s.get("gps_fix_type", 0) >= 3 and s.get("connected", False):
                    tr = self._trails.setdefault(name, [])
                    if not tr or math.hypot(tr[-1][0] - s["lat"], tr[-1][1] - s["lon"]) > 1e-7:
                        tr.append((s["lat"], s["lon"]))
                        if len(tr) > 90:
                            del tr[0]
        self.update()

    def clear_trails(self):
        self._trails.clear()
        self.update()

    def set_waypoints(self, waypoints: list[dict], selected_id: Optional[str] = None,
                      active_id: Optional[str] = None):
        self.waypoints = list(waypoints)
        self.selected_wp = selected_id
        self.active_wp = active_id
        self.update()

    def set_selected_drones(self, names):
        self.selected_drones = set(names)
        self.update()

    def set_pick_mode(self, enabled: bool, hint: Optional[str] = None):
        if hint:
            self.pick_hint = hint
        self.pick_mode = enabled
        self.setCursor(Qt.CrossCursor if enabled else self._idle_cursor())
        self.update()

    def fly_to(self, lat: float, lon: float, zoom: Optional[int] = None):
        self.center_lat, self.center_lon = lat, lon
        if zoom is not None:
            self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
        self._auto_fitted = True
        self.update()

    # ---------- проекция / вьюпорт ----------

    def _world_px(self) -> Tuple[float, float]:
        return latlon_to_world_px(self.center_lat, self.center_lon, self.zoom)

    def _view_origin(self) -> Tuple[float, float]:
        cx, cy = self._world_px()
        return cx - self.width() / 2, cy - self.height() / 2

    def latlon_to_screen(self, lat: float, lon: float) -> QPointF:
        wx, wy = latlon_to_world_px(lat, lon, self.zoom)
        ox, oy = self._view_origin()
        return QPointF(wx - ox, wy - oy)

    def screen_to_latlon(self, x: float, y: float) -> Tuple[float, float]:
        ox, oy = self._view_origin()
        return world_px_to_latlon(ox + x, oy + y, self.zoom)

    def set_zoom(self, z: int):
        self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, z))
        self._auto_fitted = True  # ручной зум отключает авто-подгонку
        self.update()

    def zoom_at(self, new_zoom: int, screen_pos: QPointF):
        new_zoom = max(MIN_ZOOM, min(MAX_ZOOM, new_zoom))
        if new_zoom == self.zoom:
            return
        geo = self.screen_to_latlon(screen_pos.x(), screen_pos.y())
        self.zoom = new_zoom
        wx, wy = latlon_to_world_px(geo[0], geo[1], self.zoom)
        cx = wx + (self.width() / 2 - screen_pos.x())
        cy = wy + (self.height() / 2 - screen_pos.y())
        self.center_lat, self.center_lon = world_px_to_latlon(cx, cy, self.zoom)
        self._auto_fitted = True
        self.update()

    def _fit_points(self, points: list[tuple[float, float]], max_zoom: int = MAX_FIT_ZOOM,
                    fill: float = 0.7, use_all: bool = True):
        if not points:
            return
        lats = [p[0] for p in points]
        lons = [p[1] for p in points]
        self.center_lat = sum(lats) / len(lats)
        self.center_lon = sum(lons) / len(lons)
        if len(points) == 1:
            self.zoom = max_zoom
            self._auto_fitted = True
            self.update()
            return
        best = MIN_ZOOM
        for z in range(max_zoom, MIN_ZOOM - 1, -1):
            wxs = [latlon_to_world_px(la, lo, z) for la, lo in zip(lats, lons)]
            xs = [w[0] for w in wxs]
            ys = [w[1] for w in wxs]
            span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
            if span <= min(self.width(), self.height()) * fill:
                best = z
                break
        self.zoom = best
        self._auto_fitted = True
        self.update()

    def fit_to_drones(self):
        points = [(s["lat"], s["lon"]) for s in self.drones.values()
                  if s.get("gps_fix_type", 0) >= 3]
        if not points:
            points = [(w["lat"], w["lon"]) for w in self.waypoints]
        if not points and self.home:
            points = [self.home]
        if points:
            self._fit_points(points, fill=0.72)

    def fit_to_waypoints(self):
        points = [(w["lat"], w["lon"]) for w in self.waypoints
                  if w.get("type") in ("WAYPOINT", "LOITER")]
        points += [(s["lat"], s["lon"]) for s in self.drones.values()
                   if s.get("gps_fix_type", 0) >= 3]
        if points:
            self._fit_points(points, fill=0.62)

    # ---------- тайлы ----------

    def _tile_url(self, z: int, tx: int, ty: int) -> str:
        return PROVIDERS[self.provider_name].format(z=z, x=tx, y=ty)

    def _visible_tile_range(self):
        z = self.zoom
        ox, oy = self._view_origin()
        tx0 = int(math.floor(ox / TILE))
        tx1 = int(math.floor((ox + self.width()) / TILE))
        ty0 = int(math.floor(oy / TILE))
        ty1 = int(math.floor((oy + self.height()) / TILE))
        return z, tx0, tx1, ty0, ty1

    def _ensure_tiles(self):
        z, tx0, tx1, ty0, ty1 = self._visible_tile_range()
        max_ty = 2 ** z - 1
        if tx1 - tx0 > 40 or ty1 - ty0 > 40:  # защита от Law-взрыва тайлов
            return
        for tx in range(tx0, tx1 + 1):
            wtx = tx % (2 ** z)
            for ty in range(ty0, ty1 + 1):
                if ty < 0 or ty > max_ty:
                    continue
                key = (z, wtx, ty)
                if key in self._tiles or key in self._pending:
                    continue
                self._request_tile(key)

    def _request_tile(self, key: tuple):
        z, tx, ty = key
        url = self._tile_url(z, tx, ty)
        self._url_to_key[url] = key
        req = QNetworkRequest(QUrl(url))
        req.setRawHeader(b"User-Agent", b"SwarmGroundStation/1.0")
        self._nam.get(req)
        self._pending.add(key)

    def _on_tile_finished(self, reply):
        url = reply.request().url().toString()
        key = self._url_to_key.pop(url, None)
        if key is not None:
            self._pending.discard(key)
        try:
            err = reply.error()
            # ВАЖНО: в PySide6 enum truthy даже для NoError, поэтому нельзя
            # `if not err` — сравниваем явно с NoError.
            if err == QNetworkReply.NetworkError.NoError:
                data = bytes(reply.readAll())
                pm = QPixmap()
                pm.loadFromData(data)
                if not pm.isNull() and key is not None:
                    self._tiles[key] = pm
                    self._tiles_loaded = True
                    self._cap_cache()
                else:
                    self._net_failed = True
                    self._last_errors.append((url, "pixmap-null"))
            else:
                self._net_failed = True
                self._last_errors.append((url, str(err)))
        finally:
            reply.deleteLater()
            self.update()

    def _cap_cache(self):
        while len(self._tiles) > 900:
            self._tiles.pop(next(iter(self._tiles)))

    # ---------- отрисовка ----------

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        self._ensure_tiles()

        # фон (пока грузятся тайлы)
        p.fillRect(self.rect(), QColor(T.BG_0))

        # тайлы
        z, tx0, tx1, ty0, ty1 = self._visible_tile_range()
        ox, oy = self._view_origin()
        max_ty = 2 ** z - 1
        drew = 0
        if tx1 - tx0 <= 40 and ty1 - ty0 <= 40:
            for tx in range(tx0, tx1 + 1):
                wtx = tx % (2 ** z)
                for ty in range(ty0, ty1 + 1):
                    if ty < 0 or ty > max_ty:
                        continue
                    pm = self._tiles.get((z, wtx, ty))
                    if pm:
                        sx = tx * TILE - ox
                        sy = ty * TILE - oy
                        p.drawPixmap(int(round(sx)), int(round(sy)), pm)
                        drew += 1

        if drew == 0:
            self._draw_placeholder(p)
        else:
            # лёгкое затемнение нижней кромки для читаемости плашек
            scrim = QLinearGradient(0, self.height() - 110, 0, self.height())
            scrim.setColorAt(0.0, QColor(17, 17, 19, 0))
            scrim.setColorAt(1.0, QColor(17, 17, 19, 170))
            p.fillRect(0, self.height() - 110, self.width(), 110, QBrush(scrim))

        self._draw_station(p)
        if self.show_bases:
            self._draw_base_pins(p)
        self._draw_routes(p)
        if self._show_trails:
            self._draw_trails(p)
        self._draw_drones(p)
        if self._show_trails:
            self._draw_waypoints(p)
        self._draw_scale_bar(p)
        if self.show_legend:
            self._draw_legend(p)
        self._draw_attribution(p)
        self._draw_map_hints(p)
        self._draw_pick_hint(p)

        # рамка карты
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(T.BORDER), 1.0))
        p.drawRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5))
        p.end()

    def _draw_placeholder(self, p: QPainter):
        pen = QPen(QColor(255, 255, 255, 10))
        pen.setWidth(1)
        p.setPen(pen)
        step = 48
        for x in range(0, self.width(), step):
            p.drawLine(x, 0, x, self.height())
        for y in range(0, self.height(), step):
            p.drawLine(0, y, self.width(), y)

        cx, cy = self.width() // 2, self.height() // 2 - 26
        icons.paint_icon(p, "layers", QRectF(cx - 18, cy - 40, 36, 36), QColor(T.TEXT_3))

        loading = not self._net_failed
        title = "Загрузка спутниковой подложки…" if loading else "Подложка недоступна"
        sub = ("Тайлы подгружаются по сети" if loading
               else "Проверьте подключение к интернету или смените провайдера")
        p.setPen(QColor(T.TEXT_1))
        p.setFont(T.ui_font(12, 600))
        p.drawText(QRectF(0, cy + 8, self.width(), 24), Qt.AlignCenter, title)
        p.setPen(QColor(T.TEXT_3))
        p.setFont(T.ui_font(10))
        p.drawText(QRectF(0, cy + 32, self.width(), 22), Qt.AlignCenter, sub)

    def _draw_station(self, p: QPainter):
        if not self.home:
            return
        pt = self.latlon_to_screen(*self.home)
        col = QColor(T.ACCENT_CYAN)
        # квадратный маркер станции (ромб)
        d = 7.0
        diamond = QPolygonF([QPointF(pt.x(), pt.y() - d), QPointF(pt.x() + d, pt.y()),
                             QPointF(pt.x(), pt.y() + d), QPointF(pt.x() - d, pt.y())])
        p.setPen(QPen(QColor(T.BG_0), 2.0))
        p.setBrush(col)
        p.drawPolygon(diamond)
        _chip(p, pt.x() + 11, pt.y() - 21, self.home_label, T.mono_font(8, 600),
              QColor(T.TEXT_1), QColor(24, 24, 27, 225), 6, 2, 5,
              QColor(T.BORDER_STRONG))

    def _draw_base_pins(self, p: QPainter):
        for name, data in self.base_pins.items():
            if not data:
                continue
            lat, lon = data[0], data[1]
            label = data[2] if len(data) > 2 else name
            pt = self.latlon_to_screen(lat, lon)
            selected = name in self.selected_drones
            col = QColor(T.ACCENT_CYAN)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(col, 2.0 if selected else 1.4))
            p.drawEllipse(pt, 9, 9)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawEllipse(pt, 3.2, 3.2)
            _chip(p, pt.x() + 11, pt.y() + 2, label, T.ui_font(9, 600),
                  QColor(T.TEXT_2), QColor(24, 24, 27, 220), 6, 2, 5,
                  QColor(T.BORDER))

    def _route_points(self):
        pts = []
        for w in self.waypoints:
            if w.get("type") in ("WAYPOINT", "LOITER"):
                pts.append((w["lat"], w["lon"]))
        return pts

    def _draw_routes(self, p: QPainter):
        route = [w for w in self.waypoints
                 if w.get("type") in ("WAYPOINT", "LOITER", "TAKEOFF", "RTL", "LAND")]
        if len(route) < 2:
            return
        screen = [self.latlon_to_screen(w["lat"], w["lon"]) for w in route]
        active_idx = -1
        for i, w in enumerate(route):
            if w.get("id") == self.active_wp:
                active_idx = i
        for i in range(1, len(screen)):
            a, b = screen[i - 1], screen[i]
            passed = active_idx >= 0 and i <= active_idx
            if passed:
                col, width = QColor(T.TEXT_4), 1.6
            elif active_idx >= 0 and i == active_idx + 1:
                col, width = QColor(T.ACCENT), 2.2
            else:
                col, width = QColor(220, 220, 224, 215), 1.8
            # тёмная подложка под линией — для читаемости на любых снимках
            p.setPen(QPen(QColor(17, 17, 19, 150), width + 1.6, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(a, b)
            p.setPen(QPen(col, width, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(a, b)

    def _draw_trails(self, p: QPainter):
        """Трассы полёта: тонкие затухающие линии последних позиций дрона."""
        for name, tr in self._trails.items():
            if len(tr) < 2:
                continue
            s = self.drones.get(name, {})
            if not s.get("connected", False):
                col = QColor(T.TEXT_3)
            elif s.get("armed", False):
                col = QColor(T.OK)
            else:
                col = QColor(T.WARN)
            pts = [self.latlon_to_screen(la, lo) for (la, lo) in tr]
            n = len(pts)
            for i in range(1, n):
                alpha = int(20 + 130 * (i / n))
                p.setPen(QPen(QColor(col.red(), col.green(), col.blue(), alpha), 1.5,
                              Qt.SolidLine, Qt.RoundCap))
                p.drawLine(pts[i - 1], pts[i])

    def _wp_anchor(self, w: dict) -> QPointF:
        pt = self.latlon_to_screen(w["lat"], w["lon"])
        return QPointF(pt.x(), pt.y() - 14)

    def _draw_waypoints(self, p: QPainter):
        if not self.waypoints:
            return
        name_font = T.ui_font(9, 600)
        num_font = T.mono_font(9, 700)
        for i, w in enumerate(self.waypoints):
            wtype = w.get("type", "WAYPOINT")
            meta = WAYPOINT_TYPES.get(wtype, WAYPOINT_TYPES["WAYPOINT"])
            color = QColor(meta["color"])
            base = self.latlon_to_screen(w["lat"], w["lon"])
            center = QPointF(base.x(), base.y() - 14)
            selected = w.get("id") == self.selected_wp
            active = w.get("id") == self.active_wp
            r = 10.0

            # активная/выбранная — кольцо вокруг пина
            if selected or active:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(T.ACCENT if selected else T.TEXT_1), 2.0))
                p.drawEllipse(center, r + 4.5, r + 4.5)

            # якорная точка
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(244, 244, 246, 220))
            p.drawEllipse(base, 2.0, 2.0)

            # «капля» пина
            tri = QPolygonF([QPointF(center.x() - r * 0.55, center.y() + r * 0.62),
                             QPointF(center.x() + r * 0.55, center.y() + r * 0.62),
                             QPointF(base.x(), base.y() + 1)])
            p.setBrush(QColor(17, 17, 19, 190))
            p.drawEllipse(center, r + 1.6, r + 1.6)
            p.setBrush(color)
            p.drawEllipse(center, r, r)
            p.drawPolygon(tri)
            p.setPen(QPen(QColor(244, 244, 246, 235), 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(center, r, r)

            # номер
            p.setPen(QColor("#111113"))
            p.setFont(num_font)
            p.drawText(QRectF(center.x() - r, center.y() - r, 2 * r, 2 * r),
                       Qt.AlignCenter, str(i + 1))

            # подпись под пином
            title = f"{w.get('name') or meta['label']}"
            if meta["uses_alt"] and wtype in ("WAYPOINT", "LOITER"):
                title += f" · {w.get('alt', 0):.0f} м"
            fm = QFontMetrics(name_font)
            tw = fm.horizontalAdvance(title) + 12
            chip_rect = QRectF(base.x() - tw / 2, base.y() + 7, tw, fm.height() + 5)
            p.setPen(QPen(QColor(T.ACCENT if selected else T.BORDER), 1))
            p.setBrush(QColor(24, 24, 27, 228))
            p.drawRoundedRect(chip_rect, 5, 5)
            p.setPen(QColor(T.TEXT_1) if selected or active else QColor(T.TEXT_2))
            p.setFont(name_font)
            p.drawText(chip_rect, Qt.AlignCenter, title)

    def _draw_drones(self, p: QPainter):
        name_font = T.ui_font(9, 600)
        sub_font = T.mono_font(8, 500)
        for name, s in self.drones.items():
            if s.get("gps_fix_type", 0) < 3:
                continue
            pt = self.latlon_to_screen(s["lat"], s["lon"])
            connected = s.get("connected", False)
            armed = s.get("armed", False)
            is_leader = (name == self.leader_name)
            is_selected = name in self.selected_drones

            if not connected:
                color = QColor(T.TEXT_3)
            elif armed:
                color = QColor(T.OK)
            else:
                color = QColor(T.WARN)

            hdg = math.radians(s.get("heading_deg", 0))
            size = 13.5 if is_leader else 11.5

            # кольца: лидер (циан) / выбранный (белый)
            if is_leader and connected:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(T.ACCENT_CYAN), 1.8))
                p.drawEllipse(pt, size + 5.5, size + 5.5)
            if is_selected:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(T.TEXT_1), 2.0))
                p.drawEllipse(pt, size + 9, size + 9)

            # вектор курса
            if connected:
                vlen = size + 13
                vx = pt.x() + vlen * math.sin(hdg)
                vy = pt.y() - vlen * math.cos(hdg)
                p.setPen(QPen(QColor(color.red(), color.green(), color.blue(), 190), 2.0,
                              Qt.SolidLine, Qt.RoundCap))
                p.drawLine(pt, QPointF(vx, vy))

            # подложка + треугольник
            poly = self._drone_triangle(pt, hdg, size)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(17, 17, 19, 190))
            p.drawEllipse(pt, size + 2.2, size + 2.2)
            p.setPen(QPen(QColor("#111113"), 1.2))
            p.setBrush(QBrush(color))
            p.drawPolygon(poly)

            # подписи с тёмной подложкой
            bat = s.get("battery_remaining", -1)
            alt = s.get("alt_m", 0)
            sub = f"{alt:.0f} м" + (f"  {bat:.0f}%" if bat >= 0 else "")
            p.setFont(name_font)
            fm_name = QFontMetrics(name_font)
            nw = fm_name.horizontalAdvance(name) + 12
            box = QRectF(pt.x() + 14, pt.y() - 21, nw, fm_name.height() + 5)
            p.setPen(QPen(QColor(T.ACCENT_CYAN) if is_leader else QColor(T.BORDER), 1))
            p.setBrush(QColor(24, 24, 27, 228))
            p.drawRoundedRect(box, 5, 5)
            p.setPen(QColor(T.TEXT_1))
            p.setFont(name_font)
            p.drawText(box, Qt.AlignCenter, name)
            p.setFont(sub_font)
            _chip(p, pt.x() + 14, box.bottom() + 2, sub, sub_font,
                  QColor(T.TEXT_2), QColor(24, 24, 27, 205), 6, 2, 5, QColor(T.BORDER))

    @staticmethod
    def _drone_triangle(center: QPointF, hdg: float, size: float) -> QPolygonF:
        pts = []
        for (da, r) in ((0.0, size), (2.45, size * 0.82), (math.pi, size * 0.42),
                        (-2.45, size * 0.82)):
            ang = hdg + da
            x = center.x() + r * math.sin(ang)
            y = center.y() - r * math.cos(ang)
            pts.append(QPointF(x, y))
        return QPolygonF(pts)

    def _draw_scale_bar(self, p: QPainter):
        mpp = 156543.034 * math.cos(math.radians(self.center_lat)) / (2 ** self.zoom)
        target_m = 90 * mpp
        exp = math.floor(math.log10(target_m)) if target_m > 0 else 0
        pow10 = 10 ** exp
        frac = target_m / pow10 if pow10 > 0 else 1
        if frac < 1.5:
            nice = pow10
        elif frac < 3.5:
            nice = 2 * pow10
        elif frac < 7.5:
            nice = 5 * pow10
        else:
            nice = 10 * pow10
        px = nice / mpp if mpp > 0 else 0
        label = f"{nice:.0f} м" if nice >= 1 else f"{nice * 100:.0f} см"

        # координаты центра/курсора + зум
        if self._mouse_pos is not None:
            la, lo = self.screen_to_latlon(self._mouse_pos.x(), self._mouse_pos.y())
        else:
            la, lo = self.center_lat, self.center_lon
        coord_txt = f"{_fmt_latlon(la, lo)}   ·   z{self.zoom}"
        cfont = T.mono_font(9, 500)
        chip_h = QFontMetrics(cfont).height() + 8
        cw = _chip(p, 12, self.height() - 44 - chip_h, coord_txt, cfont,
                   QColor(T.TEXT_2), QColor(24, 24, 27, 220), 8, 4, 6,
                   QColor(T.BORDER))

        # масштабная линейка
        x0 = 16
        y0 = self.height() - 22
        w = int(px)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(24, 24, 27, 210))
        p.drawRoundedRect(QRectF(10, y0 - 18, max(w + 18, 66), 28), 6, 6)
        p.setPen(QPen(QColor(T.TEXT_2), 1.8, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(x0, y0, x0 + w, y0)
        p.drawLine(x0, y0 - 4, x0, y0 + 3)
        p.drawLine(x0 + w, y0 - 4, x0 + w, y0 + 3)
        p.setPen(QColor(T.TEXT_2))
        p.setFont(T.mono_font(8, 600))
        p.drawText(QRectF(x0 + w + 8, y0 - 12, 70, 14), Qt.AlignLeft | Qt.AlignVCenter, label)

    def _draw_legend(self, p: QPainter):
        items = [
            ("ring", T.ACCENT_CYAN, "Лидер"),
            ("dot", T.OK, "Armed"),
            ("dot", T.WARN, "Disarm"),
            ("dot", T.TEXT_3, "Офлайн"),
            ("diamond", T.ACCENT_CYAN, "Станция / база"),
            ("line", T.TEXT_2, "Маршрут"),
        ]
        w, rowh = 148, 18
        h = 12 + rowh * len(items)
        x0 = self.width() - w - 12
        y0 = self.height() - h - 30
        p.setPen(QPen(QColor(T.BORDER), 1))
        p.setBrush(QColor(24, 24, 27, 228))
        p.drawRoundedRect(QRectF(x0, y0, w, h), 7, 7)
        p.setFont(T.ui_font(9, 500))
        for i, (kind, col, label) in enumerate(items):
            yy = y0 + 14 + i * rowh
            c = QColor(col)
            if kind == "dot":
                p.setPen(Qt.NoPen)
                p.setBrush(c)
                p.drawEllipse(QPointF(x0 + 16, yy), 3.4, 3.4)
            elif kind == "ring":
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(c, 1.8))
                p.drawEllipse(QPointF(x0 + 16, yy), 4.2, 4.2)
            elif kind == "diamond":
                p.setPen(Qt.NoPen)
                p.setBrush(c)
                p.drawPolygon(QPolygonF([QPointF(x0 + 16, yy - 4.5), QPointF(x0 + 20.5, yy),
                                         QPointF(x0 + 16, yy + 4.5), QPointF(x0 + 11.5, yy)]))
            else:
                p.setPen(QPen(c, 2.0, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(x0 + 8, yy), QPointF(x0 + 24, yy))
            p.setPen(QColor(T.TEXT_2))
            p.drawText(QRectF(x0 + 31, yy - 8, w - 36, 16), Qt.AlignLeft | Qt.AlignVCenter, label)

    def _draw_attribution(self, p: QPainter):
        txt = ATTRIBUTION.get(self.provider_name, "")
        p.setFont(T.ui_font(8))
        fm = QFontMetrics(p.font())
        w = fm.horizontalAdvance(txt) + 12
        rect = QRectF(self.width() - w - 10, self.height() - 16, w, 14)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(17, 17, 19, 160))
        p.drawRoundedRect(rect, 4, 4)
        p.setPen(QColor(T.TEXT_3))
        p.drawText(rect, Qt.AlignCenter, txt)

    def _draw_map_hints(self, p: QPainter):
        """Короткая подсказка по управлению картой (можно выключить в настройках)."""
        if not self.show_hints or self.pick_mode:
            return
        if self.hint_mode == "mission":
            text = "Клик по карте — новая точка  ·  ПКМ — меню  ·  колесо — масштаб"
        else:
            text = "Точка — кнопка слева или ПКМ по карте  ·  колесо — масштаб"
        font = T.ui_font(9, 500)
        fm = QFontMetrics(font)
        max_w = max(80, self.width() - 24)
        text = fm.elidedText(text, Qt.ElideRight, max_w - 16)
        _chip(p, 12, 48, text, font, QColor(T.TEXT_2),
              QColor(24, 24, 27, 215), 8, 4, 6, QColor(T.BORDER))

    def _draw_pick_hint(self, p: QPainter):
        if not self.pick_mode:
            return
        p.setPen(QPen(QColor(T.ACCENT), 2.0))
        p.setBrush(Qt.NoBrush)
        r = QRectF(0, 0, self.width(), self.height()).adjusted(1, 1, -1, -1)
        p.drawRect(r)
        font = T.ui_font(10, 600)
        fm = QFontMetrics(font)
        max_w = max(140, self.width() - 24)
        text = fm.elidedText(self.pick_hint, Qt.ElideRight, max_w - 22)
        tw = min(max_w, fm.horizontalAdvance(text) + 22)
        rect = QRectF((self.width() - tw) / 2, 50, tw, 28)
        p.setPen(QPen(QColor(T.ACCENT), 1))
        p.setBrush(QColor(24, 24, 27, 240))
        p.drawRoundedRect(rect, 6, 6)
        p.setPen(QColor(T.TEXT_1))
        p.setFont(font)
        p.drawText(rect, Qt.AlignCenter, text)
        if self._mouse_pos is not None:
            m = self._mouse_pos
            p.setPen(QPen(QColor(T.ACCENT), 1.2))
            p.drawLine(QPointF(m.x() - 10, m.y()), QPointF(m.x() + 10, m.y()))
            p.drawLine(QPointF(m.x(), m.y() - 10), QPointF(m.x(), m.y() + 10))

    # ---------- hit-test ----------

    def _hit_drone(self, pos: QPointF) -> Optional[str]:
        best, best_d = None, 24.0
        for name, s in self.drones.items():
            if s.get("gps_fix_type", 0) < 3:
                continue
            pt = self.latlon_to_screen(s["lat"], s["lon"])
            d = math.hypot(pt.x() - pos.x(), pt.y() - pos.y())
            if d < best_d:
                best, best_d = name, d
        return best

    def _hit_waypoint(self, pos: QPointF) -> Optional[str]:
        if not self._show_trails:
            return None
        best, best_d = None, 22.0
        for w in self.waypoints:
            c = self._wp_anchor(w)
            d = math.hypot(c.x() - pos.x(), c.y() - pos.y())
            if d < best_d:
                best, best_d = w["id"], d
        return best

    # ---------- мышь / клавиатура ----------

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta != 0:
            self.zoom_at(self.zoom + (1 if delta > 0 else -1), event.position())
            event.accept()

    def mousePressEvent(self, event):
        if event.button() in (Qt.LeftButton, Qt.MiddleButton):
            self._press_pos = event.position()
            self._last_pos = event.position()
            self._dragging = False

    def mouseMoveEvent(self, event):
        pos = event.position()
        self._mouse_pos = pos
        la, lo = self.screen_to_latlon(pos.x(), pos.y())
        self.mouseMoved.emit(la, lo)
        if self._press_pos is not None and self._last_pos is not None:
            if not self._dragging and (pos - self._press_pos).manhattanLength() > 4:
                self._dragging = True
                self.setCursor(Qt.ClosedHandCursor)
            if self._dragging:
                dx = pos.x() - self._last_pos.x()
                dy = pos.y() - self._last_pos.y()
                cx, cy = self._world_px()
                self.center_lat, self.center_lon = world_px_to_latlon(cx - dx, cy - dy, self.zoom)
                self._last_pos = pos
                self._auto_fitted = True
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() not in (Qt.LeftButton, Qt.MiddleButton):
            return
        was_drag = self._dragging
        pos = event.position()
        self._press_pos = None
        self._last_pos = None
        self._dragging = False
        self.setCursor(Qt.CrossCursor if self.pick_mode else self._idle_cursor())
        if was_drag or event.button() != Qt.LeftButton:
            return
        # клик без перетаскивания
        name = self._hit_drone(pos)
        if name:
            self.droneClicked.emit(name)
            return
        wp = self._hit_waypoint(pos)
        if wp:
            self.waypointClicked.emit(wp)
            return
        la, lo = self.screen_to_latlon(pos.x(), pos.y())
        self.mapClicked.emit(la, lo)

    def contextMenuEvent(self, event):
        """Правая кнопка мыши: меню карты строит главное окно."""
        pos = event.pos()
        la, lo = self.screen_to_latlon(pos.x(), pos.y())
        self.contextRequested.emit(event.globalPos(), la, lo)
        event.accept()

    def leaveEvent(self, event):
        self._mouse_pos = None
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.pick_mode:
            self.set_pick_mode(False)
            self.pickCancelled.emit()
            return
        if event.key() in (Qt.Key_Plus, Qt.Key_Equal):
            self.set_zoom(self.zoom + 1)
        elif event.key() == Qt.Key_Minus:
            self.set_zoom(self.zoom - 1)
        elif event.key() == Qt.Key_F:
            self.fit_to_drones()
