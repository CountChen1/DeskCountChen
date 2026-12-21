"""本轮 9 项诉求的回归：圆环空位 / 整环缩放 / 扇形缩放 / 文字颜色 / 无边框 / 边距锚定。

对应来源（用户口述）：
1. 改"图标与边框距离"后图片不得相对边框偏移；
2. 背景预设色块从右键浮窗移除，改为取色按钮；
3. 新增"图标下方文字颜色"（取色按钮）；
4. 背景区新增"无边框模式"；
5. 圆环 8 个位置有空位：拖动时空位画虚线、图标可与空位互换；
6. 圆环下悬停边框缩放要连扇形边框一起缩；
7. 圆环下 Ctrl 由"旋转"改为"整环缩放"，提示词同步；
8. 圆环默认尺寸缩到原来 2/3，中心圆同比；
9. 切布局时单图标尺寸 / 边框回到默认一致值。
"""

from __future__ import annotations

import copy
import math
import os
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import MODE_RING, MODE_ROW  # noqa: E402
from app.desktop_icons import layout as layout_mod  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.layout import (  # noqa: E402
    RING_DEFAULT_SCALE,
    RING_PAD_PX,
    LayoutEngine,
    ring_vacancies,
)
from app.desktop_icons.ring_window import RingWindow  # noqa: E402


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
    def name(self):
        return "primary"

    def geometry(self):
        return QRect(0, 0, 1920, 1080)

    def availableGeometry(self):
        return QRect(0, 0, 1920, 1040)


def _config(count: int = 8, hidden: tuple[int, ...] = ()) -> tuple[DesktopIconsConfig, list[Cat]]:
    cats = [Cat(f"cat_{i}", f"分类{i}") for i in range(count)]
    cfg = DesktopIconsConfig(mode=MODE_RING)
    cfg.slots = [
        IconSlot(i, None if i in hidden else c.id) for i, c in enumerate(cats)
    ]
    return cfg, cats


def _ring_placements(cfg: DesktopIconsConfig, cats, scale: float | None = None,
                     avail: tuple[int, int, int, int] | None = None):
    return LayoutEngine.compute_ring(
        cfg.slots, cats, 64, 64, avail or (0, 0, 1920, 1040), None, None, (),
        RING_DEFAULT_SCALE if scale is None else scale,
    )


def _border_point(window: RingWindow, sector) -> QPoint:
    """扇形"边框"上的一个点：贴着外缘、沿扇形角平分线，避开图标内容。

    圆环布局下只有在这里按 Ctrl 才能缩放整环（压在图标上是移动图标）。
    """
    center = window._shape_center(sector)
    r = sector.outer_radius - 5
    return QPoint(
        int(center.x() + r * math.cos(sector.angle)),
        int(center.y() + r * math.sin(sector.angle)),
    )


