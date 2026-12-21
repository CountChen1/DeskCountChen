"""无边框模式与"背景全透明时的边框"绘制。

两个用户口径：
1. 开了无边框模式，任何状态都不许露出描边（连鼠标贴边框的加亮也不行）；
2. 背景全透明、关掉无边框时，那圈边框必须是**完整、结实**的一条线——
   旧实现把描边压在遮罩/窗口边界上，外半边被切掉，看着残缺发虚。
"""

from __future__ import annotations

import math
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import MODE_RING  # noqa: E402
from app.desktop_icons.icon_window import IconWindow  # noqa: E402
from app.desktop_icons.layout import (  # noqa: E402
    BORDER_WIDTH_PX,
    HOVER_BORDER_WIDTH_PX,
    TRANSPARENT_BORDER_ALPHA,
    compute,
)
from app.desktop_icons.ring_window import RingWindow  # noqa: E402
from tests.test_desktop_icons_layout import PRIMARY, _config, _slot  # noqa: E402
from tests.test_desktop_icons_ring_content import (  # noqa: E402
    RING_CATS,
    RedCache,
    _render,
)

_APP = QApplication.instance() or QApplication(sys.argv[:1])
_BLUE = QColor("#3BA7FF")


def _white_pixels(image: QImage) -> list[tuple[int, int, int]]:
    hits = []
    for y in range(image.height()):
        for x in range(image.width()):
            c = image.pixelColor(x, y)
            if c.alpha() > 40 and c.red() > 200 and c.green() > 200 and c.blue() > 200:
                hits.append((x, y, c.alpha()))
    return hits


def _border_pixels(image: QImage, min_alpha: int = 60) -> list[tuple[int, int, int]]:
    """背景色描边（#3BA7FF）；图标是纯红、填充已关掉，不会误判。"""
    hits = []
    for y in range(image.height()):
        for x in range(image.width()):
            c = image.pixelColor(x, y)
            if c.alpha() < min_alpha:
                continue
            if c.blue() > 180 and c.red() < 130 and c.green() > 110:
                hits.append((x, y, c.alpha()))
    return hits


def _ring(borderless: bool, style: str, hover: bool = False) -> RingWindow:
    cfg = _config(MODE_RING, slots=[_slot(i, cat.id) for i, cat in enumerate(RING_CATS)])
    for slot in cfg.slots:
        slot.background_style = style
        slot.borderless = borderless
    placed = compute(cfg, RING_CATS, [PRIMARY])
    win = RingWindow(RING_CATS, RedCache(), 64)
    win.set_placements(placed)
    win.resize(600, 600)
    win.set_backgrounds({c.id: (style, _BLUE.name(), 0) for c in RING_CATS})
    win.set_borderless({c.id: True for c in RING_CATS} if borderless else {})
    if hover:
        win._draggable = True
        win._hover_cat = RING_CATS[0].id
        win._hover_resize = True
    return win


class RingBorderlessTests(unittest.TestCase):
    def test_hover_highlight_still_draws_when_border_is_on(self) -> None:
        win = _ring(borderless=False, style="glass", hover=True)
        self.addCleanup(win.close)
        self.assertTrue(_white_pixels(_render(win)), "有边框时悬停高亮应当可见（对照组）")

    def test_borderless_hides_even_the_hover_highlight(self) -> None:
        win = _ring(borderless=True, style="transparent", hover=True)
        self.addCleanup(win.close)
        self.assertEqual(_white_pixels(_render(win)), [], "无边框模式不许露出任何描边")

    def test_borderless_draws_nothing_at_all(self) -> None:
        win = _ring(borderless=True, style="transparent")
        self.addCleanup(win.close)
        image = _render(win)
        self.assertEqual(_border_pixels(image), [], "无边框模式连底色描边都不许画")

    def test_clear_hover_resets_sticky_state(self) -> None:
        win = _ring(borderless=False, style="glass", hover=True)
        self.addCleanup(win.close)
        win.clear_hover()
        self.assertIsNone(win._hover_cat)
        self.assertFalse(win._hover_resize)


