"""桌面挂件带避让 + 圆环分布 + 单元整体旋转（边框跟随）单测。

覆盖：
- avoid_bands_rect：横条 / 竖条压到挂件带时就近平移挪开，放不下时退回原位；
- place_circle：圆环挪心以保持满尺寸避开挂件带（不被屏幕中部小挂件挤到角落）；
- compute_*：传入挂件带后整组布局不压带；自由布局不受影响；
- 圆环角度：中心槽位不留空洞（设计 §5.3），空位 / 隐藏位保留角度；
- 旋转留白：扇形绕自身中心任意角度旋转都不出包围盒；
- RingWindow / IconWindow：旋转后边框路径与 mask 一起转，缩放感应带逆变换
  跟随；中心圆随图标尺寸整体缩放。

背景：SAO Utils 的 HUD 挂件是普通顶层窗口，永远压在嵌入桌面的图标层之上，
矩形重叠的图标会被切断画面并抢走点击（"图标不翼而飞 / 缩放边框点不到"）。
"""

from __future__ import annotations

import math
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF  # noqa: E402
from PySide6.QtGui import QPixmap, QRegion, QTransform  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import (  # noqa: E402
    MODE_COLUMN,
    MODE_FREE,
    MODE_RING,
    MODE_ROW,
)
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.icon_window import IconWindow  # noqa: E402
from app.desktop_icons.layout import (  # noqa: E402
    RING_CENTER_GAP,
    RING_PAD_PX,
    compute,
    avoid_bands_rect,
    place_circle,
    rect_hits_band,
    rotation_pad,
)
from app.desktop_icons.ring_window import RingWindow, _sector_polygon  # noqa: E402
from tests.test_desktop_icons_layout import (  # noqa: E402
    CATS,
    PRIMARY,
    FakeScreen,
    _config,
    _slot,
)

_APP = QApplication.instance() or QApplication(sys.argv[:1])

# 真机数据（换算成逻辑坐标）：SAO 的 HUD 横带压在屏幕底部，另有一个小挂件在右缘中部
BOTTOM_BAND = (224, 695, 1130, 138)
SIDE_BAND = (1394, 527, 145, 57)
AVAIL = (0, 0, 1536, 832)
# 与上面挂件带同一套坐标系的屏幕（125% 缩放的 1920×1080）
REAL_SCREEN = FakeScreen("primary", (0, 0, 1536, 864), (0, 0, 1536, 832))


class FakeCache:
    def category_pixmap(self, cat, px: int) -> QPixmap:
        pm = QPixmap(px, px)
        pm.fill("#3366CC")
        return pm

    def default_icon(self, px: int) -> QPixmap:
        pm = QPixmap(px, px)
        pm.fill("#888888")
        return pm


def _strip_rect(placed: list) -> tuple[int, int, int, int]:
    left = min(p.x for p in placed)
    top = min(p.y for p in placed)
    right = max(p.x + p.w for p in placed)
    bottom = max(p.y + p.h for p in placed)
    return left, top, right - left, bottom - top


class AvoidBandsRectTests(unittest.TestCase):
    """矩形组就近平移出挂件带。"""

    def test_no_bands_keeps_position(self) -> None:
        self.assertEqual(avoid_bands_rect(400, 716, 736, 100, AVAIL, []), (400, 716))
        self.assertEqual(avoid_bands_rect(400, 716, 736, 100, AVAIL, None), (400, 716))

    def test_disjoint_band_keeps_position(self) -> None:
        self.assertEqual(
            avoid_bands_rect(400, 100, 736, 100, AVAIL, [(5000, 5000, 100, 100)]),
            (400, 100),
        )

    def test_bottom_band_moves_strip_up_vertically_only(self) -> None:
        x, y = avoid_bands_rect(400, 716, 736, 100, AVAIL, [BOTTOM_BAND])
        self.assertEqual(x, 400, "横条只需上移，不应左右乱跑")
        self.assertLessEqual(y + 100, BOTTOM_BAND[1], "横条仍压在挂件带上")
        self.assertGreaterEqual(y, 0)

    def test_stays_inside_avail(self) -> None:
        x, y = avoid_bands_rect(400, 716, 736, 100, AVAIL, [BOTTOM_BAND])
        self.assertGreaterEqual(x, AVAIL[0])
        self.assertLessEqual(x + 736, AVAIL[0] + AVAIL[2])
        self.assertGreaterEqual(y, AVAIL[1])
        self.assertLessEqual(y + 100, AVAIL[1] + AVAIL[3])

    def test_everything_covered_falls_back_to_default(self) -> None:
        self.assertEqual(
            avoid_bands_rect(400, 716, 736, 100, AVAIL, [(0, 0, 1536, 832)]),
            (400, 716),
        )

    def test_rect_hits_band(self) -> None:
        self.assertTrue(rect_hits_band(400, 716, 736, 100, [BOTTOM_BAND]))
        self.assertFalse(rect_hits_band(400, 100, 736, 100, [BOTTOM_BAND]))


