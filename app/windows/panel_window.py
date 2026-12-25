"""PanelWindow：半透明圆角面板窗口（v1.5：毛玻璃 + 缩放缓入 + 关闭兜底）。

## 背景绘制（硬约束）

- 背景一律在 ``paintEvent`` 里画，**严禁** ``setWindowOpacity`` /
  ``QGraphicsOpacityEffect``（那会把子控件一起淡掉，opacity=0 时整块面板消失）。
  淡入用的是 painter 级 ``setOpacity``，只影响背景层，不影响子控件。
- ``material == "blur"``（v1.5 默认）：截屏 → 裁剪面板区域 → 降采样 1/8 →
  平滑放大回来（经典降采样模糊，视觉等效高斯，实测与高斯无差别但成本 < 10ms），
  再叠加 ``cat.bg_color`` + ``cat.opacity`` 的 tint，最后加 1px 顶部高光 + 内侧
  暗边做玻璃厚度感。
- ``material == "solid"``：v1.4 行为（纯 ``cat.bg_color`` 填充）。
- ``cat.opacity == 0`` 时**连模糊底图一起不画**：保持"只剩内容"的既有语义
  （模糊底属于背景，不是内容）。

## 关闭路径（四条，互不排斥）

| 原因 | 触发 | 实现 |
|---|---|---|
| ``deactivate`` | 点其他应用/桌面/任务栏（Qt 激活事件） | ``event()`` + ``changeEvent()`` → 120ms 复核；``GRACE_MS`` 内的失活**作废** |
| ``click-outside`` | 面板外左键按下（**不依赖 Qt 激活事件**） | ``OutsideClickWatcher`` 40ms 轮询 |
| ``focus-lost`` | 曾经是前台，之后持续 ≥180ms 不是 | 同上 |
| ``esc`` | 键盘 Esc | ``keyPressEvent`` |

为什么必须有 ``click-outside``：面板由 SAO Utils 唤起后台进程，Windows 前台锁定
常让 ``SetForegroundWindow`` 失败 → 面板从未成为前台 → 点桌面**没有**任何激活
事件 → 前两条路径全线失效（实测 100% 复现，见 ``tests/probe_close_bug.py``）。
"""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QGuiApplication,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.config import MATERIAL_BLUR, CategoryConfig
from app.panel_model import PanelModel
from app.win32 import input_watch
from app.windows.panel_grid import PanelGrid
from app.windows.panel_watch import GRACE_MS, OutsideClickWatcher, SystemInputSource

logger = logging.getLogger(__name__)

MIN_W = 240
MIN_H = 160
EDGE = 6          # 边缘拉伸带宽度（px）
HEADER_H = 36     # 标题拖动区高度
CLOSE_DELAY_MS = 120

# 开场宽限（秒）：**从 panel_watch.GRACE_MS 派生**，绝不另写一个 0.3。
# 两条关闭路径（轮询侧 / 激活事件侧）必须共用一个 300ms，否则将来一个人改 300、
# 一个人改 250 就悄悄漂移，而且只在特定竞态下才表现出来，极难查。
SHOW_GRACE_S = GRACE_MS / 1000.0

# -- v1.5 外观动画 ---------------------------------------------------------
SCALE_START = 0.94        # 出现时从 94% 缩放到 100%
# 出现动画时长：用户要求"放慢到现在的 0.7 倍速，帧率不变，要优雅的过渡"。
# 原来是 140ms，140 / 0.7 ≈ 200ms。Qt 的动画统一按 ~16ms（≈60fps）推进，
# 只拉长总时长、帧率不变 —— 所以是"更从容地展开"，不是"变卡"。
FADE_IN_MS = 200
FADE_OUT_MS = 80          # 关闭动画时长（可选）
# 收起动画：把"展开"倒放一遍（100%→94% + 背景 alpha→0），所以时长与 FADE_IN_MS 相同、
# 缓动取反（InCubic）。首次展开是从图标方向长出来，收起就往那个方向缩回去。
COLLAPSE_MS = FADE_IN_MS
BLUR_DOWNSCALE = 8        # 模糊降采样倍数（1/8 → 平滑放大）
RECAPTURE_DEBOUNCE_MS = 150   # 几何变化后重新截屏的去抖

REASON_DEACTIVATE = "deactivate"
REASON_ESC = "esc"
REASON_PROGRAMMATIC = "programmatic"
# 外点检测的原因值（与 panel_watch 里保持一致；钉住时这类关闭要被忽略）
REASON_CLICK_OUTSIDE = "click-outside"
# 用户再点一次同一分类的桌面图标 → 主动收起（走倒放动画）
REASON_TOGGLE = "toggle"

# QWidget 的"尺寸自由"上限（Qt 用法：把 min/max 都设成它 = 解除固定尺寸）
GRID_FLEX_MAX = 16777215


def _edge_cursor(edge: str) -> Qt.CursorShape:
    if edge in ("N", "S"):
        return Qt.CursorShape.SizeVerCursor
    if edge in ("E", "W"):
        return Qt.CursorShape.SizeHorCursor
    if edge in ("NE", "SW"):
        return Qt.CursorShape.SizeBDiagCursor
    if edge in ("NW", "SE"):
        return Qt.CursorShape.SizeFDiagCursor
    return Qt.CursorShape.ArrowCursor


class PositionDragMask(QWidget):
    """盖在面板上的一层"抓取膜"：生效时内部一律点不到，整块面板只能拖。

    用户要求（3.5.9）：「由我决定弹出位置」勾上后，面板里点图标、点按钮全部
    失效，只能拿鼠标把整块面板拖到屏幕任意位置；松手立刻把坐标报上去（实时
    保存），下次打开就固定在这个位置。

    为什么用一层膜而不是逐个禁用控件：面板内部有网格、标题、两个按钮、边缘
    拉伸区，逐个禁用既容易漏，又会改掉它们自己的光标/悬停样式；一层透明膜
    盖住以后，所有鼠标事件都落在膜上，行为唯一、可预期。
    """

    #: 松手时的窗口左上角（全局逻辑坐标）
    released = Signal(QPoint)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.SizeAllCursor)
        self.setToolTip("拖动面板到想要的位置，松手即保存")
        self._grab_offset: QPoint | None = None

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            win = self.window()
            self._grab_offset = (event.globalPosition().toPoint()
                                 - win.frameGeometry().topLeft())
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        event.accept()      # 吞掉：下面任何控件都收不到这次点击

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._grab_offset is None:
            event.accept()
            return
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            event.accept()
            return
        target = event.globalPosition().toPoint() - self._grab_offset
        self.window().move(target)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._grab_offset is not None and event.button() == Qt.MouseButton.LeftButton:
            self._grab_offset = None
            self.setCursor(Qt.CursorShape.SizeAllCursor)
            self.released.emit(self.window().pos())
        event.accept()


