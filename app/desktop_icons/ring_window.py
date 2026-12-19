"""圆环布局的单一宿主窗口。

旧实现为每个扇形创建一个窗口；扇形包围盒天然重叠，嵌入 WorkerW 后矩形窗口
会互相遮挡，透明角也无法可靠合成。这里把整环画在一个窗口里，只按扇形做
命中测试与 mask，既保证所有图标完整显示，也让透明间隔真正点击穿透。

圆环拖动采用“槽位换位”语义：拖到另一个图标上方时两者位置互换；拖到中心
图标上时与中心角色互换（原中心图标变成扇形）。绝不写单图标偏移——偏移会
让扇形飞出窗口，正是旧版“图标消失”的根因。
"""

from __future__ import annotations

import logging
import math
from typing import Iterable

from PySide6.QtCore import QPoint, QPointF, QRect, Qt, Signal
from PySide6.QtGui import (
    QColor, QCursor, QFontMetrics, QLinearGradient, QPainter, QPainterPath,
    QPixmap, QPolygon, QRegion, QTransform,
)
from PySide6.QtWidgets import QWidget

from app.config import DRAG_THRESHOLD_PX, LABEL_MAX_CHARS
from app.win32.input_watch import control_key_down
from app.desktop_icons.icon_window import (
    DEFAULT_BACKGROUND_COLOR,
    RESIZE_MARGIN_PX,
    ROTATION_HINT,
    _rounded_polygon,
)
from app.desktop_icons.layout import LABEL_HEIGHT_PX, MAX_ICON_PX, MIN_ICON_PX, PlacedIcon

logger = logging.getLogger(__name__)


