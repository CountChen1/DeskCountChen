"""桌面图标层布局算法（纯函数，不依赖 Qt 窗口 / Win32 / 文件 IO）。

坐标口径统一为 **Qt 逻辑坐标**：
- ``rect`` 既接受 ``(x, y, w, h)`` 四元组，也接受任何具有 ``x()/y()/width()/height()``
  的对象（如 ``QRect``），便于生产代码直接传 ``QScreen.availableGeometry()``；
- 屏幕列表元素只需提供 ``name()`` 与 ``geometry()/availableGeometry()``，
  测试可用轻量假对象，不需要真实 QScreen。

关键约定（D6 / R09）：
- ``slots`` 是**稳定槽位全集**，空位（``cat_id is None``）与隐藏位（``hidden=True``）
  都参与横条 / 竖条 / 圆环的站位与角度分配，只是不绘制；
- 隐藏 / 删除只改该槽位的 ``cat_id`` / ``hidden``，绝不压缩其他槽位的 index 与坐标；
- ``has_pos`` 区分“未设置”与合法 ``(0, 0)``；整组布局的拖动保存在单图标偏移中。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Iterable, Sequence

from app.desktop_icons import MODE_FREE, MODE_RING, MODE_ROW, MODE_COLUMN

# 图标窗口矩形 = 图标 + 文字 + 内边距（紧包围盒，矩形外完全穿透）
ICON_PADDING_PX = 6
LABEL_HEIGHT_PX = 22
# 文字行 = 字号 + 上下留白；默认字号 12px 时正好是 LABEL_HEIGHT_PX
DEFAULT_FONT_PX = 12
LABEL_PADDING_PX = LABEL_HEIGHT_PX - DEFAULT_FONT_PX
DEFAULT_ICON_PX = 64
MIN_ICON_PX = 32
MAX_ICON_PX = 128
DEFAULT_GAP_PX = 12

# 边框描边：宽度固定，且描边路径整体向内缩半个线宽——边框落在窗口/遮罩里面，
# 否则一半线宽会被窗口边界和 setMask 切掉，看着是"边框不完整、粗细不均"。
BORDER_WIDTH_PX = 1.5
HOVER_BORDER_WIDTH_PX = 3.0
# 背景全透明时只剩这圈线：透明度给足，否则在桌面上淡到发虚。
TRANSPARENT_BORDER_ALPHA = 215

# 首次自由布局默认坐标：从可用区左上角内缩后做网格排布，逐个避让已占用坐标
DEFAULT_FREE_MARGIN_PX = 48
DEFAULT_FREE_GAP_PX = 24
DEFAULT_AVAILABLE_RECT: tuple[int, int, int, int] = (0, 0, 1920, 1080)

# 圆环单元包围盒的最小外留白（旋转余量）。扇形绕自身中心旋转后角落会伸出
# 紧包围盒，实际所需留白由 ring_rotation_pad() 按几何计算，这里是下限。
RING_PAD_PX = 24
# 整组布局避让桌面挂件带时，图标与挂件之间保留的间距。
BAND_MARGIN_PX = 8
# 圆环避让挂件带时的最小可接受半径；再小就宁可重叠也不继续缩。
MIN_RING_FOOTPRINT_PX = 110.0
# 圆环默认大小 = 基准的 2/3（用户要求环整体收小，中心圆同比缩小）；
# Ctrl + 拖动可整体放大 / 缩小，范围见下。
RING_DEFAULT_SCALE = 0.667
RING_SCALE_MIN = 0.35
RING_SCALE_MAX = 1.25
# 相邻扇形之间的角度留白比例（占单份角度的多少），0.92 = 留 8% 缝隙。
RING_SPAN_RATIO = 0.92
# 中心圆与扇形内缘之间的间隙（逻辑像素）：约 0.05cm，用户要求"再小一点、不超过 0.5cm"
RING_CENTER_GAP = 2.0
# 圆环图标栏容量：7 块扇形 + 1 个中心圆 = 8 个位置（用户口径"图标空位一共有 8 个"）。
# 满了以后再"新增图标指向路径"/"恢复全部隐藏图标"必须提示并拒绝，不然扇形会被挤细。
RING_SLOT_CAPACITY = 8

Rect = tuple[int, int, int, int]


@dataclass(frozen=True)
class PlacedIcon:
    """一个最终落位的可见图标（隐藏 / 空位不会出现在结果里）。"""

    cat_id: str
    slot_index: int
    x: int
    y: int
    w: int
    h: int
    is_center: bool = False
    # 外观几何：row/column/free 为 rounded；ring 为环形扇形；center 为圆形。
    shape: str = "rounded"
    angle: float = 0.0
    span: float = 0.0
    inner_radius: float = 0.0
    outer_radius: float = 0.0
    # 圆环的"名义"内半径（未按单图标系数缩放）；RingWindow 预览时据此重算扇形厚度。
    ring_inner: float = 0.0
    shape_cx: float = 0.0
    shape_cy: float = 0.0
    # 单图标个性化（缩放 / 旋转），由槽位配置透传给绘制层。
    size_px: int = 0
    rotation: float = 0.0
    # 像窗口一样宽高独立：h_px 是图标区高度（0 = 与 size_px 相同，即正方形）；
    # pad_px 是图标与边框的距离、font_px 是文字大小（0 = 默认）。
    h_px: int = 0
    pad_px: int = 0
    font_px: int = 0
    # 图标内容尺寸（菜单里的"图标大小"）；0 = 跟随外框铺满图标区。
    content_px: int = 0


def slot_px(slot: Any, default_px: int) -> int:
    """槽位覆盖尺寸；非法 / 0 时回退全局 icon_px。"""
    try:
        px = int(getattr(slot, "size_px", 0) or 0)
    except (TypeError, ValueError):
        return max(16, int(default_px))
    if MIN_ICON_PX <= px <= MAX_ICON_PX:
        return px
    return max(16, int(default_px))


def slot_rotation(slot: Any) -> float:
    """槽位旋转角度（顺时针，归一化到 0–360）。"""
    try:
        return float(getattr(slot, "rotation", 0.0) or 0.0) % 360.0
    except (TypeError, ValueError):
        return 0.0


def slot_h(slot: Any, default_px: int) -> int:
    """图标区高度；未设置 / 非法时等于宽度（正方形，兼容旧配置）。"""
    try:
        height = int(getattr(slot, "h_px", 0) or 0)
    except (TypeError, ValueError):
        height = 0
    return height if MIN_ICON_PX <= height <= MAX_ICON_PX else slot_px(slot, default_px)


def slot_pad(slot: Any) -> int:
    """图标与边框的距离；未设置 = 默认。"""
    try:
        pad = int(getattr(slot, "pad_px", -1))
    except (TypeError, ValueError):
        pad = -1
    return pad if pad >= 0 else ICON_PADDING_PX


def slot_font(slot: Any) -> int:
    """图标下方文字大小；未设置 = 默认。"""
    try:
        font = int(getattr(slot, "font_px", 0) or 0)
    except (TypeError, ValueError):
        font = 0
    return font if font > 0 else DEFAULT_FONT_PX


def label_height(font_px: int) -> int:
    """文字行高度 = 字号 + 上下留白。"""
    return max(LABEL_HEIGHT_PX // 2, int(font_px) + LABEL_PADDING_PX)


# 文字显示位置：上下是横排（占一条横向文字行），左右是竖排（占一条竖向文字列）。
LABEL_SIDES = ("bottom", "top", "left", "right")
LABEL_SIDE_DEFAULT = "bottom"


def normalize_label_side(side: Any) -> str:
    """把任意输入规整成四个合法位置之一（非法 / 空 = 下方）。"""
    text = str(side or "").strip().casefold()
    return text if text in LABEL_SIDES else LABEL_SIDE_DEFAULT


def slot_label_side(slot: Any) -> str:
    """该槽位配置的文字显示位置。"""
    return normalize_label_side(getattr(slot, "label_side", ""))


def frame_size(w_px: int, h_px: int, pad: int = ICON_PADDING_PX,
               font_px: int = DEFAULT_FONT_PX, side: str = LABEL_SIDE_DEFAULT
               ) -> tuple[int, int]:
    """外框（窗口）尺寸 = 图标区 + 四周边距 + 一条文字行 / 文字列。

    文字在上下：外框比图标区高一条文字行；文字在左右：外框反而更宽一条文字列，
    高度回到"图标 + 边距"（不再预留底部文字行）。
    """
    line = label_height(font_px)
    if normalize_label_side(side) in ("left", "right"):
        return int(w_px) + 2 * int(pad) + line, int(h_px) + 2 * int(pad)
    return int(w_px) + 2 * int(pad), int(h_px) + 2 * int(pad) + line


def slot_frame(slot: Any, default_px: int) -> tuple[int, int]:
    """该槽位图标窗口的外框尺寸（宽、高各自独立，只由图标区尺寸决定）。

    边距与文字行固定用默认口径：改"图标大小 / 文字大小"绝不再改变边框大小，
    放不下的部分由绘制层裁剪隐藏（边框只跟鼠标拖边框的缩放走）。
    """
    return frame_size(slot_px(slot, default_px), slot_h(slot, default_px),
                      side=slot_label_side(slot))


def slot_content(slot: Any, default_px: int) -> int:
    """图标内容尺寸（像素，菜单"图标大小"）：单图标设置优先，否则跟随整组 ``icon_px``。

    这个尺寸与外框完全解耦：鼠标拖边框放大 / 缩小时图标本体保持原尺寸，
    外框变小到装不下就由绘制层裁剪（用户明确不要自适应缩放）。
    """
    try:
        px = int(getattr(slot, "content_px", 0) or 0)
    except (TypeError, ValueError):
        px = 0
    if MIN_ICON_PX <= px <= MAX_ICON_PX:
        return px
    base = int(default_px or DEFAULT_ICON_PX)
    return max(MIN_ICON_PX, min(MAX_ICON_PX, base))


def icon_size(icon_px: int) -> tuple[int, int]:
    """图标窗口的紧包围盒尺寸 ``(w, h)``（默认边距、默认字号）。"""
    px = max(16, int(icon_px or DEFAULT_ICON_PX))
    return frame_size(px, px)


def as_rect(value: Any) -> Rect:
    """把 QRect / 四元组 / None 统一成 ``(x, y, w, h)`` 整数元组。"""
    if value is None:
        return DEFAULT_AVAILABLE_RECT
    if hasattr(value, "x") and hasattr(value, "width"):
        try:
            return (int(value.x()), int(value.y()), int(value.width()), int(value.height()))
        except (TypeError, ValueError):
            return DEFAULT_AVAILABLE_RECT
    if isinstance(value, (tuple, list)) and len(value) == 4:
        try:
            return tuple(int(v) for v in value)  # type: ignore[return-value]
        except (TypeError, ValueError):
            return DEFAULT_AVAILABLE_RECT
    return DEFAULT_AVAILABLE_RECT


def union_rects(rects: Iterable[Any]) -> Rect:
    """多屏几何并集（支持负坐标）；空输入返回默认虚拟桌面矩形。"""
    boxes = [as_rect(r) for r in rects]
    if not boxes:
        return DEFAULT_AVAILABLE_RECT
    left = min(r[0] for r in boxes)
    top = min(r[1] for r in boxes)
    right = max(r[0] + r[2] for r in boxes)
    bottom = max(r[1] + r[3] for r in boxes)
    return (left, top, right - left, bottom - top)


def virtual_desktop_rect(screens: Sequence[Any]) -> Rect:
    """由屏幕列表求虚拟桌面矩形（跨屏拖动 clamp 用）。"""
    return union_rects(_screen_geometry(s) for s in screens)


def _screen_geometry(screen: Any) -> Rect:
    """取屏幕几何；缺字段时回退到可用区或默认矩形。"""
    getter = getattr(screen, "geometry", None)
    if callable(getter):
        try:
            return as_rect(getter())
        except Exception:  # noqa: BLE001 - 假对象 / 屏幕已失效
            pass
    getter = getattr(screen, "availableGeometry", None)
    if callable(getter):
        try:
            return as_rect(getter())
        except Exception:  # noqa: BLE001
            pass
    return as_rect(screen)


def screen_available_rect(screen: Any) -> Rect:
    """取单一屏幕可用区（扣除任务栏）；失败回退到几何或默认矩形。"""
    if screen is None:
        return DEFAULT_AVAILABLE_RECT
    getter = getattr(screen, "availableGeometry", None)
    if callable(getter):
        try:
            return as_rect(getter())
        except Exception:  # noqa: BLE001
            pass
    return _screen_geometry(screen)


def resolve_anchor_screen(config: Any, screens: Sequence[Any]) -> Any | None:
    """按 ``config.anchor_screen``（``screen.name()``）选整组布局基准屏。

    - 空串 / 找不到 → 首屏（Qt 约定首屏为主屏）；
    - 无屏幕列表 → ``None``（调用方用默认矩形兜底）。
    """
    if not screens:
        return None
    wanted = str(getattr(config, "anchor_screen", "") or "").strip()
    if wanted:
        for screen in screens:
            name_getter = getattr(screen, "name", None)
            if callable(name_getter):
                try:
                    if str(name_getter()) == wanted:
                        return screen
                except Exception:  # noqa: BLE001
                    continue
    return screens[0]


def clamp_point(x: int, y: int, w: int, h: int, rect: Any) -> tuple[int, int]:
    """把左上角 clamp 到矩形内（矩形比图标小时贴左上角，不产生负坐标爆炸）。"""
    rx, ry, rw, rh = as_rect(rect)
    x, y = int(x), int(y)
    w, h = max(1, int(w)), max(1, int(h))
    max_x, max_y = rx + rw - w, ry + rh - h
    if max_x < rx:
        max_x = rx
    if max_y < ry:
        max_y = ry
    return max(rx, min(max_x, x)), max(ry, min(max_y, y))


def _norm_bands(bands: Sequence[Any] | None) -> list[Rect]:
    """挂件带 → 有效的 ``(x, y, w, h)`` 列表（丢弃空带 / 非法值）。"""
    result: list[Rect] = []
    for band in bands or ():
        try:
            bx, by, bw, bh = as_rect(band)
        except Exception:  # noqa: BLE001 - 假对象 / 已失效矩形
            continue
        if bw > 0 and bh > 0:
            result.append((bx, by, bw, bh))
    return result


def rect_hits_band(x: int, y: int, w: int, h: int, bands: Sequence[Rect]) -> bool:
    """矩形是否压到任意一条挂件带。"""
    for (bx, by, bw, bh) in bands:
        if x < bx + bw and bx < x + w and y < by + bh and by < y + h:
            return True
    return False


def avoid_bands_rect(
    x: int,
    y: int,
    w: int,
    h: int,
    avail: Any,
    bands: Sequence[Any],
) -> tuple[int, int]:
    """把一个矩形组（横条 / 竖条）挪到离默认位置最近、且不压任何挂件带的位置。

    挂件带是 SAO Utils HUD / Rainmeter 这类**普通顶层**窗口（LAYERED +
    TOOLWINDOW），永远压在 WorkerW 子窗口（图标层）之上：矩形重叠的图标
    会被切断画面并抢走点击——"图标不翼而飞 / 缩放边框点不到"的根因。
    横条默认贴底、竖条默认贴右，正好落在挂件横带里，必须整体挪开。

    候选位置 = 默认值 + 可用区两端 + 贴靠每条带边缘（留 ``BAND_MARGIN_PX``）
    + 粗网格；取离默认位置最近的无碰撞点。全都放不下时退回默认位置
    （宁可重叠也不让整组消失）。
    """
    norm = _norm_bands(bands)
    if not norm or not rect_hits_band(x, y, w, h, norm):
        return int(x), int(y)
    ax, ay, aw, ah = as_rect(avail)
    lo_x, lo_y = ax, ay
    hi_x = max(lo_x, ax + aw - w)
    hi_y = max(lo_y, ay + ah - h)

    def axis_values(default: int, lo: int, hi: int, size: int, axis: int) -> list[int]:
        values = {int(default), int(lo), int(hi)}
        for (bx, by, bw, bh) in norm:
            band_lo, band_size = (bx, bw) if axis == 0 else (by, bh)
            values.add(int(band_lo - size - BAND_MARGIN_PX))
            values.add(int(band_lo + band_size + BAND_MARGIN_PX))
        span = hi - lo
        step = max(8, min(32, span // 24)) if span > 0 else 8
        value = lo
        while value < hi:
            values.add(int(value))
            value += step
        return sorted({min(hi, max(lo, v)) for v in values})

    best: tuple[int, int] | None = None
    best_dist = -1
    for cx in axis_values(x, lo_x, hi_x, w, 0):
        for cy in axis_values(y, lo_y, hi_y, h, 1):
            if rect_hits_band(cx, cy, w, h, norm):
                continue
            dist = (cx - x) ** 2 + (cy - y) ** 2
            if best is None or dist < best_dist:
                best, best_dist = (cx, cy), dist
    return best if best is not None else (int(x), int(y))


def place_circle(
    cx0: float,
    cy0: float,
    r_max: float,
    avail: Any,
    bands: Sequence[Any],
) -> tuple[float, float, float]:
    """为圆环找圆心：半径尽量大、圆心尽量靠近默认位置，且不压任何挂件带。

    单纯"可用区减挂件带取最大剩余矩形"会被屏幕中部一个小挂件把圆环挤到
    角落并大幅缩小；这里改为直接搜索圆心——让圆环稍稍挪位即可保持满尺寸。

    返回 ``(cx, cy, r)``；可用半径不足 ``MIN_RING_FOOTPRINT_PX`` 时退回
    默认圆心 + ``r_max``（宁可重叠也不让圆环缩成一团）。
    """
    ax, ay, aw, ah = as_rect(avail)
    norm = _norm_bands(bands)

    def fit(cx: float, cy: float) -> float:
        """该圆心处不越界、不压带的最大半径。"""
        r = min(cx - ax, ax + aw - cx, cy - ay, ay + ah - cy)
        for (bx, by, bw, bh) in norm:
            dx = max(bx - cx, 0.0, cx - (bx + bw))
            dy = max(by - cy, 0.0, cy - (by + bh))
            r = min(r, math.hypot(dx, dy))
        return max(0.0, float(r))

    def dist2(cx: float, cy: float) -> float:
        return (cx - cx0) ** 2 + (cy - cy0) ** 2

    # best = (半径, cx, cy)；对外统一返回 (cx, cy, r)
    best = (fit(float(cx0), float(cy0)), float(cx0), float(cy0))
    if best[0] >= r_max - 0.5:
        return best[1], best[2], min(best[0], float(r_max))

    def scan(x_lo: float, y_lo: float, x_hi: float, y_hi: float, step: float) -> None:
        nonlocal best
        cy = y_lo
        while cy <= y_hi + 0.5:
            cx = x_lo
            while cx <= x_hi + 0.5:
                r = fit(cx, cy)
                # 半径相差不到 1px 视为并列，并列取离默认圆心更近者
                if r > best[0] + 1.0 or (r >= best[0] - 1.0 and dist2(cx, cy) < dist2(best[1], best[2])):
                    best = (r, cx, cy)
                cx += step
            cy += step

    step = max(12.0, min(aw, ah) / 32.0)
    scan(ax, ay, ax + aw, ay + ah, step)
    # 在最优点附近细化，避免粗网格漏掉"刚好贴着挂件带"的位置
    fine = max(2.0, step / 6.0)
    for _ in range(3):
        before = best
        scan(best[1] - step, best[2] - step, best[1] + step, best[2] + step, fine)
        step, fine = fine, max(1.0, fine / 4.0)
        if before == best:
            break

    if best[0] < MIN_RING_FOOTPRINT_PX:
        return float(cx0), float(cy0), float(r_max)
    return best[1], best[2], min(best[0], float(r_max))


def has_free_coord(slot: Any) -> bool:
    """槽位是否已有有效自由坐标。

    新版 IconSlot 用显式 ``has_pos`` 标记（``(0,0)`` 是合法桌面坐标）；
    对没有该字段的 duck-typed 对象仍按旧的"非 (0,0)"规则推断。
    """
    marker = getattr(slot, "has_pos", None)
    if marker is not None:
        return bool(marker)
    x = int(getattr(slot, "x", 0) or 0)
    y = int(getattr(slot, "y", 0) or 0)
    return x != 0 or y != 0


def _rects_intersect(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    """两个轴对齐矩形是否相交（仅边界相接不算重叠）。"""
    return (a[0] < b[0] + b[2] and b[0] < a[0] + a[2]
            and a[1] < b[1] + b[3] and b[1] < a[1] + a[3])


def _slot_coord(item: Any) -> tuple[int, int] | None:
    """从 IconSlot / PlacedIcon / 二元组里取坐标（纯 duck typing）。"""
    if isinstance(item, (tuple, list)) and len(item) >= 2:
        try:
            return int(item[0]), int(item[1])
        except (TypeError, ValueError):
            return None
    x = getattr(item, "x", None)
    y = getattr(item, "y", None)
    if x is None or y is None:
        return None
    try:
        return int(x), int(y)
    except (TypeError, ValueError):
        return None


def next_free_position(
    occupied: Iterable[Any],
    w: int,
    h: int,
    rect: Any,
    margin: int = DEFAULT_FREE_MARGIN_PX,
    gap: int = DEFAULT_FREE_GAP_PX,
) -> tuple[int, int]:
    """按网格顺序找第一个不与 ``occupied`` 重叠的坐标，所有候选都 clamp 到矩形内。

    网格列数由可用区宽度与图标宽度决定；网格用尽时退化为级联偏移，仍保证
    clamp 后落在可用区内。纯函数，不读文件、不改入参。
    """
    rx, ry, rw, rh = as_rect(rect)
    w, h = max(1, int(w)), max(1, int(h))
    # 矩形相交检测：用户把图标拖到任意位置后，仅靠坐标 set 去重会重叠
    used: list[tuple[int, int, int, int]] = []
    for item in occupied:
        coord = _slot_coord(item)
        if coord is None:
            continue
        iw = int(getattr(item, "w", w) or w)
        ih = int(getattr(item, "h", h) or h)
        used.append((coord[0], coord[1], max(1, iw), max(1, ih)))
    cell_w, cell_h = w + gap, h + gap
    cols = max(1, (rw - 2 * margin + gap) // cell_w)
    rows = max(1, (rh - 2 * margin + gap) // cell_h)
    candidates = cols * rows
    for idx in range(candidates):
        cx = rx + margin + (idx % cols) * cell_w
        cy = ry + margin + (idx // cols) * cell_h
        if cx + w > rx + rw or cy + h > ry + rh:
            continue
        candidate = (cx, cy, w, h)
        if not any(_rects_intersect(candidate, other) for other in used):
            return clamp_point(cx, cy, w, h, (rx, ry, rw, rh))
    # 网格耗尽：继续级联偏移，取第一个不与已有矩形相交的候选
    for extra in range(1, 200):
        idx = candidates + extra
        cx = rx + margin + (idx % cols) * cell_w
        cy = ry + margin + (idx // cols) * cell_h
        candidate = (cx, cy, w, h)
        if not any(_rects_intersect(candidate, other) for other in used):
            return clamp_point(cx, cy, w, h, (rx, ry, rw, rh))
    # 极端情况（可用区塞满）才退化到 clamp 后的级联点
    return clamp_point(
        rx + margin + (len(used) % cols) * cell_w,
        ry + margin + (len(used) // cols) * cell_h,
        w, h, (rx, ry, rw, rh),
    )


def assign_free_coords(
    slots: Sequence[Any],
    w: int,
    h: int,
    rect: Any,
) -> dict[int, tuple[int, int]]:
    """为没有有效自由坐标的槽位生成互不重叠的默认坐标。

    Returns:
        ``{slot.index: (x, y)}``，只包含被补齐的槽位；已有有效坐标的槽位原样保留。
    """
    used: list[Any] = []
    result: dict[int, tuple[int, int]] = {}
    for slot in slots:
        index = int(getattr(slot, "index", 0) or 0)
        if has_free_coord(slot):
            used.append(slot)
            continue
        x, y = next_free_position(used, w, h, rect)
        result[index] = (x, y)
        used.append((x, y))
    return result


def _cat_id(cat: Any) -> str | None:
    """分类对象 / 字典 / 裸 id → id 字符串。"""
    if isinstance(cat, str):
        return cat
    if isinstance(cat, dict):
        value = cat.get("id")
    else:
        value = getattr(cat, "id", None)
    return str(value) if value else None


def _category_ids(categories: Iterable[Any]) -> set[str]:
    return {cid for cid in (_cat_id(c) for c in categories) if cid}


def band_slots(
    slots: Sequence[Any],
    categories: Iterable[Any],
) -> tuple[list[Any], set[str]]:
    """横条 / 竖条参与排布的槽位 + 现有分类 id 集合。

    删除图标后的空位（``cat_id`` 为空或分类已不存在）**不占坑**：后面的图标
    直接补上去，切换布局时不留下一个看不见的空洞。隐藏位仍然占坑——它只是
    "暂时不画"，恢复后应该回到原来的位置。
    """
    ids = _category_ids(categories)
    ordered = sorted(slots, key=lambda s: int(getattr(s, "index", 0) or 0))
    kept = [s for s in ordered if getattr(s, "cat_id", None) in ids]
    return kept, ids


def occupied_slots(
    slots: Sequence[Any],
    categories: Iterable[Any],
    exclude_cat_id: str | None = None,
) -> list[Any]:
    """返回"可绘制"的槽位：分类仍存在且未隐藏（可排除圆环中心分类）。"""
    ids = _category_ids(categories)
    out: list[Any] = []
    for slot in slots:
        cat_id = getattr(slot, "cat_id", None)
        if not cat_id or cat_id not in ids:
            continue
        if bool(getattr(slot, "hidden", False)):
            continue
        if exclude_cat_id is not None and cat_id == exclude_cat_id:
            continue
        out.append(slot)
    return out


def compute_free(
    slots: Sequence[Any],
    categories: Iterable[Any],
    w: int,
    h: int,
    virtual_rect: Any,
) -> list[PlacedIcon]:
    """自由布局：用槽位持久化的 x/y；未设置者按网格补齐；越界 clamp。"""
    result: list[PlacedIcon] = []
    ordered = sorted(slots, key=lambda s: int(getattr(s, "index", 0) or 0))
    fills = assign_free_coords(ordered, w, h, virtual_rect)
    for slot in occupied_slots(ordered, categories):
        index = int(getattr(slot, "index", 0) or 0)
        default_px = _px_from_wh(w)
        iw, ih = slot_frame(slot, default_px)
        if index in fills:
            x, y = fills[index]
        else:
            x, y = int(getattr(slot, "x", 0) or 0), int(getattr(slot, "y", 0) or 0)
        x, y = clamp_point(x, y, iw, ih, virtual_rect)
        result.append(PlacedIcon(
            cat_id=str(getattr(slot, "cat_id")),
            slot_index=index, x=x, y=y, w=iw, h=ih,
            size_px=slot_px(slot, default_px), rotation=slot_rotation(slot),
            h_px=slot_h(slot, default_px), pad_px=slot_pad(slot), font_px=slot_font(slot),
                content_px=slot_content(slot, default_px),
        ))
    return result


def _px_from_wh(w: int) -> int:
    """由窗口宽反推全局 icon_px（w = px + 2*padding）。"""
    return max(16, int(w) - 2 * ICON_PADDING_PX)


def fit_strip_size(
    n: int,
    main: int,
    cross: int,
    avail_main: int,
    avail_cross: int,
    gap: int = DEFAULT_GAP_PX,
) -> tuple[int, int, int]:
    """整组自适应：先压缩间距，仍超限时宽高等比缩小图标，保证整组纳入可用区。

    Args:
        n: 槽位数（含空位）。
        main: 图标沿陈列方向的原始尺寸（row=宽，column=高）。
        cross: 图标垂直陈列方向的原始尺寸（row=高，column=宽）。
        avail_main / avail_cross: 可用区对应方向尺寸。
        gap: 原始间距。

    Returns:
        ``(main_size, cross_size, actual_gap)``，满足
        ``n*main_size + (n-1)*actual_gap <= avail_main`` 且 ``cross_size <= avail_cross``。
    正常数量下原样返回，不改变既有视觉。
    """
    count = max(1, int(n))
    main, cross = max(1, int(main)), max(1, int(cross))
    avail_main, avail_cross = max(1, int(avail_main)), max(1, int(avail_cross))
    actual_gap = max(0, int(gap))

    if count * main + (count - 1) * actual_gap > avail_main:
        # 第一步：只压间距，图标尺寸不动
        if count > 1:
            room = avail_main - count * main
            actual_gap = max(0, min(actual_gap, room // (count - 1)))
    if count * main + (count - 1) * actual_gap > avail_main:
        # 第二步：n*main 仍超限 → 宽高等比缩小
        scale = avail_main / float(count * main)
        main = max(1, min(main, int(avail_main // count)))
        cross = max(1, int(round(cross * scale)))
        actual_gap = 0
    if cross > avail_cross:
        # 交叉方向也超限：继续等比缩小（例如任务栏导致可用高度很小）
        scale = avail_cross / float(cross)
        cross = max(1, min(avail_cross, int(cross * scale)))
        main = max(1, int(main * scale))
        actual_gap = 0
    # 修正取整误差：确保主方向严格装得下
    while count * main + (count - 1) * actual_gap > avail_main and main > 1:
        main -= 1
    return main, cross, actual_gap


def _split_lines(
    sizes: Sequence[tuple[int, int]],
    avail_main: int,
    avail_cross: int,
    gap: int,
    horizontal: bool,
) -> list[list[int]] | None:
    """横条 / 竖条"一行（一列）装不下就再加一排"的分组。

    用户口径（第 7 批）：横向 / 竖向布局空间多，新增图标或恢复隐藏图标时**不要把
    整组缩到看不清**，一行放不下就在图标区域附近再加一行 / 一列，位置让用户自己拖。

    Returns:
        每个子列表是一排（一列）里槽位的下标；``None`` = 一行装得下，调用方走
        原来的单行逻辑；一排放不下（单个图标比可用区还宽/高）同样返回 ``None``，
        交给原逻辑收缩兜底。
    """
    n = len(sizes)
    if n <= 1:
        return None
    main_of = (lambda pair: pair[0]) if horizontal else (lambda pair: pair[1])
    cross_of = (lambda pair: pair[1]) if horizontal else (lambda pair: pair[0])
    single_main = max(main_of(pair) for pair in sizes)
    per_line = max(1, (avail_main + gap) // (single_main + gap)) if single_main > 0 else n
    one_line_main = sum(main_of(pair) for pair in sizes) + (n - 1) * gap
    if n <= per_line and one_line_main <= avail_main:
        return None

    groups: list[list[int]] = []
    current: list[int] = []
    used = 0
    for i, pair in enumerate(sizes):
        need = main_of(pair) + (gap if current else 0)
        if current and used + need > avail_main:
            groups.append(current)
            current = [i]
            used = main_of(pair)
        else:
            current.append(i)
            used += need
    if current:
        groups.append(current)
    if len(groups) <= 1:
        return None  # 单排都装不下：交回原逻辑整组收缩，绝不挤成一列
    total_cross = sum(max(cross_of(sizes[i]) for i in group) for group in groups)
    total_cross += (len(groups) - 1) * gap
    if total_cross > avail_cross:
        return None  # 排数太多、交叉方向装不下：同样回落到整组收缩
    return groups


def _row_width(group: Sequence[int], sizes: Sequence[tuple[int, int]], gap: int) -> int:
    return sum(sizes[i][0] for i in group) + (len(group) - 1) * gap


def _col_height(group: Sequence[int], sizes: Sequence[tuple[int, int]], gap: int) -> int:
    return sum(sizes[i][1] for i in group) + (len(group) - 1) * gap


def _emit_strip(
    ordered: Sequence[Any],
    sizes: Sequence[tuple[int, int]],
    groups: Sequence[Sequence[int]],
    origins: Sequence[tuple[int, int, int]],
    dx: int,
    dy: int,
    gap: int,
    default_px: int,
    ids: set[str],
    horizontal: bool,
) -> list[PlacedIcon]:
    """把分排后的槽位落成 PlacedIcon（空位 / 隐藏位照样占坑，顺序不变）。

    ``origins`` 每项是 ``(起点 x, 起点 y, 该排的交叉方向尺寸)``：横条按行高居中，
    竖条按列宽居中。
    """
    result: list[PlacedIcon] = []
    for group, (ox, oy, extent) in zip(groups, origins):
        cursor = ox + dx if horizontal else oy + dy
        for index in group:
            slot = ordered[index]
            iw, ih = sizes[index]
            if horizontal:
                px, py = cursor, oy + dy + (extent - ih) // 2
            else:
                px, py = ox + dx + (extent - iw) // 2, cursor
            cat_id = getattr(slot, "cat_id", None)
            if cat_id and cat_id in ids and not bool(getattr(slot, "hidden", False)):
                result.append(PlacedIcon(
                    cat_id=str(cat_id),
                    slot_index=int(getattr(slot, "index", 0) or 0),
                    x=px, y=py, w=iw, h=ih,
                    size_px=slot_px(slot, default_px), rotation=slot_rotation(slot),
                    h_px=slot_h(slot, default_px), pad_px=slot_pad(slot),
                    font_px=slot_font(slot), content_px=slot_content(slot, default_px),
                ))
            cursor += (iw if horizontal else ih) + gap
    return result


def _place_rows(
    ordered: Sequence[Any],
    sizes: Sequence[tuple[int, int]],
    groups: Sequence[Sequence[int]],
    avail: Rect,
    gap: int,
    default_px: int,
    ids: set[str],
    bands: Sequence[Any] = (),
) -> list[PlacedIcon]:
    """多排横条：第一排贴底（与原来单排时位置一致），新排依次加在它上方，每排居中。"""
    ax, ay, aw, ah = avail
    origins: list[tuple[int, int, int]] = []
    cursor_bottom = ay + ah - DEFAULT_GAP_PX
    for group in groups:
        height = max(sizes[i][1] for i in group)
        width = _row_width(group, sizes, gap)
        top = cursor_bottom - height
        origins.append((ax + (aw - width) // 2, top, height))
        cursor_bottom = top - gap
    left = min(origin[0] for origin in origins)
    right = max(origin[0] + _row_width(group, sizes, gap)
                for group, origin in zip(groups, origins))
    top = min(origin[1] for origin in origins)
    bottom = max(origin[1] + origin[2] for origin in origins)
    nx, ny = clamp_point(left, top, right - left, bottom - top, (ax, ay, aw, ah))
    nx, ny = avoid_bands_rect(nx, ny, right - left, bottom - top, (ax, ay, aw, ah), bands)
    return _emit_strip(ordered, sizes, groups, origins, nx - left, ny - top,
                       gap, default_px, ids, horizontal=True)


def _place_columns(
    ordered: Sequence[Any],
    sizes: Sequence[tuple[int, int]],
    groups: Sequence[Sequence[int]],
    avail: Rect,
    gap: int,
    default_px: int,
    ids: set[str],
    bands: Sequence[Any] = (),
) -> list[PlacedIcon]:
    """多列竖条：第一列贴右（与原来单列时位置一致），新列依次加在它左侧，每列居中。"""
    ax, ay, aw, ah = avail
    origins: list[tuple[int, int, int]] = []
    cursor_right = ax + aw - DEFAULT_GAP_PX
    for group in groups:
        width = max(sizes[i][0] for i in group)
        height = _col_height(group, sizes, gap)
        left = cursor_right - width
        origins.append((left, ay + (ah - height) // 2, width))
        cursor_right = left - gap
    left = min(origin[0] for origin in origins)
    right = max(origin[0] + origin[2] for origin in origins)
    top = min(origin[1] for origin in origins)
    bottom = max(origin[1] + _col_height(group, sizes, gap)
                 for group, origin in zip(groups, origins))
    nx, ny = clamp_point(left, top, right - left, bottom - top, (ax, ay, aw, ah))
    nx, ny = avoid_bands_rect(nx, ny, right - left, bottom - top, (ax, ay, aw, ah), bands)
    return _emit_strip(ordered, sizes, groups, origins, nx - left, ny - top,
                       gap, default_px, ids, horizontal=False)


def compute_row(
    slots: Sequence[Any],
    categories: Iterable[Any],
    w: int,
    h: int,
    avail: Any,
    gap: int = DEFAULT_GAP_PX,
    bands: Sequence[Any] = (),
) -> list[PlacedIcon]:
    """横向长条：只给"还有图标"的槽位占位，删除后的空位直接跳过不压缩；
    隐藏位仍占坑（恢复后回原位）。整体居中靠下。

    超屏时整组自适应收缩（先压间距、再等比缩小图标），绝不逐图标 clamp 到同一边界。
    ``bands``：桌面挂件带（逻辑坐标），整组压到时就近平移挪开。
    """
    ax, ay, aw, ah = as_rect(avail)
    ordered, ids = band_slots(slots, categories)
    n = len(ordered)
    if n == 0:
        return []
    default_px = _px_from_wh(w)
    sizes = [slot_frame(slot, default_px) for slot in ordered]
    # 一行装不下：换行再摆一排（贴底那排位置不变，新排在它上方），图标尺寸不缩
    wrapped = _split_lines(sizes, aw, ah, gap, horizontal=True)
    if wrapped is not None:
        return _place_rows(ordered, sizes, wrapped, (ax, ay, aw, ah), gap,
                           default_px, ids, bands)
    total_w = sum(pair[0] for pair in sizes) + (n - 1) * gap
    max_h = max(pair[1] for pair in sizes)
    actual_gap = gap
    if total_w > aw:
        if n > 1:
            room = aw - sum(pair[0] for pair in sizes)
            actual_gap = max(0, min(actual_gap, room // (n - 1)))
        total_w = sum(pair[0] for pair in sizes) + (n - 1) * actual_gap
        if total_w > aw:
            scale = aw / float(total_w)
            sizes = [(max(1, int(pair[0] * scale)), max(1, int(pair[1] * scale)))
                     for pair in sizes]
            actual_gap = 0
            total_w = sum(pair[0] for pair in sizes)
            max_h = max(pair[1] for pair in sizes)
    if max_h > ah:
        scale = ah / float(max_h)
        sizes = [(max(1, int(pair[0] * scale)), max(1, int(pair[1] * scale)))
                 for pair in sizes]
        max_h = max(pair[1] for pair in sizes)
        actual_gap = 0
        total_w = sum(pair[0] for pair in sizes)
    start_x = ax + (aw - total_w) // 2
    base_y = ay + ah - max_h - DEFAULT_GAP_PX
    # 只对整组锚点 clamp 一次（整组已保证装得下）
    start_x, base_y = clamp_point(start_x, base_y, total_w, max_h, (ax, ay, aw, ah))
    # 横条默认贴底，正是 SAO HUD 等挂件横带所在的位置：整体就近上移挪开
    start_x, base_y = avoid_bands_rect(
        start_x, base_y, total_w, max_h, (ax, ay, aw, ah), bands
    )
    result: list[PlacedIcon] = []
    cursor_x = start_x
    for k, slot in enumerate(ordered):
        iw, ih = sizes[k]
        cat_id = getattr(slot, "cat_id", None)
        if cat_id and cat_id in ids and not bool(getattr(slot, "hidden", False)):
            result.append(PlacedIcon(
                cat_id=str(cat_id),
                slot_index=int(getattr(slot, "index", 0) or 0),
                x=cursor_x, y=base_y, w=iw, h=ih,
                size_px=slot_px(slot, default_px), rotation=slot_rotation(slot),
                h_px=slot_h(slot, default_px), pad_px=slot_pad(slot), font_px=slot_font(slot),
                content_px=slot_content(slot, default_px),
            ))
        cursor_x += iw + actual_gap
    return result


def compute_column(
    slots: Sequence[Any],
    categories: Iterable[Any],
    w: int,
    h: int,
    avail: Any,
    gap: int = DEFAULT_GAP_PX,
    bands: Sequence[Any] = (),
) -> list[PlacedIcon]:
    """竖向长条：只给"还有图标"的槽位占位，删除后的空位直接跳过不压缩；
    隐藏位仍占坑（恢复后回原位）。整体居中靠右。

    超屏时与 row 同款整组自适应收缩，保持单列陈列与槽位顺序。
    ``bands``：桌面挂件带（逻辑坐标），整组压到时就近平移挪开。
    """
    ax, ay, aw, ah = as_rect(avail)
    ordered, ids = band_slots(slots, categories)
    n = len(ordered)
    if n == 0:
        return []
    default_px = _px_from_wh(w)
    sizes = [slot_frame(slot, default_px) for slot in ordered]
    # 一列装不下：往左再加一列（贴右那列位置不变），图标尺寸不缩
    wrapped = _split_lines(sizes, ah, aw, gap, horizontal=False)
    if wrapped is not None:
        return _place_columns(ordered, sizes, wrapped, (ax, ay, aw, ah), gap,
                              default_px, ids, bands)
    total_h = sum(pair[1] for pair in sizes) + (n - 1) * gap
    max_w = max(pair[0] for pair in sizes)
    actual_gap = gap
    if total_h > ah:
        if n > 1:
            room = ah - sum(pair[1] for pair in sizes)
            actual_gap = max(0, min(actual_gap, room // (n - 1)))
        total_h = sum(pair[1] for pair in sizes) + (n - 1) * actual_gap
        if total_h > ah:
            scale = ah / float(total_h)
            sizes = [(max(1, int(pair[0] * scale)), max(1, int(pair[1] * scale)))
                     for pair in sizes]
            actual_gap = 0
            total_h = sum(pair[1] for pair in sizes)
            max_w = max(pair[0] for pair in sizes)
    if max_w > aw:
        scale = aw / float(max_w)
        sizes = [(max(1, int(pair[0] * scale)), max(1, int(pair[1] * scale)))
                 for pair in sizes]
        max_w = max(pair[0] for pair in sizes)
        actual_gap = 0
        total_h = sum(pair[1] for pair in sizes)
    start_y = ay + (ah - total_h) // 2
    base_x = ax + aw - max_w - DEFAULT_GAP_PX
    base_x, start_y = clamp_point(base_x, start_y, max_w, total_h, (ax, ay, aw, ah))
    # 竖条默认贴右：右缘有挂件时整组就近左移挪开
    base_x, start_y = avoid_bands_rect(
        base_x, start_y, max_w, total_h, (ax, ay, aw, ah), bands
    )
    result: list[PlacedIcon] = []
    cursor_y = start_y
    for k, slot in enumerate(ordered):
        iw, ih = sizes[k]
        cat_id = getattr(slot, "cat_id", None)
        if cat_id and cat_id in ids and not bool(getattr(slot, "hidden", False)):
            result.append(PlacedIcon(
                cat_id=str(cat_id),
                slot_index=int(getattr(slot, "index", 0) or 0),
                x=base_x, y=cursor_y, w=iw, h=ih,
                size_px=slot_px(slot, default_px), rotation=slot_rotation(slot),
                h_px=slot_h(slot, default_px), pad_px=slot_pad(slot), font_px=slot_font(slot),
                content_px=slot_content(slot, default_px),
            ))
        cursor_y += ih + actual_gap
    return result


def _sector_points(
    cx: float,
    cy: float,
    inner: float,
    outer: float,
    angle: float,
    span: float,
    steps: int = 18,
) -> list[tuple[float, float]]:
    """环形扇形多边形采样点（外弧正向、内弧反向）。"""
    start, end = angle - span / 2.0, angle + span / 2.0
    points: list[tuple[float, float]] = []
    for i in range(steps + 1):
        a = start + (end - start) * i / steps
        points.append((cx + outer * math.cos(a), cy + outer * math.sin(a)))
    for i in range(steps, -1, -1):
        a = start + (end - start) * i / steps
        points.append((cx + inner * math.cos(a), cy + inner * math.sin(a)))
    return points


def rotation_pad(
    points: Sequence[tuple[float, float]],
    cell_x: float,
    cell_y: float,
    minimum: int = RING_PAD_PX,
) -> int:
    """扇形单元绕 ``(cell_x, cell_y)`` 任意角度旋转时，包围盒所需的最小外留白。

    旋转后的扇形始终落在以单元中心为圆心、半径 ``excursion``（单元中心到最远
    顶点的距离）的圆内。包围盒在四个方向到单元中心的半宽只要再加上该留白
    都不小于 ``excursion``，就一定能装下任意角度的旋转。留白不足时旋转后的
    边框会被窗口边缘切掉（用户看到"图标被切断"）；扇形越宽留白越大。
    """
    if not points:
        return minimum
    excursion = max(math.hypot(px - cell_x, py - cell_y) for (px, py) in points)
    min_x = min(p[0] for p in points)
    max_x = max(p[0] for p in points)
    min_y = min(p[1] for p in points)
    max_y = max(p[1] for p in points)
    half_width = min(max_x - cell_x, cell_x - min_x, max_y - cell_y, cell_y - min_y)
    # +1 是取整余量：包围盒用 floor/ceil 取整，环缩到默认 2/3 后亚像素误差会露出来。
    return max(minimum, int(math.ceil(excursion - half_width)) + 1)


def ring_cell_scale(px: int, default_px: int) -> float:
    """单个扇形的径向缩放系数（拖扇形外弧调大小用）。

    扇形不是矩形，没法像方框那样改宽高：把它的径向厚度按 ``px / 默认尺寸``
    等比放大 / 缩小，外弧保持在环外缘不动，厚度向内生长——图标与边框始终
    按同一比例变化，且不会撑出窗口包围盒。
    """
    base = max(16, int(default_px or 16))
    try:
        value = int(px or 0)
    except (TypeError, ValueError):
        value = base
    if value <= 0:
        value = base
    return max(0.55, min(1.6, value / float(base)))


def slot_label_color(slot: Any) -> str:
    """槽位的文字颜色；空 = 自动。"""
    value = getattr(slot, "label_color", None)
    return str(value) if value else ""


def slot_borderless(slot: Any) -> bool:
    """槽位是否无边框模式。"""
    return bool(getattr(slot, "borderless", False))


def compute_ring(
    slots: Sequence[Any],
    categories: Iterable[Any],
    w: int,
    h: int,
    avail: Any,
    radius: int | None = None,
    center: Any | None = None,
    bands: Sequence[Any] = (),
    ring_scale: float | None = None,
    center_optional: bool = False,
    _retry: int = 0,
) -> list[PlacedIcon]:
    """游戏径向菜单式圆环：每个图标是带圆角的环形扇形，中心可选圆形图标。

    窗口矩形是该扇形的紧包围盒；透明边角由 ``RingWindow`` 的 mask 穿透。
    ``radius`` 参数保留兼容：显式给出时作为外半径上限，否则按可用区短边计算。
    ``bands``：桌面挂件带（逻辑坐标）；圆环会稍稍挪心以保持满尺寸避开它们。
    ``ring_scale``：整环大小系数（默认 :data:`RING_DEFAULT_SCALE`，Ctrl 可调）。

    角度分配（设计文档 §5.3）：参与圆环的槽位 = 全部槽位**减去**圆环中心所在
    槽位，按 ``slot.index`` 顺序均分角度；空位 / 隐藏位保留自己的角度不补位。
    """
    ax, ay, aw, ah = as_rect(avail)
    ordered = sorted(slots, key=lambda s: int(getattr(s, "index", 0) or 0))
    ids = _category_ids(categories)

    center_cat: str | None = None
    if isinstance(center, str):
        center_cat = center or None
    elif center is not None:
        raw = getattr(center, "cat_id", None)
        center_cat = str(raw) if raw else None
    # 圆环默认必须有中心图标：配置无效 / 中心被隐藏时，自动选第一个可见分类。
    if center_cat:
        center_slot = next(
            (s for s in ordered if getattr(s, "cat_id", None) == center_cat), None
        )
        if center_slot is None or center_slot.cat_id not in ids or bool(getattr(center_slot, "hidden", False)):
            center_cat = None
    if not center_cat and not center_optional:
        center_cat = next(
            (str(s.cat_id) for s in ordered
             if getattr(s, "cat_id", None) in ids and not bool(getattr(s, "hidden", False))),
            None,
        )
    center_enabled = bool(center_cat)

    scale = RING_DEFAULT_SCALE if ring_scale is None else float(ring_scale)
    scale = max(RING_SCALE_MIN, min(RING_SCALE_MAX, scale))
    half = max(24.0, min(aw, ah) / 2.0)
    base_outer = max(24.0, (half - RING_PAD_PX) * scale)
    if radius is not None:
        base_outer = min(base_outer, max(24.0, float(radius)))
    # 参与圆环的槽位 = 全部槽位减去"中心位"槽位（设计 §5.3）：中心位已经单独
    # 绘制，它的角度位必须让出来均分给其余槽位，否则圆环上会留下无意义的空洞。
    # 中心被用户拖走时中心位只是变空，槽位仍然是"中心位"，不回到圆环上——
    # 这样拖走中心图标不会让整环重排（否则环会突然变大、图标被挤出屏幕）。
    hole_index = -1
    if center is not None and not isinstance(center, str):
        try:
            hole_index = int(getattr(center, "slot_index", -1))
        except (TypeError, ValueError):
            hole_index = -1
    if center_enabled and center_cat:
        center_slot = next((s for s in ordered if getattr(s, "cat_id", None) == center_cat), None)
        if center_slot is not None:
            hole_index = int(getattr(center_slot, "index", -1))
    ring_slots = [
        s for s in ordered
        if not (hole_index >= 0 and int(getattr(s, "index", -1)) == hole_index)
        and not (center_enabled and getattr(s, "cat_id", None) == center_cat)
    ]
    n = len(ring_slots)
    span = 2.0 * math.pi * RING_SPAN_RATIO / max(1, n)
    # 中心圆是"标准尺寸"（用户 Ctrl 缩放整环时同比缩出来的），扇形按它定大小：
    # 内缘贴着中心圆只留 RING_CENTER_GAP 的间隙，扇形面积 ≈ 中心圆面积。
    # 几何与"中心位有没有图标"无关：否则把中心图标拖走，整环会突然放大一倍。
    center_radius = min(96.0, max(30.0, base_outer * 0.17))
    inner = center_radius + RING_CENTER_GAP
    outer = math.sqrt(
        inner * inner
        + 2.0 * math.pi * center_radius * center_radius / max(0.4, span)
    )
    outer = min(outer, base_outer)

    cx, cy, footprint = place_circle(
        ax + aw / 2.0, ay + ah / 2.0, outer + RING_PAD_PX, (ax, ay, aw, ah), bands
    )
    if footprint < outer + RING_PAD_PX - 0.5:
        outer = max(24.0, footprint - RING_PAD_PX)
    inner = max(8.0, min(inner, outer - 8.0))
    if inner >= outer - 12.0:
        inner = max(12.0, outer * 0.45)

    result: list[PlacedIcon] = []
    default_px = _px_from_wh(w)
    if n:
        for k, slot in enumerate(ring_slots):
            cat_id = getattr(slot, "cat_id", None)
            angle = -math.pi / 2 + 2.0 * math.pi * k / n
            if not cat_id or cat_id not in ids or bool(getattr(slot, "hidden", False)):
                continue  # 空位 / 隐藏位保留角度，不补位
            # 扇形形状恒定：厚度不随单个图标尺寸变化（尺寸只缩放扇形里的图标内容）
            cell_inner = inner
            points = _sector_points(cx, cy, cell_inner, outer, angle, span)
            min_x = min(p[0] for p in points)
            max_x = max(p[0] for p in points)
            min_y = min(p[1] for p in points)
            max_y = max(p[1] for p in points)
            # 留白按几何精确计算：绕单元中心任意角度旋转后都不得被窗口边缘切掉
            cell_x = cx + (cell_inner + outer) / 2.0 * math.cos(angle)
            cell_y = cy + (cell_inner + outer) / 2.0 * math.sin(angle)
            pad = rotation_pad(points, cell_x, cell_y)
            x = int(math.floor(min_x)) - pad
            y = int(math.floor(min_y)) - pad
            rw = int(math.ceil(max_x - min_x)) + pad * 2
            rh = int(math.ceil(max_y - min_y)) + pad * 2
            result.append(PlacedIcon(
                cat_id=str(cat_id),
                slot_index=int(getattr(slot, "index", 0) or 0),
                x=x, y=y, w=max(1, rw), h=max(1, rh),
                shape="ring_sector", angle=angle, span=span,
                inner_radius=cell_inner, outer_radius=outer,
                ring_inner=inner,
                shape_cx=cx - x, shape_cy=cy - y,
                size_px=slot_px(slot, default_px), rotation=slot_rotation(slot),
                # 扇形是楔形，只支持等比缩放：高度跟随宽度
                h_px=slot_px(slot, default_px), font_px=slot_font(slot),
                content_px=slot_content(slot, default_px),
            ))

    if center_enabled and center_cat:
        pad = RING_PAD_PX
        x = int(math.floor(cx - center_radius)) - pad
        y = int(math.floor(cy - center_radius)) - pad
        size = int(math.ceil(center_radius * 2.0)) + pad * 2
        center_slot = next((s for s in ordered if getattr(s, "cat_id", None) == center_cat), None)
        result.append(PlacedIcon(
            cat_id=str(center_cat), slot_index=-1,
            x=x, y=y, w=size, h=size, is_center=True,
            shape="center", outer_radius=center_radius,
            ring_inner=inner,
            shape_cx=cx - x, shape_cy=cy - y,
            size_px=slot_px(center_slot, default_px) if center_slot else 0,
            rotation=slot_rotation(center_slot) if center_slot else 0.0,
            h_px=slot_px(center_slot, default_px) if center_slot else 0,
            font_px=slot_font(center_slot) if center_slot else 0,
            content_px=slot_content(center_slot, default_px) if center_slot else 0,
        ))
    if result:
        # 旋转留白 / 中心圆留白会让包围盒比 footprint 稍大。超出可用区时先把
        # 整环按超出比例再缩一点重算（最多两轮）——宁可小一点，也不能让图标
        # 被屏幕边或挂件带切掉；实在缩不下去才整体平移进可用区。
        left = min(p.x for p in result)
        top = min(p.y for p in result)
        right = max(p.x + p.w for p in result)
        bottom = max(p.y + p.h for p in result)
        overflow = max(ax - left, ay - top, right - (ax + aw), bottom - (ay + ah))
        if overflow > 0:
            if _retry < 2 and footprint > 60.0:
                factor = max(0.6, 1.0 - (overflow + 2.0) / max(1.0, 2.0 * footprint))
                return compute_ring(
                    slots, categories, w, h, avail, radius, center, bands,
                    scale * factor, _retry + 1,
                )
            dx = ax - left if left < ax else (ax + aw - right if right > ax + aw else 0)
            dy = ay - top if top < ay else (ay + ah - bottom if bottom > ay + ah else 0)
            if dx or dy:
                result = [
                    replace(p, x=p.x + int(dx), y=p.y + int(dy)) for p in result
                ]
    return result


def ring_vacancies(
    slots: Sequence[Any],
    categories: Iterable[Any],
    placements: Sequence[PlacedIcon],
    hole_index: int = -1,
) -> list[dict]:
    """圆环上"空位"的几何（供 RingWindow 画虚线引导 / 接收拖入）。

    从已算好的扇形落位反推环心、内外半径与角序号，再挑出没有图标的角位；
    空位与图标之间是"互换"语义，所以空位也必须能当落点。

    ``hole_index``：中心位槽号（中心图标 / 中心空位所在槽位），不参与圆环，
    因此也不算"可拖入的空位"。
    """
    sectors = [p for p in placements if p.shape == "ring_sector"]
    if not sectors:
        return []
    center = next((p for p in placements if p.is_center), None)
    center_cat = str(center.cat_id) if center is not None else ""
    ordered = sorted(slots, key=lambda s: int(getattr(s, "index", 0) or 0))
    ids = _category_ids(categories)
    ring_slots = [
        s for s in ordered
        if not (hole_index >= 0 and int(getattr(s, "index", -1)) == int(hole_index))
        and not (center_cat and str(getattr(s, "cat_id", "") or "") == center_cat)
    ]

    n = len(ring_slots)
    if n <= 0:
        return []
    ref = sectors[0]
    cx = ref.shape_cx + ref.x
    cy = ref.shape_cy + ref.y
    base_inner = ref.ring_inner or ref.inner_radius
    span = 2.0 * math.pi * RING_SPAN_RATIO / n
    occupied = {int(p.slot_index) for p in sectors}
    result: list[dict] = []
    for k, slot in enumerate(ring_slots):
        index = int(getattr(slot, "index", 0) or 0)
        if index in occupied:
            continue
        cat_id = getattr(slot, "cat_id", None)
        if cat_id and cat_id in ids and not bool(getattr(slot, "hidden", False)):
            continue  # 占位却没算进 placements 的异常情况，跳过
        result.append({
            "index": index,
            "angle": -math.pi / 2 + 2.0 * math.pi * k / n,
            "span": span,
            "inner": base_inner,
            "outer": ref.outer_radius,
            "cx": cx,
            "cy": cy,
        })
    return result



def compute_base(config: Any, categories: Sequence[Any], screens: Sequence[Any],
                 exclude_bands: Sequence[Any] = ()) -> list[PlacedIcon]:
    """只按布局模式计算基准落位，不应用单图标拖动偏移。

    ``exclude_bands``：桌面挂件带（逻辑坐标矩形，来自 desktop_host.desktop_hud_bands
    的物理坐标经 overlay 换算）。整组布局（横条 / 竖条 / 圆环）会就近挪位避开，
    不被 SAO HUD 等顶层挂件窗口遮住。
    """
    w, h = icon_size(getattr(config, "icon_px", DEFAULT_ICON_PX))
    slots = list(getattr(config, "slots", []) or [])
    mode = str(getattr(config, "mode", MODE_ROW) or MODE_ROW)
    if mode == MODE_FREE:
        return compute_free(slots, categories, w, h, virtual_desktop_rect(screens))
    anchor = resolve_anchor_screen(config, screens)
    avail = screen_available_rect(anchor)
    if mode == MODE_ROW:
        return compute_row(slots, categories, w, h, avail, bands=exclude_bands)
    if mode == MODE_COLUMN:
        return compute_column(slots, categories, w, h, avail, bands=exclude_bands)
    if mode == MODE_RING:
        center_cfg = getattr(config, "ring_center", None)
        return compute_ring(slots, categories, w, h, avail,
                            center=center_cfg,
                            bands=exclude_bands,
                            ring_scale=getattr(config, "ring_scale", RING_DEFAULT_SCALE),
                            center_optional=bool(getattr(center_cfg, "manual_empty", False)))
    return compute_free(slots, categories, w, h, virtual_desktop_rect(screens))


def compute(config: Any, categories: Sequence[Any], screens: Sequence[Any],
            exclude_bands: Sequence[Any] = ()) -> list[PlacedIcon]:
    """按配置模式 + 单图标偏移计算最终落位（纯函数入口）。"""
    base = compute_base(config, categories, screens, exclude_bands)
    mode = str(getattr(config, "mode", MODE_ROW) or MODE_ROW)
    # free 用绝对坐标；ring 用槽位换位（偏移会让扇形飞出窗口而"消失"）。
    if mode == MODE_FREE or mode == MODE_RING:
        return base
    # 锁定只禁止拖动/缩放（由 overlay 在拖动回调处拦截），落位仍要带上已保存的
    # 单图标偏移：否则一开锁图标就集体跳回基准位置。
    slots_by_cat = {
        str(getattr(slot, "cat_id", "")): slot
        for slot in getattr(config, "slots", []) or []
        if getattr(slot, "cat_id", None)
    }
    virtual = virtual_desktop_rect(screens)
    result: list[PlacedIcon] = []
    for placed in base:
        slot = slots_by_cat.get(placed.cat_id)
        if slot is not None and bool(getattr(slot, "has_offset", False)):
            placed = replace(
                placed,
                x=placed.x + int(getattr(slot, "offset_x", 0) or 0),
                y=placed.y + int(getattr(slot, "offset_y", 0) or 0),
            )
        x, y = clamp_point(placed.x, placed.y, placed.w, placed.h, virtual)
        if (x, y) != (placed.x, placed.y):
            placed = replace(placed, x=x, y=y)
        result.append(placed)
    return result


class LayoutEngine:
    """类图约定的布局入口（全部为静态纯函数，转发到模块级实现）。

    保留模块级函数是为了让单测直接调用；本类保证调用方与架构类图一致，
    不引入状态、不依赖窗口 / Win32 / 文件 IO。
    """

    @staticmethod
    def compute(config: Any, categories: Sequence[Any], screens: Sequence[Any],
                exclude_bands: Sequence[Any] = ()) -> list[PlacedIcon]:
        return compute(config, categories, screens, exclude_bands)

    @staticmethod
    def compute_base(config: Any, categories: Sequence[Any], screens: Sequence[Any],
                     exclude_bands: Sequence[Any] = ()) -> list[PlacedIcon]:
        return compute_base(config, categories, screens, exclude_bands)

    @staticmethod
    def avoid_bands_rect(x: int, y: int, w: int, h: int, avail: Any,
                         bands: Sequence[Any]) -> tuple[int, int]:
        return avoid_bands_rect(x, y, w, h, avail, bands)

    @staticmethod
    def place_circle(cx0: float, cy0: float, r_max: float, avail: Any,
                     bands: Sequence[Any]) -> tuple[float, float, float]:
        return place_circle(cx0, cy0, r_max, avail, bands)

    @staticmethod
    def compute_free(slots: Sequence[Any], categories: Iterable[Any],
                     w: int, h: int, virtual_rect: Any) -> list[PlacedIcon]:
        return compute_free(slots, categories, w, h, virtual_rect)

    @staticmethod
    def compute_row(slots: Sequence[Any], categories: Iterable[Any],
                    w: int, h: int, avail: Any, gap: int = DEFAULT_GAP_PX,
                    bands: Sequence[Any] = ()) -> list[PlacedIcon]:
        return compute_row(slots, categories, w, h, avail, gap, bands)

    @staticmethod
    def compute_column(slots: Sequence[Any], categories: Iterable[Any],
                       w: int, h: int, avail: Any, gap: int = DEFAULT_GAP_PX,
                       bands: Sequence[Any] = ()) -> list[PlacedIcon]:
        return compute_column(slots, categories, w, h, avail, gap, bands)

    @staticmethod
    def fit_strip_size(n: int, main: int, cross: int, avail_main: int,
                       avail_cross: int, gap: int = DEFAULT_GAP_PX) -> tuple[int, int, int]:
        return fit_strip_size(n, main, cross, avail_main, avail_cross, gap)

    @staticmethod
    def compute_ring(slots: Sequence[Any], categories: Iterable[Any],
                     w: int, h: int, avail: Any,
                     radius: int | None = None, center: Any | None = None,
                     bands: Sequence[Any] = (),
                     ring_scale: float | None = None,
                     center_optional: bool = False) -> list[PlacedIcon]:
        return compute_ring(slots, categories, w, h, avail, radius, center, bands,
                            ring_scale, center_optional)

    @staticmethod
    def ring_vacancies(slots: Sequence[Any], categories: Iterable[Any],
                       placements: Sequence[PlacedIcon],
                       hole_index: int = -1) -> list[dict]:
        return ring_vacancies(slots, categories, placements, hole_index)

    @staticmethod
    def ring_cell_scale(px: int, default_px: int) -> float:
        return ring_cell_scale(px, default_px)

    @staticmethod
    def clamp_point(x: int, y: int, w: int, h: int, rect: Any) -> tuple[int, int]:
        return clamp_point(x, y, w, h, rect)

    @staticmethod
    def resolve_anchor_screen(config: Any, screens: Sequence[Any]) -> Any | None:
        return resolve_anchor_screen(config, screens)