def scaled_rect(rect: QRect, origin: QPointF, factor: float) -> QRect:
    """以 ``origin`` 为不动点把矩形缩放 ``factor`` 倍（纯函数，便于单测）。

    Args:
        rect: 目标矩形（动画终点）。
        origin: 不动点（全局坐标）。锚点模式下取"锚点被 clamp 进矩形后的点"，
            于是面板看起来是**从图标方向展开**的，而不是从屏幕中心。
        factor: 缩放系数（``SCALE_START`` = 0.94）。

    Returns:
        缩放后的矩形（宽高至少 1px）。
    """
    w = max(1, int(round(rect.width() * factor)))
    h = max(1, int(round(rect.height() * factor)))
    left = origin.x() + (rect.left() - origin.x()) * factor
    top = origin.y() + (rect.top() - origin.y()) * factor
    return QRect(int(round(left)), int(round(top)), w, h)


def image_looks_blank(img: QImage) -> bool:
    """截图是否"全黑/全透明"（远程桌面、UAC 保护、锁屏时常见）。

    9 点采样即可：只要有一个采样点有可见亮度就认为有效。这样既避开"整屏
    黑屏被当成有效底图"（面板变成一块黑玻璃），也不会因为某个点恰好是
    纯黑而误判。
    """
    if img is None or img.isNull():
        return True
    w, h = img.width(), img.height()
    if w <= 0 or h <= 0:
        return True
    for i in range(9):
        x = min(w - 1, max(0, int(w * ((i % 3) + 0.5) / 3.0)))
        y = min(h - 1, max(0, int(h * ((i // 3) + 0.5) / 3.0)))
        color = QColor.fromRgba(int(img.pixel(x, y)))
        if color.alpha() > 0 and (color.red() + color.green() + color.blue()) > 12:
            return False
    return True


class PanelWindow(QWidget):
    """一个分类的面板（同时只存在一个，由 AppController 管理）。"""

    closed = Signal(str)                    # cat_id
    open_folder_requested = Signal(str)     # cat_id
    settings_requested = Signal(str)        # cat_id：右下角「面板设置」
    resized = Signal(str, int, int)         # cat_id, w, h
    position_committed = Signal(int, int)   # 手动摆位松手的全局坐标 (x, y)

    def __init__(self, cat: CategoryConfig, item_px: int, icon_cache,
                 edit_press_ms: int = 400, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.cat = cat
        self.close_reason = ""              # 关闭原因（deactivate/click-outside/…）
        self.setMouseTracking(True)  # 无按键时也要收到 move 以更新光标
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # 注意：面板不加 WA_ShowWithoutActivating / NOACTIVATE —— 它必须能
        # 接收焦点才能实现 Esc 关闭与失焦关闭。

        # -- 背景（毛玻璃底图 / 淡入系数） ---------------------------------
        self._backdrop: QPixmap | None = None
        # 模糊底图的平均亮度缓存（换底图时清空）：文字黑/白靠它决定
        self._backdrop_lum_cache: float | None = None
        # 最近一次成功截到的底图：切回毛玻璃时直接复用，免得 hide/show 再截一次。
        # （hide/show 会重新武装"点外面关闭"的轮询，还必然闪一下，能免则免）
        self._backdrop_cache: QPixmap | None = None
        self._backdrop_dirty: bool = True
        self._fade: float = 1.0             # 背景 alpha 系数 0..1（禁用窗口透明度）
        self._fade_pending: bool = False    # prepare_show 之后、animate_show 之前
        self._closing: bool = False
        # show() 的单调时钟戳（秒）。用于 deactivate 路径的开场宽限：
        # 0.0 表示"从未 show 过"，此时宽限判定必然早已过期 → 直接走原有判死逻辑，
        # 与 v1.4 行为一致（这条宽限只会**少关**，不会多关）。
        self._shown_at: float = 0.0
        # 最近一次"失活事件"**发生**的单调时刻（秒），0.0 表示从未收到过失活事件。
        # ⚠️ 宽限判据必须用它，而不是 _check_deactivate 被调用时的 time.monotonic()：
        # singleShot(120ms) 让"检查时刻"必然晚于"事件时刻"，而 show() 之后主线程
        # 并不空闲（毛玻璃截屏 6–12ms + 缩放淡入 FADE_IN_MS + 首次建 PanelModel ~293ms），
        # 定时器完全可能被压到 300ms 之后才执行 → 打开手势造成的那次失活在检查时
        # 看起来"已经过了宽限"→ 面板一闪而过。这正是 P0-1 的同一场景。
        self._deactivate_at: float = 0.0
        # 钉住：面板设置对话框在改尺寸时，用户要一边看面板一边调，
        # 这期间面板绝不能被"失焦/点外面"关掉（见 pin_open）。
        self._pinned: bool = False
        # 摆位锁定（「由我决定弹出位置」）：内部点不到，只能拖整块面板
        self._pos_locked: bool = False
        self._last_blur_ms: float = 0.0
        self._final_geom = QRect()
        self._anim_start_geom = QRect()
        # 展开时的缩放不动点：收起要"倒放"，必须往同一个点缩回去，所以存下来复用。
        self._anim_origin: QPointF | None = None
        # 收起动画是否已经跑完（几何那一段）；淡出与几何两段都完才真正 close。
        self._collapse_geom_done: bool = True
        self._collapse_fade_done: bool = True
        # 动画期间是否把网格钉在"展开后"的尺寸上（见 _freeze_grid_layout）
        self._grid_frozen = False

        # 网格
        self.grid = PanelGrid(item_px=item_px, icon_cache=icon_cache,
                              edit_press_ms=edit_press_ms)

        # 标题区
        self._title = QLabel(cat.label)
        self._title.setStyleSheet("font-weight: 600;")
        self._title.setFixedHeight(HEADER_H - 8)

        # 底部入口：面板设置（左）+ 打开此文件夹（右）
        self._settings_btn = QPushButton("面板设置")
        self._settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._settings_btn.setFixedHeight(26)
        self._settings_btn.setToolTip("打开这个分类的面板设置（图标、文字、边框、风格）")

        self._folder_btn = QPushButton("打开此文件夹")
        self._folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._folder_btn.setFixedHeight(26)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 4, 0, 0)
        btn_row.addStretch(1)
        btn_row.addWidget(self._settings_btn)
        btn_row.addWidget(self._folder_btn)

        m = 6 if cat.radius > 0 else 2
        layout = QVBoxLayout(self)
        layout.setContentsMargins(m + 6, m + 4, m + 6, m + 4)
        layout.setSpacing(4)
        layout.addWidget(self._title)
        layout.addWidget(self.grid, 1)
        layout.addLayout(btn_row)

        self._folder_btn.clicked.connect(self._on_open_folder)
        self._settings_btn.clicked.connect(self._on_open_settings)
        # 编辑态标题提示：抖动之外唯一的文字反馈，同时让"Esc 退出"可被发现
        self.grid.edit_mode_changed.connect(self._on_grid_edit_mode_changed)

        # -- 光标统一管理（Bug 修复：子控件上 mouseMove 不经过面板） --------
        # 必须在全部子控件创建完成后调用（见 _install_cursor_watch 的注释）。
        self._install_cursor_watch()

        # 拉伸/移动状态
        self._resize_edge = ""
        self._moving = False
        self._press_global = QPoint()
        self._start_geom = QRect()
        self._start_pos = QPoint()

        # -- 手动摆位的抓取膜（「由我决定弹出位置」） -----------------------
        # 必须最后建、最后 raise：它要盖在网格/标题/按钮之上，内部才点不到。
        self._drag_mask = PositionDragMask(self)
        self._drag_mask.hide()
        self._drag_mask.released.connect(self._on_drag_released)

        w = max(MIN_W, int(cat.panel_w))
        h = max(MIN_H, int(cat.panel_h))
        self.resize(w, h)
        self._apply_text_colors()

        # -- 关闭兜底轮询（不依赖 Qt 激活事件） ---------------------------
        self._watch = OutsideClickWatcher(
            self._panel_rect,
            source=SystemInputSource(lambda: int(self.winId())),
            parent=self,
        )
        self._watch.triggered.connect(self.close_with_reason)

        # -- 动画 ---------------------------------------------------------
        self._geom_anim = QPropertyAnimation(self, b"geometry", self)
        self._geom_anim.setDuration(FADE_IN_MS)
        self._geom_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._geom_anim.finished.connect(self._on_geom_anim_finished)
        self._fade_anim = QVariantAnimation(self)
        self._fade_anim.setDuration(FADE_IN_MS)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.valueChanged.connect(self._on_fade_value)
        self._fade_anim.finished.connect(self._on_fade_finished)
        self._fade_out_anim = QVariantAnimation(self)
        self._fade_out_anim.setDuration(FADE_OUT_MS)
        self._fade_out_anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._fade_out_anim.valueChanged.connect(self._on_fade_value)
        self._fade_out_anim.finished.connect(self._on_fade_out_finished)
        # 收起动画：几何 100%→94%（就是 _geom_anim 的倒放），单独一个动画对象，
        # 免得和展开动画共用 start/end 值互相踩。
        self._geom_out_anim = QPropertyAnimation(self, b"geometry", self)
        self._geom_out_anim.setDuration(COLLAPSE_MS)
        self._geom_out_anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._geom_out_anim.finished.connect(self._on_geom_out_finished)

        self._recapture_timer = QTimer(self)
        self._recapture_timer.setSingleShot(True)
        self._recapture_timer.setInterval(RECAPTURE_DEBOUNCE_MS)
        self._recapture_timer.timeout.connect(self._on_recapture_timeout)

    # -- 文字颜色随背景明暗自动切换 -------------------------------------------

    def _apply_text_colors(self) -> None:
        """按"面板看上去到底是什么底色"选文字颜色（深底浅字 / 浅底深字）。

        只看 ``bg_color`` 是不够的：毛玻璃模式下真正的底色是"背景色按透明度叠在
        截到的桌面模糊图上"，桌面一深，浅色背景也会变成深灰，黑字就糊在里头看
        不见了（用户实测反馈）。所以这里把底图平均亮度也按透明度加权算进来。
        """
        lum = self._effective_background_lum()
        is_dark_bg = lum < 128
        # 方向：深色底配浅字，浅色底配深字（先保对比度，再谈好看）
        fg = "#FFFFFF" if is_dark_bg else "#171B22"
        # hover：深底 → 纯白（更亮），浅底 → 纯黑（更深）
        hover_fg = "#FFFFFF" if is_dark_bg else "#000000"
        self._title.setStyleSheet(f"font-weight: 600; color: {fg}; background: transparent;")
        _btn_qss = (
            "QPushButton { background: rgba(127,127,127,60); color: %s; "
            "border: none; border-radius: 5px; padding: 2px 12px; } "
            "QPushButton:hover { background: rgba(127,127,127,100); }" % fg
        )
        self._folder_btn.setStyleSheet(_btn_qss)
        self._settings_btn.setStyleSheet(_btn_qss)
        self.grid.set_hover_colors(fg, hover_fg)

    def _effective_background_lum(self) -> float:
        """面板"看上去"的背景亮度 0–255：背景色与模糊底图按透明度加权。"""
        color = QColor(self.cat.bg_color)
        bg_lum = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
        coverage = max(0.0, min(1.0, float(self.cat.opacity) / 100.0))
        backdrop_lum = self._backdrop_lum()
        if backdrop_lum is None:
            return bg_lum
        return bg_lum * coverage + backdrop_lum * (1.0 - coverage)

    def _backdrop_lum(self) -> float | None:
        """模糊底图的平均亮度（缓存；没底图时返回 None）。"""
        if self._backdrop is None or self._backdrop.isNull():
            return None
        if self._backdrop_lum_cache is not None:
            return self._backdrop_lum_cache
        try:
            tiny = self._backdrop.toImage().scaled(
                1, 1, Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            px = QColor(tiny.pixel(0, 0))
            lum = 0.299 * px.red() + 0.587 * px.green() + 0.114 * px.blue()
        except Exception:  # noqa: BLE001 - 算亮度失败就当没有底图
            return None
        self._backdrop_lum_cache = lum
        return lum

    # -- 模型与定位 ----------------------------------------------------------

    def set_model(self, panel_model: PanelModel) -> None:
        """绑定面板数据模型。"""
        self.grid.set_model(panel_model)

    # -- 设置期间的"钉住"与实时外观 -------------------------------------------

    def pin_open(self, pinned: bool = True) -> None:
        """钉住面板：设置对话框打开期间，不因失焦 / 点外面被关掉。

        解除时重新给一次开场宽限：对话框关闭往往伴随一次失活事件，不重置
        ``_shown_at`` 就会被判成"用户走开了"，面板在设置一关时立刻消失。
        """
        self._pinned = bool(pinned)
        if self._pinned:
            self._deactivate_at = 0.0
            self._watch.stop()          # 连外点检测也停：调尺寸时点哪都不该关
            return
        if self.isVisible():
            self._shown_at = time.monotonic()
            self._deactivate_at = 0.0
            if not self._pos_locked:     # 还在摆位就别把外点检测装回来
                self._watch.start()

    @property
    def pinned(self) -> bool:
        return self._pinned

    def refresh_title(self) -> None:
        """按 cat.label 重刷标题（设置里改了分类名时用）。"""
        if not self.grid.edit_mode:
            self._title.setText(self.cat.label)

    def apply_appearance(self) -> None:
        """把 ``cat`` 上的外观当场刷到面板（设置对话框实时预览用）。

        覆盖：圆角（连带布局内边距）、背景色、透明度、材质、文字颜色。
        材质切换需要重截底图——那是唯一会闪一下的操作，其余都是纯重绘。
        """
        was_blur = self.has_blur
        need_backdrop = bool(was_blur) != self._use_blur()
        m = 6 if self.cat.radius > 0 else 2
        layout = self.layout()
        if layout is not None:
            layout.setContentsMargins(m + 6, m + 4, m + 6, m + 4)
            layout.invalidate()
        self._apply_text_colors()
        if need_backdrop:
            self._refresh_backdrop_live()
        self.update()

    def _refresh_backdrop_live(self) -> None:
        """可见状态下重截底图：优先复用上次截到的图，实在没有再藏一帧重截。

        只有"面板本来就是纯色打开的、第一次切毛玻璃"才会走 hide/show 那条路。
        复用缓存几乎没有代价：面板位置没变，缓存就是它身后那块桌面。
        """
        if not self._use_blur():
            self._backdrop = None
            self._backdrop_lum_cache = None
            self._apply_text_colors()      # 回到纯色底 → 文字颜色按背景色重定
            self.update()
            return
        cache = self._backdrop_cache
        if cache is not None and not cache.isNull():
            self._backdrop = cache
            self._backdrop_lum_cache = None
            self._apply_text_colors()
            self.update()
            return
        was_visible = self.isVisible()
        if was_visible:
            self.hide()
        try:
            self.refresh_backdrop()
        finally:
            if was_visible:
                self.show()
                self.raise_()
                self.activateWindow()

    def place_near(self, icon_rect: QRect) -> None:
        """贴合图标弹出：右侧优先，放不下翻左侧，clamp 到该屏可用区。"""
        center = icon_rect.center()
        screen = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        w, h = self.width(), self.height()
        x = icon_rect.right() + 8
        if x + w > avail.right():
            x = icon_rect.left() - 8 - w
        x = max(avail.left(), min(x, avail.right() - w))
        y = max(avail.top(), min(icon_rect.top(), avail.bottom() - h))
        self.move(x, y)

    def place_center(self, icon_rect: QRect) -> None:
        """在图标所在屏的可用区居中弹出。"""
        screen = QGuiApplication.screenAt(icon_rect.center()) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        x = avail.left() + (avail.width() - self.width()) // 2
        y = avail.top() + (avail.height() - self.height()) // 2
        self.move(max(avail.left(), x), max(avail.top(), y))

    def place_manual(self, x: int, y: int) -> None:
        """按用户拖好的固定坐标弹出（manual 模式）。

        坐标是上次松手时的窗口左上角。这里再 clamp 一次：万一换过分辨率/缩放，
        坐标可能落到屏幕外，硬搬回来比"面板凭空不见"好。
        """
        point = QPoint(int(x), int(y))
        screen = QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()
        if screen is None:
            self.move(point)
            return
        avail = screen.availableGeometry()
        w, h = self.width(), self.height()
        px = min(max(avail.left(), point.x()), max(avail.left(), avail.right() - w + 1))
        py = min(max(avail.top(), point.y()), max(avail.top(), avail.bottom() - h + 1))
        self.move(px, py)

    # -- 手动摆位：抓取膜 ---------------------------------------------------

    def set_position_locked(self, locked: bool) -> None:
        """开启/关闭"只能拖整块面板、内部点不到"的抓取状态。

        勾上「由我决定弹出位置」时开着；这时面板绝不能被"点外面/失焦"关掉，
        否则用户一拖、一松手、面板就没了。
        """
        locked = bool(locked)
        if locked == self._pos_locked:
            self._sync_drag_mask()
            return
        self._pos_locked = locked
        if locked:
            self._watch.stop()      # 摆位期间别让兜底轮询把面板关掉
        else:
            # 解锁＝用户摆完位回来了：重置开场宽限，别让刚才那串拖动/点击留下的
            # 失活戳把面板在"刚放开鼠标"这一刻判死。
            self._shown_at = time.monotonic()
            self._deactivate_at = 0.0
            if not self._pinned:
                self._watch.start()
        self._sync_drag_mask()

    @property
    def position_locked(self) -> bool:
        return self._pos_locked

    @property
    def _hold_open(self) -> bool:
        """面板此刻是否"必须赖着不走"：面板设置开着（钉住）或正在手动摆位。

        这两种状态下，外点/失焦都不许把面板关掉——用户正在一边看一边调、或者
        正拖着面板找位置，任何一次误关都会让他从头再来一遍。
        """
        return self._pinned or self._pos_locked

    def _sync_drag_mask(self) -> None:
        if self._pos_locked:
            self._drag_mask.setGeometry(self.rect())
            self._drag_mask.show()
            self._drag_mask.raise_()
        else:
            self._drag_mask.hide()

    def _on_drag_released(self, pos: QPoint) -> None:
        """松手：把新的左上角坐标报给控制器（实时保存，不等点确定）。"""
        self.position_committed.emit(int(pos.x()), int(pos.y()))

    # -- 出现动画：94% → 100% + 背景 alpha 0 → 目标 -------------------------

    def prepare_show(self, anchor_rect: QRect | None = None) -> None:
        """``show()`` **之前**调用：截模糊底图 + 把几何缩到 94%（动画起点）。

        必须早于 ``show()`` 截屏，否则会把面板自己截进底图。

        Args:
            anchor_rect: 面板锚点（1×1 矩形）。用于决定缩放不动点：
                矩形外的锚点会被 clamp 到矩形边上，于是面板"从图标方向展开"。
        """
        self._final_geom = QRect(self.geometry())
        self._backdrop_dirty = False
        self._backdrop = self._capture_backdrop()
        origin = self._scale_origin(anchor_rect)
        self._anim_origin = QPointF(origin)
        self._anim_start_geom = scaled_rect(self._final_geom, origin, SCALE_START)
        # 先按最终尺寸把网格排好并钉住：缩放动画期间只让窗口长大，内容不再重排
        self._freeze_grid_layout()
        self._fade = 0.0
        self._fade_pending = True
        self.setGeometry(self._anim_start_geom)
        self.update()

    def _freeze_grid_layout(self) -> None:
        """把网格按"展开后"的尺寸先排一次并钉住，动画期间不再逐帧重排。

        为什么：几何动画每改一次窗口尺寸，``QListView`` 都要重新换行排布 + 重绘
        所有图标（图标一多就直接掉帧）；而且刚展开时面板还窄，同一批图标被挤成
        更多行，竖向滚动条会在动画中途冒出来闪一下。先按最终几何排完、把网格
        尺寸固定住，动画就只剩"窗口在长大、内容被窗口边界裁掉"，既不掉帧也不会
        再出现半路的滚动条。

        注意：网格一旦固定成最终尺寸，布局会把这个尺寸当成面板的最小尺寸，
        窗口就再也缩不到 94% 了。所以这里同时把布局约束切成 ``SetNoConstraint``
        （只影响动画这 FADE_IN_MS，结束时立刻还原），允许子控件临时溢出、被面板裁剪。
        """
        layout = self.layout()
        if layout is not None:
            layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.setGeometry(self._final_geom)
        if layout is not None:
            layout.activate()
        size = self.grid.size()
        if size.width() <= 0 or size.height() <= 0:
            return
        self.grid.lock_scroll_indicator(True)       # 动画期间绝不出滚动条
        self.grid.setFixedSize(size)
        self._grid_frozen = True
        # 预热一帧：把图标/文字的首次绘制成本挪到 show() 之前，
        # 免得动画第一帧才去解码图标，肉眼看到"卡一下"。
        try:
            self.grid.viewport().grab()
        except Exception:  # noqa: BLE001 - 预热失败只影响观感，不能影响打开
            pass

    def _release_grid_layout(self) -> None:
        """动画结束：解除网格的固定尺寸与临时布局约束，再按"真的装不下"决定滚动条。"""
        if not self._grid_frozen:
            return
        self._grid_frozen = False
        self.grid.setMinimumSize(0, 0)
        self.grid.setMaximumSize(GRID_FLEX_MAX, GRID_FLEX_MAX)
        layout = self.layout()
        if layout is not None:
            layout.setSizeConstraint(QLayout.SizeConstraint.SetDefaultConstraint)
            layout.activate()
        self.grid.lock_scroll_indicator(False)
        self.grid.refresh_scroll_indicator()
        self.grid.viewport().update()

    def _on_geom_anim_finished(self) -> None:
        self.setGeometry(self._final_geom)   # 动画收尾对齐，避免半像素残留
        self._release_grid_layout()

    def animate_show(self) -> None:
        """``show()`` **之后**调用：几何 94%→100%，背景 alpha 0→目标（FADE_IN_MS）。

        两个动画都是"属性动画"，与窗口透明度无关（硬约束）。
        """
        if not self._fade_pending:
            # 没走 prepare_show（例如单测直接 show）→ 直接把背景画满
            self._fade = 1.0
            self._release_grid_layout()
            self.update()
            return
        self._fade_pending = False
        self._geom_anim.stop()
        self._geom_anim.setStartValue(QRect(self._anim_start_geom))
        self._geom_anim.setEndValue(QRect(self._final_geom))
        self._geom_anim.start()
        self._fade_out_anim.stop()
        self._fade_anim.stop()
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.start()

    def _scale_origin(self, anchor_rect: QRect | None) -> QPointF:
        """缩放不动点：居中模式取面板中心，锚点模式取"锚点被 clamp 进面板"的点。"""
        geo = self._final_geom if self._final_geom.isValid() else QRect(self.geometry())
        if anchor_rect is None or self.cat.position_mode == "center":
            return QPointF(geo.center())
        ax = min(max(anchor_rect.center().x(), geo.left()), geo.right())
        ay = min(max(anchor_rect.center().y(), geo.top()), geo.bottom())
        return QPointF(ax, ay)

    def _on_fade_value(self, value) -> None:
        try:
            self._fade = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            self._fade = 1.0
        self.update()

    def _on_fade_finished(self) -> None:
        self._fade = 1.0
        self.update()

    def _on_fade_out_finished(self) -> None:
        self._fade = 0.0
        self.update()
        self._collapse_fade_done = True
        self._maybe_finish_collapse()

    def _on_geom_out_finished(self) -> None:
        """收起动画的几何段跑完：把几何对齐到缩放终点，等淡出段也完再关。"""
        self._collapse_geom_done = True
        self._maybe_finish_collapse()

    def _maybe_finish_collapse(self) -> None:
        if not self._closing:
            self.close()
            return
        if self._collapse_geom_done and self._collapse_fade_done:
            self.close()

    def collapse_geom(self) -> None:
        """收起时把几何从 100% 缩到 94%（展开动画的倒放）。

        内容按**当前**尺寸先钉住再缩，所以动画期间只是被窗口边界裁掉，不会重排、
        也不会半路冒滚动条——和展开那边同一套处理。
        基准取"此刻的几何"而不是 ``_final_geom``：用户可能拖过边框改过大小，
        拿开面板时的旧矩形当基准会先跳一下再缩。
        """
        base = QRect(self.geometry())
        origin = self._anim_origin
        if origin is None or not base.contains(origin.toPoint()):
            origin = QPointF(base.center())
        end = scaled_rect(base, origin, SCALE_START)
        if base == end:
            self._collapse_geom_done = True
            return
        self._freeze_grid_current()
        self._geom_out_anim.stop()
        self._geom_out_anim.setStartValue(base)
        self._geom_out_anim.setEndValue(end)
        self._geom_out_anim.start()

    def _freeze_grid_current(self) -> None:
        """把网格钉在**当前**尺寸上（收起动画专用，不改窗口几何）。"""
        if self._grid_frozen:
            return
        layout = self.layout()
        if layout is not None:
            layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
            layout.activate()
        size = self.grid.size()
        if size.width() <= 0 or size.height() <= 0:
            return
        self.grid.lock_scroll_indicator(True)
        self.grid.setFixedSize(size)
        self._grid_frozen = True

    @property
    def fade(self) -> float:
        """背景 alpha 系数（0..1，单测/探针断言用）。"""
        return self._fade

    @property
    def blur_cost_ms(self) -> float:
        """最近一次模糊底图的生成耗时（毫秒，验收证据用）。"""
        return self._last_blur_ms

    @property
    def has_blur(self) -> bool:
        """当前是否持有一张有效的模糊底图。"""
        return self._backdrop is not None and not self._backdrop.isNull()

    @property
    def backdrop_size(self) -> tuple[float, float]:
        """模糊底图的**逻辑**尺寸（无底图时返回 ``(0.0, 0.0)``，探针断言用）。"""
        if self._backdrop is None or self._backdrop.isNull():
            return 0.0, 0.0
        dpr = float(self._backdrop.devicePixelRatio()) or 1.0
        return self._backdrop.width() / dpr, self._backdrop.height() / dpr

    # -- 模糊底图 ------------------------------------------------------------

    def _use_blur(self) -> bool:
        """是否该用模糊底图：材质为 blur **且** 背景不是全透明。

        ``opacity == 0`` 的语义是"只剩内容"，此时连背景一起不画（v1.4 既有
        需求，模糊底属于背景而不是内容）。
        """
        return self.cat.material == MATERIAL_BLUR and int(self.cat.opacity) > 0

    def refresh_backdrop(self) -> None:
        """重新截屏生成模糊底图（失败/全黑/尺寸不符 → 回退纯色，不抛异常）。

        幂等：材质不是 blur、或 ``opacity == 0`` 时清空底图（回到纯色路径）。
        """
        self._backdrop_dirty = False
        if not self._use_blur():
            self._backdrop = None
            return
        start = time.perf_counter()
        try:
            backdrop = self._capture_blurred()
        except Exception as exc:  # noqa: BLE001 - 取不到底图绝不能影响面板可用性
            logger.warning("模糊底图生成失败，回退纯色绘制: %s", exc)
            backdrop = None
        self._backdrop = backdrop
        if backdrop is not None:
            self._backdrop_cache = backdrop
        # 换底图 → 亮度缓存作废，文字颜色要按新底图重新定（深底浅字/浅底深字）
        self._backdrop_lum_cache = None
        if hasattr(self, "_title"):
            self._apply_text_colors()
        self._last_blur_ms = (time.perf_counter() - start) * 1000.0
        logger.info("面板模糊底图: %s（%.2f ms）",
                    "成功" if backdrop is not None else "失败→纯色回退",
                    self._last_blur_ms)

    def _capture_backdrop(self) -> QPixmap | None:
        """``prepare_show`` 用：生成底图并返回（实现复用 :meth:`refresh_backdrop`）。"""
        self.refresh_backdrop()
        return self._backdrop

    def _capture_blurred(self) -> QPixmap | None:
        """截屏 → 裁剪面板区域 → 降采样 1/8 → 平滑放大（等效高斯模糊）。

        DPI：``grabWindow`` 返回的 pixmap 带 ``devicePixelRatio``，其像素是**物理
        像素**；``frameGeometry()`` 是逻辑坐标。裁剪矩形因此必须乘 dpr，最后再
        把 dpr 设回结果 pixmap，绘制时就能按逻辑矩形 1:1 铺满。
        """
        geo = self.frameGeometry()
        if geo.width() < 8 or geo.height() < 8:
            return None
        screen = QGuiApplication.screenAt(geo.center()) or QGuiApplication.primaryScreen()
        if screen is None:
            return None
        # 只抓面板所在的那一小块，不要抓整屏：整屏 1920x1080 实测 25–29ms，
        # 只抓面板区域 6–8ms（900x700 面板也就 10ms 出头）。
        #
        # ⚠️ grabWindow(0, x, y, w, h) 的 x/y/w/h 是**逻辑坐标**：Qt 内部会乘
        # devicePixelRatio 再抓物理像素，并把 dpr 设到返回的 pixmap 上
        # （实测：请求 575x412 得到 719x515 的 pixmap，dpr=1.25）。
        # 这里若再自己乘 dpr，就会抓错区域（偏移 25%）—— 踩过一次。
        dpr = float(screen.devicePixelRatio()) or 1.0
        sgeo = screen.geometry()
        grab_x = int(round(geo.x() - sgeo.x()))
        grab_y = int(round(geo.y() - sgeo.y()))
        grab_w = int(round(geo.width()))
        grab_h = int(round(geo.height()))
        if grab_w < 8 or grab_h < 8:
            return None
        shot = screen.grabWindow(0, grab_x, grab_y, grab_w, grab_h)
        if shot is None or shot.isNull():
            logger.info("截屏失败（grabWindow 返回空），回退纯色")
            return None
        crop = shot.toImage()
        if crop.isNull():
            logger.info("截屏转 QImage 失败，回退纯色")
            return None
        # 尺寸不符（多屏负坐标 / 屏幕边缘越界）时按实际拿到的区域继续，
        # 只要还能模糊就没有问题；实在太小就回退。
        if crop.width() < 8 or crop.height() < 8:
            logger.info("截屏裁剪区域无效（%sx%s），回退纯色", crop.width(), crop.height())
            return None
        if image_looks_blank(crop):
            logger.info("截屏内容全黑/全透明，回退纯色")
            return None
        small = crop.scaled(
            max(1, crop.width() // BLUR_DOWNSCALE),
            max(1, crop.height() // BLUR_DOWNSCALE),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        blurred = small.scaled(
            crop.width(), crop.height(),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        pixmap = QPixmap.fromImage(blurred)
        if pixmap.isNull():
            return None
        pixmap.setDevicePixelRatio(dpr)
        logical_w = pixmap.width() / dpr
        logical_h = pixmap.height() / dpr
        if abs(logical_w - geo.width()) > 2 or abs(logical_h - geo.height()) > 2:
            # 尺寸不符（多屏负坐标 / 屏幕边缘越界）→ 底图会按 rect 拉伸，
            # 视觉上仍是模糊背景，但记一条便于定位的日志。
            logger.info("底图逻辑尺寸 %.0fx%.0f 与面板 %dx%d 不符（按拉伸绘制）",
                        logical_w, logical_h, geo.width(), geo.height())
        return pixmap

    # -- 绘制：圆角背景（模糊底 + tint + 玻璃描边） ---------------------------

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._fade <= 0.001:
            return      # 完全透明：不画背景（子控件照常由 Qt 自己绘制）
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 缩放动画期间关掉平滑缩放：底图每帧都要按当前 rect 拉伸一次，
        # 双线性重采样在 60fps 下是实打实的开销，而且 94%→100% 的差别肉眼难辨。
        animating = (
            self._geom_anim.state() == QPropertyAnimation.State.Running
            or self._geom_out_anim.state() == QPropertyAnimation.State.Running
        )
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, not animating)
        p.setOpacity(self._fade)   # painter 级透明度：只影响背景层，不影响子控件
        r = float(self.cat.radius)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, r, r)

        has_backdrop = self.has_blur
        if has_backdrop:
            p.save()
            p.setClipPath(path)
            p.drawPixmap(self.rect(), self._backdrop)
            p.restore()

        bg = QColor(self.cat.bg_color)
        bg.setAlpha(round(self.cat.opacity / 100 * 255))
        p.fillPath(path, bg)

        if has_backdrop:
            # 玻璃厚度：外圈 1px 高光 + 顶部更亮的一条 + 内侧 1px 暗边
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 70), 1.0))
            p.drawPath(path)
            p.save()
            p.setClipPath(path)
            p.setPen(QPen(QColor(255, 255, 255, 120), 1.0))
            p.drawLine(QPointF(rect.left() + r, 1.0), QPointF(rect.right() - r, 1.0))
            p.restore()
            inner = QPainterPath()
            inner.addRoundedRect(rect.adjusted(1, 1, -1, -1), max(0.0, r - 1), max(0.0, r - 1))
            p.setPen(QPen(QColor(0, 0, 0, 45), 1.0))
            p.drawPath(inner)

    # -- 关闭（含原因） ------------------------------------------------------

    def close_with_reason(self, reason: str) -> None:
        """带原因关闭：淡出 80ms 后真正 ``close()``（已关闭则幂等返回）。

        原因会写进 ``closeEvent`` 的日志，便于区分"点外面关的"和"Esc 关的"。

        钉住期间（改成面板设置对话开着时）**只有显式关闭**（Esc / 程序自己调）
        能关：外点、失焦这两类"自动关闭"一律忽略。否则调设置时点一下对话框
        就算"点外面"，面板会当场消失。
        """
        if self._hold_open and reason in (REASON_DEACTIVATE, REASON_CLICK_OUTSIDE):
            logger.debug("面板被按住（setting/摆位中）：忽略自动关闭（%s）", reason)
            return
        if self._closing:
            return
        if not self.close_reason:
            self.close_reason = str(reason or "")
        if not self.isVisible():
            self.close()
            return
        self._closing = True
        # 从这一刻起别再启动条目：窗口马上要消失，用户在淡出里再点一下
        # 就等于"在正被销毁的视图的事件处理里回调 Shell"（2026-12-24 原生崩溃）
        try:
            self.grid.launches_enabled = False
        except Exception:  # noqa: BLE001 - 极端情况下 grid 已销毁，不影响关闭
            pass
        self._watch.stop()
        self._fade_anim.stop()
        if self._fade > 0.05:
            # 收起＝展开的倒放：几何 100%→94% 与背景 alpha→0 同时跑，
            # 两段都完才真正 close。收起时长用 COLLAPSE_MS（与展开同长），
            # 不用原来那个 80ms —— 否则背景早就透明了，几何还在缩，等于白缩。
            self._fade_out_anim.stop()
            self._fade_out_anim.setDuration(COLLAPSE_MS)
            self._fade_out_anim.setStartValue(float(self._fade))
            self._fade_out_anim.setEndValue(0.0)
            self._collapse_fade_done = False
            self._collapse_geom_done = False
            self._fade_out_anim.start()
            self.collapse_geom()
        else:
            self._collapse_fade_done = True
            self._collapse_geom_done = True
            self.close()

    def _panel_rect(self) -> QRect:
        """面板的全局矩形（逻辑坐标）——外部点击判定的唯一依据。"""
        return QRect(self.frameGeometry())

    # -- 失焦关闭（既有路径，行为不变） ---------------------------------------

    def event(self, event) -> bool:  # noqa: N802
        # PySide6 6.12 实测：WindowDeactivate 事件只派发到 QWidget.event()，
        # changeEvent 只能收到 ActivationChange（点任务栏时不发 ActivationChange
        # 的场景也要覆盖，因此两处都拦）。
        if event.type() == QEvent.Type.WindowDeactivate:
            self._deactivate_at = time.monotonic()      # 事件发生时刻（非检查时刻）
            QTimer.singleShot(CLOSE_DELAY_MS, self._check_deactivate)
        return super().event(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if (event.type() == QEvent.Type.ActivationChange
                and not self.isActiveWindow()):
            self._deactivate_at = time.monotonic()      # 事件发生时刻（非检查时刻）
            QTimer.singleShot(CLOSE_DELAY_MS, self._check_deactivate)

    def _check_deactivate(self) -> None:
        """复核"是否真的失活了"，确认后关闭面板。

        红线 1（开场宽限）在**激活事件**这一半同样成立：``show()`` 之后
        ``GRACE_MS`` 内收到的失活一律**作废**——不关闭，也不排到宽限之后再判。

        为什么必须有这一半：用户连点 SAO 图标唤起时，第二次点击往往落在**图标**
        上——图标在面板之外。那一下会让面板瞬间失活，而 v1.5 之前 ``event()``
        这条路径没有宽限，面板会"一闪而过"（实测 71ms 失活 → 190ms 被关）。
        这是 P0-1 的镜像：关不掉修好了，不能留下"打不开"。

        为什么是"作废"而不是"推迟到宽限结束再判"（**实测教训**）：推迟等于把
        **同一个事件**挪到更晚的时刻重新判一次，而那一刻的 ``activeWindow()``
        早就不是面板了（激活丢失本来就发生在宽限内），于是必然判死——推迟不但
        没解决问题，反而把原本无害的早期复核变成了有害的晚期复核。
        实测评测：改成推迟后 QA 的 B1/B3/B4/B5/B6 一起红（面板开出来 0.8s 后
        已经被自己关掉）。作废才是对的：这一次失活属于"打开它的那个手势"，
        不是"用户走开了"。用户真的走开时，宽限之后还会有失活/外点，那才该关。

        时间基准：**用失活事件的发生时刻 ``_deactivate_at``（由 ``event()`` /
        ``changeEvent()`` 打戳），而不是本函数被调用时的 ``time.monotonic()``。**
        ``singleShot(120ms)`` 本来就保证"检查时刻晚于事件时刻"，而 ``show()`` 之后
        主线程并不空闲（毛玻璃截屏 + FADE_IN_MS 淡入 + 首次建 ``PanelModel``），定时器被
        压到 300ms 之后执行是常态。用检查时刻判，就会把"打开它的那个手势造成的失活"
        误判成"用户走开了"，面板一闪而过。
        —— 「失活发生在什么时候」和「我们什么时候去检查它」是两件事。

        语义一句话：**事件时刻在宽限内 → 作废；事件时刻在宽限外 → 判死**
        （仍然走 120ms 复核，``CLOSE_DELAY_MS`` 未变）。
        """
        from PySide6.QtWidgets import QApplication

        if not self.isVisible():
            return
        if self._hold_open:
            return          # 设置对话框开着 / 正在摆位：面板是给人看的，不许自己关
        if self._deactivate_at <= 0.0:      # 从未收到过失活事件：没什么可判的
            return
        elapsed_ms = (self._deactivate_at - self._shown_at) * 1000.0
        if elapsed_ms < SHOW_GRACE_S * 1000.0:
            logger.debug("开场宽限内的失活：丢弃，不关闭面板（%.0fms < %sms）",
                         elapsed_ms, GRACE_MS)
            return
        if QApplication.activeWindow() is not self:
            self.close_with_reason(REASON_DEACTIVATE)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        # Esc 关闭面板：桌面弹窗没有系统返回键，Esc 是唯一的键盘退出路径
        if event.key() == Qt.Key.Key_Escape:
            self.close_with_reason(REASON_ESC)
            event.accept()
            return
        super().keyPressEvent(event)

    # -- 显示 / 隐藏 / 关闭：动画与轮询定时器的生命周期 -----------------------

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._closing = False
        # 开场宽限的起点：deactivate 与轮询共用同一个 GRACE_MS/SHOW_GRACE_S 口径。
        # ⚠️ 必须**每次** show 都重置。现在每次开面板都是新对象，天然满足；
        # 将来若把 PanelWindow 改成复用对象（缓存+重新 show），忘了重置这里就会
        # 让宽限永远"早已过期"→ 面板又回到"一闪而过"，而且巨难查。
        self._shown_at = time.monotonic()
        # ⚠️ 与 _shown_at 一起清空，不能靠 __init__ 的 0.0 兜着。
        # 判据是 (self._deactivate_at - self._shown_at)：若残留上一轮面板的旧戳，
        # 这个差会变成**负数**（旧事件早于本次 show → 永远落进宽限内 → 该关的不关）
        # 或**超大值**（跨轮次时间差 → 永远落出宽限 → 该作废的判死），两种都不可预测。
        # 目前 open_panel 每次都 new 一个 PanelWindow，__init__ 里就是 0.0，所以
        # 靠的是"恰好成立"；这行的目的是把它变成**代码里的保证**，而不是注释里的
        # 一句"将来别忘"。反例见 §12.1.1.1 第 4 条：旧戳泄漏属于"时刻混淆"。
        self._deactivate_at = 0.0
        self._recapture_timer.stop()
        if not self._fade_pending:
            self._fade = 1.0
        # 可选兜底：尽力真正抢到前台（抢到了激活事件自然正常；抢不到靠轮询）
        try:
            input_watch.force_foreground(int(self.winId()))
        except Exception as exc:  # noqa: BLE001 - 抢前台失败绝不能影响显示
            logger.debug("force_foreground 异常: %s", exc)
        # Windows 前台锁定下 activateWindow() 可能失败，但面板仍是 topmost。
        # 显式提升一次 z-order，避免它留在桌面图标层/提示窗后面，出现“看得见
        # 但点不到”的假死。showWithoutActivating 的图标层不会被激活或抢焦点。
        self.raise_()
        # 兜底轮询：从此刻开始计时 300ms 宽限期
        # ⚠️ 钉住期间（面板设置开着）绝不能重启：设置窗口重截底图时会 hide→show，
        # 一旦这里重新 start，那一次 show 就把"点外面关闭"重新武装起来，用户在
        # 设置对话框里点一下 = 点外面 → 面板当场消失（实测就是这个）。
        if not self._hold_open:
            self._watch.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._watch.stop()          # 定时器绝不能泄漏
        self._recapture_timer.stop()
        super().hideEvent(event)

    def moveEvent(self, event) -> None:  # noqa: N802
        super().moveEvent(event)
        self._on_geometry_changed()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._pos_locked:
            self._drag_mask.setGeometry(self.rect())   # 膜始终铺满整个面板
        self._on_geometry_changed()

    def _on_geometry_changed(self) -> None:
        """几何变化 → 底图失效。可见期间不重截（会截到面板自己）。"""
        self._backdrop_dirty = True
        if self.isVisible():
            return
        self._recapture_timer.start()

    def _on_recapture_timeout(self) -> None:
        if self.isVisible():
            return          # 已经可见了：不重截，避免把面板自己截进底图
        if self._backdrop_dirty:
            self.refresh_backdrop()

    # -- 边缘拉伸 + 标题拖动 ---------------------------------------------------

    def _edge_at(self, pos: QPoint) -> str:
        r = self.rect()
        left = pos.x() <= EDGE
        right = pos.x() >= r.width() - EDGE
        top = pos.y() <= EDGE
        bottom = pos.y() >= r.height() - EDGE
        if top and left:
            return "NW"
        if top and right:
            return "NE"
        if bottom and left:
            return "SW"
        if bottom and right:
            return "SE"
        if left:
            return "W"
        if right:
            return "E"
        if top:
            return "N"
        if bottom:
            return "S"
        return ""

    def _install_cursor_watch(self) -> None:
        """给所有后代控件开启 mouse tracking 并安装事件过滤器。

        为什么需要（Bug 修复）：``mouseMoveEvent`` 只在鼠标位于面板自身时触发；
        鼠标一旦进入网格/标题/按钮等子控件，move 事件被子控件消费，面板光标会
        停留在最后一次设置的 resize 箭头上不再恢复。这里把所有子控件的
        mouseMove 统一引导到 :meth:`eventFilter`，按"子控件坐标 → 面板坐标"
        重算边缘方位，非边缘一律恢复 ArrowCursor。
        开启 ``setMouseTracking`` 是因为无按键的 hover move 默认只发给开了
        tracking 的控件（如 QListView），QLabel/QPushButton 默认收不到。
        必须在全部子控件创建完成后调用（``__init__`` 末段）。
        """
        for child in self.findChildren(QWidget):
            child.setMouseTracking(True)
            child.installEventFilter(self)

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802
        # 子控件上的 mouseMove：换算成面板坐标后统一决定光标形状。
        # 不消费事件（返回 False），子控件自身的悬停/交互行为不受影响。
        # 拖拽缩放/标题移动进行中不动光标（此时 Qt 已抓取鼠标，事件本来也
        # 到不了子控件，这里只是防御性兜底）。
        if (ev.type() == QEvent.Type.MouseMove
                and isinstance(ev, QMouseEvent)
                and not self._resize_edge
                and not self._moving):
            pos = obj.mapTo(self, ev.position().toPoint())
            self.setCursor(_edge_cursor(self._edge_at(pos)))
        return super().eventFilter(obj, ev)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position().toPoint()
        edge = self._edge_at(pos)
        if edge:
            self._resize_edge = edge
            self._press_global = event.globalPosition().toPoint()
            self._start_geom = QRect(self.geometry())
            event.accept()
            return
        if pos.y() <= HEADER_H:
            self._moving = True
            self._press_global = event.globalPosition().toPoint()
            self._start_pos = self.pos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        g = event.globalPosition().toPoint()
        if self._resize_edge:
            dx = g.x() - self._press_global.x()
            dy = g.y() - self._press_global.y()
            geo = QRect(self._start_geom)
            if "W" in self._resize_edge:
                new_w = max(MIN_W, geo.width() - dx)
                geo.setLeft(geo.right() - new_w + 1)
            if "E" in self._resize_edge:
                geo.setWidth(max(MIN_W, geo.width() + dx))
            if "N" in self._resize_edge:
                new_h = max(MIN_H, geo.height() - dy)
                geo.setTop(geo.bottom() - new_h + 1)
            if "S" in self._resize_edge:
                geo.setHeight(max(MIN_H, geo.height() + dy))
            self.setGeometry(geo)
            event.accept()
            return
        if self._moving:
            self.move(self._start_pos + (g - self._press_global))
            event.accept()
            return
        self.setCursor(_edge_cursor(self._edge_at(event.position().toPoint())))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._resize_edge:
            self._resize_edge = ""
            self.cat.panel_w, self.cat.panel_h = self.width(), self.height()
            self.resized.emit(self.cat.id, self.width(), self.height())
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._moving:
            self._moving = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # -- 关闭与底部入口 -------------------------------------------------------

    def _on_open_folder(self) -> None:
        # 先发信号再关窗：controller 在直接连接的槽里同步完成 shell_open
        self.open_folder_requested.emit(self.cat.id)

    def _on_open_settings(self) -> None:
        """面板设置：先发信号，controller 负责关面板并拉起该分类的设置浮窗。"""
        self.settings_requested.emit(self.cat.id)

    def _on_grid_edit_mode_changed(self, active: bool) -> None:
        """编辑态切换时更新标题：进入提示操作方式，退出恢复分类名。

        文字超出标题宽度时省略号截断（面板可被拉伸得很窄）。
        """
        text = "编辑模式：拖动重排，Esc 退出" if active else self.cat.label
        fm = QFontMetrics(self._title.font())
        self._title.setText(
            fm.elidedText(text, Qt.TextElideMode.ElideRight, self._title.width())
        )

    def closeEvent(self, event) -> None:  # noqa: N802
        self._watch.stop()               # 定时器绝不能泄漏
        self._recapture_timer.stop()
        for anim in (self._geom_anim, self._geom_out_anim,
                     self._fade_anim, self._fade_out_anim):
            anim.stop()
        reason = self.close_reason or REASON_PROGRAMMATIC
        logger.info("面板已关闭（原因=%s）: %s", reason, self.cat.id)
        self.closed.emit(self.cat.id)
        super().closeEvent(event)

    # -- 尺寸约束辅助 ---------------------------------------------------------

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(max(MIN_W, int(self.cat.panel_w)), max(MIN_H, int(self.cat.panel_h)))