class RingScaleDefaultsTests(unittest.TestCase):
    """诉求 8：圆环默认尺寸缩到 2/3，中心圆同比。"""

    def test_sector_size_follows_center_circle(self) -> None:
        """扇形按中心圆定尺寸：间隙不超过 0.3cm（≈11px），扇形面积 ≈ 中心圆面积。"""
        cfg, cats = _config()
        placed = _ring_placements(cfg, cats)
        center = next(p for p in placed if p.is_center)
        sector = next(p for p in placed if p.shape == "ring_sector")
        gap = sector.inner_radius - center.outer_radius
        self.assertGreater(gap, 0, "扇形不能压到中心圆")
        self.assertLessEqual(gap, 11.4, "中心圆与扇形间隙不得超过 0.3cm")
        area_sector = sector.span / 2.0 * (
            sector.outer_radius ** 2 - sector.inner_radius ** 2
        )
        area_center = math.pi * center.outer_radius ** 2
        self.assertAlmostEqual(area_sector / area_center, 1.0, delta=0.15)

    def test_zoom_scales_whole_ring_proportionally(self) -> None:
        cfg, cats = _config()
        big = _ring_placements(cfg, cats, 0.9)
        small = _ring_placements(cfg, cats, 0.6)
        outer_big = max(p.outer_radius for p in big if p.shape == "ring_sector")
        outer_small = max(p.outer_radius for p in small if p.shape == "ring_sector")
        self.assertGreater(outer_big / outer_small, 1.3)
        self.assertLess(outer_big / outer_small, 1.7)

    def test_default_scale_is_two_thirds(self) -> None:
        self.assertAlmostEqual(RING_DEFAULT_SCALE, 2 / 3, delta=0.01)

    def test_ring_fits_inside_screen(self) -> None:
        cfg, cats = _config()
        placed = _ring_placements(cfg, cats)
        self.assertGreaterEqual(min(p.x for p in placed), 0)
        self.assertGreaterEqual(min(p.y for p in placed), 0)
        self.assertLessEqual(max(p.x + p.w for p in placed), 1920)
        self.assertLessEqual(max(p.y + p.h for p in placed), 1040)

    def test_max_zoom_still_fits_inside_screen(self) -> None:
        """Ctrl 放大到上限、屏幕上还有挂件带时，整环也不许顶出可用区。"""
        cfg, cats = _config()
        avail = (0, 0, 1536, 824)
        bands = [(0, 797, 159, 27), (224, 695, 1130, 138)]
        placed = LayoutEngine.compute_ring(
            cfg.slots, cats, 64, 64, avail, None, None, bands, layout_mod.RING_SCALE_MAX
        )
        self.assertGreaterEqual(min(p.x for p in placed), avail[0])
        self.assertGreaterEqual(min(p.y for p in placed), avail[1])
        self.assertLessEqual(max(p.x + p.w for p in placed), avail[0] + avail[2])
        self.assertLessEqual(max(p.y + p.h for p in placed), avail[1] + avail[3])


class RingVacancyTests(unittest.TestCase):
    """诉求 5：空位可被识别、可作为落点、与图标互换。"""

    def test_vacancies_are_the_hidden_slots(self) -> None:
        cfg, cats = _config(hidden=(2, 5))
        placed = _ring_placements(cfg, cats)
        vacancies = ring_vacancies(cfg.slots, cats, placed)
        self.assertEqual(sorted(v.get("index") for v in vacancies), [2, 5])

    def test_no_vacancy_when_all_slots_filled(self) -> None:
        cfg, cats = _config()
        placed = _ring_placements(cfg, cats)
        self.assertEqual(ring_vacancies(cfg.slots, cats, placed), [])

    def test_vacancy_geometry_sits_on_the_ring(self) -> None:
        cfg, cats = _config(hidden=(2, 5))
        placed = _ring_placements(cfg, cats)
        sector = next(p for p in placed if p.shape == "ring_sector")
        for vacancy in ring_vacancies(cfg.slots, cats, placed):
            self.assertGreater(vacancy.get("span", 0), 0)
            self.assertAlmostEqual(vacancy.get("outer", 0), sector.outer_radius, delta=1.0)
            self.assertGreaterEqual(vacancy.get("inner", 0), 0)
            self.assertLess(vacancy.get("inner", 0), vacancy.get("outer", 0))

    def test_icon_can_take_a_vacancy_and_the_old_slot_becomes_empty(self) -> None:
        cfg, cats = _config(hidden=(3,))
        taken = cfg.slot_for("cat_1")
        self.assertEqual(int(taken.index), 1)
        self.assertTrue(cfg.move_to_slot_index("cat_1", 3))
        self.assertEqual(cfg.slots[3].cat_id, "cat_1")
        self.assertIsNone(cfg.slots[1].cat_id, "原槽位让出，变成可拖入的空位")

    def test_vacancy_hit_test_returns_slot_index(self) -> None:
        app = QApplication.instance() or QApplication(sys.argv)
        cfg, cats = _config(hidden=(2, 5))
        placed = _ring_placements(cfg, cats)
        vacancies = ring_vacancies(cfg.slots, cats, placed)
        window = RingWindow(cats, FakeCache(), 64)
        self.addCleanup(window.close)
        window.set_placements(placed)
        window.set_vacancies(vacancies)
        target = vacancies[0]
        mid = (float(target["inner"]) + float(target["outer"])) / 2.0
        point = QPoint(
            int(float(target["cx"]) + mid * math.cos(float(target["angle"])) - window._origin.x()),
            int(float(target["cy"]) + mid * math.sin(float(target["angle"])) - window._origin.y()),
        )
        self.assertEqual(window._vacancy_at(point), int(target["index"]))
        self.assertIsNone(window._vacancy_at(QPoint(-40, -40)))
        app.processEvents()

    def test_ring_drop_on_vacancy_moves_the_category(self) -> None:
        cfg, cats = _config(hidden=(4,))
        # 直接验证 overlay 用它时依赖的底层语义：互换后槽位内容各就各位
        self.assertTrue(cfg.move_to_slot_index("cat_6", 4))
        self.assertEqual(cfg.slots[4].cat_id, "cat_6")
        self.assertIsNone(cfg.slots[6].cat_id)