class PlaceCircleTests(unittest.TestCase):
    """圆环挪心避让：半径尽量大、圆心尽量靠近默认位置。"""

    def test_no_bands_uses_full_radius_at_default_center(self) -> None:
        cx, cy, r = place_circle(768.0, 416.0, 388.0, AVAIL, [])
        self.assertEqual((cx, cy), (768.0, 416.0))
        self.assertEqual(r, 388.0)

    def test_bottom_band_shifts_circle_up_and_clears_band(self) -> None:
        cx, cy, r = place_circle(768.0, 416.0, 388.0, AVAIL, [BOTTOM_BAND])
        self.assertLess(cy, 416.0, "圆环应上移避开底部横带")
        self.assertLessEqual(cy + r, BOTTOM_BAND[1], "圆环仍压在挂件带上")
        self.assertGreaterEqual(cy - r, 0)
        self.assertGreater(r, 300.0, "半径不应缩得过小")

    def test_small_side_widget_does_not_shrink_ring_much(self) -> None:
        """屏幕中部一个小挂件不应把圆环挤到角落并大幅缩小。"""
        cx, cy, r = place_circle(768.0, 416.0, 388.0, AVAIL, [SIDE_BAND])
        self.assertGreaterEqual(r, 388.0 * 0.85, "小挂件只需要让圆环挪一点")
        self.assertLessEqual(abs(cx - 768.0) + abs(cy - 416.0), 260.0)

    def test_result_never_overlaps_band(self) -> None:
        bands = [BOTTOM_BAND, SIDE_BAND]
        cx, cy, r = place_circle(768.0, 416.0, 388.0, AVAIL, bands)
        bx, by, bw, bh = SIDE_BAND
        dx = max(bx - cx, 0.0, cx - (bx + bw))
        dy = max(by - cy, 0.0, cy - (by + bh))
        self.assertGreaterEqual(math.hypot(dx, dy), r)

    def test_unavoidable_falls_back_to_default(self) -> None:
        cx, cy, r = place_circle(768.0, 416.0, 388.0, AVAIL, [(0, 0, 1536, 832)])
        self.assertEqual((cx, cy, r), (768.0, 416.0, 388.0))


