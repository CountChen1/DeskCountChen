"""圆环布局的内容尺寸 / 文字排版 / 图标透明度单测。

覆盖用户第 6 批要求：
- 圆环里"图标大小""图标下方文字大小"都不受扇形几何限制，超出部分裁剪而非自适应；
- 扇形文字：5 块横排（从左到右）、正左 / 正右 2 块竖排（从上到下），贴紧外弧；
- 中心圆文字下移，不再压在图标上；
- 新增"图标透明度"（只作用于图标图片，与背景透明度无关）。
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

from PySide6.QtCore import QPoint
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import MODE_RING  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig  # noqa: E402
from app.desktop_icons.icon_window import IconWindow  # noqa: E402
from app.desktop_icons.layout import compute  # noqa: E402
from app.desktop_icons.ring_window import RingWindow, ring_label_is_vertical  # noqa: E402
from tests.test_desktop_icons_layout import CATS, PRIMARY, _config, _slot  # noqa: E402

_APP = QApplication.instance() or QApplication(sys.argv[:1])

# 8 个分类 = 1 个中心圆 + 7 个扇形（真机圆环的空位配置）
_CAT_TYPE = type(CATS[0])
RING_CATS = [_CAT_TYPE(f"ring_{i}") for i in range(8)]


class RedCache:
    """图标缓存桩：返回纯红方块，方便用像素统计验证尺寸 / 透明度 / 裁剪。"""

    def category_pixmap(self, cat, px: int) -> QPixmap:
        pm = QPixmap(int(px), int(px))
        pm.fill(QColor(255, 0, 0))
        return pm

    def default_icon(self, px: int) -> QPixmap:
        return self.category_pixmap(None, px)


def _ring_window() -> tuple[RingWindow, list]:
    cfg = _config(MODE_RING, slots=[_slot(i, cat.id) for i, cat in enumerate(RING_CATS)])
    placed = compute(cfg, RING_CATS, [PRIMARY])
    window = RingWindow(RING_CATS, RedCache(), 64)
    window.set_placements(placed)
    return window, placed


def _render(widget) -> QImage:
    # 窗口 mask 会让 offscreen 的 render 带上 device 偏移（真机绘制不受影响），
    # 离屏验证前先清掉 mask，保证像素坐标就是窗口逻辑坐标。
    widget.clearMask()
    QApplication.processEvents()
    image = QImage(widget.width(), widget.height(), QImage.Format.Format_ARGB32)
    image.fill(0)
    # QWidget.render 的入参必须是 QPaintDevice（QImage / QPixmap），不能传 QPainter
    widget.render(image)
    return image


def _red_alphas(image: QImage, step: int = 2) -> list[int]:
    """采样图中偏红像素的 alpha（图标是纯红块，背景是灰玻璃，不会混进来）。"""
    alphas: list[int] = []
    for y in range(0, image.height(), step):
        for x in range(0, image.width(), step):
            color = image.pixelColor(x, y)
            if color.red() > 150 and color.green() < 70 and color.blue() < 70:
                alphas.append(color.alpha())
    return alphas


class RingLabelDirectionTests(unittest.TestCase):
    """7 块扇形：5 块横排、正左 / 正右 2 块竖排。"""

    def test_exactly_two_sectors_are_vertical(self) -> None:
        window, placed = _ring_window()
        self.addCleanup(window.close)
        sectors = [p for p in placed if p.shape == "ring_sector"]
        vertical = [p for p in sectors if ring_label_is_vertical(p.angle)]
        self.assertEqual(len(sectors), 7)
        self.assertEqual(len(vertical), 2, "只有正左 / 正右两块扇形该竖排")
        for placed_icon in vertical:
            self.assertGreaterEqual(abs(math.cos(placed_icon.angle)), 0.9)

    def test_horizontal_sectors_are_the_other_five(self) -> None:
        window, placed = _ring_window()
        self.addCleanup(window.close)
        horizontal = [p for p in placed
                      if p.shape == "ring_sector" and not ring_label_is_vertical(p.angle)]
        self.assertEqual(len(horizontal), 5)
        for placed_icon in horizontal:
            self.assertLess(abs(math.cos(placed_icon.angle)), 0.9)


class RingContentGeometryTests(unittest.TestCase):
    def test_sector_label_hugs_outer_arc(self) -> None:
        window, placed = _ring_window()
        self.addCleanup(window.close)
        sector = next(p for p in placed if p.shape == "ring_sector")
        _icon, label = window._content_rects(sector)
        inner, outer = window._sector_radii(sector)
        center = window._shape_center(sector)
        mid = label.center()
        radius = math.hypot(mid.x() - center.x(), mid.y() - center.y())
        self.assertGreater(radius, inner + (outer - inner) * 0.5, "文字应贴在外弧一侧")
        self.assertLessEqual(radius, outer + 1.0)

    def test_center_label_sits_below_icon(self) -> None:
        window, placed = _ring_window()
        self.addCleanup(window.close)
        center = next(p for p in placed if p.is_center)
        icon, label = window._content_rects(center)
        self.assertGreaterEqual(label.top(), icon.bottom() - 1,
                                "中心圆文字下移后不得再压住图标")

    def test_center_icon_size_unlimited(self) -> None:
        window, placed = _ring_window()
        self.addCleanup(window.close)
        center = next(p for p in placed if p.is_center)
        window.set_placements([replace(p, content_px=128) if p.is_center else p
                               for p in placed])
        center = next(p for p in window._placements if p.is_center)
        icon, _label = window._content_rects(center)
        self.assertEqual(icon.width(), 128)

    def test_sector_icon_clipped_to_sector_on_render(self) -> None:
        """图标放大到 128 后超出扇形的部分必须被裁掉（画面里不出现越界红块）。"""
        window, placed = _ring_window()
        self.addCleanup(window.close)
        window.set_placements([replace(p, content_px=128) for p in placed])
        image = _render(window)
        # 红色像素必须落在某个单元的裁剪形状内（扇形 / 中心圆）
        clips = [window._content_clip_path(p) for p in window._placements]
        checked = 0
        for y in range(0, image.height(), 7):
            for x in range(0, image.width(), 7):
                color = QColor(image.pixelColor(x, y))
                if not (color.red() > 200 and color.green() < 60 and color.blue() < 60):
                    continue
                point = QPoint(x, y)
                checked += 1
                # 抗锯齿边缘允许 2px 误差
                inside = any(
                    path.contains(point + QPoint(dx, dy))
                    for path in clips
                    for dx, dy in ((0, 0), (2, 0), (-2, 0), (0, 2), (0, -2))
                )
                self.assertTrue(inside, f"红色图标像素 ({x},{y}) 画到了单元之外")
        self.assertGreater(checked, 10, "应当能采样到图标像素")


class RingBorderHitToleranceTests(unittest.TestCase):
    """用户反馈"Ctrl + 悬停边框缩放很难点中"：边框感应带必须够宽。"""

    def _sector(self, window):
        return next(p for p in window._placements if p.shape == "ring_sector")

    def test_edge_band_counts_as_border_even_with_big_icon(self) -> None:
        window, placed = _ring_window()
        self.addCleanup(window.close)
        window.set_placements([replace(p, content_px=128) for p in placed])
        window.set_draggable(True)
        sector = self._sector(window)
        center = window._shape_center(sector)
        inner, outer = window._sector_radii(sector)
        for radius in (outer - 4, inner + 4):
            point = QPoint(
                int(center.x() + radius * math.cos(sector.angle)),
                int(center.y() + radius * math.sin(sector.angle)),
            )
            self.assertTrue(window._border_hit(sector, point),
                            f"贴边 r={radius} 应算边框（图标 128 也一样）")

    def test_border_extends_inside_the_icon(self) -> None:
        window, placed = _ring_window()
        self.addCleanup(window.close)
        window.set_draggable(True)
        sector = self._sector(window)
        icon, _label = window._content_rects(sector)
        point = QPoint(icon.left() + 5, icon.center().y())
        self.assertTrue(window._border_hit(sector, point),
                        "图标边缘内侧 5px 仍应算边框，方便按住 Ctrl 缩放整环")

    def test_icon_center_is_still_not_border(self) -> None:
        window, placed = _ring_window()
        self.addCleanup(window.close)
        window.set_draggable(True)
        sector = self._sector(window)
        icon, _label = window._content_rects(sector)
        self.assertFalse(window._border_hit(sector, icon.center()),
                         "压在图标正中仍是移动图标，不能变成整环缩放")


class IconOpacityTests(unittest.TestCase):
    def test_config_roundtrip_and_apply_all(self) -> None:
        cfg = _config(slots=[_slot(0, "cat_a"), _slot(1, "cat_b")])
        first = cfg.slots[0].cat_id
        second = cfg.slots[1].cat_id
        self.assertEqual(cfg.icon_opacity(first), 100)
        cfg.set_icon_opacity(first, 40)
        self.assertEqual(cfg.icon_opacity(first), 40)
        self.assertEqual(cfg.icon_opacity(second), 100)
        data = cfg.to_dict()
        slot = next(s for s in data["slots"] if s["cat_id"] == first)
        self.assertEqual(slot["icon_opacity"], 40)
        restored = DesktopIconsConfig.from_dict(data)
        self.assertEqual(restored.icon_opacity(first), 40)
        cfg.set_icon_opacity(first, 30, apply_all=True)
        self.assertTrue(all(cfg.icon_opacity(s.cat_id) == 30 for s in cfg.slots if s.cat_id))

    def test_icon_window_draws_semi_transparent(self) -> None:
        cat = type("Cat", (), {"id": "cat_op", "label": "测试", "dir": "", "image": ""})()
        window = IconWindow(cat, RedCache(), 64)
        window.resize(76, 98)
        window.show()
        self.addCleanup(window.close)
        QApplication.processEvents()
        opaque = _render(window)
        self.assertTrue(_red_alphas(opaque), "基准渲染应能画出图标像素")
        window.set_icon_opacity(40)
        QApplication.processEvents()
        alphas = _red_alphas(_render(window))
        self.assertTrue(alphas, "应能画出图标像素")
        self.assertLess(max(alphas), 200, "透明度 40 时图标像素不该是不透明的")

    def test_ring_window_draws_semi_transparent(self) -> None:
        window, placed = _ring_window()
        window.show()
        self.addCleanup(window.close)
        QApplication.processEvents()
        window.set_icon_opacities({p.cat_id: 70 for p in window._placements})
        QApplication.processEvents()
        alphas = _red_alphas(_render(window))
        self.assertTrue(alphas)
        self.assertLess(max(alphas), 250)


if __name__ == "__main__":
    unittest.main()