class RingSectorResizeTests(unittest.TestCase):
    """诉求：扇形形状恒定——单图标尺寸只缩内容，扇形边框纹丝不动。"""

    def test_sector_radii_stay_fixed_when_icon_size_changes(self) -> None:
        app = QApplication.instance() or QApplication(sys.argv)
        cfg, cats = _config()
        placed = _ring_placements(cfg, cats)
        window = RingWindow(cats, FakeCache(), 64)
        self.addCleanup(window.close)
        window.set_placements(placed)
        sector = next(p for p in placed if p.shape == "ring_sector")
        window.set_styles({sector.cat_id: (32, 0.0)})
        small_inner, small_outer = window._sector_radii(sector)
        window.set_styles({sector.cat_id: (128, 0.0)})
        big_inner, big_outer = window._sector_radii(sector)
        self.assertAlmostEqual(small_outer, big_outer, delta=0.01)
        self.assertAlmostEqual(small_inner, big_inner, delta=0.01, msg="扇形厚度不应变化")
        self.assertLess(big_inner, big_outer)
        app.processEvents()

    def test_border_band_only_serves_ctrl_scaling(self) -> None:
        """拖边框不再改扇形形状；边框感应只给 Ctrl 整环缩放用。"""
        app = QApplication.instance() or QApplication(sys.argv)
        cfg, cats = _config()
        placed = _ring_placements(cfg, cats)
        window = RingWindow(cats, FakeCache(), 64)
        self.addCleanup(window.close)
        window.set_placements(placed)
        window.set_draggable(True)
        sector = next(p for p in placed if p.shape == "ring_sector")
        center = window._shape_center(sector)
        r = sector.outer_radius - 4
        point = QPoint(
            int(center.x() + r * math.cos(sector.angle)),
            int(center.y() + r * math.sin(sector.angle)),
        )
        self.assertTrue(window._border_hit(sector, point), "边框上应可识别")
        icon_rect, _label = window._content_rects(sector)
        self.assertFalse(window._border_hit(sector, icon_rect.center()),
                         "压在图标上不算边框")
        app.processEvents()