class TransparentBorderCompletenessTests(unittest.TestCase):
    """背景全透明时只剩一圈线：必须闭合、够实，不能被遮罩切掉外半边。"""

    def setUp(self) -> None:
        self.win = _ring(borderless=False, style="transparent")
        self.addCleanup(self.win.close)
        self.image = _render(self.win)
        self.hits = _border_pixels(self.image)

    def _alpha_near(self, x: float, y: float, radius: int = 2) -> int:
        best = 0
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                px, py = int(round(x)) + dx, int(round(y)) + dy
                if 0 <= px < self.image.width() and 0 <= py < self.image.height():
                    c = self.image.pixelColor(px, py)
                    if c.blue() > 180 and c.red() < 130 and c.green() > 110:
                        best = max(best, c.alpha())
        return best

    def test_border_is_closed_along_every_sector_arc(self) -> None:
        """每个扇形沿外弧取样都要有线——旧实现外半边被切掉会留缺口。"""
        strokes = BORDER_WIDTH_PX / 2.0
        checked = 0
        for placed in self.win._placements:
            if placed.shape != "ring_sector":
                continue
            inner, outer = self.win._sector_radii(placed)
            if outer <= inner:
                continue
            center = self.win._shape_center(placed)  # 环心（不是图标枢轴）
            for step in range(5):
                frac = 0.15 + 0.7 * step / 4.0
                angle = placed.angle - placed.span / 2.0 + placed.span * frac
                r = outer - strokes
                x = center.x() + r * math.cos(angle)
                y = center.y() + r * math.sin(angle)
                alpha = self._alpha_near(x, y)
                checked += 1
                self.assertGreater(
                    alpha, 0, f"扇形 {placed.cat_id} 外弧缺线：angle={angle:.3f}"
                )
        self.assertGreater(checked, 0, "没有取到任何扇形样本")

    def test_transparent_border_is_opaque_enough(self) -> None:
        """半像素被切掉时峰值只有 ~120；完整落在里面应当接近设定透明度。"""
        self.assertTrue(self.hits, "透明背景下一条线都没有")
        peak = max(a for _, _, a in self.hits)
        self.assertGreaterEqual(
            peak, TRANSPARENT_BORDER_ALPHA - 20,
            f"边框太淡，峰值 alpha={peak}（预期≈{TRANSPARENT_BORDER_ALPHA}）",
        )

    def test_stroke_path_is_inset_inside_fill_path(self) -> None:
        """描边路径整体内缩：几何上保证线宽不会被遮罩边界吃掉。"""
        for placed in self.win._placements:
            if placed.outer_radius <= 0:
                continue
            fill = self.win._local_path(placed)
            stroke = self.win._local_path(placed, BORDER_WIDTH_PX / 2.0)
            self.assertTrue(
                fill.boundingRect().contains(stroke.boundingRect()),
                f"{placed.cat_id} 的描边路径没有内缩到填充区域内",
            )


class NativeRegionDoesNotCutStrokeTests(unittest.TestCase):
    """真机的窗口区域是 QRegion（整像素硬边），斜边量化会啃掉描边。

    现场症状：同一圈边框，竖直径向边亮成实线、135° 径向边淡到几乎看不见。
    生产代码把区域外扩 REGION_DILATE_PX 就为保住这条线，这里钉死。
    """

    def _sample(self, image: QImage, x: float, y: float, radius: int = 2) -> int:
        best = 0
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                px, py = int(round(x)) + dx, int(round(y)) + dy
                if 0 <= px < image.width() and 0 <= py < image.height():
                    c = image.pixelColor(px, py)
                    if c.blue() > 180 and c.red() < 130 and c.green() > 110:
                        best = max(best, c.alpha())
        return best

    def test_radial_edges_survive_window_region(self) -> None:
        win = _ring(borderless=False, style="transparent")
        self.addCleanup(win.close)
        win.clearMask()
        QApplication.processEvents()
        plain = QImage(win.width(), win.height(), QImage.Format.Format_ARGB32)
        plain.fill(0)
        win.render(plain)

        region = win._region_from_paths()
        self.assertFalse(region.isEmpty())
        clipped = QImage(win.width(), win.height(), QImage.Format.Format_ARGB32)
        clipped.fill(0)
        painter = QPainter(clipped)
        painter.setClipRegion(region)
        win.render(painter, QPoint(0, 0))
        painter.end()

        strokes = BORDER_WIDTH_PX / 2.0
        checked = 0
        for placed in win._placements:
            if placed.shape != "ring_sector":
                continue
            inner, outer = win._sector_radii(placed)
            if outer <= inner:
                continue
            center = win._shape_center(placed)
            for sign in (-1.0, 1.0):
                angle = placed.angle + sign * placed.span / 2.0
                for frac in (0.3, 0.5, 0.7):
                    r = inner + (outer - inner) * frac
                    x = center.x() + r * math.cos(angle)
                    y = center.y() + r * math.sin(angle)
                    before = self._sample(plain, x, y)
                    after = self._sample(clipped, x, y)
                    checked += 1
                    self.assertGreater(before, 0)
                    self.assertGreaterEqual(
                        after, max(150, int(before * 0.9)),
                        f"扇形 {placed.cat_id} 径向边被窗口区域啃掉了：{before}→{after}",
                    )
        self.assertGreater(checked, 0, "没有取到任何径向边样本")


