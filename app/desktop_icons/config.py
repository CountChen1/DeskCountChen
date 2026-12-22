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
    LABEL_SIDES,
    MAX_ICON_PX,
    MIN_ICON_PX,
    RING_DEFAULT_SCALE,
    RING_SCALE_MAX,
    RING_SCALE_MIN,
    RING_SLOT_CAPACITY,
    icon_size,
    normalize_label_side,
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


def _normalize_hex(value: Any) -> str | None:
    """``#RRGGBB`` 归一化；非法 → None（等于"自动 / 未设置"）。"""
    if isinstance(value, str):
        text = value.strip()
        if len(text) == 7 and text.startswith("#"):
            try:
                int(text[1:], 16)
                return text.upper()
            except ValueError:
                pass
    return None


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
        for key in ("size_px", "rotation", "h_px", "pad_px", "font_px", "bg_opacity",
                    "content_px", "icon_opacity"):
            if key not in item:
                continue
            value = item[key]
            if value is None:  # 可选项为空 = 用默认
                continue
            if not isinstance(value, (int, float, str)):
                return True
            try:
                float(value)
            except (TypeError, ValueError):
                return True
        for key in ("bg_style", "bg_color"):
            if key in item and item[key] is not None and not isinstance(item[key], str):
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
    # 用户主动把中心图标拖走后，中心就是"空位"：不再自动兜底塞一个分类进来
    manual_empty: bool = False
    # 中心位所在的槽号：中心被拖走时这个槽位仍然属于"中心位"（画成空心圆），
    # 不能回到圆环上，否则圆环会从 7 格变 8 格、整环突然重排变大。
    slot_index: int = -1

    def to_dict(self) -> dict:
        return {
            "enabled": bool(self.enabled),
            "cat_id": self.cat_id,
            "manual_empty": bool(self.manual_empty),
            "slot_index": int(self.slot_index),
        }

    @classmethod
    def from_dict(cls, d: Any) -> "RingCenterConfig":
        d = d if isinstance(d, dict) else {}
        raw = d.get("cat_id")
        cat_id = str(raw) if raw else None
        try:
            slot_index = int(d.get("slot_index", -1))
        except (TypeError, ValueError):
            slot_index = -1
        return cls(
            enabled=normalize_bool(d.get("enabled"), False),
            cat_id=cat_id,
            manual_empty=normalize_bool(d.get("manual_empty"), False),
            slot_index=slot_index,
        )