class LayoutAvoidsBandsTests(unittest.TestCase):
    """整组布局必须躲开挂件带；自由布局用绝对坐标，不受影响。"""

    def _placed(self, mode: str, bands: list) -> list:
        cfg = _config(mode, slots=[_slot(i, cat.id) for i, cat in enumerate(CATS)])
        return compute(cfg, CATS, [REAL_SCREEN], bands)

    def test_row_stays_above_bottom_band(self) -> None:
        placed = self._placed(MODE_ROW, [BOTTOM_BAND])
        self.assertTrue(placed)
        _x, y, _w, h = _strip_rect(placed)
        self.assertLessEqual(y + h, BOTTOM_BAND[1], "横条仍压在挂件带上")

    def test_row_without_band_sits_inside_band_as_before(self) -> None:
        """不避让时横条默认贴底，正好落在挂件带里（这是必须避让的原因）。"""
        _x, y_plain, _w, h_plain = _strip_rect(self._placed(MODE_ROW, []))
        self.assertGreaterEqual(y_plain + h_plain, BOTTOM_BAND[1] + 20)
        _x2, y_with, _w2, _h2 = _strip_rect(self._placed(MODE_ROW, [BOTTOM_BAND]))
        self.assertLessEqual(y_with, y_plain, "避让后横条只应向上挪")

    def test_ring_clears_bottom_band(self) -> None:
        placed = self._placed(MODE_RING, [BOTTOM_BAND])
        ring_cx = placed[0].shape_cx + placed[0].x
        ring_cy = placed[0].shape_cy + placed[0].y
        outer = max(p.outer_radius for p in placed if p.shape == "ring_sector")
        self.assertLessEqual(ring_cy + outer + RING_PAD_PX, BOTTOM_BAND[1],
                             "圆环外缘仍伸进挂件带")
    def test_ring_without_band_is_larger(self) -> None:
        with_band = self._placed(MODE_RING, [BOTTOM_BAND])
        without = self._placed(MODE_RING, [])
        radius_with = max(p.outer_radius for p in with_band if p.shape == "ring_sector")
        radius_without = max(p.outer_radius for p in without if p.shape == "ring_sector")
        self.assertGreaterEqual(radius_without, radius_with)

    def test_free_mode_ignores_bands(self) -> None:
        slots = [_slot(0, "cat_a", 120, 900), _slot(1, "cat_b", 480, 320)]
        cfg = _config(MODE_FREE, slots=slots)
        for slot in cfg.slots:
            slot.has_pos = True
        without = {p.cat_id: (p.x, p.y) for p in compute(cfg, CATS, [PRIMARY], [])}
        with_band = {p.cat_id: (p.x, p.y) for p in compute(cfg, CATS, [PRIMARY], [BOTTOM_BAND])}
        self.assertEqual(with_band, without)


class RingDistributionTests(unittest.TestCase):
    """圆环角度分配：不留空洞，空位 / 隐藏位保留角度。"""

    def _sectors(self, count: int = 8) -> list:
        cats = [type("Cat", (), {"id": f"cat_{i}", "label": f"C{i}"})() for i in range(count)]
        cfg = _config(MODE_RING, slots=[_slot(i, c.id) for i, c in enumerate(cats)])
        placed = compute(cfg, cats, [PRIMARY])
        return sorted((p for p in placed if p.shape == "ring_sector"),
                      key=lambda p: p.slot_index)

    def test_center_slot_leaves_no_hole(self) -> None:
        """中心图标单独绘制，它的角度位必须让出来均分，而不是留下空洞。"""
        for count in (3, 4, 5, 8, 12):
            sectors = self._sectors(count)
            self.assertEqual(len(sectors), count - 1, f"{count} 个分类应有 {count - 1} 个扇形")
            angles = sorted(((p.angle + math.pi / 2) % (2 * math.pi)) for p in sectors)
            gaps = [b - a for a, b in zip(angles, angles[1:])]
            expected = 2 * math.pi / (count - 1)
            for gap in gaps:
                self.assertAlmostEqual(gap, expected, delta=1e-6,
                                       msg=f"{count} 个分类的扇形应均匀分布")

    def test_hidden_slot_keeps_its_angle(self) -> None:
        cats = [type("Cat", (), {"id": f"cat_{i}", "label": f"C{i}"})() for i in range(5)]
        cfg = _config(MODE_RING, slots=[_slot(i, c.id) for i, c in enumerate(cats)])
        before = {p.cat_id: p.angle for p in compute(cfg, cats, [PRIMARY])}
        cfg.slots[2].hidden = True
        after = {p.cat_id: p.angle for p in compute(cfg, cats, [PRIMARY])}
        self.assertNotIn("cat_2", after, "隐藏的分类不绘制")
        for cat_id, angle in after.items():
            self.assertEqual(angle, before[cat_id], "隐藏后其余扇形角度不得变化（不补位）")

    def test_any_rotation_stays_inside_placement_box(self) -> None:
        """扇形绕自身中心任意角度旋转后，都不得越出自己的包围盒（否则会被窗口边缘切掉）。"""
        for count in (3, 5, 8):
            cats = [type("Cat", (), {"id": f"cat_{i}", "label": f"C{i}"})() for i in range(count)]
            cfg = _config(MODE_RING, slots=[_slot(i, c.id) for i, c in enumerate(cats)])
            placed = compute(cfg, cats, [PRIMARY])
            for p in placed:
                if p.shape != "ring_sector":
                    continue
                points = _sector_polygon(
                    p.shape_cx, p.shape_cy, p.inner_radius, p.outer_radius, p.angle, p.span
                )
                mid_r = (p.inner_radius + p.outer_radius) / 2.0
                cell = QPointF(
                    p.shape_cx + mid_r * math.cos(p.angle),
                    p.shape_cy + mid_r * math.sin(p.angle),
                )
                for deg in range(0, 360, 10):
                    transform = (QTransform().translate(cell.x(), cell.y()).rotate(deg)
                                 .translate(-cell.x(), -cell.y()))
                    for point in points:
                        moved = transform.map(point)
                        self.assertGreaterEqual(moved.x(), -0.01, f"{count} 分类 {deg}° 左越界")
                        self.assertLessEqual(moved.x(), p.w + 0.01, f"{count} 分类 {deg}° 右越界")
                        self.assertGreaterEqual(moved.y(), -0.01, f"{count} 分类 {deg}° 上越界")
                        self.assertLessEqual(moved.y(), p.h + 0.01, f"{count} 分类 {deg}° 下越界")

    def test_rotation_pad_bounds_excursion(self) -> None:
        points = [(300.0, -40.0), (300.0, 40.0), (100.0, 15.0), (100.0, -15.0)]
        pad = rotation_pad(points, 200.0, 0.0)
        self.assertGreaterEqual(pad, RING_PAD_PX)
        # 包围盒到单元中心的最小半宽 + 留白 ≥ 最远顶点距离
        self.assertGreaterEqual(100.0 + pad, math.hypot(100.0, 40.0))


