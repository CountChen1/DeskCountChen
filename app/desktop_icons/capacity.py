"""图标位容量判断（圆环 8 位 vs 横竖条自动加一排）。

托盘「新建图标指向路径…」和图标右键浮窗「新增图标指向路径…」是两个入口，
必须共用同一套口径：圆环只有 8 个位置（1 中心 + 7 扇形）满了就提示并不动配置；
横竖条空间大，放不下会自动加一排，永远不拦。

这里只做纯计算，不碰 UI，便于两条入口和单测复用。
"""

from __future__ import annotations

from typing import Any, Iterable

from app.desktop_icons import MODE_RING
from app.desktop_icons.layout import RING_SLOT_CAPACITY

RING_FULL_MESSAGE = (
    "圆环形布局图标栏已满，本次没有做任何改动。"
    "想再加图标：先删掉一个图标，或把布局切成横向 / 竖向长条（那里放不下会自动加一排）。"
)


def _slots(config: Any) -> list:
    return list(getattr(config, "slots", None) or [])


def _cat_id(cat: Any) -> str:
    """分类 id：兼容 CategoryConfig 对象与测试里的 dict / 轻量替身。"""
    if cat is None:
        return ""
    if isinstance(cat, dict):
        return str(cat.get("id") or "")
    return str(getattr(cat, "id", "") or "")


def is_ring(config: Any) -> bool:
    return str(getattr(config, "mode", "")) == MODE_RING


def ring_capacity(config: Any) -> int:
    """圆环的物理位置数：默认 8（1 中心 + 7 扇形），已有更多槽位时以实际为准。"""
    return max(RING_SLOT_CAPACITY, len(_slots(config)))


def ring_used_slots(config: Any) -> int:
    """已被分类占用的位置数（隐藏图标也算：它们恢复时要用回原位）。"""
    return sum(1 for slot in _slots(config) if getattr(slot, "cat_id", None))


def visible_icon_count(config: Any, categories: Iterable = ()) -> int:
    """屏幕上真的显示出来的图标数（槽位有分类、且那分类存在、且没被隐藏）。"""
    ids = {cid for cid in (_cat_id(c) for c in categories) if cid}
    return sum(
        1
        for slot in _slots(config)
        if str(getattr(slot, "cat_id", "") or "") in ids
        and not bool(getattr(slot, "hidden", False))
    )


def ring_add_blocked(config: Any, categories: Iterable = ()) -> bool:
    """圆环要不要拒绝"新增图标"：位置占满或可见图标已满。横竖条永不拒绝。"""
    if not is_ring(config):
        return False
    limit = ring_capacity(config)
    return ring_used_slots(config) >= limit or visible_icon_count(config, categories) >= limit


def ring_restore_blocked(config: Any, categories: Iterable = ()) -> bool:
    """圆环要不要拒绝"恢复全部隐藏图标"：屏幕上已经摆满 8 个图标。"""
    if not is_ring(config):
        return False
    return visible_icon_count(config, categories) >= RING_SLOT_CAPACITY
