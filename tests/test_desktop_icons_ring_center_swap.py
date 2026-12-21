"""圆环"中心圆 ↔ 扇形"互换、中心空位、扇形形状恒定、Ctrl 实时预览的行为测试。

对应用户诉求：
1. 中心圆拖到扇形位要保留扇形原有尺寸（尺寸属于位置，不跟图标跑）；
2. 中心圆拖到扇形空位 → 中心变空位；
3. 扇形拖到中心圆上 → 两者位置互换（不是无响应 / 乱动其它扇形）；
4. 扇形大小按中心圆定（间隙 ≤ 0.3cm），形状恒定，只能整环等比缩放；
5. Ctrl 整环缩放要实时预览。
"""

from __future__ import annotations

import math
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dataclasses import dataclass  # noqa: E402

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import MODE_RING  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.layout import (  # noqa: E402
    RING_CENTER_GAP,
    LayoutEngine,
)
from app.desktop_icons.overlay import DesktopIconOverlay  # noqa: E402
from app.desktop_icons.ring_window import RingWindow  # noqa: E402

_APP = QApplication.instance() or QApplication(sys.argv[:1])


@dataclass
class Cat:
    id: str
    label: str
    dir: str = ""


class FakeCache:
    def category_pixmap(self, cat, px: int) -> QPixmap:
        pm = QPixmap(px, px)
        pm.fill("#3366CC")
        return pm

    def default_icon(self, px: int) -> QPixmap:
        pm = QPixmap(px, px)
        pm.fill("#888888")
        return pm


class FakeScreen:
    def __init__(self, name: str, geometry, available) -> None:
        from PySide6.QtCore import QRect

        self._name = name
        self._geometry = QRect(*geometry)
        self._available = QRect(*available)

    def name(self) -> str:
        return self._name

    def geometry(self):
        return self._geometry

    def availableGeometry(self):
        return self._available


CATS = [Cat(f"cat_{i}", f"分类{i}") for i in range(8)]
SCREEN = FakeScreen("primary", (0, 0, 1920, 1040), (0, 0, 1920, 1040))


def _config(slots=None) -> DesktopIconsConfig:
    cfg = DesktopIconsConfig(mode=MODE_RING)
    cfg.slots = slots or [IconSlot(i, cat.id) for i, cat in enumerate(CATS)]
    cfg.ensure_ring_center(CATS)
    return cfg