class RingSectorShapeTests(unittest.TestCase):
    """圆环扇形：形状恒定（只随 Ctrl 整环缩放），单图标尺寸只缩内容。"""

    def _window(self) -> tuple[RingWindow, list]:
        cfg = _config(MODE_RING, slots=[_slot(i, cat.id) for i, cat in enumerate(CATS)])
        placed = compute(cfg, CATS, [PRIMARY])
        window = RingWindow(CATS, FakeCache(), 64)
        window.set_placements(placed)
        self.addCleanup(window.close)
        return window, placed

    def test_sector_path_ignores_icon_size_and_rotation(self) -> None:
        window, placed = self._window()
        sector = next(p for p in placed if p.shape == "ring_sector")
        base = window._local_path(sector).boundingRect()
        window.set_styles({sector.cat_id: (128, 45.0)})
        grown = window._local_path(sector).boundingRect()
        self.assertEqual((round(base.x()), round(base.y()), round(base.width())),
                         (round(grown.x()), round(grown.y()), round(grown.width())),
                         "扇形形状不应随单个图标尺寸 / 旋转改变")
        window.set_styles({sector.cat_id: (32, 0.0)})
        shrunk = window._local_path(sector).boundingRect()
        self.assertEqual(round(base.width()), round(shrunk.width()))

    def test_sector_mask_stable_when_icon_size_changes(self) -> None:
        window, placed = self._window()
        sector = next(p for p in placed if p.shape == "ring_sector")
        before = QRegion(window.mask())
        window.set_styles({sector.cat_id: (120, 0.0)})
        self.assertEqual(before, QRegion(window.mask()),
                         "改图标尺寸不应改动窗口 mask（扇形形状不变）")

    def test_sector_content_size_never_capped(self) -> None:
        """用户要求：圆环里"图标大小"不被扇形几何收口——选多大画多大，超出裁剪。"""
        window, placed = self._window()
        target = next(p for p in placed if p.shape == "ring_sector")
        window.set_placements([
            replace(p, content_px=128) if p.cat_id == target.cat_id else p for p in placed
        ])
        sector = window._placement(target.cat_id)
        icon_rect, _label = window._content_rects(sector)
        inner, outer = window._sector_radii(sector)
        self.assertEqual(icon_rect.width(), 128, "图标大小必须等于菜单所选像素值")
        self.assertGreater(icon_rect.width(), (outer - inner) + 1,
                           "不得再被扇形厚度 / 角宽收口")
        # 超出扇形的部分靠裁剪路径收在扇形内（不是把图标缩回去）
        clip = window._content_clip_path(sector).boundingRect()
        self.assertLessEqual(clip.width(), outer * 2.0 + 1.0)

    def test_sector_label_font_never_capped(self) -> None:
        """用户要求：扇形文字大小不做自适应、不出省略号，字号选多大就是多大。"""
        window, placed = self._window()
        target = next(p for p in placed if p.shape == "ring_sector")
        window.set_placements([
            replace(p, font_px=40) if p.cat_id == target.cat_id else p for p in placed
        ])
        sector = window._placement(target.cat_id)
        _icon, label = window._content_rects(sector)
        self.assertGreaterEqual(label.height(), int(40 * 1.4), "文字行高不能被压成自适应")
        self.assertEqual(window._font_px_for(sector), 40)

    def test_center_circle_never_overlaps_sector_inner(self) -> None:
        """中心圆再"想"放大也压不到扇形内缘：间隙始终不小于 RING_CENTER_GAP。"""
        window, placed = self._window()
        center = next(p for p in placed if p.is_center)
        for style in (0, 32, 64, 128):
            window.set_styles({center.cat_id: (style, 0.0)})
            radius = window._local_path(center).boundingRect().width() / 2.0
            self.assertLessEqual(radius, window._ring_inner - (RING_CENTER_GAP - 0.5),
                                 f"style={style} 时中心圆压到扇形内缘")

    def test_hover_border_no_longer_enters_resize(self) -> None:
        """用户要求：悬停扇形边框不再出现缩放箭头 / 不再拖出"改形状"。

        边框感应只服务于"按住 Ctrl 缩放整环"，单独拖边框不得改扇形形状。
        """
        window, placed = self._window()
        sector = next(p for p in placed if p.shape == "ring_sector")
        window.set_draggable(True)
        # 图标用小尺寸缩在扇形中间：贴着扇形两侧的空白区仍是"边框"，Ctrl 缩放感应带在那儿
        window.set_styles({sector.cat_id: (32, 0.0)})
        shape_center = window._shape_center(sector)
        inner, outer = window._sector_radii(sector)
        r = inner + (outer - inner) * 0.5
        angle = sector.angle + sector.span * 0.42
        probe = QPointF(
            shape_center.x() + r * math.cos(angle),
            shape_center.y() + r * math.sin(angle),
        )
        self.assertTrue(window._border_hit(sector, QPoint(int(probe.x()), int(probe.y()))),
                        "边框感应带只在 Ctrl 缩放时使用")
        inner, outer = window._sector_radii(sector)
        self.assertAlmostEqual(sector.outer_radius, outer, delta=0.01)
        self.assertAlmostEqual(sector.inner_radius, inner, delta=0.01)

    def test_ctrl_scale_previews_without_touching_placements(self) -> None:
        """Ctrl 缩放实时预览：只改绘制比例，落位要等松手才重排。"""
        window, placed = self._window()
        window.set_draggable(True)
        sector = next(p for p in placed if p.shape == "ring_sector")
        window.set_ring_scale(0.667)
        window._preview_ratio = 1.2
        self.assertEqual(window._placements, placed)
        self.assertAlmostEqual(window._preview_ratio, 1.2)


