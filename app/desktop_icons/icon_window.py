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
import os
from typing import Callable

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QRect,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygon,
    QRegion,
    QTransform,
)
from PySide6.QtWidgets import QWidget

from app.config import DRAG_THRESHOLD_PX, LABEL_MAX_CHARS
from app.desktop_icons.painting import centered_pixmap, refresh
from app.icon_provider import normalize_pixmap_dpr
from app.win32.input_watch import control_key_down
from app.desktop_icons.layout import (
    BORDER_WIDTH_PX,
    DEFAULT_FONT_PX,
    DEFAULT_ICON_PX,
    HOVER_BORDER_WIDTH_PX,
    ICON_PADDING_PX,
    LABEL_HEIGHT_PX,
    MAX_ICON_PX,
    MIN_ICON_PX,
    TRANSPARENT_BORDER_ALPHA,
    frame_size,
    icon_size,
    label_height,
    normalize_label_side,
)

logger = logging.getLogger(__name__)

DRAG_THRESHOLD = DRAG_THRESHOLD_PX
DEFAULT_BACKGROUND_COLOR = QColor(32, 38, 48)
RADIUS = 10.0
# 边框感应宽度：鼠标进入这个范围就变成缩放箭头，提示用户可拖动缩放。
# 桌面子窗口命中区域较窄，太窄会让用户"找不到缩放边框"。
RESIZE_MARGIN_PX = 10
ROTATION_HINT = "长按 Ctrl 键拖动图标可实现图标的旋转"
# 拖放收纳：文件悬停在图标上时的加亮圈颜色（亮蓝，与白色悬停描边区分开）
DROP_ACCENT_COLOR = "#4FB8FF"
# 悬停抬起：鼠标停在图标上时，整块（边框 + 图标 + 文字）往上抬这么多像素。
# 窗口是"图标多大窗口就多大"，抬起来的内容会顶出上边界被裁掉，所以抬多少就
# 同步把内容整体缩到"高度少这么多"——看上去就是轻轻往上一浮，顶边不出界。
HOVER_LIFT_PX = 7.0
HOVER_LIFT_MS = 150
# 背景全透明时补一层"人眼看不见的底"的最低 alpha（2/255 ≈ 0.8%，肉眼无感）。
# 必须 > 0：图标窗口是分层窗口（WS_EX_LAYERED），系统按像素 alpha 判命中，
# alpha=0 的像素算"透明"，鼠标消息直接落到桌面 —— 图标图片与边框之间的空白
# 就收不到 Enter，悬停抬起只在图标图上生效。补这层底之后整个边框区域都能悬停。
HIT_FILL_ALPHA = 2


