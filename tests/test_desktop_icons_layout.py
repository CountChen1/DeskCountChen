"""桌面图标层纯布局 / 配置单测（无 Qt 窗口、无 Win32、无真实桌面）。

覆盖：四模式、圆环中心去重、隐藏/删除空位不补位、多屏负坐标、越界 clamp、
anchor_screen、首启默认坐标不叠原点、整组首次切 free 补齐坐标、配置损坏容错。

框架：unittest（与现有 tests/ 一致，直接 ``python tests/test_desktop_icons_layout.py``）。
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.desktop_icons import MODE_COLUMN, MODE_FREE, MODE_RING, MODE_ROW  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.layout import (  # noqa: E402
    PlacedIcon,
    assign_free_coords,
    clamp_point,
    compute,
    compute_free,
    compute_column,
    compute_row,
    icon_size,
    next_free_position,
    resolve_anchor_screen,
    union_rects,
    virtual_desktop_rect,
)


@dataclass
class Cat:
    id: str
    label: str = ""


class FakeScreen:
    """仅提供布局算法需要的 name/geometry/availableGeometry。"""

    def __init__(self, name: str,
                 geom: tuple[int, int, int, int],
                 avail: tuple[int, int, int, int] | None = None):
        self._name = name
        self._geom = geom
        self._avail = avail if avail is not None else geom

    def name(self) -> str:
        return self._name

    def geometry(self):
        return self._geom

    def availableGeometry(self):
        return self._avail


PRIMARY = FakeScreen("primary", (0, 0, 1920, 1080), (0, 0, 1920, 1040))
SECOND = FakeScreen("second", (-1920, 0, 1920, 1080), (-1920, 0, 1920, 1040))
CATS = [Cat("cat_a"), Cat("cat_b"), Cat("cat_c")]


def _config(mode: str = MODE_FREE, slots: list[IconSlot] | None = None) -> DesktopIconsConfig:
    cfg = DesktopIconsConfig(mode=mode)
    cfg.slots = slots if slots is not None else []
    return cfg


def _slot(index: int, cat_id: str | None, x: int = 0, y: int = 0,
          hidden: bool = False) -> IconSlot:
    # 兼容旧测试语义：非 (0,0) 视为已设置；显式 (0,0) 用例另用 has_pos=True
    return IconSlot(index=index, cat_id=cat_id, hidden=hidden, x=x, y=y,
                    has_pos=(x != 0 or y != 0))


def _positions(placed: list[PlacedIcon]) -> dict[str, tuple[int, int]]:
    return {p.cat_id: (p.x, p.y) for p in placed}


def _assert_no_overlap(test: unittest.TestCase, placed: list[PlacedIcon]) -> None:
    for i, a in enumerate(placed):
        for b in placed[i + 1:]:
            test.assertTrue(
                a.x + a.w <= b.x or b.x + b.w <= a.x or a.y + a.h <= b.y or b.y + b.h <= a.y,
                f"图标重叠: {a} / {b}",
            )


class ModeTests(unittest.TestCase):
    """四种布局模式。"""

    def test_free_mode_preserves_saved_coords(self) -> None:
        cfg = _config(slots=[_slot(0, "cat_a", 120, 96), _slot(1, "cat_b", 480, 320)])
        placed = compute(cfg, CATS, [PRIMARY])
        self.assertEqual(_positions(placed), {"cat_a": (120, 96), "cat_b": (480, 320)})

    def test_row_mode_skips_deleted_slot_so_icons_compact(self) -> None:
        """删除后的空位（cat_id=None）不占坑：后面的图标直接补上去。"""
        cfg = _config(MODE_ROW, slots=[
            _slot(0, "cat_a", 999, 999), _slot(1, None), _slot(2, "cat_c", 111, 111),
        ])
        placed = compute(cfg, CATS, [PRIMARY])
        self.assertEqual([p.cat_id for p in placed], ["cat_a", "cat_c"])
        step = placed[1].x - placed[0].x
        self.assertEqual(step, placed[0].w + 12, "空位应被压缩，图标紧挨着排")
        self.assertEqual(placed[0].y, placed[1].y)

    def test_column_mode_skips_deleted_slot_so_icons_compact(self) -> None:
        """竖向同理：删除的槽位不留空，下面的图标往上补。"""
        cfg = _config(MODE_COLUMN, slots=[
            _slot(0, "cat_a"), _slot(1, None), _slot(2, "cat_c"),
        ])
        placed = compute(cfg, CATS, [PRIMARY])
        step = placed[1].y - placed[0].y
        self.assertEqual(step, placed[0].h + 12, "空位应被压缩，图标紧挨着排")
        self.assertEqual(placed[0].x, placed[1].x)

    def test_switch_layout_after_delete_leaves_no_hole(self) -> None:
        """删掉中间图标后横竖来回切，都不得留下空洞。"""
        cfg = _config(MODE_ROW, slots=[
            _slot(0, "cat_a"), _slot(1, "cat_b"), _slot(2, "cat_c"),
        ])
        cfg.sync_categories(CATS, PRIMARY.geometry())
        first = compute(cfg, CATS, [PRIMARY])
        gap = first[1].x - first[0].x
        self.assertEqual(gap, first[0].w + 12)

        # 删掉中间的 cat_b：槽位置空（与真实删除流程一致）
        cfg.sync_categories([Cat("cat_a"), Cat("cat_c")], PRIMARY.geometry())
        cats = [Cat("cat_a"), Cat("cat_c")]
        for mode in (MODE_COLUMN, MODE_ROW, MODE_COLUMN, MODE_ROW):
            cfg.mode = mode
            placed = compute(cfg, cats, [PRIMARY])
            self.assertEqual([p.cat_id for p in placed], ["cat_a", "cat_c"])
            if mode == MODE_ROW:
                self.assertEqual(placed[1].x - placed[0].x, placed[0].w + 12,
                                 "横向布局留了空洞")
            else:
                self.assertEqual(placed[1].y - placed[0].y, placed[0].h + 12,
                                 "竖向布局留了空洞")

    def test_ring_mode_distributes_by_slot_index(self) -> None:
        cfg = _config(MODE_RING, slots=[_slot(i, cat.id) for i, cat in enumerate(CATS)])
        placed = compute(cfg, CATS, [PRIMARY])
        centers = [p for p in placed if p.is_center]
        ring = [p for p in placed if not p.is_center]
        self.assertEqual(len(placed), 3)
        self.assertEqual(len(centers), 1, "圆环默认必须有中心图标")
        self.assertEqual(len(ring), 2)
        self.assertEqual(len({(p.x, p.y) for p in placed}), 3)
        self.assertTrue(all(p.shape == "ring_sector" for p in ring))
        self.assertTrue(all(p.outer_radius > p.inner_radius > 0 for p in ring))
        self.assertTrue(all(0 < p.span < 2 * math.pi for p in ring))

    def test_group_layout_offsets_survive_lock(self) -> None:
        """锁定只禁止拖动/缩放，落位必须保持用户摆好的偏移（不跳回基准位置）。"""
        for mode in (MODE_ROW, MODE_COLUMN):
            cfg = _config(mode, slots=[_slot(i, cat.id) for i, cat in enumerate(CATS)])
            base = {p.cat_id: (p.x, p.y) for p in compute(cfg, CATS, [PRIMARY])}
            cfg.slots[0].offset_x = 37
            cfg.slots[0].offset_y = -19
            cfg.slots[0].has_offset = True
            moved_list = compute(cfg, CATS, [PRIMARY])
            moved = {p.cat_id: (p.x, p.y) for p in moved_list}
            expected = clamp_point(
                base["cat_a"][0] + 37, base["cat_a"][1] - 19,
                moved_list[0].w, moved_list[0].h, PRIMARY.geometry(),
            )
            self.assertEqual(moved["cat_a"], expected)
            self.assertEqual(moved["cat_b"], base["cat_b"])
            cfg.layout_locked = True
            locked = {p.cat_id: (p.x, p.y) for p in compute(cfg, CATS, [PRIMARY])}
            self.assertEqual(locked, moved, "锁定时图标不得移动")

    def test_ring_layout_ignores_offsets_so_sectors_never_fly_away(self) -> None:
        """圆环拖拽走换位语义；偏移必须被忽略，否则扇形会飞出窗口而消失。"""
        cfg = _config(MODE_RING, slots=[_slot(i, cat.id) for i, cat in enumerate(CATS)])
        base = {p.cat_id: (p.x, p.y) for p in compute(cfg, CATS, [PRIMARY])}
        for slot in cfg.slots:
            slot.offset_x = 500
            slot.offset_y = -400
            slot.has_offset = True
        after = {p.cat_id: (p.x, p.y) for p in compute(cfg, CATS, [PRIMARY])}
        self.assertEqual(after, base)


class RingCenterTests(unittest.TestCase):
    """圆环中心去重。"""

    def test_ring_center_dedup_and_center_placement(self) -> None:
        cfg = _config(MODE_RING, slots=[_slot(i, cat.id) for i, cat in enumerate(CATS)])
        cfg.set_ring_center("cat_b")
        placed = compute(cfg, CATS, [PRIMARY])
        centers = [p for p in placed if p.is_center]
        ring = [p for p in placed if not p.is_center]
        self.assertEqual(len(centers), 1)
        self.assertEqual(centers[0].cat_id, "cat_b")
        self.assertEqual(centers[0].shape, "center")
        self.assertGreater(centers[0].outer_radius, 0)
        self.assertNotIn("cat_b", {p.cat_id for p in ring})
        self.assertEqual({p.cat_id for p in ring}, {"cat_a", "cat_c"})
        self.assertLess(abs(centers[0].x + centers[0].w / 2 - 960), centers[0].w)
        self.assertLess(abs(centers[0].y + centers[0].h / 2 - 520), centers[0].h)

    def test_ring_center_without_cat_defaults_to_first_visible(self) -> None:
        """圆心未指定时自动使用第一个可见分类，圆心始终有一个图标。"""
        cfg = _config(MODE_RING, slots=[_slot(i, cat.id) for i, cat in enumerate(CATS)])
        cfg.ring_center.enabled = True
        cfg.ring_center.cat_id = None
        placed = compute(cfg, CATS, [PRIMARY])
        centers = [p for p in placed if p.is_center]
        self.assertEqual(len(centers), 1)
        self.assertEqual(centers[0].cat_id, "cat_a")
        self.assertEqual(len(placed), 3)


class StableSlotTests(unittest.TestCase):
    """隐藏 / 删除空位不补位。"""

    def test_hidden_and_deleted_slots_never_compress(self) -> None:
        cfg = _config(slots=[
            _slot(0, "cat_a", 100, 100),
            _slot(1, "cat_b", 200, 100, hidden=True),
            _slot(2, "cat_c", 300, 100),
        ])
        before = [(s.index, s.cat_id, s.x, s.y) for s in cfg.slots]
        placed = compute(cfg, CATS, [PRIMARY])
        self.assertEqual(_positions(placed), {"cat_a": (100, 100), "cat_c": (300, 100)})
        self.assertEqual([(s.index, s.cat_id, s.x, s.y) for s in cfg.slots], before)

        cfg.sync_categories([Cat("cat_a"), Cat("cat_c")])
        after = [(s.index, s.cat_id, s.x, s.y) for s in cfg.slots]
        self.assertEqual(after[0], (0, "cat_a", 100, 100))
        self.assertEqual(after[1], (1, None, 200, 100))
        self.assertEqual(after[2], (2, "cat_c", 300, 100))

    def test_sync_categories_keeps_input_order_on_first_run(self) -> None:
        """首次无配置时槽位顺序必须等于 categories 原始顺序（不能用 set 迭代）。"""
        cfg = _config()
        for _ in range(5):
            fresh = _config()
            fresh.sync_categories([Cat("cat_c"), Cat("cat_a"), Cat("cat_b")])
            self.assertEqual([s.cat_id for s in fresh.slots],
                             ["cat_c", "cat_a", "cat_b"])
            self.assertEqual([s.index for s in fresh.slots], [0, 1, 2])
            coords = [(s.x, s.y) for s in fresh.slots]
            self.assertEqual(len(set(coords)), 3)

    def test_new_category_reuses_empty_slot(self) -> None:
        cfg = _config(slots=[
            _slot(0, "cat_a", 10, 10), _slot(1, None, 20, 20), _slot(2, "cat_c", 30, 30),
        ])
        slot = cfg.ensure_slot("cat_d")
        self.assertEqual(slot.index, 1)
        self.assertEqual((slot.x, slot.y), (20, 20))
        self.assertEqual(len(cfg.slots), 3)
        self.assertEqual([(s.index, s.x, s.y) for s in cfg.slots],
                         [(0, 10, 10), (1, 20, 20), (2, 30, 30)])

    def test_hidden_slot_keeps_cat_id_for_restore(self) -> None:
        cfg = _config(slots=[_slot(0, "cat_a", 50, 60, hidden=True)])
        cfg.set_hidden("cat_a", False)
        self.assertEqual(cfg.slots[0].cat_id, "cat_a")
        self.assertEqual((cfg.slots[0].x, cfg.slots[0].y), (50, 60))
        self.assertEqual(len(compute(cfg, CATS, [PRIMARY])), 1)


class MultiScreenTests(unittest.TestCase):
    """多屏负坐标 / clamp / anchor_screen。"""

    def test_clamp_point_negative_and_out_of_bounds(self) -> None:
        # 负坐标副屏范围是 x=[-1920, 0)，x=-10 的图标会跨出右边界 → clamp 到 -76
        self.assertEqual(clamp_point(-10, -10, 76, 92, (-1920, 0, 1920, 1040)), (-76, 0))
        self.assertEqual(clamp_point(5000, 5000, 76, 92, (0, 0, 1920, 1040)), (1844, 948))
        # x 越左边界被 clamp；y=-50 在 [-1080,1080] 内，原样保留
        self.assertEqual(clamp_point(-2500, -50, 76, 92, (-1920, -1080, 3840, 2160)),
                         (-1920, -50))

    def test_virtual_desktop_rect_union_supports_negative_coords(self) -> None:
        rect = union_rects([PRIMARY.geometry(), SECOND.geometry()])
        self.assertEqual(rect, (-1920, 0, 3840, 1080))
        self.assertEqual(virtual_desktop_rect([PRIMARY, SECOND]), rect)

    def test_free_mode_clamps_to_virtual_desktop_not_single_screen(self) -> None:
        cfg = _config(slots=[_slot(0, "cat_a", -2100, -500), _slot(1, "cat_b", 5000, 5000)])
        placed = compute(cfg, CATS, [PRIMARY, SECOND])
        rect = virtual_desktop_rect([PRIMARY, SECOND])
        for p in placed:
            self.assertEqual((p.x, p.y), clamp_point(p.x, p.y, p.w, p.h, rect))

    def test_resolve_anchor_screen(self) -> None:
        cfg = _config(MODE_ROW)
        self.assertIs(resolve_anchor_screen(cfg, [PRIMARY, SECOND]), PRIMARY)
        cfg.anchor_screen = "second"
        self.assertIs(resolve_anchor_screen(cfg, [PRIMARY, SECOND]), SECOND)
        cfg.anchor_screen = "missing"
        self.assertIs(resolve_anchor_screen(cfg, [PRIMARY, SECOND]), PRIMARY)
        self.assertIsNone(resolve_anchor_screen(cfg, []))

    def test_row_mode_anchors_to_selected_screen(self) -> None:
        cfg = _config(MODE_ROW, slots=[_slot(0, "cat_a")])
        cfg.anchor_screen = "second"
        placed = compute(cfg, CATS, [PRIMARY, SECOND])
        self.assertLess(placed[0].x, 0)


class StripStressTests(unittest.TestCase):
    """整组布局超屏压力测试（QA 第 1 轮阻塞 Bug 回归）。"""

    @staticmethod
    def _inside(placed: list[PlacedIcon], avail: tuple[int, int, int, int]) -> bool:
        ax, ay, aw, ah = avail
        return all(
            p.x >= ax and p.y >= ay
            and p.x + p.w <= ax + aw and p.y + p.h <= ay + ah
            for p in placed
        )

    def _run(self, mode: str, n: int, lines: int) -> None:
        cats = [Cat(f"cat_{i:03d}") for i in range(n)]
        slots = [_slot(i, cat.id) for i, cat in enumerate(cats)]
        cfg = _config(mode, slots=slots)
        avail = (0, 0, 1920, 1040)
        placed = compute(cfg, cats, [FakeScreen("primary", (0, 0, 1920, 1080), avail)])
        self.assertEqual(len(placed), n)
        self.assertEqual([p.slot_index for p in placed], list(range(n)), "槽位顺序应保持不变")
        _assert_no_overlap(self, placed)
        self.assertTrue(self._inside(placed, avail), "整组必须完整落在可用区内")
        # 第 7 批：横条 / 竖条一行装不下就再加一排，不再把图标缩到看不清
        if mode == MODE_ROW:
            self.assertEqual(len({p.y for p in placed}), lines)
        else:
            self.assertEqual(len({p.x for p in placed}), lines)

    def test_row_20_stays_one_line(self) -> None:
        self._run(MODE_ROW, 20, 1)

    def test_row_50_wraps_into_multiple_rows(self) -> None:
        self._run(MODE_ROW, 50, 3)

    def test_column_20_wraps_a_bit(self) -> None:
        self._run(MODE_COLUMN, 20, 3)

    def test_column_50_wraps_into_multiple_columns(self) -> None:
        self._run(MODE_COLUMN, 50, 6)

    def test_wrapped_rows_do_not_shrink_icons(self) -> None:
        """换行后每个图标仍是默认尺寸（不再整组缩小）。"""
        n = 50
        cats = [Cat(f"cat_{i:03d}") for i in range(n)]
        cfg = _config(MODE_ROW, slots=[_slot(i, cat.id) for i, cat in enumerate(cats)])
        avail = (0, 0, 1920, 1040)
        placed = compute(cfg, cats, [FakeScreen("primary", (0, 0, 1920, 1080), avail)])
        self.assertEqual({(p.w, p.h) for p in placed}, {(76, 98)})

    def test_normal_count_keeps_original_size_and_gap(self) -> None:
        cats = [Cat("cat_a"), Cat("cat_b"), Cat("cat_c")]
        cfg = _config(MODE_ROW, slots=[_slot(i, cat.id) for i, cat in enumerate(cats)])
        placed = compute(cfg, cats, [PRIMARY])
        self.assertEqual([(p.w, p.h) for p in placed], [(76, 98)] * 3)
        self.assertEqual(placed[1].x - placed[0].x, 76 + 12)


class DefaultFreeCoordTests(unittest.TestCase):
    """首启 / 整组切 free 的默认坐标（主理人补充要求）。"""

    def test_ensure_slot_assigns_non_overlapping_default_coords(self) -> None:
        cfg = _config()
        for cat in CATS:
            cfg.ensure_slot(cat.id)
        coords = [(s.x, s.y) for s in cfg.slots]
        self.assertEqual(len(set(coords)), 3, f"默认坐标重叠: {coords}")
        self.assertTrue(all(x != 0 or y != 0 for x, y in coords))
        w, h = icon_size(cfg.icon_px)
        placed = compute_free(cfg.slots, CATS, w, h, (0, 0, 1920, 1040))
        _assert_no_overlap(self, placed)

    def test_switch_from_ring_to_free_fills_missing_coords_and_preserves_valid(self) -> None:
        cfg = _config(MODE_RING, slots=[
            _slot(0, "cat_a", 777, 333),
            _slot(1, "cat_b", 0, 0),
            _slot(2, "cat_c", 0, 0),
        ])
        cfg.mode = MODE_FREE
        cfg.ensure_free_coords((0, 0, 1920, 1040))
        self.assertEqual((cfg.slots[0].x, cfg.slots[0].y), (777, 333))
        self.assertNotEqual((cfg.slots[1].x, cfg.slots[1].y), (0, 0))
        self.assertNotEqual((cfg.slots[2].x, cfg.slots[2].y), (0, 0))
        coords = [(s.x, s.y) for s in cfg.slots]
        self.assertEqual(len(set(coords)), 3)
        w, h = icon_size(cfg.icon_px)
        placed = compute_free(cfg.slots, CATS, w, h, (0, 0, 1920, 1040))
        _assert_no_overlap(self, placed)
        self.assertEqual(_positions(placed)["cat_a"], (777, 333))

    def test_zero_zero_is_valid_persisted_coordinate(self) -> None:
        """(0,0) 是合法落点：显式 has_pos=True 后不得被当作未设置而挪走。"""
        cfg = DesktopIconsConfig.from_dict({
            "version": 1, "mode": "free", "ring_center": {"enabled": False, "cat_id": None},
            "anchor_screen": "", "icon_px": 64,
            "slots": [
                {"index": 0, "cat_id": "cat_a", "x": 0, "y": 0, "has_pos": True},
                {"index": 1, "cat_id": "cat_b", "x": 0, "y": 0},
            ],
        })
        self.assertTrue(cfg.slots[0].has_free_coord())
        self.assertFalse(cfg.slots[1].has_free_coord())
        cfg.sync_categories(CATS, (0, 0, 1920, 1040))
        self.assertEqual((cfg.slots[0].x, cfg.slots[0].y), (0, 0))
        self.assertNotEqual((cfg.slots[1].x, cfg.slots[1].y), (0, 0))
        placed = compute(cfg, CATS, [PRIMARY])
        self.assertIn("cat_a", _positions(placed))
        self.assertEqual(_positions(placed)["cat_a"], (0, 0))
        # 往返序列化后仍保持 (0,0)
        restored = DesktopIconsConfig.from_dict(cfg.to_dict())
        self.assertTrue(restored.slots[0].has_free_coord())
        self.assertEqual((restored.slots[0].x, restored.slots[0].y), (0, 0))

    def test_next_free_position_avoids_rectangle_overlap(self) -> None:
        """已有图标被拖到任意位置后，新默认坐标不得矩形重叠。"""
        w, h = icon_size(64)
        existing = [IconSlot(index=0, cat_id="cat_a", x=100, y=100, has_pos=True)]
        x, y = next_free_position(existing, w, h, (0, 0, 1920, 1040))
        new_rect = (x, y, w, h)
        old_rect = (100, 100, w, h)
        intersects = (new_rect[0] < old_rect[0] + old_rect[2]
                      and old_rect[0] < new_rect[0] + new_rect[2]
                      and new_rect[1] < old_rect[1] + old_rect[3]
                      and old_rect[1] < new_rect[1] + new_rect[3])
        self.assertFalse(intersects, f"默认坐标与已有图标重叠: {new_rect} / {old_rect}")

    def test_hidden_center_is_replaced_by_next_visible(self) -> None:
        """圆心分类被隐藏后自动换下一个可见分类，隐藏者不出现在圆环上。"""
        cfg = _config(MODE_RING, slots=[_slot(i, cat.id) for i, cat in enumerate(CATS)])
        cfg.set_ring_center("cat_b")
        cfg.set_hidden("cat_b", True)
        placed = compute(cfg, CATS, [PRIMARY])
        centers = [p for p in placed if p.is_center]
        self.assertEqual(len(centers), 1)
        self.assertEqual(centers[0].cat_id, "cat_a")
        self.assertNotIn("cat_b", {p.cat_id for p in placed})
        self.assertEqual({p.cat_id for p in placed}, {"cat_a", "cat_c"})

    def test_assign_free_coords_is_pure_and_skips_valid_slots(self) -> None:
        slots = [_slot(0, "cat_a", 100, 100), _slot(1, "cat_b", 0, 0)]
        w, h = icon_size(64)
        fills = assign_free_coords(slots, w, h, (0, 0, 1920, 1040))
        self.assertEqual(list(fills), [1])
        self.assertEqual((slots[0].x, slots[0].y), (100, 100))
        self.assertEqual((slots[1].x, slots[1].y), (0, 0))


class ConfigPersistenceTests(unittest.TestCase):
    """配置损坏容错 / 字段归一化。"""

    def test_config_load_corrupt_does_not_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".desktop_icons.json"
            broken = "{not json"
            path.write_text(broken, encoding="utf-8")
            cfg = DesktopIconsConfig.load(path)
            self.assertEqual(cfg.mode, MODE_ROW)
            self.assertEqual(cfg.slots, [])
            self.assertFalse(cfg.load_ok, "损坏文件必须标记禁止自动写回")
            self.assertEqual(path.read_text(encoding="utf-8"), broken)

            # 文件不存在（首次启动）允许创建
            fresh = DesktopIconsConfig.load(Path(tmp) / "new.json")
            self.assertTrue(fresh.load_ok)

            cfg.sync_categories(CATS)
            cfg.save()
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], 1)
            self.assertEqual(len(saved["slots"]), 3)

    def test_load_structural_problems_are_read_only(self) -> None:
        """合法 JSON 但结构/版本错误：内存回退默认，原文件绝不覆盖。"""
        valid = {
            "version": 1, "mode": "free",
            "ring_center": {"enabled": False, "cat_id": None},
            "anchor_screen": "", "icon_px": 64, "slots": [],
        }
        cases = []
        cases.append([])  # 顶层非 dict
        bad = dict(valid); bad["slots"] = "not a list"; cases.append(bad)
        bad = dict(valid); bad["slots"] = [
            {"index": 0, "cat_id": "cat_a"}, {"index": 0, "cat_id": "cat_b"},
        ]; cases.append(bad)  # 重复 index
        bad = dict(valid); bad["version"] = 2; cases.append(bad)  # 未来版本
        bad = dict(valid); bad["mode"] = 123; cases.append(bad)  # 关键字段类型错误
        cases.append({"version": 1, "mode": "free"})  # 字段缺失
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".desktop_icons.json"
            for data in cases:
                text = json.dumps(data, ensure_ascii=False)
                path.write_text(text, encoding="utf-8")
                cfg = DesktopIconsConfig.load(path)
                self.assertFalse(cfg.load_ok, f"结构错误应只读: {data}")
                self.assertEqual(cfg.slots, [])
                self.assertEqual(path.read_text(encoding="utf-8"), text, "原文件被覆盖")

    def test_config_from_dict_normalizes_bad_fields(self) -> None:
        cfg = DesktopIconsConfig.from_dict({
            "mode": "bogus",
            "ring_center": {"enabled": "false", "cat_id": None},
            "icon_px": 9999,
            "slots": [
                {"index": 0, "cat_id": "cat_a", "hidden": "true", "x": -50, "y": "80"},
                {"index": 0, "cat_id": "cat_b", "x": 0, "y": 0},
                "损坏项",
            ],
        })
        self.assertEqual(cfg.mode, MODE_ROW)
        self.assertEqual(cfg.icon_px, 128)
        self.assertFalse(cfg.ring_center.enabled)
        self.assertEqual([s.index for s in cfg.slots], [0, 1])
        self.assertTrue(cfg.slots[0].hidden)
        self.assertEqual((cfg.slots[0].x, cfg.slots[0].y), (-50, 80))

    def test_new_fields_roundtrip_and_legacy_defaults(self) -> None:
        legacy = DesktopIconsConfig.from_dict({
            "version": 1, "mode": "row", "ring_center": {"enabled": False, "cat_id": None},
            "anchor_screen": "", "icon_px": 64,
            "slots": [{"index": 0, "cat_id": "cat_a", "x": 10, "y": 20}],
        })
        self.assertFalse(legacy.layout_locked)
        self.assertEqual(legacy.background_style, "glass")
        self.assertEqual(legacy.background_color, "#202630")
        self.assertEqual(legacy.background_opacity, 55)
        self.assertFalse(legacy.slots[0].has_offset)

        legacy.layout_locked = True
        legacy.background_style = "transparent"
        legacy.background_opacity = 0
        legacy.slots[0].offset_x = 42
        legacy.slots[0].offset_y = -7
        legacy.slots[0].has_offset = True
        restored = DesktopIconsConfig.from_dict(legacy.to_dict())
        self.assertTrue(restored.layout_locked)
        self.assertEqual(restored.background_style, "transparent")
        self.assertEqual(restored.background_opacity, 0)
        self.assertEqual((restored.slots[0].offset_x, restored.slots[0].offset_y), (42, -7))
        self.assertTrue(restored.slots[0].has_offset)

    def test_set_layout_locked_keeps_offsets(self) -> None:
        """锁定 = 冻结现状：已有偏移必须原样保留，不得清零导致图标跳位。"""
        cfg = _config(MODE_ROW, slots=[_slot(0, "cat_a")])
        cfg.slots[0].offset_x = 10
        cfg.slots[0].offset_y = 20
        cfg.slots[0].has_offset = True
        cfg.set_layout_locked(True)
        self.assertTrue(cfg.layout_locked)
        self.assertTrue(cfg.slots[0].has_offset)
        self.assertEqual((cfg.slots[0].offset_x, cfg.slots[0].offset_y), (10, 20))


if __name__ == "__main__":
    unittest.main(verbosity=2)