class RingCtrlScaleTests(unittest.TestCase):
    """诉求 7：圆环下 Ctrl 拖动 = 整环缩放，提示词同步。"""

    def test_ctrl_press_enters_ring_scale_mode_with_matching_hint(self) -> None:
        app = QApplication.instance() or QApplication(sys.argv)
        cfg, cats = _config()
        placed = _ring_placements(cfg, cats)
        window = RingWindow(cats, FakeCache(), 64)
        self.addCleanup(window.close)
        window.set_placements(placed)
        window.set_draggable(True)
        window.resize(400, 400)
        window.set_ring_scale(RING_DEFAULT_SCALE)
        sector = next(p for p in placed if p.shape == "ring_sector")
        icon_rect, _ = window._content_rects(sector)
        hints: list[str] = []
        window.operation_hint.connect(lambda text, _pos: hints.append(text))
        press = _border_point(window, sector)
        event = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress, press, window.mapToGlobal(press),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        )
        window.mousePressEvent(event)
        self.assertEqual(window._mode, "ring_scale")
        self.assertTrue(hints, "按下时要弹提示")
        self.assertIn("整个圆环", hints[-1])
        self.assertNotIn("旋转", hints[-1])

        # 压在图标本体上按 Ctrl：只当移动图标，并提示去边框上操作
        window._drag_cat = None
        window._mode = "none"
        hints.clear()
        press_icon = icon_rect.center()
        window.mousePressEvent(QMouseEvent(
            QMouseEvent.Type.MouseButtonPress, press_icon, window.mapToGlobal(press_icon),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        ))
        self.assertEqual(window._mode, "drag", "图标上按 Ctrl 不应缩放整环")
        self.assertTrue(hints and "边框" in hints[-1])
        app.processEvents()

    def test_drag_changes_scale_and_release_lands_it(self) -> None:
        app = QApplication.instance() or QApplication(sys.argv)
        cfg, cats = _config()
        placed = _ring_placements(cfg, cats)
        window = RingWindow(cats, FakeCache(), 64)
        self.addCleanup(window.close)
        window.set_placements(placed)
        window.set_draggable(True)
        window.resize(400, 400)
        window.set_ring_scale(0.6)
        sector = next(p for p in placed if p.shape == "ring_sector")
        icon_rect, _ = window._content_rects(sector)
        start = _border_point(window, sector)
        previewed: list[float] = []
        finished: list[float] = []
        window.ring_scale_previewed.connect(previewed.append)
        window.ring_scale_finished.connect(finished.append)

        def _send(kind, point, buttons) -> None:
            window.mouseMoveEvent(QMouseEvent(
                kind, point, window.mapToGlobal(point),
                Qt.MouseButton.NoButton, buttons,
                Qt.KeyboardModifier.ControlModifier,
            ))

        press = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress, start, window.mapToGlobal(start),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        )
        window.mousePressEvent(press)
        anchor = max(12.0, window._radius_from_center(sector, start))
        center = window._shape_center(sector)
        # 沿半径向外拖到 2 倍半径 → 缩放系数按比例变大
        direction = _direction(center, start)
        target = QPoint(
            int(center.x() + anchor * 2.0 * direction[0]),
            int(center.y() + anchor * 2.0 * direction[1]),
        )
        _send(QMouseEvent.Type.MouseMove, target, Qt.MouseButton.LeftButton)
        self.assertTrue(previewed, "拖动中要有预览值")
        self.assertGreater(previewed[-1], 0.6)
        self.assertLessEqual(previewed[-1], layout_mod.RING_SCALE_MAX)
        release = QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease, target, window.mapToGlobal(target),
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ControlModifier,
        )
        window.mouseReleaseEvent(release)
        self.assertEqual(len(finished), 1, "松手落定一次")
        self.assertAlmostEqual(finished[0], previewed[-1], delta=0.02)
        app.processEvents()

    def test_scale_is_clamped(self) -> None:
        app = QApplication.instance() or QApplication(sys.argv)
        cfg, cats = _config()
        placed = _ring_placements(cfg, cats)
        window = RingWindow(cats, FakeCache(), 64)
        self.addCleanup(window.close)
        window.set_placements(placed)
        window.set_ring_scale(99.0)
        self.assertLessEqual(window._ring_scale, layout_mod.RING_SCALE_MAX)
        window.set_ring_scale(0.01)
        self.assertGreaterEqual(window._ring_scale, layout_mod.RING_SCALE_MIN)
        app.processEvents()