class RowBorderTests(unittest.TestCase):
    def _window(self, borderless: bool, style: str, hover_edge: str) -> IconWindow:
        cat = RING_CATS[0]
        win = IconWindow(cat, RedCache(), 64)
        win.resize(140, 120)
        win.set_background(style, _BLUE.name(), 0)
        win.set_borderless(borderless)
        win._draggable = True
        win._hover_edge = hover_edge
        return win

    def test_hover_edge_highlight_visible_without_borderless(self) -> None:
        win = self._window(False, "glass", "right")
        self.addCleanup(win.close)
        self.assertTrue(_white_pixels(_render(win)))

    def test_borderless_hides_hover_edge_highlight(self) -> None:
        win = self._window(True, "transparent", "right")
        self.addCleanup(win.close)
        self.assertEqual(_white_pixels(_render(win)), [])

    def test_clear_hover_drops_the_edge_marker(self) -> None:
        win = self._window(True, "transparent", "right")
        self.addCleanup(win.close)
        win.clear_hover()
        self.assertEqual(win._hover_edge, "")

    def test_transparent_border_covers_all_four_edges(self) -> None:
        """透明底 + 有边框：上下左右四条边都得有线，且线宽完整（不被窗口边界切）。"""
        win = self._window(False, "transparent", "")
        self.addCleanup(win.close)
        image = _render(win)
        w, h = image.width(), image.height()
        # 描边中心落在 inset = 线宽/2 处
        off = BORDER_WIDTH_PX / 2.0
        samples = {
            "左": (off, h / 2.0),
            "右": (w - 1 - off, h / 2.0),
            "上": (w / 2.0, off),
            "下": (w / 2.0, h - 1 - off),
        }
        for name, (x, y) in samples.items():
            c = image.pixelColor(int(round(x)), int(round(y)))
            self.assertGreaterEqual(
                max(a for _, _, a in _border_pixels(image)), TRANSPARENT_BORDER_ALPHA - 20
            )
            self.assertGreater(c.alpha(), 120, f"{name}边没线")

    def test_transparent_border_has_no_gap_on_long_edges(self) -> None:
        win = self._window(False, "transparent", "")
        self.addCleanup(win.close)
        image = _render(win)
        h = image.height()
        col = int(round(BORDER_WIDTH_PX / 2.0))
        for y in range(6, h - 6):
            alpha = image.pixelColor(col, y).alpha()
            self.assertGreater(alpha, 100, f"左边框在 y={y} 处断线（alpha={alpha}）")

    def test_hover_highlight_widens_the_line_response(self) -> None:
        """有边框 + 悬停：仍然是加亮的白色粗线（视觉反馈来源）。"""
        win = self._window(False, "glass", "left")
        self.addCleanup(win.close)
        hits = _white_pixels(_render(win))
        self.assertTrue(hits)
        col = int(round(HOVER_BORDER_WIDTH_PX / 2.0))
        bright = [a for x, y, a in hits if x >= col - 1 and x <= col + 2]
        self.assertTrue(bright, "悬停高亮没有落在左边框上")


if __name__ == "__main__":
    unittest.main()
