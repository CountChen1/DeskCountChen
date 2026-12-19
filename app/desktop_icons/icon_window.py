"""单个桌面分类图标窗口（紧包围盒 QWidget）。

- 窗口矩形 = 图标 + 文字 + 内边距，矩形外没有窗口 → 完全穿透桌面；
- 无边框 / Tool / WA_ShowWithoutActivating / WS_EX_NOACTIVATE（由 desktop_host 设置）
  → 不抢焦点、不进任务栏与 Alt+Tab；
- 仅自由布局可拖动（阈值 4px）；拖动实时位置由 overlay 的回调经 Win32 落位，
  松手发 ``drag_finished`` 由 overlay 持久化；
- 图标复用 ``IconCache.category_pixmap`` / ``default_icon``，与面板视觉一致。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFontMetrics, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QWidget

from app.config import DRAG_THRESHOLD_PX, LABEL_MAX_CHARS
from app.desktop_icons.layout import ICON_PADDING_PX, LABEL_HEIGHT_PX, icon_size

logger = logging.getLogger(__name__)

DRAG_THRESHOLD = DRAG_THRESHOLD_PX  # 硬性 4px（与全局配置常量一致，不另立魔法数）
BACKGROUND_COLOR = QColor(248, 249, 251, 210)
BORDER_COLOR = QColor(255, 255, 255, 120)
TEXT_COLOR = QColor(38, 42, 48)
RADIUS = 10.0


class IconWindow(QWidget):
    """一个分类的外层图标窗口（自身不知道布局与桌面层，只发信号）。"""

    pressed = Signal(str)
    clicked = Signal(str)
    context_menu_requested = Signal(str, QPoint)
    drag_finished = Signal(str, int, int)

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
        # 嵌入桌面宿主后几何走 Win32；未嵌入（离屏测试 / L2 降级）走 Qt
        self._use_qt_geometry = True

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(False)
        self.setToolTip(self.label)
        self.resize(self._w, self._h)

        self._cat_signature = self._signature(cat)
        self.set_icon(self._load_pixmap(cat, icon_cache))

    # -- 内容 ---------------------------------------------------------------

    @staticmethod
    def _signature(cat) -> tuple[str, str]:
        """分类身份签名（label / image 变化才需要重建图标文本与 pixmap）。"""
        return (
            str(getattr(cat, "label", "") or getattr(cat, "dir", "") or ""),
            str(getattr(cat, "image", "") or ""),
        )

    def refresh_category(self, cat, icon_cache, px: int) -> None:
        """分类重命名 / 换图标后刷新内容（无变化则零开销）。"""
        signature = self._signature(cat)
        if signature == self._cat_signature:
            return
        self._cat_signature = signature
        self.label = signature[0][:LABEL_MAX_CHARS]
        self.setToolTip(self.label)
        self.set_icon(self._load_pixmap(cat, icon_cache))
        self.update()


    def _load_pixmap(self, cat, icon_cache) -> QPixmap:
        """取分类图标；失败回退默认图标，再失败返回空图（paintEvent 画占位）。"""
        try:
            pixmap = icon_cache.category_pixmap(cat, self._px)
            if isinstance(pixmap, QPixmap) and not pixmap.isNull():
                return pixmap
        except Exception as exc:  # noqa: BLE001 - 图标源异常不能拖垮图标层
            logger.warning("分类图标加载失败 cat=%s: %s", self.cat_id, exc)
        try:
            pixmap = icon_cache.default_icon(self._px)
            if isinstance(pixmap, QPixmap) and not pixmap.isNull():
                return pixmap
        except Exception as exc:  # noqa: BLE001
            logger.warning("默认图标加载失败: %s", exc)
        return QPixmap()

    def set_icon(self, pixmap: QPixmap) -> None:
        """替换图标（缩放保持比例，不放大模糊图）。"""
        if isinstance(pixmap, QPixmap) and not pixmap.isNull():
            self._pixmap = pixmap
        else:
            self._pixmap = QPixmap()
        self.update()

    def set_placement(self, gx: int, gy: int, w: int, h: int) -> None:
        """记录全局逻辑落位；未嵌入桌面时用 Qt setGeometry，嵌入后只记坐标。"""
        self._base_gx, self._base_gy = int(gx), int(gy)
        self._last_gx, self._last_gy = int(gx), int(gy)
        self._w, self._h = max(1, int(w)), max(1, int(h))
        if self._use_qt_geometry:
            self.setGeometry(QRect(self._base_gx, self._base_gy, self._w, self._h))

    def set_use_qt_geometry(self, enabled: bool) -> None:
        """设置几何更新方式（嵌入桌面后必须关掉 Qt move）。"""
        self._use_qt_geometry = bool(enabled)

    def set_move_callback(self, callback) -> None:
        """设置拖动实时落位回调 ``(cat_id, gx, gy) -> None``（由 overlay 提供）。"""
        self._move_callback = callback

    def set_draggable(self, enabled: bool) -> None:
        """仅自由布局为 True；整组布局拖拽不产生换序（D6）。"""
        self._draggable = bool(enabled)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(self._w, self._h)

    # -- 鼠标 ---------------------------------------------------------------

    @staticmethod
    def _mouse_pos(ev) -> QPoint:
        """Qt6 ``position()`` / Qt5 ``pos()`` 兼容取值。"""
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

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self._dragging = False
            self._press_global = self._mouse_global(ev)
            self.pressed.emit(self.cat_id)
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        if not self._pressed or not self._draggable:
            ev.accept()
            return
        now = self._mouse_global(ev)
        dx, dy = now.x() - self._press_global.x(), now.y() - self._press_global.y()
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
            if self._dragging:
                self.drag_finished.emit(self.cat_id, self._last_gx, self._last_gy)
                # 落点成为下一次拖动的基准，避免下次拖动跳回旧位置
                self._base_gx, self._base_gy = self._last_gx, self._last_gy
            else:
                self.clicked.emit(self.cat_id)
            self._pressed = False
            self._dragging = False
        ev.accept()

    def contextMenuEvent(self, ev) -> None:  # noqa: N802
        pos = self._mouse_global(ev) if hasattr(ev, "globalPosition") else QCursor.pos()
        self.context_menu_requested.emit(self.cat_id, pos)
        ev.accept()

    # -- 绘制 ---------------------------------------------------------------

    def paintEvent(self, ev) -> None:  # noqa: N802
        """按**实际窗口矩形**绘制，支持整组布局超屏时等比缩小后的 placement。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        if rect.width() < 2 or rect.height() < 2:
            painter.end()
            return

        radius = max(1.0, min(RADIUS, rect.width() / 4.0, rect.height() / 4.0))
        path = QPainterPath()
        path.addRoundedRect(rect.adjusted(1, 1, -1, -1), radius, radius)
        painter.fillPath(path, BACKGROUND_COLOR)
        painter.setPen(BORDER_COLOR)
        painter.drawPath(path)

        # 可用区随实际尺寸收缩；文字区与内边距保留，tooltip 仍是完整分类名
        pad = max(1, min(ICON_PADDING_PX, min(rect.width(), rect.height()) // 8))
        label_h = min(LABEL_HEIGHT_PX, max(10, rect.height() // 3))
        icon_area = QRect(
            pad, pad,
            max(0, rect.width() - 2 * pad),
            max(0, rect.height() - label_h - 2 * pad),
        )
        if not self._pixmap.isNull() and icon_area.width() > 0 and icon_area.height() > 0:
            target = self._pixmap.scaled(
                icon_area.width(), icon_area.height(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            ix = icon_area.x() + (icon_area.width() - target.width()) // 2
            iy = icon_area.y() + (icon_area.height() - target.height()) // 2
            painter.drawPixmap(ix, iy, target)
        elif icon_area.width() > 0 and icon_area.height() > 0:
            painter.setPen(QColor(160, 164, 170))
            painter.drawText(icon_area, Qt.AlignmentFlag.AlignCenter, "?")

        label_rect = QRect(
            pad, rect.height() - label_h - pad,
            max(0, rect.width() - 2 * pad), label_h,
        )
        metrics = QFontMetrics(painter.font())
        text = metrics.elidedText(self.label, Qt.TextElideMode.ElideRight, label_rect.width())
        painter.setPen(TEXT_COLOR)
        painter.drawText(
            label_rect,
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        painter.end()