def _opt_int(value: Any, lo: int, hi: int) -> int | None:
    """可选整数：None / 空 / 非法 → None（用默认）；越界夹到范围内。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return max(int(lo), min(int(hi), number))


# 图标与边框距离、文字大小的取值范围（像素）
PAD_MIN_PX, PAD_MAX_PX = 0, 48
FONT_MIN_PX, FONT_MAX_PX = 8, 40


def _opt_scale(value: Any) -> float:
    """圆环大小系数：None / 非法 / 越界 → 夹到合法范围，缺省回退默认 2/3。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return RING_DEFAULT_SCALE
    try:
        number = float(value)
    except (TypeError, ValueError):
        return RING_DEFAULT_SCALE
    return max(RING_SCALE_MIN, min(RING_SCALE_MAX, number))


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
    # 像窗口一样宽高独立：size_px 是图标区宽度，h_px 是高度；None / 非法 = 正方形。
    h_px: int | None = None
    # 图标与边框的距离（像素）；None = 默认。外框尺寸不变，图片随边距放大缩小。
    pad_px: int | None = None
    # 图标下方文字大小（像素）；None = 默认。
    font_px: int | None = None
    # 单图标背景覆盖；None = 跟随全局设置。
    bg_style: str | None = None
    bg_color: str | None = None
    bg_opacity: int | None = None
    # 图标下方文字颜色（#RRGGBB）；None = 自动（按背景亮度取深 / 浅）。
    label_color: str | None = None
    # 图标文字不透明度（0–100）；None = 100（完全不透明）。
    label_opacity: int | None = None
    # 文字显示位置：bottom / top / left / right；None = bottom（下方横排）。
    # 上下是横排文字，左右是竖排文字（外框几何随之变化，见 layout.frame_size）。
    label_side: str | None = None
    # 边框描边颜色（#RRGGBB）；None = 自动（玻璃白 / 跟随背景色）。
    border_color: str | None = None
    # 无边框模式：只隐藏边框描边，背景照常绘制。
    borderless: bool = False
    # 图标内容尺寸（像素，菜单里的"图标大小"）；None / 0 = 跟随外框铺满图标区。
    # 只缩放图标本体，绝不改变边框大小；超出边框的部分绘制时裁剪。
    content_px: int | None = None
    # 图标本身的不透明度（0–100，100 = 完全不透明）；None = 默认 100。
    # 与"背景透明度"是两回事：只作用于图标图片。
    icon_opacity: int | None = None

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
            "h_px": int(self.h_px) if self.h_px else None,
            "pad_px": int(self.pad_px) if self.pad_px is not None else None,
            "font_px": int(self.font_px) if self.font_px is not None else None,
            "bg_style": self.bg_style,
            "bg_color": self.bg_color,
            "bg_opacity": int(self.bg_opacity) if self.bg_opacity is not None else None,
            "label_color": self.label_color,
            "label_opacity": int(self.label_opacity) if self.label_opacity is not None else None,
            "label_side": self.label_side,
            "border_color": self.border_color,
            "borderless": bool(self.borderless),
            "content_px": int(self.content_px) if self.content_px else None,
            "icon_opacity": int(self.icon_opacity) if self.icon_opacity is not None else None,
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
        raw_h = d.get("h_px")
        try:
            height_value = int(float(raw_h)) if raw_h not in (None, "") else None
        except (TypeError, ValueError):
            height_value = None
        # 超出取值范围的高度视为"没设置"（回到正方形），而不是夹到边界上
        h_px = height_value if height_value and MIN_ICON_PX <= height_value <= MAX_ICON_PX else None
        bg_style = str(d.get("bg_style")).strip().casefold() if d.get("bg_style") else None
        if bg_style not in BACKGROUND_STYLES:
            bg_style = None
        bg_color = str(d.get("bg_color")) if d.get("bg_color") else None
        if bg_color is not None and not bg_color.strip().startswith("#"):
            bg_color = None
        label_color = str(d.get("label_color")) if d.get("label_color") else None
        if label_color is not None:
            text = label_color.strip()
            try:
                valid = len(text) == 7 and text.startswith("#") and int(text[1:], 16) >= 0
            except ValueError:
                valid = False
            label_color = text.upper() if valid else None
        border_color = str(d.get("border_color")) if d.get("border_color") else None
        if border_color is not None:
            text = border_color.strip()
            try:
                valid = len(text) == 7 and text.startswith("#") and int(text[1:], 16) >= 0
            except ValueError:
                valid = False
            border_color = text.upper() if valid else None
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
            h_px=h_px,
            pad_px=_opt_int(d.get("pad_px"), PAD_MIN_PX, PAD_MAX_PX),
            font_px=_opt_int(d.get("font_px"), FONT_MIN_PX, FONT_MAX_PX),
            bg_style=bg_style,
            bg_color=bg_color,
            bg_opacity=_opt_int(d.get("bg_opacity"), 0, 100),
            label_color=label_color,
            label_opacity=_opt_int(d.get("label_opacity"), 0, 100),
            label_side=(
                normalize_label_side(d.get("label_side"))
                if str(d.get("label_side") or "").strip().casefold() in LABEL_SIDES
                else None
            ),
            border_color=border_color,
            borderless=normalize_bool(d.get("borderless"), False),
            content_px=_opt_int(d.get("content_px"), MIN_ICON_PX, MAX_ICON_PX),
            icon_opacity=_opt_int(d.get("icon_opacity"), 0, 100),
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
    # 圆环整体大小系数（Ctrl + 拖动调，越大环越大）；默认已按用户要求缩到基准的 2/3。
    ring_scale: float = RING_DEFAULT_SCALE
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
            "ring_scale": round(float(self.ring_scale), 3),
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
            ring_scale=_opt_scale(d.get("ring_scale")),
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

    def ring_used_slots(self) -> int:
        """圆环里已被分类占用的位置数（隐藏图标也占位：恢复时要用回原位）。"""
        return sum(1 for slot in self.slots if slot.cat_id)

    def ring_capacity_full(self, capacity: int = RING_SLOT_CAPACITY) -> bool:
        """圆环图标栏是否已满（默认 8 个位置 = 1 个中心圆 + 7 个扇形）。

        圆环的扇形角度是按槽位数均分的，位置再多扇形就会被挤细，所以满了以后
        新增图标 / 恢复隐藏图标必须先提示"图标栏已满"并且什么都不做。
        横向 / 竖向长条不受此限制（一行放不下会再加一排）。
        """
        if str(self.mode) != MODE_RING:
            return False
        limit = max(int(capacity), len(self.slots))
        return self.ring_used_slots() >= limit

    def set_ring_center(self, cat_id: str | None, slot_index: int | None = None) -> None:
        """设置圆心分类；None 表示中心故意留空（用户把中心图标拖走了）。

        ``slot_index`` 始终指向"中心位"槽号：有中心图标时就是它所在的槽位，
        中心空了也继续记住这个槽位（它不回圆环，只当空心圆位）。
        ``slot_index`` 参数用于"中心图标刚被搬走"的场景：调用方知道哪个槽位空了，
        直接指定比反推更可靠（此时 center 的旧 cat_id 已经不在原位）。
        """
        if cat_id is None:
            if slot_index is not None and int(slot_index) >= 0:
                self.ring_center.slot_index = int(slot_index)
            else:
                slot = self._slot_of_center_slot()
                if slot is not None:
                    self.ring_center.slot_index = int(slot.index)
            self.ring_center.enabled = False
            self.ring_center.cat_id = None
            self.ring_center.manual_empty = True
        else:
            self.ring_center.enabled = True
            self.ring_center.cat_id = str(cat_id)
            self.ring_center.manual_empty = False
            slot = self.slot_for(str(cat_id))
            if slot is not None:
                self.ring_center.slot_index = int(slot.index)

    def _slot_of_center_slot(self) -> Any | None:
        """当前"中心位"槽位对象：按 slot_index 找，找不到再按 cat_id 找。"""
        try:
            index = int(getattr(self.ring_center, "slot_index", -1))
        except (TypeError, ValueError):
            index = -1
        if index >= 0:  # 注意：0 是合法槽号，不能写成 `or`
            slot = next((s for s in self.slots if int(s.index) == index), None)
            if slot is not None:
                return slot
        cat_id = self.ring_center.cat_id
        if cat_id:
            return self.slot_for(str(cat_id))
        return None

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
        """圆环布局默认中心：已有有效中心沿用，否则取第一个可见分类。

        用户主动把中心图标拖走（``manual_empty``）后不再兜底，中心保持空位。
        """
        if self.ring_center.manual_empty:
            self.ring_center.enabled = False
            self.ring_center.cat_id = None
            return None
        visible = self.visible_cat_ids(categories)
        current = self.ring_center.cat_id
        if current not in visible:
            current = visible[0] if visible else None
        self.ring_center.enabled = bool(current)
        self.ring_center.cat_id = str(current) if current else None
        if current:
            slot = self.slot_for(str(current))
            if slot is not None:
                self.ring_center.slot_index = int(slot.index)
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
        return self._swap_slot_contents(a, b)

    def move_to_slot_index(self, cat_id: str, slot_index: int) -> bool:
        """把分类搬到指定槽位（圆环空位用）：走同一套"内容互换"逻辑。

        目标槽位是空位（``cat_id is None``）时，效果等于"占用空位"，
        原槽位变空、角度位置让出——空位与图标之间也是互换语义。
        """
        a = self.slot_for(cat_id)
        b = next((s for s in self.slots if int(s.index) == int(slot_index)), None)
        if a is None or b is None or a is b:
            return False
        return self._swap_slot_contents(a, b)

    def _swap_slot_contents(self, a: IconSlot, b: IconSlot) -> bool:
        """互换两个槽位的"图标内容"，坐标 / index / 尺寸属于位置、留在原槽位。

        尺寸（图标 px、文字字号、边距、旋转）必须留在位置上：圆环的扇形大小由
        槽位尺寸决定，若是尺寸跟着图标跑，中心圆换到扇形位就会把扇形撑坏。
        """
        a.cat_id, b.cat_id = b.cat_id, a.cat_id
        a.hidden, b.hidden = b.hidden, a.hidden
        a.bg_style, b.bg_style = b.bg_style, a.bg_style
        a.bg_color, b.bg_color = b.bg_color, a.bg_color
        a.bg_opacity, b.bg_opacity = b.bg_opacity, a.bg_opacity
        a.label_color, b.label_color = b.label_color, a.label_color
        a.label_opacity, b.label_opacity = b.label_opacity, a.label_opacity
        a.border_color, b.border_color = b.border_color, a.border_color
        a.borderless, b.borderless = b.borderless, a.borderless
        return True

    def move_to_center(self, cat_id: str) -> bool:
        """把分类搬到圆心（扇形 ↔ 中心圆互换）。

        圆心原有分类时，两者互换位置：原中心图标落到该分类的扇形槽位。
        圆心是空位（中心位没有图标）时，该分类与"中心位槽位"互换：它进中心，
        它原来的槽位变成空位——中心位槽号固定不变，圆环不会因此重排。
        """
        slot = self.slot_for(cat_id)
        if slot is None:
            return False
        current = self.ring_center.cat_id if self.ring_center.enabled else None
        if current == cat_id:
            return False
        if current:
            other = self.slot_for(current)
            if other is None or other is slot:
                return False
            self._swap_slot_contents(slot, other)
            self.set_ring_center(cat_id)
            return True
        center_slot = self._slot_of_center_slot()
        if center_slot is not None and center_slot is not slot:
            # 中心位是空槽：图标搬进中心位，原槽位让出来（同样是互换语义）
            self._swap_slot_contents(slot, center_slot)
            self.set_ring_center(cat_id)
            return True
        # 没有可用的中心位槽（旧配置）：图标留在自己的槽位，直接把这个槽位当中心位
        self.set_ring_center(cat_id)
        return True

    def reset_icon_appearance(self) -> None:
        """把全部槽位的单图标尺寸 / 角度 / 边距 / 字号恢复默认（切布局时统一大小与边框）。

        ``size_px=0`` 表示"用整组默认尺寸"：布局计算时按 ``icon_px`` 兜底，
        因此切布局后每个图标的图标尺寸与扇形/方框边框尺寸都一致。
        旋转角度同理归零：带着角度切到别的布局，整组就不一致了。
        """
        for slot in self.slots:
            slot.size_px = 0
            slot.h_px = None
            slot.rotation = 0.0
            slot.pad_px = None
            slot.font_px = None
            slot.content_px = None

    def set_icon_style(self, cat_id: str, *, size_px: int | None = None,
                       rotation: float | None = None, h_px: int | None = None) -> None:
        """持久化单图标尺寸（像素）/ 旋转角度。

        ``size_px`` 是图标区宽度，``h_px`` 是高度；都传 0 表示"用整组默认"，
        ``h_px=0`` 同时表示回到正方形（高度跟随宽度）。
        """
        slot = self.slot_for(cat_id)
        if slot is None:
            return
        if size_px is not None:
            px = int(size_px)
            slot.size_px = px if MIN_ICON_PX <= px <= MAX_ICON_PX else 0
        if rotation is not None:
            slot.rotation = float(rotation) % 360.0
        if h_px is not None:
            hp = int(h_px)
            slot.h_px = hp if MIN_ICON_PX <= hp <= MAX_ICON_PX else None

    def set_icon_metrics(self, cat_id: str, *, pad_px: int | None = None,
                         font_px: int | None = None, content_px: int | None = None,
                         apply_all: bool = False) -> None:
        """持久化"图标大小 / 文字大小"；传 ``""`` 之类的空值 = 恢复默认。

        ``content_px`` 只缩放图标本体（菜单里的"图标大小"），不参与外框尺寸计算；
        ``font_px`` 只改文字字号，同样不改外框高度。``apply_all`` 时所有槽位一起改，
        这样"应用至全局"能把图标大小 / 文字大小也带到每个图标上。
        """
        targets = list(self.slots) if apply_all else [self.slot_for(cat_id)]
        for slot in targets:
            if slot is None:
                continue
            if pad_px is not None:
                slot.pad_px = _opt_int(pad_px, PAD_MIN_PX, PAD_MAX_PX)
            if font_px is not None:
                slot.font_px = _opt_int(font_px, FONT_MIN_PX, FONT_MAX_PX)
            if content_px is not None:
                slot.content_px = _opt_int(content_px, MIN_ICON_PX, MAX_ICON_PX)

    def icon_background(self, cat_id: str) -> tuple[str, str, int]:
        """该分类实际生效的 ``(样式, 颜色, 不透明度)``：单图标覆盖优先，否则用全局。"""
        slot = self.slot_for(cat_id)
        style = self.background_style
        color = self.background_color
        opacity = self.background_opacity
        if slot is not None:
            if slot.bg_style:
                style = slot.bg_style
            if slot.bg_color:
                color = _normalize_color(slot.bg_color)
            if slot.bg_opacity is not None:
                opacity = int(slot.bg_opacity)
        if style == "transparent":
            opacity = 0
        return style, color, max(0, min(100, opacity))

    def set_icon_background(self, cat_id: str, style: str | None = None, color: str | None = None,
                            opacity: int | None = None) -> None:
        """只改这一个图标的背景（其余图标不动）。"""
        slot = self.slot_for(cat_id)
        if slot is None:
            return
        if style is not None:
            normalized = str(style).strip().casefold()
            if normalized in BACKGROUND_STYLES:
                slot.bg_style = normalized
        if color is not None:
            slot.bg_color = _normalize_color(color)
        if opacity is not None:
            slot.bg_opacity = clamp_int(opacity, 0, 100, DEFAULT_BACKGROUND_OPACITY)
        if slot.bg_style == "transparent":
            slot.bg_opacity = 0

    def apply_background_to_all(self, style: str | None = None, color: str | None = None,
                                opacity: int | None = None) -> None:
        """「应用至全局」：写全局背景，并清掉每个图标各自的覆盖，全部分类保持一致。"""
        self.set_background(style, color, opacity)
        for slot in self.slots:
            slot.bg_style = None
            slot.bg_color = None
            slot.bg_opacity = None

    def icon_label_color(self, cat_id: str) -> str | None:
        """该图标文字颜色；None = 自动（按背景亮度取深 / 浅）。"""
        slot = self.slot_for(cat_id)
        return slot.label_color if slot is not None else None

    def set_icon_label_color(self, cat_id: str, color: str | None,
                             apply_all: bool = False) -> None:
        """设置图标文字颜色；``color=None`` 恢复自动。``apply_all`` 时全部一起改。"""
        target = None if color is None else _normalize_hex(color)
        if apply_all:
            for slot in self.slots:
                slot.label_color = target
            return
        slot = self.slot_for(cat_id)
        if slot is not None:
            slot.label_color = target

    def icon_label_opacity(self, cat_id: str) -> int:
        """图标下方文字的不透明度（0–100）；未设置 = 100。"""
        slot = self.slot_for(cat_id)
        value = getattr(slot, "label_opacity", None) if slot is not None else None
        try:
            return max(0, min(100, int(value)))
        except (TypeError, ValueError):
            return 100

    def set_icon_label_opacity(self, cat_id: str, opacity: int | None,
                               apply_all: bool = False) -> None:
        """设置文字不透明度；``None`` = 恢复 100。``apply_all`` 时全部一起改。"""
        value = None if opacity is None else clamp_int(opacity, 0, 100, 100)
        targets = list(self.slots) if apply_all else [self.slot_for(cat_id)]
        for slot in targets:
            if slot is not None:
                slot.label_opacity = value

    def icon_label_side(self, cat_id: str) -> str:
        """该图标的文字显示位置（bottom / top / left / right）；未设置 = bottom。"""
        slot = self.slot_for(cat_id)
        return normalize_label_side(getattr(slot, "label_side", "")) if slot is not None else "bottom"

    def set_icon_label_side(self, cat_id: str, side: str,
                            apply_all: bool = False) -> None:
        """设置文字显示位置：上下横排、左右竖排。值原样存（无效值当默认）。"""
        value = normalize_label_side(side)
        targets = list(self.slots) if apply_all else [self.slot_for(cat_id)]
        for slot in targets:
            if slot is not None:
                # 存 None 表示"跟随默认"，四边里只有 bottom 是默认值
                slot.label_side = None if value == "bottom" else value

    def icon_border_color(self, cat_id: str) -> str | None:
        """该图标边框描边颜色；None = 自动（玻璃白 / 跟随背景色）。"""
        slot = self.slot_for(cat_id)
        return slot.border_color if slot is not None else None

    def set_icon_border_color(self, cat_id: str, color: str | None,
                              apply_all: bool = False) -> None:
        """设置边框颜色；``color=None`` 恢复自动。``apply_all`` 时全部一起改。"""
        target = None if color is None else _normalize_hex(color)
        targets = list(self.slots) if apply_all else [self.slot_for(cat_id)]
        for slot in targets:
            if slot is not None:
                slot.border_color = target

    def icon_opacity(self, cat_id: str) -> int:
        """图标本身的不透明度（0–100）；未设置 = 100（完全不透明）。"""
        slot = self.slot_for(cat_id)
        value = getattr(slot, "icon_opacity", None) if slot is not None else None
        try:
            return max(0, min(100, int(value)))
        except (TypeError, ValueError):
            return 100

    def set_icon_opacity(self, cat_id: str, opacity: int | None,
                         apply_all: bool = False) -> None:
        """设置图标透明度；``None`` = 恢复默认 100。``apply_all`` 时全部分类一起改。"""
        value = None if opacity is None else clamp_int(opacity, 0, 100, 100)
        targets = list(self.slots) if apply_all else [self.slot_for(cat_id)]
        for slot in targets:
            if slot is not None:
                slot.icon_opacity = value

    def icon_borderless(self, cat_id: str) -> bool:
        """该图标是否处于无边框模式。"""
        slot = self.slot_for(cat_id)
        return bool(slot.borderless) if slot is not None else False

    def set_icon_borderless(self, cat_id: str, borderless: bool,
                            apply_all: bool = False) -> None:
        """开关无边框模式（只隐藏边框描边，背景照常）。"""
        if apply_all:
            for slot in self.slots:
                slot.borderless = bool(borderless)
            return
        slot = self.slot_for(cat_id)
        if slot is not None:
            slot.borderless = bool(borderless)

    def set_ring_scale(self, scale: float) -> None:
        """圆环整体大小系数（0.35–1.25），Ctrl + 拖动改，落在配置里。"""
        try:
            value = float(scale)
        except (TypeError, ValueError):
            return
        self.ring_scale = max(RING_SCALE_MIN, min(RING_SCALE_MAX, value))

    def set_layout_locked(self, locked: bool) -> None:
        """锁定布局：只读状态开关，不许改动任何图标位置 / 偏移。

        锁定只表示"禁止拖动与缩放"，因此**绝不清除已有偏移**——旧实现锁定时
        ``clear_offsets()`` 会把图标弹回基准位置，与用户的"锁定 = 冻结现状"预期相反。
        """
        self.layout_locked = bool(locked)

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
