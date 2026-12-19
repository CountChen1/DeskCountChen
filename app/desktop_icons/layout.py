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
- 自由坐标 ``(0, 0)`` 视为"尚未设置"的哨兵，首次分配时按网格避让生成，不叠加原点。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from app.desktop_icons import MODE_FREE, MODE_RING, MODE_ROW, MODE_COLUMN

# 图标窗口矩形 = 图标 + 文字 + 内边距（紧包围盒，矩形外完全穿透）
ICON_PADDING_PX = 6
LABEL_HEIGHT_PX = 22
DEFAULT_ICON_PX = 64
DEFAULT_GAP_PX = 12

# 首次自由布局默认坐标：从可用区左上角内缩后做网格排布，逐个避让已占用坐标
DEFAULT_FREE_MARGIN_PX = 48
DEFAULT_FREE_GAP_PX = 24
DEFAULT_AVAILABLE_RECT: tuple[int, int, int, int] = (0, 0, 1920, 1080)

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


def icon_size(icon_px: int) -> tuple[int, int]:
    """图标窗口的紧包围盒尺寸 ``(w, h)``。"""
    px = max(16, int(icon_px or DEFAULT_ICON_PX))
    return px + 2 * ICON_PADDING_PX, px + LABEL_HEIGHT_PX + 2 * ICON_PADDING_PX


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
        if index in fills:
            x, y = fills[index]
        else:
            x, y = int(getattr(slot, "x", 0) or 0), int(getattr(slot, "y", 0) or 0)
        x, y = clamp_point(x, y, w, h, virtual_rect)
        result.append(PlacedIcon(
            cat_id=str(getattr(slot, "cat_id")),
            slot_index=index, x=x, y=y, w=w, h=h,
        ))
    return result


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


def compute_row(
    slots: Sequence[Any],
    categories: Iterable[Any],
    w: int,
    h: int,
    avail: Any,
    gap: int = DEFAULT_GAP_PX,
) -> list[PlacedIcon]:
    """横向长条：全槽位（含空位）等宽占位，空位留白不压缩；整体居中靠下。

    超屏时整组自适应收缩（先压间距、再等比缩小图标），绝不逐图标 clamp 到同一边界。
    """
    ax, ay, aw, ah = as_rect(avail)
    ordered = sorted(slots, key=lambda s: int(getattr(s, "index", 0) or 0))
    n = len(ordered)
    if n == 0:
        return []
    iw, ih, actual_gap = fit_strip_size(n, w, h, aw, ah, gap)
    total_w = n * iw + (n - 1) * actual_gap
    start_x = ax + (aw - total_w) // 2
    base_y = ay + ah - ih - DEFAULT_GAP_PX
    # 只对整组锚点 clamp 一次（整组已保证装得下）
    start_x, base_y = clamp_point(start_x, base_y, total_w, ih, (ax, ay, aw, ah))
    ids = _category_ids(categories)
    result: list[PlacedIcon] = []
    for k, slot in enumerate(ordered):
        cat_id = getattr(slot, "cat_id", None)
        if not cat_id or cat_id not in ids or bool(getattr(slot, "hidden", False)):
            continue
        result.append(PlacedIcon(
            cat_id=str(cat_id),
            slot_index=int(getattr(slot, "index", 0) or 0),
            x=start_x + k * (iw + actual_gap), y=base_y, w=iw, h=ih,
        ))
    return result


def compute_column(
    slots: Sequence[Any],
    categories: Iterable[Any],
    w: int,
    h: int,
    avail: Any,
    gap: int = DEFAULT_GAP_PX,
) -> list[PlacedIcon]:
    """竖向长条：全槽位（含空位）等高占位，空位留白不压缩；整体居中靠右。

    超屏时与 row 同款整组自适应收缩，保持单列陈列与槽位顺序。
    """
    ax, ay, aw, ah = as_rect(avail)
    ordered = sorted(slots, key=lambda s: int(getattr(s, "index", 0) or 0))
    n = len(ordered)
    if n == 0:
        return []
    ih, iw, actual_gap = fit_strip_size(n, h, w, ah, aw, gap)
    total_h = n * ih + (n - 1) * actual_gap
    start_y = ay + (ah - total_h) // 2
    base_x = ax + aw - iw - DEFAULT_GAP_PX
    base_x, start_y = clamp_point(base_x, start_y, iw, total_h, (ax, ay, aw, ah))
    ids = _category_ids(categories)
    result: list[PlacedIcon] = []
    for k, slot in enumerate(ordered):
        cat_id = getattr(slot, "cat_id", None)
        if not cat_id or cat_id not in ids or bool(getattr(slot, "hidden", False)):
            continue
        result.append(PlacedIcon(
            cat_id=str(cat_id),
            slot_index=int(getattr(slot, "index", 0) or 0),
            x=base_x, y=start_y + k * (ih + actual_gap), w=iw, h=ih,
        ))
    return result