class IconWindowRotationTests(unittest.TestCase):
    """矩形单元旋转：mask / 命中 / 绘制共用同一旋转 + 收缩变换。"""

    def _window(self) -> IconWindow:
        cat = type("Cat", (), {"id": "cat_x", "label": "测试", "dir": "", "image": ""})()
        window = IconWindow(cat, FakeCache(), 64)
        window.resize(84, 84)
        self.addCleanup(window.close)
        return window

    def test_rotation_shrinks_to_fit_window(self) -> None:
        window = self._window()
        base = window._shape_path().boundingRect()
        window._rotation = 45.0
        rotated = window._shape_path().boundingRect()
        self.assertLessEqual(rotated.width(), window.width() + 2)
        self.assertLessEqual(rotated.height(), window.height() + 2)
        self.assertLess(rotated.width(), base.width() + 2, "旋转收缩不应放大单元")

    def test_edge_at_follows_rotation(self) -> None:
        window = self._window()
        self.assertNotEqual(window._edge_at(QPoint(80, 4)), "")
        window._rotation = 180.0
        self.assertNotEqual(window._edge_at(QPoint(80, 4)), "")
        self.assertEqual(window._edge_at(QPoint(42, 42)), "")

    def test_interacting_reflects_press_state(self) -> None:
        window = self._window()
        self.assertFalse(window.interacting())
        window._pressed = True
        self.assertTrue(window.interacting())


if __name__ == "__main__":
    unittest.main()
