"""圆环布局的单一宿主窗口。

旧实现为每个扇形创建一个窗口；扇形包围盒天然重叠，嵌入 WorkerW 后矩形窗口
会互相遮挡，透明角也无法可靠合成。这里把整环画在一个窗口里，只按扇形做
命中测试与 mask，既保证所有图标完整显示，也让透明间隔真正点击穿透。

圆环拖动采用"槽位换位"语义：拖到另一个图标上方时两者位置互换；拖到中心
图标上时与中心角色互换（原中心图标变成扇形）。绝不写单图标偏移——偏移会让
扇形飞出窗口，正是旧版"图标消失"的根因之一。

旋转 / 缩放（未锁定时）：
- Ctrl + 拖动：图标单元**连同边框**一起绕单元中心旋转（用户明确要求边框
  跟着转），角度持久化到槽位；
- 鼠标贴到扇形外弧 / 中心圆外缘 → 光标变缩放箭头、边框加亮；拖动改变该
  图标的尺寸（32–128 px），缩放期间弹出醒目提示"长按 Ctrl 拖动可旋转"。
"""

from __future__ import annotations

import logging
import math
from typing import Any, Callable, Iterable

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QPolygon,
    QRegion,
    QTransform,
)
from PySide6.QtWidgets import QWidget

from app.config import DRAG_THRESHOLD_PX, LABEL_MAX_CHARS
from app.desktop_icons.painting import centered_pixmap, refresh
from app.win32.input_watch import control_key_down
from app.desktop_icons.icon_window import (
    DEFAULT_BACKGROUND_COLOR,
    ROTATION_HINT,
    _rounded_polygon,
    resize_hint_text,
)
from app.desktop_icons.layout import (
    BORDER_WIDTH_PX,
    HOVER_BORDER_WIDTH_PX,
    MAX_ICON_PX,
    MIN_ICON_PX,
    RING_CENTER_GAP,
    RING_SCALE_MAX,
    RING_SCALE_MIN,
    TRANSPARENT_BORDER_ALPHA,
    PlacedIcon,
    ring_cell_scale,
)
from app.win32.desktop_host import DesktopHost

logger = logging.getLogger(__name__)

# 缩放感应带宽度（逻辑像素）：贴着扇形外弧 / 中心圆外缘的内侧一圈。
# 太宽会让"点图标打开面板"被误判成缩放，太窄用户又找不到。
RING_RESIZE_BAND_PX = 10
# 窗口区域外扩（设备像素）：QRegion 是整像素硬边，斜边量化会啃掉内缩描边，
# 外扩这几像素只为保住那条线。
REGION_DILATE_PX = 2
# 图标本体的判定内缩量：图标越大，边框越窄，"按住 Ctrl 拖边框缩放整环"越难点中。
# 把图标判定往内收这一圈，边框区就有稳定的可点面积（图标本身照常绘制、照常拖动）。
RING_CONTENT_HIT_SHRINK_PX = 6
# 旋转手势的角度参考点半径小于此值时不采样起始角（鼠标几乎按在圆心上时
# 角度极不稳定，等移出这个范围再取起始角）。
ROTATE_DEAD_ZONE_PX = 12.0
# 扇形文字的排列方式：|cos(角度)| ≥ 此值说明该扇形在"正左 / 正右"，文字从上到下竖排；
# 其余扇形（顶部、左上、右上、左下、右下）一律从左到右横排。
RING_VERTICAL_LABEL_COS = 0.90


def _dilate(region: QRegion, px: int) -> QRegion:
    """把窗口区域整体外扩 px 像素（QRegion 没有 dilate，用四个方向的并集凑）。"""
    if px <= 0 or region.isEmpty():
        return region
    grown = QRegion(region)
    for dx, dy in ((px, 0), (-px, 0), (0, px), (0, -px)):
        grown = grown.united(region.translated(dx, dy))
    return grown


def ring_label_is_vertical(angle: float) -> bool:
    """该角度（弧度）所在扇形的文字是否从上到下竖排。

    圆环 7 格时扇形角度为 ``-90° + 51.43°·k``，只有落在"正左 / 正右"附近
    （``cos`` 接近 ±1）的两块用竖排，其余五块一律横排。
    """
    return abs(math.cos(float(angle))) >= RING_VERTICAL_LABEL_COS


def _sector_polygon(cx: float, cy: float, inner: float, outer: float,
                    angle: float, span: float, steps: int = 24) -> list[QPointF]:
    """环形扇形采样点：外弧正向 + 内弧反向（未圆角）。"""
    start, end = angle - span / 2.0, angle + span / 2.0
    points: list[QPointF] = []
    for i in range(steps + 1):
        a = start + (end - start) * i / steps
        points.append(QPointF(cx + outer * math.cos(a), cy + outer * math.sin(a)))
    for i in range(steps, -1, -1):
        a = start + (end - start) * i / steps
        points.append(QPointF(cx + inner * math.cos(a), cy + inner * math.sin(a)))
    return points


class RingHoverTip(QWidget):
    """圆环悬停分类名：独立置顶、不吃鼠标的提示窗。

    第 9 批：原来把文字画在圆环窗口内部，而圆环的窗口区域只覆盖扇形，文字一出
    图标边框就被裁掉（用户："只显示在图标边框内，要悬浮在图标层的上方"）。改成
    独立的 ToolTip 顶层窗口，整块浮在图标层之上，跟图标边框没有任何裁剪关系。
    """

    PAD_X = 7
    PAD_Y = 4

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._text = ""
        self._font = QFont(self.font())
        self._font.setPixelSize(12)
        self.setFont(self._font)

    def show_text(self, text: str, below: QPoint, above: QPoint) -> None:
        """贴在被悬停图标下方显示；下面顶到屏幕底时改到图标上方。"""
        self._text = str(text)
        metrics = QFontMetrics(self._font)
        width = metrics.horizontalAdvance(self._text) + 2 * self.PAD_X
        height = metrics.height() + 2 * self.PAD_Y
        screen = QGuiApplication.screenAt(below) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        x = below.x() - width // 2
        y = below.y() + 5
        if y + height > area.bottom() - 2:
            y = above.y() - height - 5
        x = max(area.left() + 2, min(x, area.right() - width - 2))
        y = max(area.top() + 2, min(y, area.bottom() - height - 2))
        self.resize(max(1, width), max(1, height))
        self.move(x, y)
        self.show()
        self.raise_()
        self.update()

    def hide_tip(self) -> None:
        if self.isVisible():
            self.hide()

    def paintEvent(self, ev) -> None:  # noqa: N802
        base, text_color, border = RingWindow._hover_tip_colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(base)
        painter.drawRoundedRect(rect, 3.0, 3.0)
        painter.setFont(self._font)
        painter.setPen(text_color)
        painter.drawText(self.rect(),
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                         self._text)
        painter.end()