class CenterSwapConfigTests(unittest.TestCase):
    """配置层：中心与扇形互换 / 中心变空位。"""

    def test_move_to_center_swaps_with_existing_center(self) -> None:
        cfg = _config()
        center = cfg.ring_center.cat_id
        other = next(cat.id for cat in CATS if cat.id != center)
        other_slot_before = cfg.slot_for(other).index
        self.assertTrue(cfg.move_to_center(other))
        self.assertEqual(cfg.ring_center.cat_id, other)
        self.assertFalse(cfg.ring_center.manual_empty)
        # 原中心落到对方原来的槽位
        self.assertEqual(cfg.slot_for(center).index, other_slot_before)

    def test_move_to_center_when_center_empty_makes_slot_vacant(self) -> None:
        cfg = _config()
        center = cfg.ring_center.cat_id
        # 真实流程：先把中心图标拖进一个空位，中心位才真正空出来
        cfg.slots[6].cat_id = None
        self.assertTrue(cfg.move_to_slot_index(center, 6))
        cfg.set_ring_center(None, slot_index=0)
        self.assertTrue(cfg.ring_center.manual_empty)

        target = cfg.slot_for("cat_3")
        self.assertEqual(int(target.index), 3)
        self.assertTrue(cfg.move_to_center("cat_3"))
        self.assertEqual(cfg.ring_center.cat_id, "cat_3")
        self.assertFalse(cfg.ring_center.manual_empty)
        self.assertEqual(int(cfg.ring_center.slot_index), 0, "中心位槽号固定不变")
        self.assertIsNone(target.cat_id, "原槽位应变成空位")
        placed = LayoutEngine.compute(cfg, CATS, [SCREEN])
        center_placed = next(p for p in placed if p.is_center)
        self.assertEqual(center_placed.cat_id, "cat_3")
        # 圆环始终 7 格：中心位不进圆环，拖走中心也不会让整环重排变大
        self.assertEqual(len([p for p in placed if p.shape == "ring_sector"]), 6)

    def test_dragging_center_out_does_not_resize_ring(self) -> None:
        """中心被拖走前后，扇形内外径必须一致（否则整环突然放大、图标被挤出屏）。"""
        cfg = _config()
        before = LayoutEngine.compute(cfg, CATS, [SCREEN])
        sector_before = next(p for p in before if p.shape == "ring_sector")
        center = cfg.ring_center.cat_id
        cfg.slots[6].cat_id = None
        cfg.move_to_slot_index(center, 6)
        cfg.set_ring_center(None, slot_index=0)
        after = LayoutEngine.compute(cfg, CATS, [SCREEN])
        sector_after = next(p for p in after if p.shape == "ring_sector")
        self.assertAlmostEqual(sector_after.outer_radius, sector_before.outer_radius, delta=0.5)
        self.assertAlmostEqual(sector_after.inner_radius, sector_before.inner_radius, delta=0.5)
        self.assertFalse(any(p.is_center for p in after))


    def test_center_dragged_to_vacancy_keeps_center_empty(self) -> None:
        cfg = _config()
        center = cfg.ring_center.cat_id
        empty_index = 5
        cfg.slots[empty_index].cat_id = None  # 空位
        self.assertTrue(cfg.move_to_slot_index(center, empty_index))
        cfg.set_ring_center(None)
        self.assertTrue(cfg.ring_center.manual_empty)
        placed = LayoutEngine.compute(cfg, CATS, [SCREEN])
        self.assertFalse(any(p.is_center for p in placed), "圆心应变成空位")
        self.assertIn(center, {p.cat_id for p in placed if p.shape == "ring_sector"})

    def test_manual_empty_center_is_respected_by_layout(self) -> None:
        cfg = _config()
        cfg.slots[0].cat_id = None
        cfg.set_ring_center(None, slot_index=0)
        placed = LayoutEngine.compute(cfg, CATS, [SCREEN])
        self.assertFalse(any(p.is_center for p in placed))
        sectors = [p for p in placed if p.shape == "ring_sector"]
        self.assertEqual(len(sectors), 7, "中心位不进圆环，其余 7 格照旧")

    def test_manual_empty_roundtrip_through_dict(self) -> None:
        cfg = _config()
        cfg.set_ring_center(None)
        again = DesktopIconsConfig.from_dict(cfg.to_dict())
        self.assertTrue(again.ring_center.manual_empty)
        self.assertIsNone(again.ring_center.cat_id)

    def test_swap_keeps_slot_geometry(self) -> None:
        cfg = _config()
        cfg.set_icon_metrics("cat_1", pad_px=12, font_px=18)
        cfg.set_icon_style("cat_1", size_px=96, rotation=20.0)
        center = cfg.ring_center.cat_id
        cfg.move_to_center("cat_1")
        # 中心图标（cat_1）走人，尺寸留在了 1 号槽位
        self.assertEqual(cfg.slots[1].size_px, 96)
        self.assertEqual(cfg.slots[1].pad_px, 12)
        self.assertEqual(cfg.slots[1].font_px, 18)
        self.assertTrue(center)


class CenterSwapGeometryTests(unittest.TestCase):
    """几何层：扇形按中心圆定尺寸，形状恒定。"""

    def test_gap_between_center_and_sector_is_under_three_millimetres(self) -> None:
        cfg = _config()
        placed = LayoutEngine.compute(cfg, CATS, [SCREEN])
        center = next(p for p in placed if p.is_center)
        sector = next(p for p in placed if p.shape == "ring_sector")
        self.assertAlmostEqual(
            sector.inner_radius - center.outer_radius, RING_CENTER_GAP, delta=0.5
        )
        self.assertLessEqual(sector.inner_radius - center.outer_radius, 11.4)

    def test_all_sectors_share_same_radii(self) -> None:
        cfg = _config()
        placed = LayoutEngine.compute(cfg, CATS, [SCREEN])
        radii = {(round(p.inner_radius, 2), round(p.outer_radius, 2))
                 for p in placed if p.shape == "ring_sector"}
        self.assertEqual(len(radii), 1, "所有扇形尺寸必须一致")

    def test_sector_area_matches_center_area(self) -> None:
        cfg = _config()
        placed = LayoutEngine.compute(cfg, CATS, [SCREEN])
        center = next(p for p in placed if p.is_center)
        sector = next(p for p in placed if p.shape == "ring_sector")
        area = sector.span / 2.0 * (sector.outer_radius ** 2 - sector.inner_radius ** 2)
        self.assertAlmostEqual(area / (math.pi * center.outer_radius ** 2), 1.0, delta=0.15)