class RingWindow(QWidget):
    """整环一个窗口；内部扇形独立命中、拖动、缩放与旋转。"""

    pressed = Signal(str)
    clicked = Signal(str)
    context_menu_requested = Signal(str, QPoint)
    drag_finished = Signal(str, int, int)
    # 圆环专用：拖放 (被拖分类, 目标分类 or None, 全局落点)；None 表示取消。
    ring_drop = Signal(str, object, QPoint)
    resize_finished = Signal(str, int)
    rotate_finished = Signal(str, float)
    operation_hint = Signal(str, QPoint)

    def __init__(self, categories: Iterable, icon_cache, px: int) -> None:
        super().__init__(None)
        self._categories = list(categories)
        self._by_id = {str(getattr(c, "id", "")): c for c in self._categories}
        self._icon_cache = icon_cache
        self._px = max(16, int(px or 64))
        self._pixmaps: dict[str, QPixmap] = {}
        self._placements: list[PlacedIcon] = []
        self._paths: dict[str, QPainterPath] = {}
        self._styles: dict[str, tuple[int, float]] = {}
        self._origin = QPoint(0, 0)
        self._draggable = False
        self._drag_cat: str | None = None
        self._drag_origin = QPoint(0, 0)
        self._drag_press = QPoint(0, 0)
        self._drag_delta = QPoint(0, 0)
        self._dragging = False
        self._mode = "none"  # none / drag / resize / rotate
        self._rotate_start_angle = 0.0
        self._rotate_start_rotation = 0.0
        self._resize_start_px = 0
        self._resize_start_radius = 0.0
        self._background_style = "glass"
        self._background_color = QColor(DEFAULT_BACKGROUND_COLOR)
        self._background_opacity = 55
        self._use_qt_geometry = True
        self._mask_disabled = False

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self._reload_pixmaps()

    def _refresh(self) -> None:
        """同步重绘：嵌入 WorkerW 的桌面子窗口里 ``update()`` 的异步重绘会被吞掉。"""
        self.repaint()

    def _set_mask_enabled(self, enabled: bool) -> None:
        """交互期间临时解除窗口 mask，结束后恢复扇形间隙的点击穿透。

        ``setMask`` 是窗口级裁剪：拖动 / 缩放 / 旋转时绘制内容一旦移出扇形并集
        就会被系统裁掉（表现为"图标消失"），且鼠标移出 region 后不再收到
        ``mouseMove``。交互期间清 mask 同时解决这两个问题，交互结束由
        ``_rebuild_paths`` 恢复精确命中形状。
        """
        if not enabled:
            if not self._mask_disabled:
                self.clearMask()
                self._mask_disabled = True
        elif self._mask_disabled:
            self._mask_disabled = False
            self._rebuild_paths()

    def _reload_pixmaps(self) -> None:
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
        self._refresh()

    def set_styles(self, styles: dict[str, tuple[int, float]]) -> None:
        """每个分类的 ``(size_px, rotation)``；圆环内只影响图标绘制。"""
        self._styles = dict(styles)
        self._refresh()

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
            self._mode = "none"
            self._refresh()

    def set_use_qt_geometry(self, enabled: bool) -> None:
        self._use_qt_geometry = bool(enabled)

    def _shape_center(self, placed: PlacedIcon) -> QPointF:
        return QPointF(
            placed.shape_cx + placed.x - self._origin.x(),
            placed.shape_cy + placed.y - self._origin.y(),
        )

    def _local_path(self, placed: PlacedIcon) -> QPainterPath:
        cx, cy = self._shape_center(placed).x(), self._shape_center(placed).y()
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
        self._mask_disabled = False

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
        self._refresh()

    def _content_rects(self, placed: PlacedIcon) -> tuple[QRect, QRect]:
        center = self._shape_center(placed)
        cx, cy = center.x(), center.y()
        style_px, _ = self._styles.get(placed.cat_id, (placed.size_px, 0.0))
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
        # 单图标缩放：在扇形可用半径内放大/缩小图标区。
        scale = 1.0
        if MIN_ICON_PX <= style_px <= MAX_ICON_PX:
            scale = style_px / float(max(16, self._px))
        side = max(12, int(min(thickness * 0.56, angular_width * 0.56, self._px * 1.10) * scale))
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

    def _radial_distance(self, placed: PlacedIcon, pos: QPoint) -> float:
        center = self._shape_center(placed)
        return math.hypot(pos.x() - center.x(), pos.y() - center.y())

    def _angle_from_center(self, placed: PlacedIcon, global_pos: QPoint) -> float:
        center = self._shape_center(placed)
        gx = self._origin.x() + center.x()
        gy = self._origin.y() + center.y()
        return math.degrees(math.atan2(global_pos.y() - gy, global_pos.x() - gx))

    def _border_hit(self, placed: PlacedIcon, pos: QPoint) -> bool:
        """鼠标是否靠近该图标的外缘（缩放感应区）。

        外弧**外侧**不在窗口 mask 内，Windows 不会把鼠标消息派发给本窗口，
        所以感应区必须主要落在外弧内侧；否则用户"移到边框旁"根本触发不了。
        """
        if placed is None:
            return False
        r = self._radial_distance(placed, pos)
        if placed.shape == "center":
            band = max(RESIZE_MARGIN_PX + 6, placed.outer_radius * 0.24)
            return abs(r - placed.outer_radius) <= band
        band = max(RESIZE_MARGIN_PX + 8, placed.outer_radius * 0.12)
        return (placed.outer_radius - band) <= r <= (placed.outer_radius + 2)

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton:
            local = self._mouse_pos(ev)
            cat_id = self._hit(local)
            if cat_id is None:
                ev.ignore()
                return
            placed = self._placement(cat_id)
            self._drag_cat = cat_id
            self._drag_origin = QPoint(placed.x, placed.y) if placed else QPoint()
            self._drag_press = self._mouse_global(ev)
            self._drag_delta = QPoint(0, 0)
            self._dragging = False
            self._mode = "drag"
            # 一次交互开始即临时解除 mask：绘制内容与鼠标事件都不会被
            # 窗口级 region 裁掉（否则拖动中图标会"消失"）。
            self._set_mask_enabled(False)
            ctrl = bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier) or control_key_down()
            if self._draggable and ctrl:
                self._mode = "rotate"
                self._rotate_start_angle = self._angle_from_center(placed, self._drag_press)
                self._rotate_start_rotation = self._styles.get(
                    cat_id, (self._px, placed.rotation if placed else 0.0)
                )[1]
            elif self._draggable and placed is not None and self._border_hit(placed, local):
                self._mode = "resize"
                self._resize_start_px = self._styles.get(cat_id, (self._px, 0.0))[0] or self._px
                self._resize_start_radius = self._radial_distance(placed, local)
                self.operation_hint.emit(ROTATION_HINT, self._drag_press)
            self.pressed.emit(cat_id)
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        if self._drag_cat is None:
            local = self._mouse_pos(ev)
            placed = self._placement(self._hit(local) or "")
            self.setCursor(QCursor(Qt.CursorShape.SizeFDiagCursor)
                           if placed is not None and self._border_hit(placed, local)
                           else QCursor(Qt.CursorShape.ArrowCursor))
            ev.accept()
            return
        if not self._draggable:
            ev.accept()
            return
        now = self._mouse_global(ev)
        dx, dy = now.x() - self._drag_press.x(), now.y() - self._drag_press.y()
        if self._mode == "rotate":
            placed = self._placement(self._drag_cat)
            if placed is None:
                ev.accept()
                return
            delta = self._angle_from_center(placed, now) - self._rotate_start_angle
            if delta > 180.0:
                delta -= 360.0
            elif delta < -180.0:
                delta += 360.0
            angle = (self._rotate_start_rotation + delta) % 360.0
            old = self._styles.get(self._drag_cat, (self._px, 0.0))
            self._styles[self._drag_cat] = (old[0], angle)
            self._refresh()
        elif self._mode == "resize":
            placed = self._placement(self._drag_cat)
            if placed is not None:
                delta_r = self._radial_distance(placed, self._mouse_pos(ev)) - self._resize_start_radius
                px = max(MIN_ICON_PX, min(MAX_ICON_PX, self._resize_start_px + delta_r))
                old = self._styles.get(self._drag_cat, (self._px, 0.0))
                self._styles[self._drag_cat] = (int(px), old[1])
                self._refresh()
        else:
            if not self._dragging and (abs(dx) > DRAG_THRESHOLD_PX or abs(dy) > DRAG_THRESHOLD_PX):
                self._dragging = True
            if self._dragging:
                self._drag_delta = QPoint(dx, dy)
                self._refresh()
        ev.accept()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton and self._drag_cat is not None:
            cat_id = self._drag_cat
            if self._mode == "resize":
                px, _ = self._styles.get(cat_id, (self._px, 0.0))
                self.resize_finished.emit(cat_id, int(px))
                self.operation_hint.emit("", QPoint(0, 0))
            elif self._mode == "rotate":
                _, angle = self._styles.get(cat_id, (self._px, 0.0))
                self.rotate_finished.emit(cat_id, float(angle))
            elif self._dragging:
                # 环形拖放只看落点命中的分类：命中自己/空处 = 取消，绝不写偏移。
                drop_local = QPoint(
                    self._mouse_global(ev).x() - self._origin.x(),
                    self._mouse_global(ev).y() - self._origin.y(),
                )
                target = self._hit(drop_local)
                if target == cat_id:
                    target = None
                self.ring_drop.emit(cat_id, target, self._mouse_global(ev))
            else:
                self.clicked.emit(cat_id)
            self._drag_cat = None
            self._dragging = False
            self._drag_delta = QPoint(0, 0)
            self._mode = "none"
            # 落点取消 / 换位失败时 overlay 不会重排，这里必须自己恢复 mask
            # 并同步重绘，否则图标会一直停在"消失"状态。
            self._set_mask_enabled(True)
            self._refresh()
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
                _, rotation = self._styles.get(cat_id, (self._px, placed.rotation))
                if rotation:
                    pixmap = pixmap.transformed(
                        QTransform().rotate(rotation),
                        Qt.TransformationMode.SmoothTransformation,
                    )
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
