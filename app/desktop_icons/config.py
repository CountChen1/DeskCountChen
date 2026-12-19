"""桌面图标层配置数据层（独立文件 APP_DIR/.desktop_icons.json）。

设计约束：
- 复用 :func:`app.config.atomic_write_json`，损坏文件回退默认且**不覆盖原文件**；
- ``slots`` 是稳定槽位列表，顺序即槽位 ID，删除 / 隐藏只置空不压缩；
- ``has_pos`` 区分“未分配”与合法 ``(0, 0)``；首次分配按网格避让已有槽位；
- 整组布局用 ``offset_x/offset_y`` 保存单图标拖动偏移，``layout_locked`` 控制是否允许拖动；
- 已有有效 x/y 一律原样保留，只在布局入口 clamp 到虚拟桌面。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from app.config import atomic_write_json, clamp_int, normalize_bool
from app.desktop_icons import MODE_FREE, MODE_RING, MODE_ROW, MODES
from app.desktop_icons.layout import (
    DEFAULT_AVAILABLE_RECT,
    MAX_ICON_PX,
    MIN_ICON_PX,
    icon_size,
    next_free_position,
    assign_free_coords,
)

logger = logging.getLogger(__name__)

CONFIG_VERSION = 1
DEFAULT_ICON_PX = 64
DEFAULT_BACKGROUND_COLOR = "#202630"
DEFAULT_BACKGROUND_OPACITY = 55
BACKGROUND_STYLES = ("transparent", "glass")


def _normalize_color(value: Any) -> str:
    if isinstance(value, str):
        text = value.strip()
        if len(text) == 7 and text.startswith("#"):
            try:
                int(text[1:], 16)
                return text.upper()
            except ValueError:
                pass
    return DEFAULT_BACKGROUND_COLOR


# 本 schema 必须出现的顶层字段（旧版 / 未来版本文件一律只读回退，不静默改写）
_REQUIRED_KEYS = ("version", "mode", "ring_center", "anchor_screen", "icon_px", "slots")


def _has_structural_problems(d: Any) -> bool:
    """结构 / 版本校验：有任何一项不成立都视为"损坏"，禁止写回原文件。

    只做校验、不做修正：from_dict 的 clamp / 重编号是内存容错，不能成为覆盖
    用户文件的依据。
    """
    if not isinstance(d, dict):
        return True
    if any(key not in d for key in _REQUIRED_KEYS):
        return True
    if d.get("version") != CONFIG_VERSION:
        return True
    if not isinstance(d.get("mode"), str):
        return True
    if not isinstance(d.get("anchor_screen"), str):
        return True
    if not isinstance(d.get("ring_center"), dict):
        return True
    for key in ("icon_px",):
        value = d.get(key)
        if not isinstance(value, (int, float, str)):
            return True
        try:
            int(value)
        except (TypeError, ValueError):
            return True
    slots = d.get("slots")
    if not isinstance(slots, list):
        return True
    seen: set[int] = set()
    for item in slots:
        if not isinstance(item, dict):
            return True
        if "index" not in item:
            return True
        try:
            index = int(item["index"])
        except (TypeError, ValueError):
            return True
        if index in seen:  # 重复 index 不能静默重编号后写回
            return True
        seen.add(index)
        cat_id = item.get("cat_id")
        if cat_id is not None and not isinstance(cat_id, str):
            return True
        for key in ("x", "y"):
            if key in item:
                value = item[key]
                if not isinstance(value, (int, float, str)):
                    return True
                try:
                    int(value)
                except (TypeError, ValueError):
                    return True
        if "hidden" in item and not isinstance(item["hidden"], (bool, int, float, str)):
            return True
        for key in ("offset_x", "offset_y"):
            if key in item:
                value = item[key]
                if not isinstance(value, (int, float, str)):
                    return True
                try:
                    int(value)
                except (TypeError, ValueError):
                    return True
        if "has_offset" in item and not isinstance(item["has_offset"], (bool, int, float, str)):
            return True
        for key in ("size_px", "rotation"):
            if key not in item:
                continue
            value = item[key]
            if not isinstance(value, (int, float, str)):
                return True
            try:
                float(value)
            except (TypeError, ValueError):
                return True
    for key in ("layout_locked",):
        if key in d and not isinstance(d[key], (bool, int, float, str)):
            return True
    for key in ("background_style", "background_color"):
        if key in d and not isinstance(d[key], str):
            return True
    if "background_opacity" in d:
        value = d["background_opacity"]
        if not isinstance(value, (int, float, str)):
            return True
        try:
            int(value)
        except (TypeError, ValueError):
            return True
    return False


@dataclass
class RingCenterConfig:
    """圆环中心配置：开启且指定了分类时，该分类在圆心绘制并从圆环排除。"""

    enabled: bool = False
    cat_id: str | None = None

    def to_dict(self) -> dict:
        return {"enabled": bool(self.enabled), "cat_id": self.cat_id}

    @classmethod
    def from_dict(cls, d: Any) -> "RingCenterConfig":
        d = d if isinstance(d, dict) else {}
        raw = d.get("cat_id")
        cat_id = str(raw) if raw else None
        return cls(enabled=normalize_bool(d.get("enabled"), False), cat_id=cat_id)


@dataclass
class IconSlot:
    """稳定槽位：``cat_id=None`` 表示删除后的空位；``hidden=True`` 保留 cat_id 与坐标。"""

    index: int
    cat_id: str | None
    hidden: bool = False
    x: int = 0
    y: int = 0
    # (0,0) 是合法桌面坐标，不能当哨兵；显式标记是否已有自由坐标。
    # 旧配置没有该字段时按 x/y 是否非 (0,0) 推断，保持向后兼容。
    has_pos: bool = False
    # 整组布局下的单图标拖动偏移。布局锁定或切换布局时忽略/清除。
    offset_x: int = 0
    offset_y: int = 0
    has_offset: bool = False
    # 单图标个性化：size_px=0 表示跟随全局 icon_px；rotation 为顺时针角度。
    size_px: int = 0
    rotation: float = 0.0

    def to_dict(self) -> dict:
        return {
            "index": int(self.index),
            "cat_id": self.cat_id,
            "hidden": bool(self.hidden),
            "x": int(self.x),
            "y": int(self.y),
            "has_pos": bool(self.has_pos),
            "offset_x": int(self.offset_x),
            "offset_y": int(self.offset_y),
            "has_offset": bool(self.has_offset),
            "size_px": int(self.size_px),
            "rotation": round(float(self.rotation), 2),
        }

    @classmethod
    def from_dict(cls, d: Any) -> "IconSlot":
        d = d if isinstance(d, dict) else {}
        raw = d.get("cat_id")
        cat_id = str(raw) if raw else None
        x = clamp_int(d.get("x"), -100_000, 100_000, 0)
        y = clamp_int(d.get("y"), -100_000, 100_000, 0)
        raw_has_pos = d.get("has_pos")
        if raw_has_pos is None:
            has_pos = x != 0 or y != 0  # 旧配置推断
        else:
            has_pos = normalize_bool(raw_has_pos, False)
        offset_x = clamp_int(d.get("offset_x"), -100_000, 100_000, 0)
        offset_y = clamp_int(d.get("offset_y"), -100_000, 100_000, 0)
        raw_has_offset = d.get("has_offset")
        if raw_has_offset is None:
            has_offset = offset_x != 0 or offset_y != 0
        else:
            has_offset = normalize_bool(raw_has_offset, False)
        try:
            size_px = int(d.get("size_px") or 0)
        except (TypeError, ValueError):
            size_px = 0
        if size_px and not (MIN_ICON_PX <= size_px <= MAX_ICON_PX):
            size_px = 0
        try:
            rotation = float(d.get("rotation") or 0.0) % 360.0
        except (TypeError, ValueError):
            rotation = 0.0
        return cls(
            index=clamp_int(d.get("index"), 0, 1_000_000, 0),
            cat_id=cat_id,
            hidden=normalize_bool(d.get("hidden"), False),
            x=x, y=y,
            has_pos=has_pos,
            offset_x=offset_x,
            offset_y=offset_y,
            has_offset=has_offset,
            size_px=size_px,
            rotation=rotation,
        )

    def has_free_coord(self) -> bool:
        """是否已有有效自由坐标（``(0,0)`` 只要 has_pos=True 就是有效落点）。"""
        return bool(self.has_pos)


@dataclass
class DesktopIconsConfig:
    """图标层配置根对象。"""

    version: int = CONFIG_VERSION
    mode: str = MODE_ROW
    layout_locked: bool = False
    background_style: str = "glass"
    background_color: str = DEFAULT_BACKGROUND_COLOR
    background_opacity: int = DEFAULT_BACKGROUND_OPACITY
    ring_center: RingCenterConfig = field(default_factory=RingCenterConfig)
    anchor_screen: str = ""
    icon_px: int = DEFAULT_ICON_PX
    slots: list[IconSlot] = field(default_factory=list)
    config_path: Path | None = field(default=None, repr=False)
    # 损坏文件回退默认时必须"不覆盖原文件"：此标记阻止后续自动落盘。
    # 文件不存在（首次启动）时为 True，允许创建；解析失败时为 False。
    load_ok: bool = field(default=True, repr=False)

    # -- 序列化 ------------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "version": int(self.version),
            "mode": self.mode,
            "layout_locked": bool(self.layout_locked),
            "background_style": self.background_style,
            "background_color": self.background_color,
            "background_opacity": int(self.background_opacity),
            "ring_center": self.ring_center.to_dict(),
            "anchor_screen": self.anchor_screen,
            "icon_px": int(self.icon_px),
            "slots": [s.to_dict() for s in self.slots],
        }

    @classmethod
    def from_dict(cls, d: Any, config_path: Path | None = None) -> "DesktopIconsConfig":
        d = d if isinstance(d, dict) else {}
        mode = str(d.get("mode") or MODE_ROW).strip().casefold()
        if mode not in MODES:
            mode = MODE_ROW
        raw_slots = d.get("slots")
        slots: list[IconSlot] = []
        if isinstance(raw_slots, list):
            seen: set[int] = set()
            for item in raw_slots:
                if not isinstance(item, dict):
                    logger.warning("图标槽位配置损坏，已跳过: %r", item)
                    continue
                try:
                    slot = IconSlot.from_dict(item)
                except Exception as exc:  # noqa: BLE001 - 单条损坏不拖垮全局
                    logger.warning("图标槽位配置损坏，已跳过: %s (%s)", item, exc)
                    continue
                if slot.index in seen:  # 重复 index 防御：重新编号，不丢槽位
                    slot.index = max(seen) + 1
                seen.add(slot.index)
                slots.append(slot)
        slots.sort(key=lambda s: s.index)
        anchor = d.get("anchor_screen")
        background_style = str(d.get("background_style") or "glass").strip().casefold()
        if background_style not in BACKGROUND_STYLES:
            background_style = "glass"
        background_opacity = clamp_int(
            d.get("background_opacity"), 0, 100, DEFAULT_BACKGROUND_OPACITY
        )
        if background_style == "transparent":
            background_opacity = 0
        elif background_opacity <= 0:
            background_opacity = DEFAULT_BACKGROUND_OPACITY
        return cls(
            version=clamp_int(d.get("version"), 1, 1, CONFIG_VERSION),
            mode=mode,
            layout_locked=normalize_bool(d.get("layout_locked"), False),
            background_style=background_style,
            background_color=_normalize_color(d.get("background_color")),
            background_opacity=background_opacity,
            ring_center=RingCenterConfig.from_dict(d.get("ring_center")),
            anchor_screen=str(anchor).strip() if isinstance(anchor, str) else "",
            icon_px=clamp_int(d.get("icon_px"), 48, 128, DEFAULT_ICON_PX),
            slots=slots,
            config_path=config_path,
        )

    @classmethod
    def load(cls, path: Path) -> "DesktopIconsConfig":
        """加载配置；缺失 / 损坏 / 字段缺失 → 默认配置且不覆盖原文件。"""
        try:
            text = Path(path).read_text(encoding="utf-8")
            data = json.loads(text)
        except FileNotFoundError:
            logger.info("桌面图标层配置不存在，使用默认: %s", path)
            return cls(config_path=path)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            logger.warning("桌面图标层配置损坏，使用默认(不覆盖原文件) %s: %s", path, exc)
            return cls(config_path=path, load_ok=False)
        if _has_structural_problems(data):
            logger.warning("桌面图标层配置结构/版本不兼容，使用内存默认且不覆盖原文件: %s", path)
            return cls(config_path=path, load_ok=False)
        cfg = cls.from_dict(data, config_path=path)
        logger.info("桌面图标层配置已加载: %s（%d 槽位）", path, len(cfg.slots))
        return cfg

    def save(self, path: Path | None = None) -> None:
        """原子写配置（唯一写入口）。"""
        target = path or self.config_path
        if target is None:
            return
        atomic_write_json(Path(target), self.to_dict())

    # -- 槽位管理 ----------------------------------------------------------

    def slot_for(self, cat_id: str) -> IconSlot | None:
        for slot in self.slots:
            if slot.cat_id == cat_id:
                return slot
        return None

    def ensure_free_coords(self, available_rect: Any = None) -> dict[int, tuple[int, int]]:
        """为未设置自由坐标的槽位生成级联网格坐标（已有坐标原样保留）。"""
        rect = DEFAULT_AVAILABLE_RECT if available_rect is None else available_rect
        w, h = icon_size(self.icon_px)
        fills = assign_free_coords(self.slots, w, h, rect)
        for slot in self.slots:
            if slot.index in fills:
                slot.x, slot.y = fills[slot.index]
                slot.has_pos = True
        return fills

    def ensure_slot(self, cat_id: str, available_rect: Any = None) -> IconSlot:
        """取得分类的稳定槽位：优先复用空位，否则追加，绝不压缩已有槽位。

        新槽位（含被复用的无坐标空位）会按网格规则分配一个不与已有槽位重叠的
        默认自由坐标；已有有效坐标原样保留。
        """
        existing = self.slot_for(cat_id)
        if existing is not None:
            return existing
        rect = DEFAULT_AVAILABLE_RECT if available_rect is None else available_rect
        for slot in self.slots:
            if slot.cat_id is None:
                slot.cat_id = cat_id
                slot.hidden = False
                if not slot.has_free_coord():
                    w, h = icon_size(self.icon_px)
                    slot.x, slot.y = next_free_position(
                        [s for s in self.slots if s is not slot], w, h, rect
                    )
                    slot.has_pos = True
                return slot
        index = max((s.index for s in self.slots), default=-1) + 1
        w, h = icon_size(self.icon_px)
        x, y = next_free_position(self.slots, w, h, rect)
        slot = IconSlot(index=index, cat_id=cat_id, hidden=False, x=x, y=y, has_pos=True)
        self.slots.append(slot)
        return slot

    def set_hidden(self, cat_id: str, hidden: bool) -> None:
        """隐藏 / 恢复图标：只改 hidden，**保留 cat_id 与 x/y 空位**。"""
        slot = self.slot_for(cat_id)
        if slot is None:
            return
        slot.hidden = bool(hidden)

    def set_ring_center(self, cat_id: str | None) -> None:
        """设置圆心分类；None 表示中心不放（enabled=False）。"""
        if cat_id is None:
            self.ring_center.enabled = False
            self.ring_center.cat_id = None
        else:
            self.ring_center.enabled = True
            self.ring_center.cat_id = str(cat_id)

    def visible_cat_ids(self, categories: Iterable[Any]) -> list[str]:
        """按槽位顺序返回存在且未隐藏的分类 id（去重）。"""
        ids = {
            str(cat) if isinstance(cat, str) else str(getattr(cat, "id", ""))
            for cat in categories
        }
        ids.discard("")
        result: list[str] = []
        for slot in self.slots:
            cat_id = slot.cat_id
            if cat_id and cat_id in ids and not slot.hidden and cat_id not in result:
                result.append(cat_id)
        return result

    def ensure_ring_center(self, categories: Iterable[Any]) -> str | None:
        """圆环布局默认中心：已有有效中心沿用，否则取第一个可见分类。"""
        visible = self.visible_cat_ids(categories)
        current = self.ring_center.cat_id
        if current not in visible:
            current = visible[0] if visible else None
        self.set_ring_center(current)
        return current

    def swap_categories(self, cat_a: str, cat_b: str) -> bool:
        """交换两个分类所在的槽位内容（位置互换），槽位 index 不变。

        圆环拖动换位用：category 自带尺寸 / 角度 / 隐藏状态随分类一起走，
        槽位 index 与桌面坐标属于"位置"，留在原槽位。
        """
        a = self.slot_for(cat_a)
        b = self.slot_for(cat_b)
        if a is None or b is None or a is b:
            return False
        a.cat_id, b.cat_id = b.cat_id, a.cat_id
        a.hidden, b.hidden = b.hidden, a.hidden
        a.size_px, b.size_px = b.size_px, a.size_px
        a.rotation, b.rotation = b.rotation, a.rotation
        return True

    def set_icon_style(self, cat_id: str, *, size_px: int | None = None,
                       rotation: float | None = None) -> None:
        """持久化单图标尺寸（像素）/ 旋转角度。"""
        slot = self.slot_for(cat_id)
        if slot is None:
            return
        if size_px is not None:
            px = int(size_px)
            slot.size_px = px if MIN_ICON_PX <= px <= MAX_ICON_PX else 0
        if rotation is not None:
            slot.rotation = float(rotation) % 360.0

    def set_layout_locked(self, locked: bool) -> None:
        """锁定布局；锁定时清除单图标拖动偏移，恢复纯自动陈列。"""
        self.layout_locked = bool(locked)
        if self.layout_locked:
            self.clear_offsets()

    def clear_offsets(self) -> None:
        for slot in self.slots:
            slot.offset_x = 0
            slot.offset_y = 0
            slot.has_offset = False

    def set_background(self, style: str | None = None, color: str | None = None,
                       opacity: int | None = None) -> None:
        if style is not None:
            normalized = str(style).strip().casefold()
            if normalized in BACKGROUND_STYLES:
                self.background_style = normalized
        if color is not None:
            self.background_color = _normalize_color(color)
        if opacity is not None:
            self.background_opacity = clamp_int(opacity, 0, 100, DEFAULT_BACKGROUND_OPACITY)
        if self.background_style == "transparent":
            self.background_opacity = 0
        elif self.background_style == "glass" and self.background_opacity <= 0:
            self.background_opacity = DEFAULT_BACKGROUND_OPACITY

    def sync_categories(self, categories: Iterable[Any], available_rect: Any = None) -> None:
        """分类增删改 / 重命名后的槽位同步。

        - 新分类优先复用 ``cat_id=None`` 的空位，否则追加新槽位；
        - 已删除分类的槽位置空（保留 x/y），**其他槽位 index 与坐标不变**；
        - 圆心分类失效时清除圆心设置；
        - 无有效自由坐标的槽位按网格补齐（整组首次切 free 也复用本方法）。
        """
        # 新槽位必须按 categories 原始顺序分配：set 的迭代序不确定，会让首次启动
        # 的默认布局 / 分类顺序随机。ordered_ids 保序去重，ids 仅用于删除检测。
        ids: set[str] = set()
        ordered_ids: list[str] = []
        for cat in categories:
            raw = cat if isinstance(cat, str) else getattr(cat, "id", None)
            if not raw:
                continue
            cat_id = str(raw)
            if cat_id not in ids:
                ordered_ids.append(cat_id)
            ids.add(cat_id)
        rect = DEFAULT_AVAILABLE_RECT if available_rect is None else available_rect
        for cat_id in ordered_ids:
            self.ensure_slot(cat_id, rect)
        for slot in self.slots:
            if slot.cat_id and slot.cat_id not in ids:
                slot.cat_id = None
                slot.hidden = False
        if self.ring_center.cat_id and self.ring_center.cat_id not in ids:
            self.ring_center.cat_id = None
            self.ring_center.enabled = False
        if self.mode == MODE_RING:
            self.ensure_ring_center(categories)
        self.ensure_free_coords(rect)