class RingWindow(QWidget):
    """整环一个窗口；内部扇形独立命中、拖动、缩放与旋转。"""

    pressed = Signal(str)
    clicked = Signal(str)
    context_menu_requested = Signal(str, QPoint)
    drag_finished = Signal(str, int, int)
    # 圆环专用：拖放 (被拖分类, 目标分类 / 空位槽号 or None, 全局落点)；None 表示取消。
    ring_drop = Signal(str, object, QPoint)
    resize_finished = Signal(str, int)
    rotate_finished = Signal(str, float)
    # 整环缩放（Ctrl + 拖动）：预览值 / 落定值（缩放系数）
    ring_scale_previewed = Signal(float)
    ring_scale_finished = Signal(float)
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
        self._label_colors: dict[str, str] = {}
        # 边框描边颜色（自定义色）；缺省 = 自动
        self._border_colors: dict[str, str] = {}
        self._borderless: dict[str, bool] = {}
        # 图标本身的不透明度（0–100）；缺省 = 100
        self._icon_opacities: dict[str, int] = {}
        # 空位（虚线引导 + 可拖入）：[{index, angle, span, inner, outer, cx, cy}]（全局坐标）
        self._vacancies: list[dict] = []
        self._origin = QPoint(0, 0)
        self._draggable = False
        self._drag_cat: str | None = None
        self._drag_press = QPoint(0, 0)
        self._drag_delta = QPoint(0, 0)
        self._dragging = False
        self._mode = "none"  # none / drag / resize / rotate / ring_scale
        self._rotate_start_angle: float | None = None
        self._rotate_start_rotation = 0.0
        self._resize_start_px = 0
        self._resize_start_radius = 0.0
        self._ring_scale = 1.0
        self._ring_scale_start = 1.0
        self._ring_scale_anchor = 0.0
        # Ctrl 整环缩放的实时预览比例（1.0 = 当前落位；绘制时以环心为中心整体缩放）
        self._preview_ratio = 1.0
        # 圆心是空位（用户把中心图标拖走了）：落点 / 虚线引导都要认这块区域
        self._center_empty = False
        self._hover_cat: str | None = None
        self._hover_resize = False
        # 悬停分类名的独立置顶提示窗（浮在图标层之上，不受窗口区域裁剪）
        self._hover_tip = RingHoverTip(self)
        self._background_style = "glass"
        self._background_color = QColor(DEFAULT_BACKGROUND_COLOR)
        self._background_opacity = 55
        self._use_qt_geometry = True
        self._mask_disabled = False
        # 整环窗口铺满整个桌面（用户要求）：窗口只按窗口大小裁切，铺满后拖动 /
        # 实时缩放时图标不会在窗口边缘被"切掉"。
        self._full_canvas = False
        self._ring_inner = 0.0
        # 嵌入桌面后由 overlay 注入（见 painting.py）：Qt 拒绝绘制时先恢复 exposed
        self._expose_recovery: Callable[[], None] | None = None

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self._reload_pixmaps()

    # -- 刷新 / exposed 自愈 ---------------------------------------------------

    def _refresh(self) -> None:
        """同步重绘（带自愈）。

        嵌入 WorkerW 的半透明窗口在 Qt 看来并未 exposed，裸调 ``repaint()`` 连
        paintEvent 都不进——这是"配置写进去了、画面不变 / 拖动后图标消失"的
        统一根因（真机矩阵探针 tests/probe_embed_matrix.py）。每次刷新先自检，
        必要时由 overlay 恢复 exposed 再重绘。
        """
        refresh(self, self._expose_recovery)

    def set_expose_recovery(self, callback: Callable[[], None] | None) -> None:
        """注入 exposed 恢复动作（hide → show → 重新落位）。"""
        self._expose_recovery = callback

    def interacting(self) -> bool:
        """是否有进行中的鼠标交互（看门狗等后台任务此时不得动窗口）。"""
        return self._drag_cat is not None

    def _set_mask_enabled(self, enabled: bool) -> None:
        """交互期间临时解除窗口 mask，结束后恢复扇形间隙的点击穿透。

        ``setMask`` 是窗口级裁剪：拖动 / 缩放 / 旋转时绘制内容一旦移出扇形并集
        就会被系统裁掉（表现为"图标消失"）。交互期间清 mask 解决这个问题，
        交互结束由 ``_rebuild_paths`` 恢复精确命中形状。
        """
        if not enabled:
            if not self._mask_disabled:
                self.clearMask()
                self._mask_disabled = True
                self._clear_native_region()
        elif self._mask_disabled:
            self._mask_disabled = False
            self._rebuild_paths()

    # -- 图标源 ---------------------------------------------------------------

    def _reload_pixmaps(self) -> None:
        self._pixmaps.clear()
        # 圆环的 icon_rect 上限是 px*1.25，再乘屏幕缩放才是上屏需要的真实像素；
        # 少要了就只能放大，圆环里的图标会发糊。
        try:
            scale = max(1.0, float(self.devicePixelRatioF() or 1.0))
        except Exception:  # noqa: BLE001
            scale = 1.0
        want = int(round(self._px * 1.25 * scale))
        for cat in self._categories:
            cat_id = str(getattr(cat, "id", ""))
            pixmap = QPixmap()
            try:
                candidate = self._icon_cache.category_pixmap(cat, want)
                if isinstance(candidate, QPixmap) and not candidate.isNull():
                    pixmap = candidate
            except Exception as exc:  # noqa: BLE001
                logger.warning("圆环分类图标加载失败 cat=%s: %s", cat_id, exc)
            if pixmap.isNull():
                try:
                    candidate = self._icon_cache.default_icon(want)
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

    # -- 外观 -----------------------------------------------------------------

    def _style_of(self, placed: PlacedIcon) -> tuple[int, float]:
        """该分类的 ``(size_px, rotation)``；未个性化时用布局透传的槽位值。"""
        style = self._styles.get(placed.cat_id)
        if style is not None:
            return int(style[0] or 0), float(style[1] or 0.0) % 360.0
        return int(placed.size_px or 0), float(placed.rotation or 0.0) % 360.0

    def set_styles(self, styles: dict[str, tuple[int, float]]) -> None:
        """每个分类的 ``(size_px, rotation)``。旋转会改变边框路径 → 同步 mask 与命中。"""
        self._styles = dict(styles)
        if self._mask_disabled:
            self._refresh_paths_only()
        else:
            self._rebuild_paths()
        self._refresh()

    def set_background(self, style: str, color: QColor | str, opacity: int) -> None:
        self._background_style = "transparent" if str(style) == "transparent" else "glass"
        self._background_color = QColor(color) if isinstance(color, QColor) else QColor(str(color))
        if not self._background_color.isValid():
            self._background_color = QColor(DEFAULT_BACKGROUND_COLOR)
        self._background_opacity = max(0, min(100, int(opacity)))
        if self._background_style == "transparent":
            self._background_opacity = 0
        # 背景设置属于即时反馈，必须同步重绘；带自愈（见 _refresh）。
        self._refresh()

    def set_label_colors(self, colors: dict[str, str]) -> None:
        """每个分类的图标下方文字颜色；空串 / 缺省 = 自动（按背景亮度取深 / 浅）。"""
        self._label_colors = {
            str(cid): str(value).strip()
            for cid, value in (colors or {}).items()
            if value
        }
        self._refresh()

    def set_border_colors(self, colors: dict[str, str]) -> None:
        """每个分类的边框描边颜色；空串 / 缺省 = 自动（玻璃白 / 跟随背景色）。"""
        self._border_colors = {
            str(cid): str(value).strip()
            for cid, value in (colors or {}).items()
            if value
        }
        self._refresh()

    def set_borderless(self, flags: dict[str, bool]) -> None:
        """每个分类是否无边框模式（彻底不描边，背景照常）。"""
        self._borderless = {
            str(cid): bool(value)
            for cid, value in (flags or {}).items()
            if value
        }
        self._refresh()

    def clear_hover(self) -> None:
        """清掉"鼠标贴在边框上"的高亮状态（弹设置浮窗时调用，防高亮卡住）。"""
        if self._hover_cat is not None or self._hover_resize:
            self._hover_cat, self._hover_resize = None, False
            self._refresh()

    def set_icon_opacities(self, opacities: dict[str, int]) -> None:
        """每个分类图标本身的不透明度（0–100）；缺省 = 100。"""
        clean: dict[str, int] = {}
        for cid, value in (opacities or {}).items():
            try:
                clean[str(cid)] = max(0, min(100, int(value)))
            except (TypeError, ValueError):
                continue
        self._icon_opacities = clean
        self._refresh()

    def _icon_opacity_of(self, cat_id: str) -> int:
        return max(0, min(100, int(self._icon_opacities.get(str(cat_id), 100))))

    def set_ring_scale(self, scale: float) -> None:
        """记录当前整环大小系数（Ctrl + 拖动的起点值）。"""
        try:
            self._ring_scale = max(RING_SCALE_MIN, min(RING_SCALE_MAX, float(scale)))
        except (TypeError, ValueError):
            self._ring_scale = 1.0

    def set_vacancies(self, vacancies: list[dict]) -> None:
        """空位几何（全局逻辑坐标）：拖动时画虚线引导，也可作为落点。"""
        self._vacancies = list(vacancies or [])
        self._refresh()

    def set_center_empty(self, empty: bool) -> None:
        """圆心是否为"空位"（用户把中心图标拖走了）：空位也能当落点。"""
        self._center_empty = bool(empty)
        self._refresh()

    def _ring_center_point(self) -> QPointF:
        """环心在窗口坐标系中的位置（取任一单元反推，不依赖中心图标存在）。"""
        for placed in self._placements:
            return self._shape_center(placed)
        return QPointF(self.width() / 2.0, self.height() / 2.0)

    def _center_hole_radius(self) -> float:
        """中心空位的半径：扇形内缘再往里留一个间隙。"""
        inner = float(self._ring_inner or 0.0)
        return max(8.0, inner - RING_CENTER_GAP)

    def _center_hit(self, pos: QPoint) -> bool:
        """落点是否在中心空位里（圆心为空时，扇形可以拖进圆心）。"""
        if not self._center_empty:
            return False
        if any(p.is_center for p in self._placements):
            return False
        center = self._ring_center_point()
        return math.hypot(pos.x() - center.x(), pos.y() - center.y()) <= self._center_hole_radius()

    def set_draggable(self, enabled: bool) -> None:
        self._draggable = bool(enabled)
        if not self._draggable:
            self._drag_cat = None
            self._dragging = False
            self._drag_delta = QPoint(0, 0)
            self._mode = "none"
            self._hover_resize = False
        self._refresh()


    def set_use_qt_geometry(self, enabled: bool) -> None:
        self._use_qt_geometry = bool(enabled)

    def set_full_canvas(self, enabled: bool) -> None:
        """整环窗口是否铺满整个桌面（默认开）。

        窗口过小时，拖动 / Ctrl 实时缩放画出去的部分会被窗口边界裁掉——表现
        是"拖动或缩放时图标缺一块、松手又好了"。铺满桌面后不存在这个边界；
        平时靠窗口 mask 维持扇形间隙的点击穿透，交互期间临时解除 mask。
        """
        self._full_canvas = bool(enabled)

    def _desktop_canvas_rect(self) -> QRect:
        """整屏矩形（逻辑坐标，多屏取并集）。"""
        rect = QRect()
        for screen in QGuiApplication.screens():
            rect = screen.geometry() if rect.isNull() else rect.united(screen.geometry())
        if rect.isNull() or rect.width() <= 0 or rect.height() <= 0:
            rect = QRect(0, 0, max(1, self.width()), max(1, self.height()))
        return rect


    # -- 几何 -----------------------------------------------------------------

    def _shape_center(self, placed: PlacedIcon) -> QPointF:
        """环心在窗口坐标系中的位置。"""
        return QPointF(
            placed.shape_cx + placed.x - self._origin.x(),
            placed.shape_cy + placed.y - self._origin.y(),
        )

    def _cell_rotation(self, placed: PlacedIcon) -> float:
        return self._style_of(placed)[1]

    def _cell_scale(self, placed: PlacedIcon) -> float:
        """单元整体缩放系数。只有中心圆整体缩放（图标 + 圆形边框一起变大变小），
        扇形单元形状恒定，绝不缩放。"""
        if placed.shape != "center" or placed.outer_radius <= 0:
            return 1.0
        style_px = self._style_of(placed)[0]
        if not (MIN_ICON_PX <= style_px <= MAX_ICON_PX):
            return 1.0
        scale = style_px / float(max(16, self._px))
        # 中心圆放大不得压到扇形内缘（留一个 RING_CENTER_GAP 的间隙）
        limit = 1.5
        inner = float(self._ring_inner or 0.0)
        if inner > 12.0:
            limit = max(0.5, (inner - RING_CENTER_GAP) / placed.outer_radius)
        return max(0.5, min(scale, limit))

    def _cell_center(self, placed: PlacedIcon) -> QPointF:
        """旋转 / 缩放枢轴：扇形取图标中心（中半径 × 中角），中心圆取圆心。"""
        center = self._shape_center(placed)
        if placed.shape == "ring_sector" and placed.outer_radius > placed.inner_radius:
            mid_r = placed.inner_radius + (placed.outer_radius - placed.inner_radius) * 0.5
            return QPointF(
                center.x() + mid_r * math.cos(placed.angle),
                center.y() + mid_r * math.sin(placed.angle),
            )
        return center

    def _cell_transform(self, placed: PlacedIcon, offset: QPoint = QPoint()) -> QTransform:
        """单元内容的绘制变换：平移拖动偏移 + 绕单元中心旋转 / 缩放。

        边框路径（mask / 命中 / 绘制共用）与图标、文字全部经过同一变换，
        整体作为刚体运动——用户要求"旋转带着边框一起"。
        """
        transform = QTransform()
        if not offset.isNull():
            transform.translate(offset.x(), offset.y())
        if placed.shape != "center":
            # 扇形：只跟随拖动平移，绝不缩放 / 旋转——形状必须永远不变
            return transform
        scale = self._cell_scale(placed)
        rotation = self._cell_rotation(placed)
        if scale != 1.0 or rotation:
            pivot = self._cell_center(placed)
            transform.translate(pivot.x(), pivot.y())
            if rotation:
                transform.rotate(rotation)
            if scale != 1.0:
                transform.scale(scale, scale)
            transform.translate(-pivot.x(), -pivot.y())
        return transform

    def _sector_radii(self, placed: PlacedIcon) -> tuple[float, float]:
        """该扇形的 ``(内半径, 外半径)``：形状恒定，不随单个图标的尺寸变化。

        用户要求"扇形的形状永远不变"：单图标尺寸只缩放扇形里的图标内容，
        环的形状只能通过 Ctrl 整环等比缩放来改变。
        """
        outer = float(placed.outer_radius)
        inner = float(placed.inner_radius)
        if placed.shape != "ring_sector" or outer <= 0:
            return inner, outer
        return max(1.0, min(outer - 1.0, inner)), outer

    def _local_path(self, placed: PlacedIcon, inset: float = 0.0) -> QPainterPath:
        """图标单元的边框路径（含旋转）：mask、命中与绘制共用同一几何。

        ``inset`` 只给描边用：路径向内缩，线宽才不会被遮罩 / 窗口边界切掉一半。
        """
        cx, cy = self._shape_center(placed).x(), self._shape_center(placed).y()
        inner, outer = self._sector_radii(placed)
        if inset > 0:
            if placed.shape == "center":
                pass
            elif outer - inset > inner + inset + 1.0:
                inner, outer = inner + inset, outer - inset
            else:
                inset = 0.0
        if placed.shape == "center" and placed.outer_radius > 0:
            path = QPainterPath()
            r = max(0.5, placed.outer_radius - inset)
            path.addEllipse(QPointF(cx, cy), r, r)
        elif placed.shape == "ring_sector" and outer > inner:
            points = _sector_polygon(
                cx, cy, inner, outer, placed.angle, placed.span
            )
            radius = max(3.0, min(10.0, min(outer - inner, placed.span * inner) / 12.0))
            path = _rounded_polygon(points, radius)
        else:
            path = QPainterPath()
            box = QRect(0, 0, placed.w, placed.h).translated(
                placed.x - self._origin.x(), placed.y - self._origin.y()
            )
            if inset > 0 and box.width() > 2 * inset and box.height() > 2 * inset:
                box = box.adjusted(inset, inset, -inset, -inset)
            path.addRoundedRect(box, 10, 10)
        return self._cell_transform(placed).map(path)

    def _vacancy_path(self, vacancy: dict) -> QPainterPath:
        """空位扇形路径（窗口坐标，未圆角）：拖动时画虚线引导。"""
        cx = float(vacancy.get("cx", 0)) - self._origin.x()
        cy = float(vacancy.get("cy", 0)) - self._origin.y()
        points = _sector_polygon(
            cx, cy, float(vacancy.get("inner", 0)), float(vacancy.get("outer", 0)),
            float(vacancy.get("angle", 0.0)), float(vacancy.get("span", 0.0)),
        )
        path = QPainterPath()
        if points:
            path.moveTo(points[0])
            for point in points[1:]:
                path.lineTo(point)
            path.closeSubpath()
        return path

    def _vacancy_at(self, pos: QPoint) -> int | None:
        """落点落在哪个空位里（按角度 + 半径判断，返回槽位 index）。"""
        for vacancy in self._vacancies:
            cx = float(vacancy.get("cx", 0)) - self._origin.x()
            cy = float(vacancy.get("cy", 0)) - self._origin.y()
            dx, dy = pos.x() - cx, pos.y() - cy
            radius = math.hypot(dx, dy)
            inner = float(vacancy.get("inner", 0))
            outer = float(vacancy.get("outer", 0))
            if not (inner - 10 <= radius <= outer + 10):
                continue
            delta = (math.atan2(dy, dx) - float(vacancy.get("angle", 0.0)) + math.pi) % (2 * math.pi) - math.pi
            if abs(delta) <= float(vacancy.get("span", 0.0)) / 2.0 + 0.12:
                return int(vacancy.get("index", -1))
        return None

    def _nearest_vacancy(self, pos: QPoint) -> int | None:
        """落点擦着空位边缘时按角度取最近的那个空位。

        用户反馈"很难把图标拖进空位"：扇形之间有间隙、空位判定又严格，鼠标
        稍微偏一点就落空。这里用宽容的第二道判定兜底。
        """
        best: int | None = None
        best_delta: float | None = None
        for vacancy in self._vacancies:
            cx = float(vacancy.get("cx", 0)) - self._origin.x()
            cy = float(vacancy.get("cy", 0)) - self._origin.y()
            dx, dy = pos.x() - cx, pos.y() - cy
            radius = math.hypot(dx, dy)
            inner = float(vacancy.get("inner", 0))
            outer = float(vacancy.get("outer", 0))
            if not (inner - 24 <= radius <= outer + 24):
                continue
            delta = abs(
                (math.atan2(dy, dx) - float(vacancy.get("angle", 0.0)) + math.pi)
                % (2 * math.pi)
                - math.pi
            )
            if best_delta is None or delta < best_delta:
                best, best_delta = int(vacancy.get("index", -1)), delta
        return best


    def _region_from_paths(self, scale: float = 1.0) -> QRegion:
        region = QRegion()
        for path in self._paths.values():
            polygon = path.toFillPolygon()
            region = region.united(QRegion(QPolygon(
                [QPoint(round(p.x() * scale), round(p.y() * scale)) for p in polygon]
            )))
        # 第 9 批：悬停分类名已经搬到独立的置顶提示窗里绘制，窗口区域只保留扇形
        # 并集（不再是"并进药丸矩形"，那样文字始终困在图标框里、被边缘裁断）。
        # 第 19 批：QRegion 是按整像素量化的硬边（无抗锯齿），斜向边界的量化误差
        # 会啃进内缩描边——现场表现就是"同一圈边框，竖直边是亮线、斜边淡成虚线"。
        # 这里把区域整体外扩 2 个设备像素，只为了不切描边；多出来的 2px 点击穿透
        # 差异不可感知（原先扇形间隙本来就是整片穿透）。
        return _dilate(region, REGION_DILATE_PX)

    def _rebuild_paths(self) -> None:
        """重算全部边框路径并同步窗口区域（扇形间隙点击穿透）。"""
        self._paths = {p.cat_id: self._local_path(p) for p in self._placements}
        region = self._region_from_paths()
        self.setMask(region)
        self._mask_disabled = False
        self.sync_native_region()

    def _clear_native_region(self) -> None:
        """临时解除原生窗口区域：交互期间绘制内容不能被区域裁掉。"""
        if not self._full_canvas:
            return
        try:
            hwnd = int(self.winId() or 0)
        except Exception:  # noqa: BLE001
            hwnd = 0
        if hwnd:
            DesktopHost.clear_window_region(hwnd)

    def sync_native_region(self) -> None:
        """把扇形并集区域写进原生窗口。

        圆环窗口现在铺满整个桌面。Qt 的 ``setMask`` 在窗口被塞进 WorkerW 之后
        不生效（真机 GetWindowRgn=0），不自己补一刀的话整屏窗口会把桌面点击
        全吃掉：桌面图标点不动、右键也没反应。
        """
        if not self._full_canvas or self._mask_disabled:
            return
        hwnd = 0
        try:
            hwnd = int(self.winId() or 0)
        except Exception:  # noqa: BLE001
            hwnd = 0
        if not hwnd:
            return
        try:
            scale = float(self.devicePixelRatioF() or 1.0)
        except Exception:  # noqa: BLE001
            scale = 1.0
        region = self._region_from_paths(scale)
        if region.isEmpty():
            return
        try:
            hrgn = int(region.toHRGN() or 0)
        except Exception:  # noqa: BLE001
            hrgn = 0
        if hrgn:
            DesktopHost.apply_window_rgn(hwnd, hrgn)

    def _refresh_paths_only(self) -> None:
        """只重算边框路径（旋转时边框实时跟着转），不动窗口 mask。

        交互期间 mask 处于解除状态（``_set_mask_enabled(False)``）；直接调
        ``_rebuild_paths`` 会把 mask 设回去，拖动 / 旋转中的绘制会被裁切。
        """
        self._paths = {p.cat_id: self._local_path(p) for p in self._placements}

    def set_placements(self, placements: list[PlacedIcon]) -> None:
        """整环统一重排；窗口 bounds 取所有单元包围盒的并集（或整屏，见 set_full_canvas）。"""
        self._placements = list(placements)
        if not self._placements:
            self.hide()
            return
        left = min(p.x for p in self._placements)
        top = min(p.y for p in self._placements)
        right = max(p.x + p.w for p in self._placements)
        bottom = max(p.y + p.h for p in self._placements)
        inners = [p.inner_radius for p in self._placements if p.shape == "ring_sector"]
        self._ring_inner = max(inners) if inners else 0.0
        if self._full_canvas:
            canvas = self._desktop_canvas_rect()
            self._origin = QPoint(canvas.x(), canvas.y())
            self.resize(max(1, canvas.width()), max(1, canvas.height()))
        else:
            self._origin = QPoint(left, top)
            self.resize(max(1, right - left), max(1, bottom - top))
        if self._use_qt_geometry:
            self.move(self._origin)
        self._rebuild_paths()
        self._refresh()
        # 落位变了，悬停提示的位置也要跟着走（或跟随消失）
        if self._hover_cat:
            self._update_hover_tip()


    def _content_rects(self, placed: PlacedIcon) -> tuple[QRect, QRect]:
        """图标区与文字区（未旋转的窗口坐标；绘制时再套用单元变换）。

        图标大小 / 文字大小都不做任何"自适应"收口：菜单选多大就画多大，
        超出扇形或中心圆的部分由 ``_content_clip_path`` 裁剪隐藏。
        """
        center = self._shape_center(placed)
        cx, cy = center.x(), center.y()
        style_px, _ = self._style_of(placed)
        target_px = style_px if MIN_ICON_PX <= style_px <= MAX_ICON_PX else self._px
        content_px = int(getattr(placed, "content_px", 0) or 0)
        has_content = MIN_ICON_PX <= content_px <= MAX_ICON_PX
        font_px = self._font_px_for(placed)
        if placed.shape == "center" and placed.outer_radius > 0:
            # 中心圆：内容尺寸就是所选像素值（默认按圆半径给一个初始值）
            r = placed.outer_radius
            side = max(8, content_px if has_content else int(r * 1.05))
            # 圆环布局已取消常显文字，图标直接落在圆心（不再为文字上移）
            icon = QRect(int(cx - side / 2), int(cy - side / 2), side, side)
            # 文字压到图标下方：图标底边约 cy + 0.47r，这里从 0.56r 起排（留一点呼吸）
            label_w = max(20, int(r * 1.9))
            label_h = max(12, int(font_px * 1.4))
            label = QRect(int(cx - label_w / 2), int(cy + r * 0.56), label_w, label_h)
            return icon, label
        inner, outer = self._sector_radii(placed)
        thickness = max(1.0, outer - inner)
        mid_r = inner + thickness * 0.50
        side = max(12, int(content_px if has_content else target_px))
        ix = cx + mid_r * math.cos(placed.angle)
        iy = cy + mid_r * math.sin(placed.angle)
        icon = QRect(int(ix - side / 2), int(iy - side / 2), side, side)
        # 文字贴紧外弧（圆弧上）：半径取离外缘约一个字高的一半
        label_r = max(inner + 2.0, outer - max(3.0, font_px * 0.62))
        lx = cx + label_r * math.cos(placed.angle)
        ly = cy + label_r * math.sin(placed.angle)
        label_w = max(20, int(placed.span * label_r))
        label_h = max(12, int(font_px * 1.4))
        label = QRect(int(lx - label_w / 2), int(ly - label_h / 2), label_w, label_h)
        return icon, label.intersected(self.rect())

    def _font_px_for(self, placed: PlacedIcon) -> int:
        """该单元的文字像素大小（未单独设置时用窗口默认字号）。"""
        value = int(getattr(placed, "font_px", 0) or 0)
        if value > 0:
            return value
        base = int(self.font().pixelSize() or 0)
        return base if base > 0 else 12

    def _content_clip_path(self, placed: PlacedIcon) -> QPainterPath:
        """图标 / 文字的裁剪形状（未旋转的窗口坐标，与内容同一坐标系）。

        内容放大超出单元后只裁掉溢出部分，不缩放内容本身——用户明确要求
        "不要自适应，影响美观他自己重新裁图 / 调字号"。
        """
        cx, cy = self._shape_center(placed).x(), self._shape_center(placed).y()
        path = QPainterPath()
        if placed.shape == "center" and placed.outer_radius > 0:
            path.addEllipse(QPointF(cx, cy), placed.outer_radius, placed.outer_radius)
            return path
        inner, outer = self._sector_radii(placed)
        if placed.shape == "ring_sector" and outer > inner:
            points = _sector_polygon(cx, cy, inner, outer, placed.angle, placed.span)
            if points:
                path.moveTo(points[0])
                for point in points[1:]:
                    path.lineTo(point)
                path.closeSubpath()
                return path
        fallback = self._paths.get(placed.cat_id)
        return QPainterPath(fallback) if fallback is not None else path

    # -- 命中测试 -------------------------------------------------------------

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
        """命中测试；后绘制的单元在上层，倒序匹配以保持与视觉层级一致。"""
        point = QPointF(pos)
        for placed in reversed(self._placements):
            path = self._paths.get(placed.cat_id)
            if path is not None and path.contains(point):
                return placed.cat_id
        return None

    def _placement(self, cat_id: str) -> PlacedIcon | None:
        return next((p for p in self._placements if p.cat_id == cat_id), None)

    def _radial_distance(self, placed: PlacedIcon, pos: QPoint) -> float:
        """点到环心的距离（先逆变换回单元未旋转 / 未缩放的坐标系）。

        旋转后外弧随边框一起转；直接用原始 pos 测会把缩放感应带留在旧位置
        （表现为"旋转过就再也摸不到缩放边框"）。
        """
        transform = self._cell_transform(placed)
        if not transform.isIdentity():
            inverse, ok = transform.inverted()
            if ok:
                mapped = inverse.map(QPointF(pos))
                pos = QPoint(int(round(mapped.x())), int(round(mapped.y())))
        center = self._shape_center(placed)
        return math.hypot(pos.x() - center.x(), pos.y() - center.y())

    def _angle_from_center(self, placed: PlacedIcon, global_pos: QPoint) -> float:
        """鼠标绕环心的角度（度）。旋转手势以环心为参考点，半径大、角度稳。"""
        center = self._shape_center(placed)
        gx = self._origin.x() + center.x()
        gy = self._origin.y() + center.y()
        return math.degrees(math.atan2(global_pos.y() - gy, global_pos.x() - gx))

    def _radius_from_center(self, placed: PlacedIcon, global_pos: QPoint) -> float:
        center = self._shape_center(placed)
        gx = self._origin.x() + center.x()
        gy = self._origin.y() + center.y()
        return math.hypot(global_pos.x() - gx, global_pos.y() - gy)

    def _content_hit(self, placed: PlacedIcon, pos: QPoint) -> bool:
        """落点是否压在图标本体上（含单元变换，中心圆放大后同样准）。

        只认图标图片本身：扇形里的文字占的是靠近外缘的窄带，把文字也算成
        "内容"的话，扇形几乎整圈都是内容、没有一个地方能按住 Ctrl 缩放。
        """
        icon, _label = self._content_rects(placed)
        point = QPointF(pos)
        transform = self._cell_transform(placed)
        if not transform.isIdentity():
            inverse, ok = transform.inverted()
            if ok:
                point = inverse.map(point)
        return icon.adjusted(-3, -3, 3, 3).contains(point.toPoint())

    def _edge_distance(self, placed: PlacedIcon, pos: QPoint) -> float:
        """点到单元边界（外弧 / 内弧 / 两条侧边 / 中心圆缘）的近似距离（像素）。"""
        center = self._shape_center(placed)
        dx = pos.x() - center.x()
        dy = pos.y() - center.y()
        radius = math.hypot(dx, dy)
        if placed.shape == "center" and placed.outer_radius > 0:
            return abs(radius - placed.outer_radius)
        inner, outer = self._sector_radii(placed)
        if placed.shape != "ring_sector" or outer <= inner:
            fallback = self._paths.get(placed.cat_id)
            if fallback is not None and fallback.contains(QPointF(pos)):
                return 0.0
            return 1e9
        delta = (math.atan2(dy, dx) - placed.angle + math.pi) % (2 * math.pi) - math.pi
        arc_from_side = abs(delta) * max(1.0, radius) - placed.span / 2.0 * max(1.0, radius)
        return min(abs(radius - inner), abs(radius - outer), abs(arc_from_side))

    def _border_hit(self, placed: PlacedIcon, pos: QPoint) -> bool:
        """鼠标是否压在"边框"上：在单元范围内、但不在图标 / 文字上。

        圆环布局只允许"在边框上按住 Ctrl 拖动"来缩放整个圆环（在图标上拖
        永远是移动图标，用户明确要求把这两种手势分开）。

        判定刻意放宽（用户反馈现在很难点中放大缩小）：
        - 贴着单元边缘 ``RING_RESIZE_BAND_PX`` 的一圈一律算边框，图标再大也行；
        - 图标本体的判定向内收缩 ``RING_CONTENT_HIT_SHRINK_PX``，保证图标四周
          始终留出一圈可点的边框。
        """
        path = self._paths.get(placed.cat_id)
        if path is None:
            return False
        point = QPointF(pos)
        if not path.contains(point):
            return False
        if self._edge_distance(placed, pos) <= RING_RESIZE_BAND_PX:
            return True
        icon, _label = self._content_rects(placed)
        icon = icon.adjusted(RING_CONTENT_HIT_SHRINK_PX, RING_CONTENT_HIT_SHRINK_PX,
                             -RING_CONTENT_HIT_SHRINK_PX, -RING_CONTENT_HIT_SHRINK_PX)
        transform = self._cell_transform(placed)
        if not transform.isIdentity():
            inverse, ok = transform.inverted()
            if ok:
                point = inverse.map(point)
        return not icon.contains(point.toPoint())


    # -- 鼠标 -----------------------------------------------------------------

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton:
            local = self._mouse_pos(ev)
            cat_id = self._hit(local)
            if cat_id is None:
                ev.ignore()
                return
            placed = self._placement(cat_id)
            if placed is None:
                ev.ignore()
                return
            self._drag_cat = cat_id
            self._drag_press = self._mouse_global(ev)
            self._drag_delta = QPoint(0, 0)
            self._dragging = False
            self._mode = "drag"
            # 开始交互就把悬停分类名收起，别挡着拖动 / 缩放
            self._update_hover_tip()
            # 一次交互开始即临时解除 mask：绘制内容不会被窗口级 region 裁掉
            # （否则拖动中的图标会被"切断"）。
            self._set_mask_enabled(False)
            ctrl = bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier) or control_key_down()
            if self._draggable and ctrl and self._border_hit(placed, local):
                # Ctrl + 在边框上拖动 = 整体缩放整个圆环（不是旋转：圆环布局下图标
                # 方向由角度决定，旋转会把图标转出扇形，用户明确要求换成整环缩放）。
                self._mode = "ring_scale"
                self._ring_scale_start = float(self._ring_scale or 1.0)
                self._ring_scale_anchor = max(
                    ROTATE_DEAD_ZONE_PX, self._radius_from_center(placed, self._drag_press)
                )
                self.operation_hint.emit(
                    f"按住 Ctrl 拖动 = 放大 / 缩小整个圆环（当前 {int(self._ring_scale_start * 100)}%）",
                    self._drag_press,
                )
            elif self._draggable and ctrl:
                # 压在图标上按 Ctrl：只当移动图标，顺带提示手势该怎么用
                self.operation_hint.emit(
                    "Ctrl 缩放整个圆环：请把鼠标移到图标的边框上再拖动", self._drag_press
                )
            self.pressed.emit(cat_id)
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        if self._drag_cat is None:
            # 悬停：圆环布局不做边框缩放（扇形形状恒定），但把鼠标所在的边框
            # 加亮，让"按住 Ctrl 拖边框缩放整环"的可点区域看得见。
            local = self._mouse_pos(ev)
            cat_id = self._hit(local)
            placed = self._placement(cat_id) if cat_id else None
            resize = bool(
                self._draggable and placed is not None and self._border_hit(placed, local)
            )
            if cat_id != self._hover_cat or self._hover_resize != resize:
                self._hover_cat, self._hover_resize = cat_id, resize
                self._refresh()
                # 悬停分类名走独立置顶窗，这里只负责跟着悬停变化显示 / 收起
                self._update_hover_tip()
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
            if self._rotate_start_angle is None:
                # 仍在圆心死区内：不旋转
                if self._radius_from_center(placed, now) < ROTATE_DEAD_ZONE_PX:
                    ev.accept()
                    return
                self._rotate_start_angle = self._angle_from_center(placed, now)
            delta = self._angle_from_center(placed, now) - self._rotate_start_angle
            if delta > 180.0:
                delta -= 360.0
            elif delta < -180.0:
                delta += 360.0
            angle = (self._rotate_start_rotation + delta) % 360.0
            size_px, _ = self._style_of(placed)
            self._styles[self._drag_cat] = (size_px, angle)
            # 边框实时跟着旋转（只重算路径，不动交互期间已解除的 mask）。
            self._refresh_paths_only()
            self._refresh()
        elif self._mode == "ring_scale":
            placed = self._placement(self._drag_cat)
            if placed is None:
                ev.accept()
                return
            radius = self._radius_from_center(placed, now)
            ratio = radius / self._ring_scale_anchor if self._ring_scale_anchor else 1.0
            value = max(RING_SCALE_MIN, min(RING_SCALE_MAX, self._ring_scale_start * ratio))
            if abs(value - self._ring_scale) >= 0.005:
                self._ring_scale = value
                # 实时预览：以环心为中心按比例缩放整环绘制，松手才写配置
                self._preview_ratio = (
                    value / self._ring_scale_start if self._ring_scale_start else 1.0
                )
                self.ring_scale_previewed.emit(float(value))
                self.operation_hint.emit(f"整个圆环大小：{int(value * 100)}%", now)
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
            placed = self._placement(cat_id)
            if self._mode == "ring_scale":
                self._preview_ratio = 1.0
                self.ring_scale_finished.emit(float(self._ring_scale))
                self.operation_hint.emit("", QPoint(0, 0))
            elif self._mode == "rotate" and placed is not None:
                angle = self._style_of(placed)[1]
                self.rotate_finished.emit(cat_id, float(angle))
            elif self._dragging:
                # 环形拖放：落在图标上换位；落在空位上"图标 ↔ 空位"互换，绝不写偏移。
                drop_local = self._mouse_global(ev) - self._origin
                target = self._hit(drop_local)
                center_cat = next(
                    (p.cat_id for p in self._placements if p.is_center), None
                )
                if target is not None and center_cat and target == center_cat:
                    target = "center"  # 拖到中心圆上 = 与圆心互换
                elif target is None and self._center_hit(drop_local):
                    target = "center"  # 圆心是空位时也能把图标拖进去
                if target == cat_id:
                    target = None
                if target is None:
                    vacancy = self._vacancy_at(drop_local)
                    if vacancy is None:
                        vacancy = self._nearest_vacancy(drop_local)
                    if vacancy is not None:
                        target = int(vacancy)
                self.ring_drop.emit(cat_id, target, self._mouse_global(ev))
            else:
                self.clicked.emit(cat_id)
            self._drag_cat = None
            self._dragging = False
            self._drag_delta = QPoint(0, 0)
            self._mode = "none"
            self._preview_ratio = 1.0
            # 落点取消 / 换位失败时 overlay 不会重排，这里必须自己恢复 mask
            # 并同步重绘，否则图标会一直停在"消失"状态。
            self._set_mask_enabled(True)
            self._refresh()
        ev.accept()

    def leaveEvent(self, ev) -> None:  # noqa: N802
        super().leaveEvent(ev)
        if self._hover_cat is not None:
            self._hover_cat, self._hover_resize = None, False
            self._refresh()
            self._update_hover_tip()

    def hideEvent(self, ev) -> None:  # noqa: N802
        """整环窗口一藏起来，置顶提示窗必须跟着收起（否则留在桌面上）。"""
        tip = getattr(self, "_hover_tip", None)
        if tip is not None:
            tip.hide_tip()
        self._hover_cat, self._hover_resize = None, False
        super().hideEvent(ev)

    def contextMenuEvent(self, ev) -> None:  # noqa: N802
        cat_id = self._hit(self._mouse_pos(ev))
        if cat_id is not None:
            pos = self._mouse_global(ev) if hasattr(ev, "globalPosition") else QCursor.pos()
            self.context_menu_requested.emit(cat_id, pos)
        ev.accept()

    def anchor_global_rect(self, cat_id: str) -> QRect:
        """某个图标单元（扇形 / 中心圆）在屏幕上的矩形，供右键浮窗避开。

        圆环里图标是自绘的，没有独立窗口，用单元边框路径的包围盒换算。
        """
        placed = self._placement(cat_id)
        if placed is None:
            return QRect()
        try:
            box = self._local_path(placed).boundingRect().toRect()
            origin = self.mapToGlobal(QPoint(0, 0))
        except Exception:  # pragma: no cover - 几何还没算好时无需锚点
            return QRect()
        return QRect(origin + box.topLeft(), box.size())

    def anchor_global_rects(self) -> list[QRect]:
        """全部图标单元在屏幕上的矩形（给右键浮窗算遮挡用）。"""
        origin = self.mapToGlobal(QPoint(0, 0))
        rects: list[QRect] = []
        for placed in self._placements:
            try:
                box = self._local_path(placed).boundingRect().toRect()
            except Exception:  # pragma: no cover - 几何未就绪时跳过
                continue
            rects.append(QRect(origin + box.topLeft(), box.size()))
        return rects

    def _drag_offset(self, cat_id: str) -> QPoint:
        return self._drag_delta if self._dragging and self._drag_cat == cat_id else QPoint(0, 0)

    # -- 背景 -----------------------------------------------------------------

    @staticmethod
    def _normalize_background(style: Any, color: Any, opacity: Any) -> tuple[str, QColor, int]:
        normalized = "transparent" if str(style) == "transparent" else "glass"
        tint = QColor(color) if isinstance(color, QColor) else QColor(str(color))
        if not tint.isValid():
            tint = QColor("#202630")
        level = max(0, min(100, int(opacity)))
        if normalized == "transparent":
            level = 0
        return normalized, tint, level

    def set_backgrounds(self, backgrounds: dict[str, tuple[Any, Any, Any]]) -> None:
        """每个分类各自的 ``(样式, 颜色, 不透明度)``；没给出的分类用全局背景。"""
        self._backgrounds = {
            str(cat_id): self._normalize_background(style, color, opacity)
            for cat_id, (style, color, opacity) in (backgrounds or {}).items()
        }
        self._refresh()

    def _background_of(self, cat_id: str) -> tuple[str, QColor, int]:
        """该分类实际生效的背景：单图标覆盖优先，否则用全局。"""
        own = (getattr(self, "_backgrounds", None) or {}).get(cat_id)
        if own is not None:
            return own
        return self._background_style, self._background_color, self._background_opacity

    # -- 绘制 -----------------------------------------------------------------

    def paintEvent(self, ev) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # Ctrl 整环缩放实时预览：以环心为中心整体等比缩放（松手后由 overlay 落真值）
        preview = float(self._preview_ratio or 1.0)
        if abs(preview - 1.0) > 1e-3 and self._placements:
            center = self._ring_center_point()
            painter.translate(center)
            painter.scale(preview, preview)
            painter.translate(-center)
        # 拖动中：空位画虚线引导，提示"可以拖进来"
        if self._dragging and self._vacancies:
            guide = QPen(QColor(124, 156, 255, 220))
            guide.setWidthF(1.6)
            guide.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(guide)
            painter.setBrush(QColor(124, 156, 255, 26))
            for vacancy in self._vacancies:
                painter.drawPath(self._vacancy_path(vacancy))
            # 圆心是空位时一并画出来：虚线圆，提示这里也能放图标
            if self._center_empty and not any(p.is_center for p in self._placements):
                center = self._ring_center_point()
                radius = self._center_hole_radius()
                painter.drawEllipse(center, radius, radius)
            painter.setBrush(Qt.BrushStyle.NoBrush)
        for placed in self._placements:
            cat_id = placed.cat_id
            path = self._paths.get(cat_id)
            if path is None:
                continue
            style, bg, opacity = self._background_of(cat_id)
            alpha = 0 if style == "transparent" else int(255 * opacity / 100)
            luminance = (0.299 * bg.red() + 0.587 * bg.green() + 0.114 * bg.blue()) / 255.0
            text_color = QColor(32, 38, 48) if luminance > 0.62 else QColor(245, 247, 250)
            custom = self._label_colors.get(cat_id)
            if custom:
                candidate = QColor(custom)
                if candidate.isValid():
                    text_color = candidate
            offset = self._drag_offset(cat_id)
            if not offset.isNull():
                path = QPainterPath(path)
                path.translate(offset.x(), offset.y())
            if alpha > 0:
                base = QColor(bg)
                base.setAlpha(alpha)
                if style == "glass":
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
            if style == "glass":
                border = QColor(255, 255, 255, 150)
            else:
                border = QColor(bg)
                border.setAlpha(180)
            # 背景全透明时只剩这一圈线，透明度不够会淡到发虚、看着"边框不完整"
            transparent_bg = style == "transparent"
            if transparent_bg:
                border.setAlpha(max(border.alpha(), TRANSPARENT_BORDER_ALPHA))
            # 自定义边框颜色：只换色相，透明度仍按背景样式走
            custom_border = self._border_colors.get(cat_id)
            if custom_border:
                candidate = QColor(custom_border)
                if candidate.isValid():
                    candidate.setAlpha(border.alpha())
                    border = candidate
            # 鼠标贴在缩放边框上：加亮加粗，和缩放箭头光标一起给出反馈；
            # 背景全透明时不加粗（否则像凭空多出一圈粗边），交给光标提示。
            hover = (
                self._draggable
                and cat_id == self._hover_cat
                and self._hover_resize
                and not transparent_bg
            )
            if hover:
                width = HOVER_BORDER_WIDTH_PX
                border = QColor(255, 255, 255, 235)
            elif transparent_bg:
                width = BORDER_WIDTH_PX
            else:
                width = 1.0
            pen = QPen(border)
            pen.setWidthF(width)
            # 无边框模式优先级最高：任何状态（含悬停高亮）都不描边，
            # 可缩放只靠光标变箭头提示——用户口径是"打开就完全看不到边框"。
            if not self._borderless.get(cat_id):
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                # 描边路径向内缩半个线宽：否则外半边被遮罩切掉，弧线看着残缺
                stroke = self._local_path(placed, width / 2.0)
                if not offset.isNull():
                    stroke.translate(offset.x(), offset.y())
                painter.drawPath(stroke)

            # 图标与文字套用与边框相同的变换：整体作为刚体平移 / 旋转
            painter.save()
            painter.setTransform(self._cell_transform(placed, offset), True)
            # 内容一律裁到单元形状内：图标 / 文字放大后超出边框的部分直接隐藏
            painter.setClipPath(self._content_clip_path(placed))
            icon_rect, label_rect = self._content_rects(placed)
            pixmap = self._pixmaps.get(cat_id, QPixmap())
            if not pixmap.isNull() and icon_rect.width() > 0 and icon_rect.height() > 0:
                # 同 IconWindow：按屏幕 dpr 备足物理像素再画，圆环这边也不能放大糊
                target, pos = centered_pixmap(pixmap, icon_rect, self.devicePixelRatioF())
                icon_alpha = self._icon_opacity_of(cat_id)
                if icon_alpha < 100:
                    painter.setOpacity(max(0.0, icon_alpha / 100.0))
                painter.drawPixmap(pos, target)
                painter.setOpacity(1.0)
            painter.restore()
            # 第 7 批起圆环取消常显文字；第 9 批起悬停名字改由独立的置顶提示窗显示
            # （见 _update_hover_tip），窗口内不再画任何文字，避免被扇形区域裁断。
        painter.end()

    def _label_of(self, cat_id: str) -> str:
        cat = self._by_id.get(cat_id)
        return str(getattr(cat, "label", "") or getattr(cat, "dir", "") or "")[:LABEL_MAX_CHARS]

    @staticmethod
    def _hover_tip_colors() -> tuple[QColor, QColor, QColor]:
        """悬停提示的配色 = 系统 tooltip 配色（和面板里按钮的说明框同一套观感）。"""
        palette = QGuiApplication.palette()
        base = palette.color(QPalette.ColorRole.ToolTipBase)
        text = palette.color(QPalette.ColorRole.ToolTipText)
        if not base.isValid():
            base = QColor(255, 255, 225)
        if not text.isValid():
            text = QColor(32, 32, 32)
        border = QColor(text)
        border.setAlpha(70)
        return base, text, border

    def _hover_label_font(self) -> QFont:
        """提示文字走小号常规字（tooltip 观感），不跟图标字号放大缩小。"""
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setBold(False)
        return font

    def _hover_anchors(self, placed: PlacedIcon) -> tuple[QPoint, QPoint]:
        """被悬停图标的全局锚点：``(图标底边中点, 图标顶边中点)``。"""
        icon, _unused = self._content_rects(placed)
        transform = self._cell_transform(placed)
        bottom = transform.map(QPointF(icon.center().x(), icon.bottom()))
        top = transform.map(QPointF(icon.center().x(), icon.top()))
        return (self.mapToGlobal(QPoint(round(bottom.x()), round(bottom.y()))),
                self.mapToGlobal(QPoint(round(top.x()), round(top.y()))))

    def _update_hover_tip(self) -> None:
        """悬停分类名交给独立置顶提示窗显示（画在图标层之上，不会被窗口区域裁掉）。"""
        tip = getattr(self, "_hover_tip", None)
        if tip is None:
            return
        cat_id = self._hover_cat
        placed = self._placement(cat_id) if cat_id else None
        label = self._label_of(cat_id) if cat_id else ""
        if not placed or not label or self._drag_cat is not None or not self.isVisible():
            tip.hide_tip()
            return
        below, above = self._hover_anchors(placed)
        tip.show_text(label, below, above)

    def _draw_ring_label(self, painter: QPainter, placed: PlacedIcon, label: str,
                         text_color: QColor, label_rect: QRect) -> None:
        """圆环文字：贴紧外弧；5 个扇形横排（从左到右），正左 / 正右两块竖排（从上到下）。

        文字按原字号整串绘制、超出扇形就裁剪，不做省略号也不做自适应。
        """
        if not label:
            return
        font_px = self._font_px_for(placed)
        font = painter.font()
        font.setPixelSize(max(6, int(font_px)))
        painter.setFont(font)
        painter.setPen(text_color)
        if placed.shape == "center":
            painter.drawText(label_rect,
                             Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                             label)
            return
        metrics = QFontMetrics(font)
        center = self._shape_center(placed)
        cx, cy = center.x(), center.y()
        inner, outer = self._sector_radii(placed)
        radius = max(inner + font_px * 0.5, outer - max(3.0, font_px * 0.62))
        px = cx + radius * math.cos(placed.angle)
        py = cy + radius * math.sin(placed.angle)
        if ring_label_is_vertical(placed.angle):
            # 正左 / 正右的扇形：从上到下逐字排
            step = font_px * 1.05
            top = py - step * len(label) / 2.0
            for index, char in enumerate(label):
                width = max(1, metrics.horizontalAdvance(char))
                cell = QRectF(px - width / 2.0, top + index * step, width, step)
                painter.drawText(cell,
                                 Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                                 char)
            return
        # 其余扇形：一行横排（从左到右），居中在对准扇形中角、贴近外弧的位置
        width = max(1, metrics.horizontalAdvance(label))
        height = metrics.height()
        band = QRectF(px - width / 2.0, py - height / 2.0, width, height)
        painter.drawText(band,
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                         label)