def compute_ring(
    slots: Sequence[Any],
    categories: Iterable[Any],
    w: int,
    h: int,
    avail: Any,
    radius: int | None = None,
    center: Any | None = None,
) -> list[PlacedIcon]:
    """圆环：全槽位（含空位）均分角度；中心分类从圆环排除并在圆心单独绘制。

    Args:
        radius: 显式半径（像素）；None 时按可用区短边自动计算。
        center: ``RingCenterConfig`` 风格对象（``enabled`` / ``cat_id``）或分类 id 字符串。
    """
    ax, ay, aw, ah = as_rect(avail)
    cx, cy = ax + aw // 2, ay + ah // 2
    ordered = sorted(slots, key=lambda s: int(getattr(s, "index", 0) or 0))
    n = len(ordered)
    ids = _category_ids(categories)

    center_cat: str | None = None
    center_enabled = False
    if isinstance(center, str):
        center_enabled, center_cat = bool(center), center
    elif center is not None:
        center_enabled = bool(getattr(center, "enabled", False))
        raw = getattr(center, "cat_id", None)
        center_cat = str(raw) if raw else None
    if center_enabled and center_cat and center_cat not in ids:
        center_cat = None
    # 中心分类同样受 hidden 约束：隐藏后圆心不得继续绘制（也不回环）
    if center_cat:
        center_slot = next(
            (s for s in ordered if getattr(s, "cat_id", None) == center_cat), None
        )
        if center_slot is None or bool(getattr(center_slot, "hidden", False)):
            center_cat = None

    r = radius
    if r is None:
        r = min(aw, ah) // 2 - DEFAULT_GAP_PX - max(w, h) // 2
    r = max(0, int(r))

    result: list[PlacedIcon] = []
    for k, slot in enumerate(ordered):
        cat_id = getattr(slot, "cat_id", None)
        if not cat_id or cat_id not in ids or bool(getattr(slot, "hidden", False)):
            continue  # 空位/隐藏位保留角度 k，只是不绘制
        if center_enabled and center_cat and cat_id == center_cat:
            continue
        angle = -math.pi / 2 + 2 * math.pi * k / n
        x = int(round(cx + r * math.cos(angle) - w / 2))
        y = int(round(cy + r * math.sin(angle) - h / 2))
        x, y = clamp_point(x, y, w, h, (ax, ay, aw, ah))
        result.append(PlacedIcon(
            cat_id=str(cat_id),
            slot_index=int(getattr(slot, "index", 0) or 0),
            x=x, y=y, w=w, h=h,
        ))

    if center_enabled and center_cat:
        x, y = clamp_point(cx - w // 2, cy - h // 2, w, h, (ax, ay, aw, ah))
        result.append(PlacedIcon(
            cat_id=center_cat, slot_index=-1,
            x=x, y=y, w=w, h=h, is_center=True,
        ))
    return result


def compute(config: Any, categories: Sequence[Any], screens: Sequence[Any]) -> list[PlacedIcon]:
    """按配置模式计算全部可见图标落位（纯函数入口）。"""
    w, h = icon_size(getattr(config, "icon_px", DEFAULT_ICON_PX))
    slots = list(getattr(config, "slots", []) or [])
    mode = str(getattr(config, "mode", MODE_FREE) or MODE_FREE)
    if mode == MODE_FREE:
        return compute_free(slots, categories, w, h, virtual_desktop_rect(screens))
    anchor = resolve_anchor_screen(config, screens)
    avail = screen_available_rect(anchor)
    if mode == MODE_ROW:
        return compute_row(slots, categories, w, h, avail)
    if mode == MODE_COLUMN:
        return compute_column(slots, categories, w, h, avail)
    if mode == MODE_RING:
        return compute_ring(slots, categories, w, h, avail,
                            center=getattr(config, "ring_center", None))
    # 未知模式安全回退自由布局（配置容错）
    return compute_free(slots, categories, w, h, virtual_desktop_rect(screens))


class LayoutEngine:
    """类图约定的布局入口（全部为静态纯函数，转发到模块级实现）。

    保留模块级函数是为了让单测直接调用；本类保证调用方与架构类图一致，
    不引入状态、不依赖窗口 / Win32 / 文件 IO。
    """

    @staticmethod
    def compute(config: Any, categories: Sequence[Any], screens: Sequence[Any]) -> list[PlacedIcon]:
        return compute(config, categories, screens)

    @staticmethod
    def compute_free(slots: Sequence[Any], categories: Iterable[Any],
                     w: int, h: int, virtual_rect: Any) -> list[PlacedIcon]:
        return compute_free(slots, categories, w, h, virtual_rect)

    @staticmethod
    def compute_row(slots: Sequence[Any], categories: Iterable[Any],
                    w: int, h: int, avail: Any, gap: int = DEFAULT_GAP_PX) -> list[PlacedIcon]:
        return compute_row(slots, categories, w, h, avail, gap)

    @staticmethod
    def compute_column(slots: Sequence[Any], categories: Iterable[Any],
                       w: int, h: int, avail: Any, gap: int = DEFAULT_GAP_PX) -> list[PlacedIcon]:
        return compute_column(slots, categories, w, h, avail, gap)

    @staticmethod
    def fit_strip_size(n: int, main: int, cross: int, avail_main: int,
                       avail_cross: int, gap: int = DEFAULT_GAP_PX) -> tuple[int, int, int]:
        return fit_strip_size(n, main, cross, avail_main, avail_cross, gap)

    @staticmethod
    def compute_ring(slots: Sequence[Any], categories: Iterable[Any],
                     w: int, h: int, avail: Any,
                     radius: int | None = None, center: Any | None = None) -> list[PlacedIcon]:
        return compute_ring(slots, categories, w, h, avail, radius, center)

    @staticmethod
    def clamp_point(x: int, y: int, w: int, h: int, rect: Any) -> tuple[int, int]:
        return clamp_point(x, y, w, h, rect)

    @staticmethod
    def resolve_anchor_screen(config: Any, screens: Sequence[Any]) -> Any | None:
        return resolve_anchor_screen(config, screens)