def resize_hint_text(px: int, h_px: int | None = None) -> str:
    """缩放过程中的醒目提示：当前尺寸 + 旋转快捷键（宽高不同时显示 宽 × 高）。"""
    if h_px and int(h_px) != int(px):
        size = f"{int(px)} × {int(h_px)} px"
    else:
        size = f"{int(px)} px"
    return f"图标大小 {size}　·　{ROTATION_HINT}"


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
    # 宽高独立的缩放结果 ``(cat_id, 图标区宽, 图标区高)``；resize_finished 只带宽度。
    size_changed = Signal(str, int, int)
    rotate_finished = Signal(str, float)
    # 操作提示：非空文本 + 全局坐标显示；空文本隐藏。
    operation_hint = Signal(str, QPoint)
    # 用户把文件 / 快捷方式拖到这个图标上松手：``(cat_id, [本地路径...])``
    files_dropped = Signal(str, object)

    def __init__(self, cat, icon_cache, px: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cat_id = str(getattr(cat, "id", "") or "")
        self.label = str(getattr(cat, "label", "") or getattr(cat, "dir", "") or "")[:LABEL_MAX_CHARS]
        self._px = max(16, int(px or 64))
        self._h_px = self._px
        self._w, self._h = icon_size(self._px)
        self._pixmap = QPixmap()
        self._cat = cat
        self._icon_cache = icon_cache
        # 0 = 用默认值；由 overlay 按配置设置（图标大小 / 文字大小）
        self._pad = 0
        self._font_px = 0
        # 图标内容尺寸（菜单里的"图标大小"）；0 = 跟随外框铺满图标区
        self._content_px = 0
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
        # "" = 自动（按背景亮度取深 / 浅文字色）；否则为 #RRGGBB
        self._label_color: str = ""
        # 文字不透明度（0–100，只作用于图标下方文字）
        self._label_opacity = 100
        # 文字显示位置：bottom / top / left / right（左右为竖排，外框几何随之变化）
        self._label_side = "bottom"
        # "" = 自动（玻璃白 / 跟随背景色）；否则为 #RRGGBB
        self._border_color: str = ""
        # 无边框模式：只隐藏边框描边，背景照常
        self._borderless = False
        # 图标本身的不透明度（0–100，只作用于图片）
        self._icon_opacity = 100

        # 缩放 / 旋转交互状态
        self._mode = "none"  # none / drag / resize / rotate
        # 拖放收纳：文件拖到这个图标上方时整圈加亮，松手交给 controller 处理
        self._drop_active = False
        self._resize_edge = ""
        self._hover_edge = ""                # 悬停中的缩放边框（高亮反馈）
        # 悬停抬起动效：0 = 原位，1 = 抬到底。抬起时会先把窗口往上长一截
        # （见 _grow_up），绘制按"长出来的量"往下补，静止位置纹丝不动。
        self._hover_t = 0.0
        self._lift_span = 0.0        # 本次悬停一共抬多少像素
        self._lift_grown = 0.0       # 已经往上长出来的窗口像素
        self._lift_geometry_callback: Callable[..., None] | None = None
        self._geometry_busy = False  # 自己 setGeometry 期间别当成"外部改了几何"
        self._lift_anim: QVariantAnimation | None = None
        # 窗口式缩放：起始外框（全局逻辑坐标）+ 按下点在"未旋转边框坐标系"里的位置
        self._resize_start = QRect()
        self._resize_inverse: QTransform | None = None
        self._resize_origin = QPointF()
        self._last_preview = (0, 0, 0, 0)
        self._rotation = 0.0
        self._rotate_start_angle = 0.0
        self._rotate_start_rotation = 0.0

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        # 必须在边框上悬停就能变箭头，否则用户不知道可以缩放。
        self.setMouseTracking(True)
        # 拖放收纳：桌面 / 资源管理器把文件拖到分类图标上松手，直接收进该分类文件夹
        self.setAcceptDrops(True)
        self.setToolTip(self.label)
        self.resize(self._w, self._h)
        # 嵌入桌面后由 overlay 注入（见 painting.py）：Qt 拒绝绘制时先恢复 exposed
        self._expose_recovery: Callable[[], None] | None = None

        self._cat_signature = self._signature(cat)
        self.set_icon(self._load_pixmap(cat, icon_cache))

    def _refresh(self) -> None:
        """同步重绘（带自愈）。

        嵌入 WorkerW 的半透明窗口在 Qt 看来并未 exposed，裸调 ``repaint()`` 连
        paintEvent 都不进——这是"配置写进去了、画面不变 / 拖动后图标消失"的
        统一根因。每次刷新先自检，必要时由 overlay 恢复 exposed 再重绘。
        """
        refresh(self, self._expose_recovery)

    def set_expose_recovery(self, callback: Callable[[], None] | None) -> None:
        """注入 exposed 恢复动作（hide → show → 重新落位）。"""
        self._expose_recovery = callback

    def interacting(self) -> bool:
        """是否有进行中的鼠标交互（后台任务此时不得 hide/show，会丢失鼠标捕获）。"""
        return bool(self._pressed)

    # -- 内容 ---------------------------------------------------------------

    @staticmethod
    def _signature(cat) -> tuple[str, str, int]:
        """内容指纹：名称 + 图片路径 + 图片文件的修改时间（同一路径重新保存也要刷新）。"""
        image = str(getattr(cat, "image", "") or "")
        try:
            mtime = os.stat(image).st_mtime_ns if image else 0
        except OSError:
            mtime = 0
        return (
            str(getattr(cat, "label", "") or getattr(cat, "dir", "") or ""),
            image,
            mtime,
        )

    def refresh_category(self, cat, icon_cache, px: int) -> None:
        signature = self._signature(cat)
        if signature == self._cat_signature:
            return
        self._cat_signature = signature
        self.label = signature[0][:LABEL_MAX_CHARS]
        self.setToolTip(self.label)
        self._cat = cat
        self.set_icon(self._load_pixmap(cat, icon_cache))
        self._refresh()

    def _source_px(self) -> int:
        """向图标缓存要的边长：宽高不同时取较大者，缩小总比放大清晰。"""
        return max(self._px, self._h_px)

    def _device_scale(self) -> float:
        """屏幕缩放（125% 屏 = 1.25）；取不到就按 1 处理。"""
        try:
            return max(1.0, float(self.devicePixelRatioF() or 1.0))
        except Exception:  # noqa: BLE001
            return 1.0

    def _request_px(self) -> int:
        """向缓存要多少个真实像素：外框边长与「图标大小 × 屏幕缩放」取大者。

        125% 屏上 64 逻辑像素的图要 80 个真实像素才不发糊；外框一般比图标大，
        所以多数情况 ``_source_px()`` 已经够用，只在图标被撑到接近边框时才需要要更多。
        """
        content = int(self._content_px or DEFAULT_ICON_PX)
        needed = int(round(content * self._device_scale()))
        return max(self._source_px(), needed)

    def _load_pixmap(self, cat, icon_cache) -> QPixmap:
        want = self._request_px()
        try:
            pixmap = icon_cache.category_pixmap(cat, want)
            if isinstance(pixmap, QPixmap) and not pixmap.isNull():
                return pixmap
        except Exception as exc:  # noqa: BLE001
            logger.warning("分类图标加载失败 cat=%s: %s", self.cat_id, exc)
        try:
            pixmap = icon_cache.default_icon(want)
            if isinstance(pixmap, QPixmap) and not pixmap.isNull():
                return pixmap
        except Exception as exc:  # noqa: BLE001
            logger.warning("默认图标加载失败: %s", exc)
        return QPixmap()

    def set_icon(self, pixmap: QPixmap) -> None:
        # 统一成 dpr=1 的位图：QIcon 在 125% 屏上会给出 dpr=1.25 的图，
        # 带进绘制就会让图片缩小并贴到框的左上角（"图片歪"的根因）。
        self._pixmap = normalize_pixmap_dpr(pixmap) if isinstance(pixmap, QPixmap) and not pixmap.isNull() else QPixmap()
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

    def set_label_color(self, color: str | None) -> None:
        """图标下方文字颜色；``""`` / None = 自动（按背景亮度）。"""
        self._label_color = str(color or "").strip()
        self._refresh()

    def set_label_opacity(self, opacity: int) -> None:
        """图标下方文字的不透明度（0–100，只作用于文字本身）。"""
        try:
            value = int(opacity)
        except (TypeError, ValueError):
            value = 100
        self._label_opacity = max(0, min(100, value))
        self._refresh()

    def set_label_side(self, side: str) -> None:
        """文字显示位置：bottom / top / left / right（左右为竖排）。"""
        value = normalize_label_side(side)
        if value == self._label_side:
            return
        self._label_side = value
        self._refresh()

    def set_border_color(self, color: str | None) -> None:
        """边框描边颜色；``""`` / None = 自动（玻璃白 / 跟随背景色）。"""
        self._border_color = str(color or "").strip()
        self._refresh()

    def set_borderless(self, borderless: bool) -> None:
        """无边框模式：彻底不画边框描边（鼠标悬停边框也不加亮，只给缩放光标）。"""
        self._borderless = bool(borderless)
        self._refresh()

    def clear_hover(self) -> None:
        """清掉"鼠标贴在边框上"的高亮状态（弹设置浮窗时调用，防高亮卡住）。"""
        if self._hover_edge:
            self._hover_edge = ""
            self._refresh()
        # 抬起动效也一起归位：弹窗/换布局时不能把图标停在半空中
        self._reset_lift()

    # ---------------------------------------------------------------- 悬停抬起

    def hover_lift(self) -> float:
        """当前抬起进度（0 = 原位，1 = 抬到底）；给测试和排查用。"""
        return float(self._hover_t)

    def _rest_size(self) -> tuple[int, int]:
        """"没抬起来时"的窗口尺寸（悬停时窗口会比它高出一截）。"""
        if self._lift_grown > 0 and self._w > 1 and self._h > 1:
            return int(self._w), int(self._h)
        return self.width(), self.height()

    def _lift_span_px(self) -> float:
        """本次悬停实际要抬多少像素（不超过常量、不超过高度的 18%、不超过头顶空间）。"""
        _w, rest_h = self._rest_size()
        return min(HOVER_LIFT_PX, max(0.0, rest_h * 0.18), self._lift_room())

    def _hover_lift_px(self) -> float:
        """当前已经抬起来的像素（给绘制用）。"""
        self._validate_lift_geometry()
        if self._hover_t <= 0.0 or self._lift_span <= 0.0:
            return 0.0
        return float(self._lift_span) * float(self._hover_t)

    def _validate_lift_geometry(self) -> None:
        """外部把窗口尺寸改掉了（缩放预览 / 换布局）就放弃这次抬起，别画歪。"""
        if self._lift_grown <= 0:
            return
        want_h = max(1, int(self._h)) + int(self._lift_grown)
        if self.width() != max(1, int(self._w)) or self.height() != want_h:
            self._release_lift_state()

    def _lift_room(self) -> float:
        """头顶还剩多少空间能往上长：不能长到屏幕外面去。"""
        top = 0
        screen = None
        try:
            from PySide6.QtGui import QGuiApplication

            screen = QGuiApplication.screenAt(QPoint(int(self._base_gx), int(self._base_gy)))
        except Exception:  # noqa: BLE001 - 拿不到屏就当上边界是 0
            screen = None
        if screen is not None:
            top = screen.geometry().top()
        return float(max(0.0, int(self._base_gy) - int(top)))

    def _place_for_lift(self, gx: int, gy: int, w: int, h: int) -> None:
        """把窗口（含长出来的那一截）摆到指定几何；嵌入桌面时同步交给 overlay 走 Win32。"""
        rect = QRect(int(gx), int(gy), int(w), int(h))
        self._geometry_busy = True
        try:
            if self._use_qt_geometry:
                self.setGeometry(rect)
            else:
                # 嵌入态位置由 Win32 定，这里先让 Qt 侧尺寸/坐标跟上（重绘按它画）
                self.setGeometry(rect)
            callback = self._lift_geometry_callback
            if callback is not None:
                callback(self.cat_id, rect.x(), rect.y(), rect.width(), rect.height())
        finally:
            self._geometry_busy = False
        self._update_mask()

    def _grow_up(self, amount: float) -> None:
        """把窗口往上长 amount 像素（给"整块上浮"腾头顶空间）。

        为什么要长：窗口高度就是边框高度，内容往上顶会被窗口裁掉（上边框线会
        整条消失）。往上长出同样的量、内容按同样量往下补，静止位置一丝不变；
        抬起来时整块（边框 + 图标 + 文字）就是刚体平移，四个方向的文字一起飘。
        """
        if self._shape != "rounded":
            return
        px = int(round(amount))
        if px <= 0 or self._lift_grown > 0:
            return
        self._lift_grown = float(px)
        self._place_for_lift(int(self._base_gx), int(self._base_gy) - px,
                             max(1, int(self._w)), max(1, int(self._h)) + px)
        self.update()

    def _ungrow(self) -> None:
        """把"往上长出来的那截"收回去，几何回到用户摆的那个位置（分毫不差）。"""
        if self._lift_grown <= 0:
            return
        self._lift_grown = 0.0
        self._place_for_lift(int(self._base_gx), int(self._base_gy),
                             max(1, int(self._w)), max(1, int(self._h)))
        self.update()

    def _release_lift_state(self) -> None:
        """只把抬起状态归零、不发几何（随后外部会写正确的几何）。"""
        if self._lift_anim is not None:
            self._lift_anim.stop()
        self._hover_t = 0.0
        self._lift_span = 0.0
        self._lift_grown = 0.0

    def _reset_lift(self) -> None:
        """立刻归零（进度、抬起量、长出来的几何全部还原）。"""
        if self._lift_anim is not None:
            self._lift_anim.stop()
        self._hover_t = 0.0
        self._lift_span = 0.0
        self._ungrow()
        self.update()

    def _ensure_lift_anim(self) -> QVariantAnimation:
        if self._lift_anim is None:
            anim = QVariantAnimation(self)
            anim.setDuration(HOVER_LIFT_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(self._on_lift_value)
            anim.finished.connect(self._on_lift_finished)
            self._lift_anim = anim
        return self._lift_anim

    def _on_lift_value(self, value) -> None:
        try:
            self._hover_t = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return
        self.update()

    def _on_lift_finished(self) -> None:
        """落回原位后把那截"长出来的窗口"收掉：视觉位置不变，几何干净。"""
        if self._hover_t <= 0.001:
            if self._lift_grown > 0:
                self._ungrow()
            self._lift_span = 0.0
            self.update()

    def _prepare_lift_span(self) -> None:
        """决定这次抬多少、并把窗口往上长好（圆环没有方框可长，只记像素）。"""
        if self._lift_span > 0.0:
            return
        if self._shape == "rounded":
            self._grow_up(self._lift_span_px())
            self._lift_span = float(self._lift_grown)
        else:
            _w, rest_h = self._rest_size()
            self._lift_span = min(HOVER_LIFT_PX, max(0.0, rest_h * 0.18))

    def _animate_lift(self, target: float) -> None:
        """把抬起进度缓动到 target（已在目标值就什么都不做）。"""
        target = 1.0 if target >= 0.5 else 0.0
        if target > 0.0:
            self._prepare_lift_span()
            if self._lift_span <= 0.0:
                # 头顶没空间（贴在屏幕最上沿）就干脆不抬，绝不把上边框裁掉
                return
        if abs(self._hover_t - target) < 0.001:
            if target <= 0.0:
                self._on_lift_finished()
            return
        anim = self._ensure_lift_anim()
        anim.stop()
        anim.setStartValue(float(self._hover_t))
        anim.setEndValue(float(target))
        anim.start()

    def _set_hover_lift_now(self, value: float) -> None:
        """立刻把抬起进度设成某值（不走动画）；压平交互前用。"""
        if value <= 0.0:
            self._reset_lift()
            return
        if self._lift_anim is not None:
            self._lift_anim.stop()
        self._prepare_lift_span()
        self._hover_t = 1.0
        self.update()

    def enterEvent(self, ev) -> None:  # noqa: N802
        super().enterEvent(ev)
        self._animate_lift(1.0)

    def set_icon_opacity(self, opacity: int) -> None:
        """图标本身的不透明度（0–100，只作用于图标图片，不动背景）。"""
        try:
            value = int(opacity)
        except (TypeError, ValueError):
            value = 100
        self._icon_opacity = max(0, min(100, value))
        self._refresh()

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

    def set_personal(self, size_px: int, rotation: float, h_px: int = 0,
                     pad_px: int = 0, font_px: int = 0, content_px: int = 0) -> None:
        """同步单图标的尺寸 / 旋转 / 边距 / 字号 / 图标大小（来自配置，不触发外部写回）。"""
        px = int(size_px or 0)
        if MIN_ICON_PX <= px <= MAX_ICON_PX:
            self._px = px
        height = int(h_px or 0)
        self._h_px = height if MIN_ICON_PX <= height <= MAX_ICON_PX else self._px
        self._pad = max(0, int(pad_px or 0))
        self._font_px = max(0, int(font_px or 0))
        content = int(content_px or 0)
        self._content_px = content if MIN_ICON_PX <= content <= MAX_ICON_PX else 0
        self._rotation = float(rotation or 0.0) % 360.0
        # 图标被拉大后原图分辨率不够会发糊：按新尺寸重新取图（不额外触发重绘）
        if not self._pixmap.isNull() and self._pixmap.width() < self._request_px():
            pixmap = self._load_pixmap(self._cat, self._icon_cache)
            if not pixmap.isNull():
                self._pixmap = pixmap
        self._refresh()

    def _configured_pad(self) -> int:
        """配置里的边距（未设置 = 默认值），只由设置决定、与窗口大小无关。"""
        return self._pad if self._pad > 0 else ICON_PADDING_PX

    def _pad_for(self, width: int, height: int) -> int:
        """边框内留白：固定默认口径，不随设置变化。

        边框大小只由"鼠标拖边框缩放"决定；图标大小 / 文字大小都不许改变它，
        否则用户拖一下"图标大小"就会看到边框跟着长大。
        """
        limit = max(1, (min(width, height) - 8) // 2)
        return max(1, min(ICON_PADDING_PX, limit))

    def _label_for(self, width: int, height: int, pad: int) -> int:
        """文字行高度：固定一行默认高度；字号更大时只在行内裁剪，不撑高边框。

        文字在左右时这条是"文字列宽度"（竖排），所以按宽度算。
        """
        span = width if self._label_side in ("left", "right") else height
        return min(LABEL_HEIGHT_PX, max(8, span - 2 * pad - 8))

    def _image_area_of(self, width: int, height: int) -> tuple[int, int]:
        """给定外框尺寸时留给图片的区域大小（宽, 高）。

        文字占哪条边，就从那条边扣掉文字行 / 文字列的厚度。
        """
        pad = self._pad_for(width, height)
        line = self._label_for(width, height, pad)
        if self._label_side in ("left", "right"):
            return (max(0, width - 2 * pad - line), max(0, height - 2 * pad))
        return (max(0, width - 2 * pad), max(0, height - 2 * pad - line))

    def _pad_px(self) -> int:
        return self._pad_for(self.width(), self.height())

    def _label_px(self) -> int:
        return self._label_for(self.width(), self.height(), self._pad_px())

    def _image_area(self) -> tuple[int, int]:
        """当前窗口里留给图片的区域大小（宽, 高）。"""
        return self._image_area_of(self.width(), self.height())

    def _size_limits(self) -> tuple[int, int, int, int]:
        """外框的最小 / 最大宽、高：按默认边距与文字行换算（与设置无关）。"""
        side = self._label_side
        min_w, min_h = frame_size(MIN_ICON_PX, MIN_ICON_PX, side=side)
        max_w, max_h = frame_size(MAX_ICON_PX, MAX_ICON_PX, side=side)
        return min_w, max_w, min_h, max_h

    def set_placement(self, gx: int, gy: int, w: int, h: int) -> None:
        # 槽位尺寸/位置要重排了：把悬停抬起时"长出来的那截"先收掉，
        # 否则下面按新尺寸摆的时候会多出几像素，位置就飘了。
        self._release_lift_state()
        self._base_gx, self._base_gy = int(gx), int(gy)
        self._last_gx, self._last_gy = int(gx), int(gy)
        self._w, self._h = max(1, int(w)), max(1, int(h))
        if self._use_qt_geometry:
            self.setGeometry(QRect(self._base_gx, self._base_gy, self._w, self._h))
        elif (self.width(), self.height()) != (self._w, self._h):
            # 嵌入态位置由 Win32 决定，但 Qt 侧尺寸必须同步：
            # 否则紧随其后的重绘按旧尺寸画，放大后新增区域是空的。
            self.resize(self._w, self._h)
        self._update_mask()

    def set_use_qt_geometry(self, enabled: bool) -> None:
        self._use_qt_geometry = bool(enabled)

    def set_move_callback(self, callback) -> None:
        self._move_callback = callback

    def set_geometry_callback(self, callback) -> None:
        """缩放预览回调 ``(cat_id, x, y, w, h)``，由 overlay 处理嵌入窗口几何。"""
        self._geometry_callback = callback

    def set_lift_geometry_callback(self, callback) -> None:
        """悬停抬起时"长高"的几何同步回调，由 overlay 交给 Win32 落位。"""
        self._lift_geometry_callback = callback

    def set_draggable(self, enabled: bool) -> None:
        """是否允许拖动；由“锁定布局”开关决定，与布局模式无关。"""
        self._draggable = bool(enabled)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._w, self._h)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._update_mask()

    def hideEvent(self, ev) -> None:  # noqa: N802
        """藏起来之前把"长出来的那截"收回去，免得下次显出来比原位高一截。"""
        super().hideEvent(ev)
        if self._lift_grown > 0:
            self._reset_lift()

    # -- 旋转几何 -----------------------------------------------------------

    def _rotation_transform(self) -> QTransform:
        """单元旋转+收缩变换：绕窗口中心旋转，并收缩到旋转后仍完整在窗口内。

        用户要求"旋转带着边框一起转"：边框路径（mask / 命中 / 绘制共用）、
        图标与文字全部经过同一变换，作为刚体转动。旋转后矩形包围盒会变大
        （45° 时对角线最长），按 (|cos|,|sin|) 组合收缩，保证不出窗口、不被
        邻居槽位切掉。
        """
        rotation = float(self._rotation or 0.0)
        if not rotation:
            return QTransform()
        # 用"没抬起来时的尺寸"算：悬停时窗口会往上长一截，那个多出来的高度
        # 不参与旋转收缩，否则悬停一瞬间图标会缩一圈。
        w, h = (float(v) for v in self._rest_size())
        if w < 2 or h < 2:
            return QTransform()
        rad = math.radians(rotation)
        c, s = abs(math.cos(rad)), abs(math.sin(rad))
        fit = min(
            1.0,
            w / max(1.0, w * c + h * s),
            h / max(1.0, w * s + h * c),
        )
        cx, cy = w / 2.0, h / 2.0
        return (QTransform().translate(cx, cy).rotate(rotation)
                .scale(fit, fit).translate(-cx, -cy))

    def _map_to_local(self, pos: QPoint) -> QPoint:
        """把鼠标坐标逆变换回"未旋转"的单元坐标系（边框命中测试用）。"""
        # 悬停时内容整体被下补了 offset（窗口往上长出来的那截），先把这层位移去掉
        offset = max(0.0, float(self._lift_grown) - self._hover_lift_px())
        if offset > 0.01:
            pos = QPoint(pos.x(), int(round(pos.y() - offset)))
        transform = self._rotation_transform()
        if transform.isIdentity():
            return pos
        mapped = transform.inverted()[0].map(QPointF(pos))
        return QPoint(int(round(mapped.x())), int(round(mapped.y())))

    # -- 窗口式缩放 ---------------------------------------------------------

    def _to_frame_space(self, global_pos: QPoint) -> QPointF:
        """全局鼠标坐标 → 未旋转边框坐标系。

        必须用全局坐标：拖左边框时窗口左边会跟着鼠标走，鼠标相对窗口的坐标
        几乎不变，用相对坐标窗口就长不大。变换与原点都固定为按下那一刻的值，
        所以这个坐标与鼠标的屏幕位移一一对应（旋转过的图标同样成立）。
        """
        point = QPointF(global_pos) - QPointF(self._resize_start.x(), self._resize_start.y())
        if self._resize_inverse is None:
            return point
        return self._resize_inverse.map(point)

    def _resize_hint(self) -> str:
        width, height = self._image_area()
        return resize_hint_text(width, height)

    def _resized_rect(self, edge: str, dx: float, dy: float) -> QRect:
        """从起始外框出发，按鼠标位移得到新的外框矩形。

        拖左边框 → 左边随鼠标移动、右边不动；拖上边框 → 上边动、下边不动；
        四个角 → 两条边一起动。宽、高各自限制在 MIN–MAX（图标区口径），
        到限后不再继续，且始终是对侧边不动。
        """
        start = self._resize_start
        x1, y1 = float(start.x()), float(start.y())
        x2, y2 = x1 + start.width(), y1 + start.height()
        drag_left = edge in ("l", "tl", "bl")
        drag_right = edge in ("r", "tr", "br")
        drag_top = edge in ("t", "tl", "tr")
        drag_bottom = edge in ("b", "bl", "br")
        if drag_left:
            x1 += dx
        if drag_right:
            x2 += dx
        if drag_top:
            y1 += dy
        if drag_bottom:
            y2 += dy
        min_w, max_w, min_h, max_h = self._size_limits()
        if x2 - x1 < min_w:
            x1, x2 = (x2 - min_w, x2) if drag_left else (x1, x1 + min_w)
        elif x2 - x1 > max_w:
            x1, x2 = (x2 - max_w, x2) if drag_left else (x1, x1 + max_w)
        if y2 - y1 < min_h:
            y1, y2 = (y2 - min_h, y2) if drag_top else (y1, y1 + min_h)
        elif y2 - y1 > max_h:
            y1, y2 = (y2 - max_h, y2) if drag_top else (y1, y1 + max_h)
        left, top = round(x1), round(y1)
        return QRect(left, top, max(1, round(x2) - left), max(1, round(y2) - top))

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
        """鼠标距边框多近时进入缩放态；返回 tl/tr/bl/br/l/r/t/b 或空串。

        旋转后边框位置随单元一起转：先把 pos 逆变换回未旋转坐标系再测，
        否则旋转过的图标永远摸不到缩放边框。
        """
        pos = self._map_to_local(pos)
        # 用"没抬起来时"的边框尺寸判定：悬停时窗口会往上长一截，那截不算边框
        rest_w, rest_h = self._rest_size()
        rect = QRect(0, 0, max(1, rest_w), max(1, rest_h))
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

    # -- 拖放收纳（文件 / 快捷方式拖到这个图标上松手 = 收进该分类文件夹） -------

    @staticmethod
    def _local_paths(mime) -> list[str]:
        """从拖放数据里取本地路径（桌面/资源管理器拖过来的都是 file:// 列表）。"""
        paths: list[str] = []
        try:
            if not mime or not mime.hasUrls():
                return paths
            for url in mime.urls():
                path = url.toLocalFile() if url.isLocalFile() else ""
                if path:
                    paths.append(str(path))
        except Exception:  # noqa: BLE001 - 拖放数据来自外部进程，别让它拖垮界面
            return []
        return paths

    def _set_drop_active(self, active: bool) -> None:
        active = bool(active)
        if self._drop_active == active:
            return
        self._drop_active = active
        self._refresh()

    def dragEnterEvent(self, ev) -> None:  # noqa: N802
        if not self._local_paths(ev.mimeData()):
            ev.ignore()
            return
        self._set_drop_active(True)
        # 只声明"复制"：真正的移动 / 生成快捷方式由 controller 自己做，
        # 让系统再替我们移动一次会把源文件删掉（重复操作）
        ev.setDropAction(Qt.DropAction.CopyAction)
        ev.accept()

    def dragMoveEvent(self, ev) -> None:  # noqa: N802
        if not self._local_paths(ev.mimeData()):
            ev.ignore()
            return
        ev.setDropAction(Qt.DropAction.CopyAction)
        ev.accept()

    def dragLeaveEvent(self, ev) -> None:  # noqa: N802
        self._set_drop_active(False)
        ev.accept()

    def dropEvent(self, ev) -> None:  # noqa: N802
        paths = self._local_paths(ev.mimeData())
        self._set_drop_active(False)
        if not paths:
            ev.ignore()
            return
        ev.setDropAction(Qt.DropAction.CopyAction)
        ev.accept()
        self.files_dropped.emit(self.cat_id, paths)

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton:
            # 先把自己摆回"没抬起来"的实位（视觉上完全不动，长出来的那截收回、
            # 内容跟着补偿），这样后面的缩放/拖动算的窗口尺寸就是真实边框尺寸。
            self._set_hover_lift_now(0.0)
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
                # 窗口式缩放：记下起始外框，并把鼠标位移换算到"未旋转的边框坐标系"
                self._resize_start = QRect(self._base_gx, self._base_gy, self.width(), self.height())
                transform = self._rotation_transform()
                self._resize_inverse = None if transform.isIdentity() else transform.inverted()[0]
                self._resize_origin = self._to_frame_space(self._press_global)
                self._last_preview = (self._resize_start.x(), self._resize_start.y(),
                                      self._resize_start.width(), self._resize_start.height())
                # 缩放一开始就在醒目位置提示旋转快捷键。
                self.operation_hint.emit(self._resize_hint(), self._press_global)
            else:
                self._mode = "drag"
                self._dragging = False
            # 开始交互就把"抬起"收回去（前面已收回，这里只是兜底保证贴着实位走）
            if self._hover_t > 0.0 or self._lift_grown > 0.0:
                self._set_hover_lift_now(0.0)
            self.pressed.emit(self.cat_id)
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        if not self._pressed:
            # 兜底：嵌入桌面的分层窗口偶尔收不到 Enter 事件，鼠标一动也把
            # "抬起"补上（不按移动距离判定，纯视觉，不影响点击/拖动）。
            if self._hover_t < 0.999:
                self._animate_lift(1.0)
            edge = self._edge_at(self._mouse_pos(ev)) if self._draggable else ""
            self.setCursor(self._edge_cursor(edge))
            # 鼠标贴近边框 → 边框高亮，明确提示"这里可以缩放"
            if edge != self._hover_edge:
                self._hover_edge = edge
                self._refresh()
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
            # 像普通窗口一样：左右边只改宽、上下边只改高、四个角两者都改，
            # 不按比例；被拖动的那条边跟着鼠标走，对侧边保持不动。
            frame = self._to_frame_space(now)
            rect = self._resized_rect(
                self._resize_edge,
                frame.x() - self._resize_origin.x(),
                frame.y() - self._resize_origin.y(),
            )
            preview = (rect.x(), rect.y(), rect.width(), rect.height())
            if preview != self._last_preview:
                self._last_preview = preview
                if self._geometry_callback is not None:
                    self._geometry_callback(self.cat_id, *preview)
                # 缩放预览必须同步重绘，否则嵌入子窗口里看不到实时变化。
                self._refresh()
                self.operation_hint.emit(resize_hint_text(*self._image_area_of(rect.width(), rect.height())), now)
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
                # 以最后计算出的预览外框为准（不依赖回调是否已把几何应用上去）
                width, height = self._image_area_of(self._last_preview[2], self._last_preview[3])
                self.resize_finished.emit(self.cat_id, int(width))
                self.size_changed.emit(self.cat_id, int(width), int(height))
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
            # 松手后鼠标如果还停在图标上，抬起效果接着回来（交互期间是压平的）
            if self.underMouse():
                self._animate_lift(1.0)
        ev.accept()

    def contextMenuEvent(self, ev) -> None:  # noqa: N802
        pos = self._mouse_global(ev) if hasattr(ev, "globalPosition") else QCursor.pos()
        self.context_menu_requested.emit(self.cat_id, pos)
        ev.accept()

    def anchor_global_rect(self) -> QRect:
        """本图标在屏幕上的矩形（逻辑坐标）；右键设置浮窗据此避开它。"""
        try:
            return QRect(self.mapToGlobal(QPoint(0, 0)), self.size())
        except Exception:  # pragma: no cover - 窗口已销毁时无需锚点
            return QRect()

    def leaveEvent(self, ev) -> None:  # noqa: N802
        super().leaveEvent(ev)
        if self._hover_edge:
            self._hover_edge = ""
            self._refresh()
        self._animate_lift(0.0)      # 鼠标离开 → 缓缓落回原位

    # -- 绘制 ---------------------------------------------------------------

    def _sector_points(self, inset: float = 0.0) -> list[QPointF]:
        start, end = self._angle - self._span / 2.0, self._angle + self._span / 2.0
        outer = self._outer_radius - inset
        inner = self._inner_radius + inset
        if outer <= inner + 1.0:  # 环太窄，缩不进去就按原几何描边
            outer, inner = self._outer_radius, self._inner_radius
        steps = 24
        points: list[QPointF] = []
        for i in range(steps + 1):
            a = start + (end - start) * i / steps
            points.append(QPointF(
                self._shape_cx + outer * math.cos(a),
                self._shape_cy + outer * math.sin(a),
            ))
        for i in range(steps, -1, -1):
            a = start + (end - start) * i / steps
            points.append(QPointF(
                self._shape_cx + inner * math.cos(a),
                self._shape_cy + inner * math.sin(a),
            ))
        return points

    def _base_shape_path(self, inset: float = 0.0,
                         box: QRect | None = None) -> QPainterPath:
        """未旋转的边框路径（绘制内容裁剪用；与 _shape_path 同一几何）。

        ``inset`` 只给描边用：路径向内缩，线宽才不会被窗口边界 / 遮罩切掉。
        ``box`` 只给悬停抬起用：方框类图标把高度收掉几个像素画，宽高不变形。
        """
        rect = box if box is not None else self.rect()
        if self._shape == "ring_sector" and self._outer_radius > 0:
            return _rounded_polygon(
                self._sector_points(inset), max(3.0, min(10.0, rect.width() / 40.0))
            )
        if self._shape == "center" and self._outer_radius > 0:
            path = QPainterPath()
            r = max(0.5, self._outer_radius - inset)
            path.addEllipse(QPointF(self._shape_cx, self._shape_cy), r, r)
            return path
        radius = max(1.0, min(RADIUS, rect.width() / 4.0, rect.height() / 4.0))
        path = QPainterPath()
        inner = rect.adjusted(1, 1, -1, -1)
        if inset > 0:
            inner = inner.adjusted(inset, inset, -inset, -inset)
            if inner.width() < 1 or inner.height() < 1:
                inner = rect.adjusted(1, 1, -1, -1)
        path.addRoundedRect(inner, radius, radius)
        return path

    def _stroke_path(self, inset: float, box: QRect | None = None) -> QPainterPath:
        """描边用路径：向内缩后套上同一旋转，整条线都落在遮罩内。"""
        path = self._base_shape_path(inset, box)
        transform = self._rotation_transform()
        if not transform.isIdentity():
            path = transform.map(path)
        return path

    def _shape_path(self, box: QRect | None = None) -> QPainterPath:
        path = self._base_shape_path(0.0, box)
        # 边框与内容作为刚体一起旋转（含收缩），mask / 命中 / 绘制共用。
        transform = self._rotation_transform()
        if not transform.isIdentity():
            path = transform.map(path)
        return path

    def _update_mask(self) -> None:
        if self._shape not in ("ring_sector", "center"):
            self.clearMask()
            return
        if self.width() < 2 or self.height() < 2:
            return
        polygon = self._shape_path().toFillPolygon()
        self.setMask(QRegion(QPolygon([QPoint(round(p.x()), round(p.y())) for p in polygon])))

    def _content_rects(self, box: QRect | None = None) -> tuple[QRect, QRect]:
        """返回图标区与文字区；圆环内容沿扇形半径方向放置。

        ``box`` 只给悬停抬起用（方框高度收掉几个像素），平时就是 ``self.rect()``。
        """
        rect = box if box is not None else self.rect()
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
        # 图标与边框的距离、文字行高度都可以逐图标调整（未设置 = 默认值）
        pad = self._pad_px()
        label_h = self._label_px()
        # 图片永远居中在外框里（水平 + 垂直都是边框正中）：拖边框放大缩小时只动边框，
        # 图片相对边框的位置一丝不变。旧实现把图片居中在"边框减去文字行"的那块区域里，
        # 图始终比边框中心高 11px 左右，圆形图标看着就是"偏上、不正"。
        side = int(self._content_px or DEFAULT_ICON_PX)
        icon = QRect(0, 0, side, side)
        icon.moveCenter(rect.center())
        # 文字条贴在被选中的那条边：上下是横排文字行，左右是竖排文字列。
        # 文字只画在这条里，装不下的部分由 paintEvent 的裁剪直接切掉。
        # 靠边框的那一侧再让开几个像素（含悬停加粗的描边），保证文字永远压不到边框线上。
        inset = int(HOVER_BORDER_WIDTH_PX) + 1
        thin = max(0, label_h - inset)
        if self._label_side == "top":
            label = QRect(pad, inset, max(0, rect.width() - 2 * pad), thin)
        elif self._label_side == "left":
            label = QRect(inset, pad, thin, max(0, rect.height() - 2 * pad))
        elif self._label_side == "right":
            label = QRect(max(0, rect.width() - label_h), pad, thin,
                          max(0, rect.height() - 2 * pad))
        else:
            label = QRect(pad, max(0, rect.height() - label_h),
                          max(0, rect.width() - 2 * pad), thin)
        return icon, label

    def paintEvent(self, ev) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        if rect.width() < 2 or rect.height() < 2:
            painter.end()
            return

        # 悬停抬起：整块（边框 + 图标 + 文字）当刚体往上平移，四个方向的文字
        # 都跟着一起飘。窗口悬停时已经往上长高了 _lift_grown 像素（_grow_up），
        # 这里把这一截补回去：静止时内容落在用户摆的原位，抬起来时内容顶到
        # 窗口最上沿 —— 全程完整，上边框线不会被裁。
        lift = self._hover_lift_px()
        offset = max(0.0, float(self._lift_grown) - lift)
        rest_w, rest_h = self._rest_size()
        frame_box = QRect(0, 0, max(1, rest_w), max(1, rest_h))
        if offset > 0.01:
            painter.translate(0.0, offset)
        elif lift > 0.01 and self._shape != "rounded":
            # 圆环扇形 / 中心圆没有方框可长（几何由半径算出来），改用以底边为
            # 基准统一缩放 + 上移的等效做法：半径仍是正圆，不会变扁。
            w, h = float(frame_box.width()), float(frame_box.height())
            scale = max(0.5, (h - lift) / h)
            painter.translate(0.0, -lift)
            painter.translate(w / 2.0, h)
            painter.scale(scale, scale)
            painter.translate(-w / 2.0, -h)

        path = self._shape_path(frame_box)
        alpha = 0 if self._background_style == "transparent" else int(255 * self._background_opacity / 100)
        # 命中底：图标窗口是分层窗口，系统按像素 alpha 判命中，alpha=0 的像素等于
        # "这里没有窗口"，鼠标直接落到桌面 —— 用户在图标图片与边框之间的空白处
        # 就收不到 Enter，看着像"只有图标图能触发悬停"。
        hit_fill = QColor(self._background_color)
        if not hit_fill.isValid():
            hit_fill = QColor("#000000")
        hit_fill.setAlpha(HIT_FILL_ALPHA)
        if alpha <= 0:
            painter.fillPath(path, hit_fill)
        # 上浮时整块往上挪了 lift，原位最下面会腾出一条空档：那条空档也必须铺上
        # 命中底，否则鼠标停在那里的瞬间被判成桌面 → 收回 → 又命中 → 无限抽搐。
        band_top = int(round(offset)) + frame_box.height()
        if self.height() > band_top:
            painter.fillRect(QRect(0, band_top, self.width(), self.height() - band_top), hit_fill)
        if alpha > 0:
            base = QColor(self._background_color)
            base.setAlpha(alpha)
            if self._background_style == "glass":
                gradient = QLinearGradient(0, 0, 0, max(1, frame_box.height()))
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
        # 背景全透明时只剩这一圈线，透明度不够会淡到发虚、看着"边框不完整"
        transparent_bg = self._background_style == "transparent"
        if transparent_bg:
            border.setAlpha(max(border.alpha(), TRANSPARENT_BORDER_ALPHA))
        # 自定义边框颜色：只换色相，透明度仍按背景样式走（透明底要够实）
        if self._border_color:
            custom_border = QColor(self._border_color)
            if custom_border.isValid():
                custom_border.setAlpha(border.alpha())
                border = custom_border
        # 无边框模式优先级最高：任何状态（包括鼠标贴在边框上的高亮）都不描边，
        # 可缩放只靠光标变成箭头提示——用户口径是"打开就完全看不到边框"。
        hover = bool(self._hover_edge) and self._draggable and not transparent_bg
        if self._borderless:
            pass
        elif hover:
            # 鼠标贴在缩放边框上：加亮加粗，和缩放箭头光标一起给出反馈
            border = QColor(255, 255, 255, 235)
            pen = QPen(border)
            pen.setWidthF(HOVER_BORDER_WIDTH_PX)
            painter.setPen(pen)
            painter.drawPath(self._stroke_path(HOVER_BORDER_WIDTH_PX / 2.0, frame_box))
        else:
            width = BORDER_WIDTH_PX if transparent_bg else 1.0
            pen = QPen(border)
            pen.setWidthF(width)
            painter.setPen(pen)
            # 描边路径向内缩半个线宽：否则一半线宽被窗口边界/遮罩切掉，线条残缺
            painter.drawPath(self._stroke_path(width / 2.0, frame_box))

        # 拖放收纳：文件悬停在这个图标上时整圈亮蓝，告诉用户"松手就收进这里"。
        # 无边框模式也照画——这是临时反馈，不是常驻边框。
        if self._drop_active:
            accent = QPen(QColor(DROP_ACCENT_COLOR))
            accent.setWidthF(HOVER_BORDER_WIDTH_PX + 1.5)
            painter.setPen(accent)
            painter.drawPath(self._stroke_path((HOVER_BORDER_WIDTH_PX + 1.5) / 2.0, frame_box))

        icon_area, label_rect = self._content_rects(frame_box)
        bg = self._background_color
        luminance = (0.299 * bg.red() + 0.587 * bg.green() + 0.114 * bg.blue()) / 255.0
        text_color = QColor(32, 38, 48) if luminance > 0.62 else QColor(245, 247, 250)
        if self._label_color:
            custom = QColor(self._label_color)
            if custom.isValid():
                text_color = custom
        # 图标与文字在边框的同一旋转/收缩变换里绘制——整体作为刚体旋转。
        painter.save()
        transform = self._rotation_transform()
        if not transform.isIdentity():
            painter.setTransform(transform, combine=True)
        # 图标可以被"图标大小"放大到比边框还大：超出边框的部分直接裁掉，
        # 边框尺寸不受影响（裁剪路径与边框同一几何、同一旋转）。
        painter.setClipPath(self._base_shape_path(0.0, frame_box))
        if not self._pixmap.isNull() and icon_area.width() > 0 and icon_area.height() > 0:
            # 内容盒子固定为"图标大小"那一格正方形（居中于图标区），与边框无关：
            # 拖边框放大缩小只动边框，图标本体尺寸不变，装不下就被上面的裁剪切掉。
            side = int(self._content_px or DEFAULT_ICON_PX)
            box = QRect(0, 0, side, side)
            box.moveCenter(icon_area.center())
            # 按屏幕 dpr 备足物理像素再画，否则 125% / 150% 屏上等于用小图放大（发糊）
            target, pos = centered_pixmap(self._pixmap, box, self.devicePixelRatioF())
            if self._icon_opacity < 100:
                painter.setOpacity(max(0.0, self._icon_opacity / 100.0))
            painter.drawPixmap(pos, target)
            painter.setOpacity(1.0)
        elif icon_area.width() > 0 and icon_area.height() > 0:
            painter.setPen(text_color)
            painter.drawText(icon_area, Qt.AlignmentFlag.AlignCenter, "?")

        if self._font_px > 0:
            font = painter.font()
            font.setPixelSize(self._font_px)
            painter.setFont(font)
        # 文字只按自己的字号画，不缩放也不省略：边框装不下的部分直接裁掉。
        painter.setClipRect(label_rect)
        painter.setPen(text_color)
        # 文字不透明度：只作用于文字，不动图标与背景
        if self._label_opacity < 100:
            painter.setOpacity(max(0.0, self._label_opacity / 100.0))
        if self._label_side in ("left", "right"):
            # 竖排：一个字占一格、从上往下排（汉字竖排的正常样子，字形保持正向）。
            # 装不下的字落在文字条外，被上面的裁剪连同超出边框的部分一起切掉。
            fm = painter.fontMetrics()
            step = max(1, fm.height())
            count = len(self.label or "")
            start = label_rect.center().y() - (step * count) // 2
            for i, ch in enumerate(self.label or ""):
                cell = QRect(label_rect.left(), start + i * step,
                             label_rect.width(), step)
                painter.drawText(cell, Qt.AlignmentFlag.AlignCenter, ch)
        else:
            painter.drawText(
                label_rect,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
                self.label,
            )
        painter.setOpacity(1.0)
        painter.restore()
        painter.end()
