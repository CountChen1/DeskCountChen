"""圆环布局的单一宿主窗口。

旧实现为每个扇形创建一个窗口；扇形包围盒天然重叠，嵌入 WorkerW 后矩形窗口
会互相遮挡，透明角也无法可靠合成。这里把整环画在一个窗口里，只按扇形做
命中测试与 mask，既保证所有图标完整显示，也让透明间隔真正点击穿透。
"""

from __future__ import annotations

import logging
import math
from typing import Iterable

from PySide6.QtCore import QPoint, QPointF, QRect, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPixmap, QPolygon, QRegion
from PySide6.QtWidgets import QWidget

from app.config import DRAG_THRESHOLD_PX, LABEL_MAX_CHARS
from app.desktop_icons.icon_window import DEFAULT_BACKGROUND_COLOR, _rounded_polygon
from app.desktop_icons.layout import LABEL_HEIGHT_PX, PlacedIcon

logger = logging.getLogger(__name__)


class RingWindow(QWidget):
    """整环一个窗口；内部扇形独立命中、拖动与右键。"""

    pressed = Signal(str)
    clicked = Signal(str)
    context_menu_requested = Signal(str, QPoint)
    drag_finished = Signal(str, int, int)

    def __init__(self, categories: Iterable, icon_cache, px: int) -> None:
        super().__init__(None)
        self._categories = list(categories)
        self._by_id = {str(getattr(c, "id", "")): c for c in self._categories}
        self._icon_cache = icon_cache
        self._px = max(16, int(px or 64))
        self._pixmaps: dict[str, QPixmap] = {}
        self._placements: list[PlacedIcon] = []
        self._paths: dict[str, QPainterPath] = {}
        self._origin = QPoint(0, 0)
        self._draggable = False
        self._drag_cat: str | None = None
        self._drag_origin = QPoint(0, 0)
        self._drag_press = QPoint(0, 0)
        self._drag_delta = QPoint(0, 0)
        self._dragging = False
        self._background_style = "glass"
        self._background_color = QColor(DEFAULT_BACKGROUND_COLOR)
        self._background_opacity = 55
        self._use_qt_geometry = True

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(False)
        self._reload_pixmaps()

    def _reload_pixmaps(self) -> None:
        from PySide6.QtGui import QPixmap

        self._pixmaps.clear()
        for cat in self._categories:
            cat_id = str(getattr(cat, "id", ""))
            pixmap = QPixmap()
            try:
                candidate = self._icon_cache.category_pixmap(cat, self._px)
                if isinstance(candidate, QPixmap) and not candidate.isNull():
                    pixmap = candidate
            except Exception as exc:  # noqa: BLE001
                logger.warning("圆环分类图标加载失败 cat=%s: %s", cat_id, exc)
            if pixmap.isNull():
                try:
                    candidate = self._icon_cache.default_icon(self._px)
                    if isinstance(candidate, QPixmap) and not candidate.isNull():
                        pixmap = candidate
                except Exception as exc:  # noqa: BLE001
                    logger.warning("圆环默认图标加载失败: %s", exc)
            self._pixmaps[cat_id] = pixmap

    def refresh_categories(self, categories: Iterable, px: int) -> None:
        self._categories = list(categories)
        self._by_id = {str(getattr(c, "id", "")): c for c in self._categories}
        self._px = max(16, int(px or 64))
        self._reload_pixmaps()
        self.update()

    def set_background(self, style: str, color: QColor | str, opacity: int) -> None:
        self._background_style = "transparent" if str(style) == "transparent" else "glass"
        self._background_color = QColor(color) if isinstance(color, QColor) else QColor(str(color))
        if not self._background_color.isValid():
            self._background_color = QColor(DEFAULT_BACKGROUND_COLOR)
        self._background_opacity = max(0, min(100, int(opacity)))
        if self._background_style == "transparent":
            self._background_opacity = 0
        self.repaint()

    def set_draggable(self, enabled: bool) -> None:
        self._draggable = bool(enabled)
        if not self._draggable:
            self._drag_cat = None
            self._dragging = False
            self._drag_delta = QPoint(0, 0)
            self.update()

    def set_use_qt_geometry(self, enabled: bool) -> None:
        self._use_qt_geometry = bool(enabled)

    def _local_path(self, placed: PlacedIcon) -> QPainterPath:
        cx = placed.shape_cx + placed.x - self._origin.x()
        cy = placed.shape_cy + placed.y - self._origin.y()
        if placed.shape == "center" and placed.outer_radius > 0:
            path = QPainterPath()
            path.addEllipse(QPointF(cx, cy), placed.outer_radius, placed.outer_radius)
            return path
        if placed.shape == "ring_sector" and placed.outer_radius > placed.inner_radius:
            start = placed.angle - placed.span / 2.0
            end = placed.angle + placed.span / 2.0
            points: list[QPointF] = []
            for i in range(25):
                a = start + (end - start) * i / 24
                points.append(QPointF(cx + placed.outer_radius * math.cos(a),
                                      cy + placed.outer_radius * math.sin(a)))
            for i in range(24, -1, -1):
                a = start + (end - start) * i / 24
                points.append(QPointF(cx + placed.inner_radius * math.cos(a),
                                      cy + placed.inner_radius * math.sin(a)))
            return _rounded_polygon(points, max(3.0, min(10.0, min(placed.w, placed.h) / 40.0)))
        path = QPainterPath()
        path.addRoundedRect(QRect(0, 0, placed.w, placed.h).translated(
            placed.x - self._origin.x(), placed.y - self._origin.y()
        ), 10, 10)
        return path

    def _rebuild_paths(self) -> None:
        self._paths = {p.cat_id: self._local_path(p) for p in self._placements}
        region = QRegion()
        for path in self._paths.values():
            polygon = path.toFillPolygon()
            region = region.united(QRegion(QPolygon(
                [QPoint(round(p.x()), round(p.y())) for p in polygon]
            )))
        self.setMask(region)

    def set_placements(self, placements: list[PlacedIcon]) -> None:
        """整环统一重排；窗口 bounds 取所有扇形包围盒的并集。"""
        self._placements = list(placements)
        if not self._placements:
            self.hide()
            return
        left = min(p.x for p in self._placements)
        top = min(p.y for p in self._placements)
        right = max(p.x + p.w for p in self._placements)
        bottom = max(p.y + p.h for p in self._placements)
        self._origin = QPoint(left, top)
        self.resize(max(1, right - left), max(1, bottom - top))
        if self._use_qt_geometry:
            self.move(self._origin)
        self._rebuild_paths()
        self.update()

    def _content_rects(self, placed: PlacedIcon) -> tuple[QRect, QRect]:
        cx = placed.shape_cx + placed.x - self._origin.x()
        cy = placed.shape_cy + placed.y - self._origin.y()
        if placed.shape == "center" and placed.outer_radius > 0:
            r = placed.outer_radius
            side = max(8, int(r * 1.05))
            icon = QRect(int(cx - side / 2), int(cy - r * 0.58), side, side)
            label_w = max(20, int(r * 1.65))
            label = QRect(int(cx - label_w / 2), int(cy + r * 0.36),
                          label_w, min(LABEL_HEIGHT_PX, max(12, int(r * 0.28))))
            return icon, label
        thickness = placed.outer_radius - placed.inner_radius
        mid_r = placed.inner_radius + thickness * 0.50
        angular_width = max(12.0, placed.span * mid_r)
        side = max(12, int(min(thickness * 0.56, angular_width * 0.56, self._px * 1.10)))
        ix = cx + mid_r * math.cos(placed.angle)
        iy = cy + mid_r * math.sin(placed.angle)
        icon = QRect(int(ix - side / 2), int(iy - side / 2), side, side)
        label_r = placed.inner_radius + thickness * 0.76
        lx = cx + label_r * math.cos(placed.angle)
        ly = cy + label_r * math.sin(placed.angle)
        label_w = max(20, int(placed.span * label_r * 0.62))
        label_h = min(LABEL_HEIGHT_PX, max(12, int(thickness * 0.20)))
        label = QRect(int(lx - label_w / 2), int(ly - label_h / 2), label_w, label_h)
        return icon, label.intersected(self.rect())

    @staticmethod
    def _mouse_pos(ev) -> QPoint:
        getter = getattr(ev, "position", None)
        if callable(getter):
            p = getter()
            return QPoint(int(p.x()), int(p.y()))
        return ev.pos()

    @staticmethod
    def _mouse_global(ev) -> QPoint:
        getter = getattr(ev, "globalPosition", None)
        if callable(getter):
            p = getter()
            return QPoint(int(p.x()), int(p.y()))
        return ev.globalPos()

    def _hit(self, pos: QPoint) -> str | None:
        point = QPointF(pos)
        for placed in self._placements:
            path = self._paths.get(placed.cat_id)
            if path is not None and path.contains(point):
                return placed.cat_id
        return None

    def _placement(self, cat_id: str) -> PlacedIcon | None:
        return next((p for p in self._placements if p.cat_id == cat_id), None)

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton:
            cat_id = self._hit(self._mouse_pos(ev))
            if cat_id is None:
                ev.ignore()
                return
            placed = self._placement(cat_id)
            self._drag_cat = cat_id
            self._drag_origin = QPoint(placed.x, placed.y) if placed else QPoint()
            self._drag_press = self._mouse_global(ev)
            self._drag_delta = QPoint(0, 0)
            self._dragging = False
            self.pressed.emit(cat_id)
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        if self._drag_cat is None or not self._draggable:
            ev.accept()
            return
        now = self._mouse_global(ev)
        dx, dy = now.x() - self._drag_press.x(), now.y() - self._drag_press.y()
        if not self._dragging and (abs(dx) > DRAG_THRESHOLD_PX or abs(dy) > DRAG_THRESHOLD_PX):
            self._dragging = True
        if self._dragging:
            self._drag_delta = QPoint(dx, dy)
            self.update()
        ev.accept()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton and self._drag_cat is not None:
            cat_id = self._drag_cat
            if self._dragging:
                self.drag_finished.emit(cat_id, self._drag_origin.x() + self._drag_delta.x(),
                                        self._drag_origin.y() + self._drag_delta.y())
            else:
                self.clicked.emit(cat_id)
            self._drag_cat = None
            self._dragging = False
            self._drag_delta = QPoint(0, 0)
        ev.accept()

    def contextMenuEvent(self, ev) -> None:  # noqa: N802
        cat_id = self._hit(self._mouse_pos(ev))
        if cat_id is not None:
            pos = self._mouse_global(ev) if hasattr(ev, "globalPosition") else QCursor.pos()
            self.context_menu_requested.emit(cat_id, pos)
        ev.accept()

    def _drag_offset(self, cat_id: str) -> QPoint:
        return self._drag_delta if self._dragging and self._drag_cat == cat_id else QPoint(0, 0)

    def paintEvent(self, ev) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        alpha = 0 if self._background_style == "transparent" else int(255 * self._background_opacity / 100)
        for placed in self._placements:
            cat_id = placed.cat_id
            path = self._paths.get(cat_id)
            if path is None:
                continue
            offset = self._drag_offset(cat_id)
            if not offset.isNull():
                path = QPainterPath(path)
                path.translate(offset.x(), offset.y())
            if alpha > 0:
                base = QColor(self._background_color)
                base.setAlpha(alpha)
                if self._background_style == "glass":
                    gradient = QLinearGradient(0, 0, 0, max(1, self.height()))
                    top = QColor(base)
                    top.setAlpha(min(255, alpha + 18))
                    bottom = QColor(base)
                    bottom.setAlpha(max(0, int(alpha * 0.72)))
                    gradient.setColorAt(0.0, top)
                    gradient.setColorAt(1.0, bottom)
                    painter.fillPath(path, gradient)
                else:
                    painter.fillPath(path, base)
            border = QColor(255, 255, 255, 150) if self._background_style == "glass" else QColor(self._background_color)
            if self._background_style != "glass":
                border.setAlpha(180)
            painter.setPen(border)
            painter.drawPath(path)

            icon_rect, label_rect = self._content_rects(placed)
            icon_rect.translate(offset)
            label_rect.translate(offset)
            bg = self._background_color
            luminance = (0.299 * bg.red() + 0.587 * bg.green() + 0.114 * bg.blue()) / 255.0
            text_color = QColor(32, 38, 48) if luminance > 0.62 else QColor(245, 247, 250)
            pixmap = self._pixmaps.get(cat_id, QPixmap())
            if not pixmap.isNull() and icon_rect.width() > 0 and icon_rect.height() > 0:
                target = pixmap.scaled(icon_rect.width(), icon_rect.height(),
                                       Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
                # 关键：不裁剪图标本身，避免扇形 mask/路径切掉完整应用图标。
                painter.drawPixmap(icon_rect.x() + (icon_rect.width() - target.width()) // 2,
                                   icon_rect.y() + (icon_rect.height() - target.height()) // 2,
                                   target)
            cat = self._by_id.get(cat_id)
            label = str(getattr(cat, "label", "") or getattr(cat, "dir", "") or "")[:LABEL_MAX_CHARS]
            metrics = QFontMetrics(painter.font())
            text = metrics.elidedText(label, Qt.TextElideMode.ElideRight, label_rect.width())
            painter.setPen(text_color)
            painter.drawText(label_rect, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, text)
        painter.end()
