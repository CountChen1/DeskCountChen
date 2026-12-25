"""桌面图标外观测试：环形扇形、中心圆形、mask 与背景透明度。"""

from __future__ import annotations

import math
import os
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons.icon_window import IconWindow  # noqa: E402


@dataclass
class Cat:
    id: str
    label: str


class FakeCache:
    def category_pixmap(self, cat, px: int) -> QPixmap:
        pm = QPixmap(px, px)
        pm.fill("#3366CC")
        return pm

    def default_icon(self, px: int) -> QPixmap:
        pm = QPixmap(px, px)
        pm.fill("#888888")
        return pm


class IconAppearanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _window(self) -> IconWindow:
        window = IconWindow(Cat("cat_a", "分类A"), FakeCache(), 64)
        window.set_placement(0, 0, 240, 240)
        self.addCleanup(window.close)
        return window

    def test_ring_sector_has_shape_mask_and_radial_content(self) -> None:
        window = self._window()
        window.configure_shape(
            "ring_sector",
            angle=0.0,
            span=math.pi / 2,
            inner_radius=40.0,
            outer_radius=100.0,
            shape_cx=120.0,
            shape_cy=120.0,
        )
        path = window._shape_path()
        self.assertFalse(path.isEmpty())
        self.assertFalse(window.mask().isEmpty())
        icon_rect, label_rect = window._content_rects()
        self.assertGreater(icon_rect.width(), 0)
        self.assertGreater(label_rect.width(), 0)
        self.assertTrue(window.rect().contains(icon_rect))
        self.assertTrue(window.rect().contains(label_rect))
        window.show()
        self.app.processEvents()
        self.assertFalse(window.grab().isNull())

    def test_center_icon_uses_circle_mask(self) -> None:
        window = self._window()
        window.configure_shape(
            "center",
            outer_radius=60.0,
            shape_cx=120.0,
            shape_cy=120.0,
        )
        self.assertFalse(window.mask().isEmpty())
        self.assertEqual(window._shape, "center")
        icon_rect, label_rect = window._content_rects()
        self.assertTrue(window.rect().contains(icon_rect))
        self.assertTrue(window.rect().contains(label_rect))

    def test_background_color_and_opacity_repaint_immediately(self) -> None:
        window = self._window()
        window.set_icon(QPixmap())
        window.set_background("glass", "#FF0000", 80)
        window.show()
        self.app.processEvents()
        red = window.grab().toImage().pixelColor(50, 10)
        self.assertGreater(red.alpha(), 0)
        self.assertGreater(red.red(), red.green())
        window.set_background("transparent", "#FF0000", 80)
        self.app.processEvents()
        # 全透明背景不再是真的 alpha=0：分层窗口按像素 alpha 判命中，alpha=0 会让
        # 鼠标在"图标与边框之间的空白"上直接落到桌面、收不到 Enter（悬停动效失灵）。
        # 所以留一层肉眼看不见的底（≤8/255），只为让整块边框都能被鼠标命中。
        faded = window.grab().toImage().pixelColor(50, 10).alpha()
        self.assertGreater(faded, 0)
        self.assertLessEqual(faded, 8)

    def test_transparent_background_forces_zero_opacity(self) -> None:
        window = self._window()
        window.set_background("transparent", "#112233", 80)
        self.assertEqual(window._background_style, "transparent")
        self.assertEqual(window._background_opacity, 0)
        window.set_background("glass", "#112233", 80)
        self.assertEqual(window._background_style, "glass")
        self.assertEqual(window._background_opacity, 80)
        self.assertEqual(window._background_color.name(), "#112233")


if __name__ == "__main__":
    unittest.main(verbosity=2)