class IconStylePlumbingTests(unittest.TestCase):
    """诉求 3 / 4：文字颜色与无边框要能存下来、能到达窗口。"""

    def test_label_color_and_borderless_round_trip(self) -> None:
        cfg, _cats = _config()
        cfg.set_icon_label_color("cat_1", "#FF3366")
        cfg.set_icon_borderless("cat_1", True)
        again = DesktopIconsConfig.from_dict(cfg.to_dict())
        self.assertEqual(again.icon_label_color("cat_1"), "#FF3366")
        self.assertTrue(again.icon_borderless("cat_1"))

    def test_invalid_label_color_falls_back_to_auto(self) -> None:
        cfg, _cats = _config()
        cfg.set_icon_label_color("cat_1", "紫红色")
        self.assertIsNone(cfg.icon_label_color("cat_1"))

    def test_apply_all_label_color_hits_every_slot(self) -> None:
        cfg, _cats = _config()
        cfg.set_icon_label_color("cat_1", "#FFFFFF", apply_all=True)
        self.assertTrue(all(slot.label_color == "#FFFFFF" for slot in cfg.slots))

    def test_borderless_survives_slot_swap(self) -> None:
        cfg, _cats = _config()
        cfg.set_icon_borderless("cat_1", True)
        self.assertTrue(cfg.swap_categories("cat_1", "cat_4"))
        # 外观跟着"图标内容"换位走：无边框仍是 cat_1 的设置，只是位置变了
        self.assertTrue(cfg.icon_borderless("cat_1"))
        self.assertFalse(cfg.icon_borderless("cat_4"))
        self.assertEqual(cfg.slots[4].cat_id, "cat_1")

    def test_ring_scale_round_trip_and_clamp(self) -> None:
        cfg, _cats = _config()
        cfg.set_ring_scale(0.9)
        self.assertAlmostEqual(DesktopIconsConfig.from_dict(cfg.to_dict()).ring_scale, 0.9)
        cfg.set_ring_scale(5.0)
        self.assertLessEqual(cfg.ring_scale, layout_mod.RING_SCALE_MAX)

    def test_ring_window_receives_label_colors_and_borderless(self) -> None:
        app = QApplication.instance() or QApplication(sys.argv)
        cfg, cats = _config()
        placed = _ring_placements(cfg, cats)
        window = RingWindow(cats, FakeCache(), 64)
        self.addCleanup(window.close)
        window.set_placements(placed)
        window.set_label_colors({"cat_2": "#FFEE00"})
        window.set_borderless({"cat_2": True})
        self.assertEqual(window._label_colors.get("cat_2"), "#FFEE00")
        self.assertTrue(window._borderless.get("cat_2"))
        app.processEvents()


class LayoutResetTests(unittest.TestCase):
    """诉求 1 / 9：切布局时单图标尺寸、边框尺寸回到默认且一致。"""

    def test_reset_appearance_unifies_size_and_frame(self) -> None:
        cfg, cats = _config()
        cfg.slots[0].size_px = 100
        cfg.slots[1].pad_px = 22
        cfg.slots[2].font_px = 26
        cfg.slots[3].rotation = 33.0
        cfg.reset_icon_appearance()
        for slot in cfg.slots:
            self.assertEqual(slot.size_px, 0)
            self.assertIsNone(slot.pad_px)
            self.assertIsNone(slot.font_px)
            self.assertEqual(slot.rotation, 0.0)

    def test_same_config_gives_identical_frames_in_row(self) -> None:
        cfg, cats = _config()
        cfg.mode = MODE_ROW
        cfg.reset_icon_appearance()
        placed = LayoutEngine.compute(cfg, cats, [FakeScreen()])
        frames = {(p.w, p.h) for p in placed}
        self.assertEqual(len(frames), 1, f"每个图标外框必须一致：{frames}")

    def test_ring_sectors_share_frame_after_reset(self) -> None:
        cfg, cats = _config()
        cfg.slots[0].size_px = 96
        cfg.reset_icon_appearance()
        placed = _ring_placements(cfg, cats)
        thickness = {
            round(p.outer_radius - p.inner_radius, 1)
            for p in placed if p.shape == "ring_sector"
        }
        self.assertEqual(len(thickness), 1, f"扇形厚度必须一致：{thickness}")


def _direction(center, point) -> tuple[float, float]:
    dx = float(point.x()) - float(center.x())
    dy = float(point.y()) - float(center.y())
    length = math.hypot(dx, dy) or 1.0
    return dx / length, dy / length


if __name__ == "__main__":
    unittest.main()
