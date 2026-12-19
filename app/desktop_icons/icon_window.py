"""单个桌面分类图标窗口。

- 窗口矩形 = 图标 + 文字 + 内边距，矩形外没有窗口 → 完全穿透桌面；
- 无边框 / Tool / WA_ShowWithoutActivating / WS_EX_NOACTIVATE（由 desktop_host 设置）
  → 不抢焦点、不进任务栏与 Alt+Tab；
- 是否拖动由 overlay 的“锁定布局”开关决定，与横条/竖条/圆环模式无关；
- 每个图标支持边框缩放、Ctrl+拖动旋转，尺寸与角度持久化到槽位；
- 圆环图标绘制为去尖角环形扇形，中心图标绘制为圆形，并设置对应窗口 mask；
- 图标复用 ``IconCache.category_pixmap`` / ``default_icon``，与面板视觉一致。
"""

from __future__ import annotations

import logging
import math

from PySide6.QtCore import QPoint, QPointF, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPixmap,
    QPolygon,
    QRegion,
    QTransform,
)
from PySide6.QtWidgets import QWidget

from app.config import DRAG_THRESHOLD_PX, LABEL_MAX_CHARS
from app.win32.input_watch import control_key_down
from app.desktop_icons.layout import (
    ICON_PADDING_PX,
    LABEL_HEIGHT_PX,
    MAX_ICON_PX,
    MIN_ICON_PX,
    icon_size,
)

logger = logging.getLogger(__name__)

DRAG_THRESHOLD = DRAG_THRESHOLD_PX
DEFAULT_BACKGROUND_COLOR = QColor(32, 38, 48)
RADIUS = 10.0
# 边框感应宽度：鼠标进入这个范围就变成缩放箭头，提示用户可拖动缩放。
# 桌面子窗口命中区域较窄，太窄会让用户"找不到缩放边框"。
RESIZE_MARGIN_PX = 10
ROTATION_HINT = "长按 Ctrl 键拖动图标可实现图标的旋转"


def _rounded_polygon(points: list[QPointF], radius: float) -> QPainterPath:
    """把多边形各尖角改为二次曲线圆角，得到“去掉尖角”的扇形边框。"""
    path = QPainterPath()
    if len(points) < 3:
        return path
    count = len(points)
    for i, current in enumerate(points):
        prev = points[(i - 1) % count]
        nxt = points[(i + 1) % count]
        v1, v2 = prev - current, nxt - current
        len1, len2 = math.hypot(v1.x(), v1.y()), math.hypot(v2.x(), v2.y())
        if len1 < 0.001 or len2 < 0.001:
            continue
        cut = min(radius, len1 / 2.0, len2 / 2.0)
        p1 = current + v1 * (cut / len1)
        p2 = current + v2 * (cut / len2)
        if i == 0:
            path.moveTo(p1)
        else:
            path.lineTo(p1)
        path.quadTo(current, p2)
    path.closeSubpath()
    return path