class RingWindowDropTargetTests(unittest.TestCase):
    """窗口层：拖到中心圆 / 中心空位都要识别成 "center" 落点。"""

    def _window(self, cfg: DesktopIconsConfig | None = None) -> tuple[RingWindow, list]:
        cfg = cfg or _config()
        placed = LayoutEngine.compute(cfg, CATS, [SCREEN])
        window = RingWindow(CATS, FakeCache(), 64)
        window.set_placements(placed)
        window.set_draggable(True)
        self.addCleanup(window.close)
        return window, placed

    def test_center_hit_detects_occupied_circle(self) -> None:
        window, placed = self._window()
        center = next(p for p in placed if p.is_center)
        point = window._shape_center(center).toPoint()
        self.assertEqual(window._hit(point), center.cat_id)

    def test_center_hole_is_hit_when_center_empty(self) -> None:
        cfg = _config()
        cfg.set_ring_center(None)
        window, placed = self._window(cfg)
        window.set_center_empty(True)
        point = window._ring_center_point().toPoint()
        self.assertTrue(window._center_hit(point))
        self.assertIsNone(window._hit(point))

    def test_center_hole_not_hit_when_center_occupied(self) -> None:
        window, placed = self._window()
        window.set_center_empty(False)
        point = window._ring_center_point().toPoint()
        self.assertFalse(window._center_hit(point))

    def test_ctrl_preview_ratio_does_not_touch_placements(self) -> None:
        window, placed = self._window()
        window.set_ring_scale(0.667)
        before = list(window._placements)
        window._preview_ratio = 1.15
        self.assertEqual(window._placements, before)
        window._preview_ratio = 1.0
        self.assertEqual(window._placements, before)


class OverlayCenterDropTests(unittest.TestCase):
    """overlay：三种拖放（扇形→中心、中心→空位、中心→空白）的落定结果。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _overlay(self):
        cfg = _config()
        ctrl = type("Ctrl", (), {"cfg": type("Cfg", (), {"categories": CATS})()})()
        overlay = DesktopIconOverlay(ctrl, cfg, FakeCache())
        overlay._categories = CATS
        overlay._embedded = False
        self.addCleanup(overlay.stop)
        overlay.apply_layout()
        return overlay

    def test_sector_dropped_on_center_swaps_positions(self) -> None:
        overlay = self._overlay()
        center = overlay.config.ring_center.cat_id
        sector = next(c for c in (cat.id for cat in CATS) if c != center)
        overlay._on_ring_drop(sector, "center", QPoint(0, 0))
        self.assertEqual(overlay.config.ring_center.cat_id, sector)
        placed = {p.cat_id: p for p in overlay._placements.values()}
        self.assertTrue(placed[sector].is_center)
        self.assertEqual(placed[center].shape, "ring_sector")

    def test_center_dropped_on_vacancy_leaves_center_empty(self) -> None:
        overlay = self._overlay()
        center = overlay.config.ring_center.cat_id
        overlay.config.slots[6].cat_id = None
        overlay.apply_layout()
        overlay._on_ring_drop(center, 6, QPoint(0, 0))
        self.assertTrue(overlay.config.ring_center.manual_empty)
        self.assertFalse(any(p.is_center for p in overlay._placements.values()))
        placed = {p.cat_id: p for p in overlay._placements.values()}
        self.assertEqual(placed[center].shape, "ring_sector")

    def test_sector_dropped_into_empty_center_becomes_center(self) -> None:
        overlay = self._overlay()
        overlay.config.set_ring_center(None)
        overlay.apply_layout()
        sector = overlay.config.slots[0].cat_id
        overlay._on_ring_drop(sector, "center", QPoint(0, 0))
        self.assertEqual(overlay.config.ring_center.cat_id, sector)
        self.assertFalse(overlay.config.ring_center.manual_empty)


class RingDragEmitsCenterTargetTests(unittest.TestCase):
    """真交互：鼠标从扇形拖到中心圆，release 必须发出 target="center"。"""

    def test_release_over_center_emits_center(self) -> None:
        cfg = _config()
        placed = LayoutEngine.compute(cfg, CATS, [SCREEN])
        window = RingWindow(CATS, FakeCache(), 64)
        self.addCleanup(window.close)
        window.set_placements(placed)
        window.set_draggable(True)
        center = next(p for p in placed if p.is_center)
        sector = next(p for p in placed if p.shape == "ring_sector")

        captured: list[tuple[str, object]] = []
        window.ring_drop.connect(lambda cat, target, pos: captured.append((cat, target)))

        window._drag_cat = sector.cat_id
        window._dragging = True
        window._mode = "drag"
        window._origin = QPoint(
            min(p.x for p in placed), min(p.y for p in placed)
        )

        center_global = QPoint(
            window._origin.x() + int(window._shape_center(center).x()),
            window._origin.y() + int(window._shape_center(center).y()),
        )

        class FakeEv:
            def button(self):
                return Qt.MouseButton.LeftButton

            def globalPosition(self):
                return QPointF(center_global.x(), center_global.y())

            def accept(self):
                pass

            def ignore(self):
                pass

        window.mouseReleaseEvent(FakeEv())
        self.assertTrue(captured, "release 没有发出 ring_drop")
        self.assertEqual(captured[-1][1], "center")


if __name__ == "__main__":
    unittest.main()