class IconWindow(QWidget):
    """一个分类的外层图标窗口（自身不知道布局与桌面层，只发信号）。"""

    pressed = Signal(str)
    clicked = Signal(str)
    context_menu_requested = Signal(str, QPoint)
    drag_finished = Signal(str, int, int)
    resize_finished = Signal(str, int)
    rotate_finished = Signal(str, float)
    # 操作提示：非空文本 + 全局坐标显示；空文本隐藏。
    operation_hint = Signal(str, QPoint)

    def __init__(self, cat, icon_cache, px: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cat_id = str(getattr(cat, "id", "") or "")
        self.label = str(getattr(cat, "label", "") or getattr(cat, "dir", "") or "")[:LABEL_MAX_CHARS]
        self._px = max(16, int(px or 64))
        self._w, self._h = icon_size(self._px)
        self._pixmap = QPixmap()
        self._draggable = False
        self._pressed = False
        self._dragging = False
        self._press_global = QPoint(0, 0)
        self._base_gx = 0
        self._base_gy = 0
        self._last_gx = 0
        self._last_gy = 0
        self._move_callback = None
        self._geometry_callback = None
        self._use_qt_geometry = True

        self._shape = "rounded"
        self._angle = 0.0
        self._span = 0.0
        self._inner_radius = 0.0
        self._outer_radius = 0.0
        self._shape_cx = 0.0
        self._shape_cy = 0.0
        self._background_style = "glass"
        self._background_color = QColor(DEFAULT_BACKGROUND_COLOR)
        self._background_opacity = 55

        # 缩放 / 旋转交互状态
        self._mode = "none"  # none / drag / resize / rotate
        self._resize_edge = ""
        self._resize_px = self._px
        self._rotation = 0.0
        self._rotate_start_angle = 0.0
        self._rotate_start_rotation = 0.0

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        # 必须在边框上悬停就能变箭头，否则用户不知道可以缩放。
        self.setMouseTracking(True)
        self.setToolTip(self.label)
        self.resize(self._w, self._h)

        self._cat_signature = self._signature(cat)
        self.set_icon(self._load_pixmap(cat, icon_cache))

    def _refresh(self) -> None:
        """同步重绘：嵌入 WorkerW 的桌面子窗口里 ``update()`` 的异步重绘会被吞掉。

        这是"配置已写入但画面不变 / 拖动后图标消失"的统一根因。之前只有
        ``set_background`` 改成了 ``repaint()``，其余交互刷新仍走 ``update()``。
        """
        self.repaint()

    # -- 内容 ---------------------------------------------------------------

    @staticmethod
    def _signature(cat) -> tuple[str, str]:
        return (
            str(getattr(cat, "label", "") or getattr(cat, "dir", "") or ""),
            str(getattr(cat, "image", "") or ""),
        )

    def refresh_category(self, cat, icon_cache, px: int) -> None:
        signature = self._signature(cat)
        if signature == self._cat_signature:
            return
        self._cat_signature = signature
        self.label = signature[0][:LABEL_MAX_CHARS]
        self.setToolTip(self.label)
        self.set_icon(self._load_pixmap(cat, icon_cache))
        self._refresh()

    def _load_pixmap(self, cat, icon_cache) -> QPixmap:
        try:
            pixmap = icon_cache.category_pixmap(cat, self._px)
            if isinstance(pixmap, QPixmap) and not pixmap.isNull():
                return pixmap
        except Exception as exc:  # noqa: BLE001
            logger.warning("分类图标加载失败 cat=%s: %s", self.cat_id, exc)
        try:
            pixmap = icon_cache.default_icon(self._px)
            if isinstance(pixmap, QPixmap) and not pixmap.isNull():
                return pixmap
        except Exception as exc:  # noqa: BLE001
            logger.warning("默认图标加载失败: %s", exc)
        return QPixmap()

    def set_icon(self, pixmap: QPixmap) -> None:
        self._pixmap = pixmap if isinstance(pixmap, QPixmap) and not pixmap.isNull() else QPixmap()
        self._refresh()

    def set_background(self, style: str, color: QColor | str, opacity: int) -> None:
        self._background_style = "transparent" if str(style) == "transparent" else "glass"
        self._background_color = QColor(color) if isinstance(color, QColor) else QColor(str(color))
        if not self._background_color.isValid():
            self._background_color = QColor(DEFAULT_BACKGROUND_COLOR)
        self._background_opacity = max(0, min(100, int(opacity)))
        if self._background_style == "transparent":
            self._background_opacity = 0
        # 桌面子窗口在普通 update() 下偶尔不触发重绘；背景设置属于即时反馈，
        # 直接同步重绘，避免菜单勾选已变化但桌面颜色仍是旧值。
        self.repaint()

    def configure_shape(
        self,
        shape: str,
        *,
        angle: float = 0.0,
        span: float = 0.0,
        inner_radius: float = 0.0,
        outer_radius: float = 0.0,
        shape_cx: float = 0.0,
        shape_cy: float = 0.0,
    ) -> None:
        """设置外观几何；ring_sector/center 会同步更新窗口 mask。"""
        self._shape = shape if shape in ("rounded", "ring_sector", "center") else "rounded"
        self._angle = float(angle)
        self._span = max(0.0, float(span))
        self._inner_radius = max(0.0, float(inner_radius))
        self._outer_radius = max(0.0, float(outer_radius))
        self._shape_cx = float(shape_cx)
        self._shape_cy = float(shape_cy)
        self._update_mask()
        self._refresh()

    def set_personal(self, size_px: int, rotation: float) -> None:
        """同步单图标的尺寸与旋转（来自配置，不触发外部写回）。"""
        px = int(size_px or 0)
        if MIN_ICON_PX <= px <= MAX_ICON_PX:
            self._px = px
        self._rotation = float(rotation or 0.0) % 360.0
        self._refresh()

    def set_placement(self, gx: int, gy: int, w: int, h: int) -> None:
        self._base_gx, self._base_gy = int(gx), int(gy)
        self._last_gx, self._last_gy = int(gx), int(gy)
        self._w, self._h = max(1, int(w)), max(1, int(h))
        if self._use_qt_geometry:
            self.setGeometry(QRect(self._base_gx, self._base_gy, self._w, self._h))
        self._update_mask()

    def set_use_qt_geometry(self, enabled: bool) -> None:
        self._use_qt_geometry = bool(enabled)

    def set_move_callback(self, callback) -> None:
        self._move_callback = callback

    def set_geometry_callback(self, callback) -> None:
        """缩放预览回调 ``(cat_id, x, y, w, h)``，由 overlay 处理嵌入窗口几何。"""
        self._geometry_callback = callback

    def set_draggable(self, enabled: bool) -> None:
        """是否允许拖动；由“锁定布局”开关决定，与布局模式无关。"""
        self._draggable = bool(enabled)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._w, self._h)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._update_mask()

    # -- 鼠标 ---------------------------------------------------------------

    @staticmethod
    def _mouse_pos(ev) -> QPoint:
        getter = getattr(ev, "position", None)
        if callable(getter):
            try:
                p = getter()
                return QPoint(int(p.x()), int(p.y()))
            except Exception:  # noqa: BLE001
                pass
        return QPoint(ev.pos().x(), ev.pos().y())

    @staticmethod
    def _mouse_global(ev) -> QPoint:
        getter = getattr(ev, "globalPosition", None)
        if callable(getter):
            try:
                p = getter()
                return QPoint(int(p.x()), int(p.y()))
            except Exception:  # noqa: BLE001
                pass
        return QPoint(ev.globalPos().x(), ev.globalPos().y())

    def _edge_at(self, pos: QPoint) -> str:
        """鼠标距边框多近时进入缩放态；返回 tl/tr/bl/br/l/r/t/b 或空串。"""
        rect = self.rect()
        margin = max(2, min(RESIZE_MARGIN_PX, min(rect.width(), rect.height()) // 4))
        left = pos.x() <= margin
        right = pos.x() >= rect.width() - margin
        top = pos.y() <= margin
        bottom = pos.y() >= rect.height() - margin
        if top and left:
            return "tl"
        if top and right:
            return "tr"
        if bottom and left:
            return "bl"
        if bottom and right:
            return "br"
        if left:
            return "l"
        if right:
            return "r"
        if top:
            return "t"
        if bottom:
            return "b"
        return ""

    @staticmethod
    def _edge_cursor(edge: str) -> QCursor:
        return {
            "tl": QCursor(Qt.CursorShape.SizeFDiagCursor),
            "br": QCursor(Qt.CursorShape.SizeFDiagCursor),
            "tr": QCursor(Qt.CursorShape.SizeBDiagCursor),
            "bl": QCursor(Qt.CursorShape.SizeBDiagCursor),
            "l": QCursor(Qt.CursorShape.SizeHorCursor),
            "r": QCursor(Qt.CursorShape.SizeHorCursor),
            "t": QCursor(Qt.CursorShape.SizeVerCursor),
            "b": QCursor(Qt.CursorShape.SizeVerCursor),
        }.get(edge, QCursor(Qt.CursorShape.ArrowCursor))

    def _angle_from_center(self, global_pos: QPoint) -> float:
        cx = self._base_gx + self.width() / 2.0
        cy = self._base_gy + self.height() / 2.0
        return math.degrees(math.atan2(global_pos.y() - cy, global_pos.x() - cx))

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self._press_global = self._mouse_global(ev)
            self._last_gx, self._last_gy = self._base_gx, self._base_gy
            # 嵌入 WorkerW 的窗口永远无焦点，Qt 的 modifiers 可能不同步；
            # 用 Win32 真实键盘状态兜底，保证 Ctrl+拖动旋转可靠触发。
            ctrl = bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier) or control_key_down()
            edge = self._edge_at(self._mouse_pos(ev))
            if ctrl and self._draggable:
                self._mode = "rotate"
                self._rotate_start_angle = self._angle_from_center(self._press_global)
                self._rotate_start_rotation = self._rotation
            elif edge and self._draggable:
                self._mode = "resize"
                self._resize_edge = edge
                self._resize_px = self._px
                # 缩放一开始就在醒目位置提示旋转快捷键。
                self.operation_hint.emit(ROTATION_HINT, self._press_global)
            else:
                self._mode = "drag"
                self._dragging = False
            self.pressed.emit(self.cat_id)
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        if not self._pressed:
            self.setCursor(self._edge_cursor(self._edge_at(self._mouse_pos(ev))))
            ev.accept()
            return
        now = self._mouse_global(ev)
        dx, dy = now.x() - self._press_global.x(), now.y() - self._press_global.y()
        if self._mode == "rotate":
            delta = self._angle_from_center(now) - self._rotate_start_angle
            if delta > 180.0:
                delta -= 360.0
            elif delta < -180.0:
                delta += 360.0
            self._rotation = (self._rotate_start_rotation + delta) % 360.0
            self._refresh()
        elif self._mode == "resize":
            edge = self._resize_edge
            if edge in ("l", "r"):
                delta = dx if edge == "r" else -dx
            elif edge in ("t", "b"):
                delta = dy if edge == "b" else -dy
            else:
                raw = dx if abs(dx) >= abs(dy) else dy
                sign = 1 if edge in ("br", "tr", "r", "b") else -1
                delta = raw * sign
            px = max(MIN_ICON_PX, min(MAX_ICON_PX, self._resize_px + delta))
            self._px = int(px)
            nw, nh = icon_size(self._px)
            if self._geometry_callback is not None:
                self._geometry_callback(self.cat_id, self._base_gx, self._base_gy, nw, nh)
            # 缩放预览必须同步重绘，否则嵌入子窗口里看不到实时变化。
            self._refresh()
        elif self._mode == "drag" and self._draggable:
            if not self._dragging and (abs(dx) > DRAG_THRESHOLD or abs(dy) > DRAG_THRESHOLD):
                self._dragging = True
            if self._dragging:
                gx, gy = self._base_gx + dx, self._base_gy + dy
                self._last_gx, self._last_gy = gx, gy
                if self._move_callback is not None:
                    self._move_callback(self.cat_id, gx, gy)
                elif self._use_qt_geometry:
                    self.move(gx, gy)
        ev.accept()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton and self._pressed:
            if self._mode == "resize":
                self.resize_finished.emit(self.cat_id, int(self._px))
                self.operation_hint.emit("", QPoint(0, 0))
            elif self._mode == "rotate":
                self.rotate_finished.emit(self.cat_id, float(self._rotation))
            elif self._mode == "drag":
                if self._dragging:
                    self.drag_finished.emit(self.cat_id, self._last_gx, self._last_gy)
                    self._base_gx, self._base_gy = self._last_gx, self._last_gy
                else:
                    self.clicked.emit(self.cat_id)
            self._pressed = False
            self._dragging = False
            self._mode = "none"
            self._resize_edge = ""
        ev.accept()

    def contextMenuEvent(self, ev) -> None:  # noqa: N802
        pos = self._mouse_global(ev) if hasattr(ev, "globalPosition") else QCursor.pos()
        self.context_menu_requested.emit(self.cat_id, pos)
        ev.accept()

    # -- 绘制 ---------------------------------------------------------------

    def _sector_points(self) -> list[QPointF]:
        start, end = self._angle - self._span / 2.0, self._angle + self._span / 2.0
        steps = 24
        points: list[QPointF] = []
        for i in range(steps + 1):
            a = start + (end - start) * i / steps
            points.append(QPointF(
                self._shape_cx + self._outer_radius * math.cos(a),
                self._shape_cy + self._outer_radius * math.sin(a),
            ))
        for i in range(steps, -1, -1):
            a = start + (end - start) * i / steps
            points.append(QPointF(
                self._shape_cx + self._inner_radius * math.cos(a),
                self._shape_cy + self._inner_radius * math.sin(a),
            ))
        return points

    def _shape_path(self) -> QPainterPath:
        rect = self.rect()
        if self._shape == "ring_sector" and self._outer_radius > 0:
            return _rounded_polygon(self._sector_points(), max(3.0, min(10.0, rect.width() / 40.0)))
        if self._shape == "center" and self._outer_radius > 0:
            path = QPainterPath()
            r = self._outer_radius
            path.addEllipse(QPointF(self._shape_cx, self._shape_cy), r, r)
            return path
        radius = max(1.0, min(RADIUS, rect.width() / 4.0, rect.height() / 4.0))
        path = QPainterPath()
        path.addRoundedRect(rect.adjusted(1, 1, -1, -1), radius, radius)
        return path

    def _update_mask(self) -> None:
        if self._shape not in ("ring_sector", "center"):
            self.clearMask()
            return
        if self.width() < 2 or self.height() < 2:
            return
        polygon = self._shape_path().toFillPolygon()
        self.setMask(QRegion(QPolygon([QPoint(round(p.x()), round(p.y())) for p in polygon])))

    def _content_rects(self) -> tuple[QRect, QRect]:
        """返回图标区与文字区；圆环内容沿扇形半径方向放置。"""
        rect = self.rect()
        if self._shape == "center" and self._outer_radius > 0:
            r = self._outer_radius
            icon_side = max(8, int(r * 1.05))
            icon = QRect(
                int(self._shape_cx - icon_side / 2),
                int(self._shape_cy - r * 0.58),
                icon_side, icon_side,
            )
            label_w = max(20, int(r * 1.65))
            label = QRect(
                int(self._shape_cx - label_w / 2),
                int(self._shape_cy + r * 0.36),
                label_w, min(LABEL_HEIGHT_PX, max(12, int(r * 0.28))),
            )
            return icon, label
        if self._shape == "ring_sector" and self._outer_radius > self._inner_radius:
            thickness = self._outer_radius - self._inner_radius
            mid_r = self._inner_radius + thickness * 0.52
            angular_width = max(12.0, self._span * mid_r)
            side = max(12, int(min(thickness * 0.48, angular_width * 0.48, self._px * 1.25)))
            ix = self._shape_cx + mid_r * math.cos(self._angle)
            iy = self._shape_cy + mid_r * math.sin(self._angle)
            icon = QRect(int(ix - side / 2), int(iy - side / 2), side, side)
            label_r = self._inner_radius + thickness * 0.70
            lx = self._shape_cx + label_r * math.cos(self._angle)
            ly = self._shape_cy + label_r * math.sin(self._angle)
            label_w = max(20, int(self._span * label_r * 0.50))
            label_h = min(LABEL_HEIGHT_PX, max(12, int(thickness * 0.24)))
            label = QRect(int(lx - label_w / 2), int(ly - label_h / 2), label_w, label_h)
            label = label.intersected(rect)
            return icon, label
        pad = max(1, min(ICON_PADDING_PX, min(rect.width(), rect.height()) // 8))
        label_h = min(LABEL_HEIGHT_PX, max(10, rect.height() // 3))
        icon = QRect(pad, pad, max(0, rect.width() - 2 * pad),
                     max(0, rect.height() - label_h - 2 * pad))
        label = QRect(pad, rect.height() - label_h - pad,
                      max(0, rect.width() - 2 * pad), label_h)
        return icon, label

    def paintEvent(self, ev) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        if rect.width() < 2 or rect.height() < 2:
            painter.end()
            return

        path = self._shape_path()
        alpha = 0 if self._background_style == "transparent" else int(255 * self._background_opacity / 100)
        if alpha > 0:
            base = QColor(self._background_color)
            base.setAlpha(alpha)
            if self._background_style == "glass":
                gradient = QLinearGradient(0, 0, 0, max(1, rect.height()))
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

        icon_area, label_rect = self._content_rects()
        bg = self._background_color
        luminance = (0.299 * bg.red() + 0.587 * bg.green() + 0.114 * bg.blue()) / 255.0
        text_color = QColor(32, 38, 48) if luminance > 0.62 else QColor(245, 247, 250)
        painter.save()
        # 背景和边框按形状绘制，但应用图标本身不再按路径裁剪，保证图标完整。
        if not self._pixmap.isNull() and icon_area.width() > 0 and icon_area.height() > 0:
            source = self._pixmap
            if self._rotation:
                source = source.transformed(
                    QTransform().rotate(self._rotation),
                    Qt.TransformationMode.SmoothTransformation,
                )
            target = source.scaled(
                icon_area.width(), icon_area.height(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            ix = icon_area.x() + (icon_area.width() - target.width()) // 2
            iy = icon_area.y() + (icon_area.height() - target.height()) // 2
            painter.drawPixmap(ix, iy, target)
        elif icon_area.width() > 0 and icon_area.height() > 0:
            painter.setPen(text_color)
            painter.drawText(icon_area, Qt.AlignmentFlag.AlignCenter, "?")

        metrics = QFontMetrics(painter.font())
        text = metrics.elidedText(self.label, Qt.TextElideMode.ElideRight, label_rect.width())
        painter.setPen(text_color)
        painter.drawText(
            label_rect,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        painter.restore()
        painter.end()
