"""圆环单宿主窗口回归：所有扇形同窗、完整图标、背景即时生效、命中与拖动。"""

from __future__ import annotations

import math
import os
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect  # noqa: E402
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import MODE_RING  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.layout import LayoutEngine  # noqa: E402
from app.desktop_icons.overlay import DesktopIconOverlay  # noqa: E402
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


class RingWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)
        cls.cats = [Cat(f"cat_{i}", f"分类{i}") for i in range(8)]
        cls.cfg = DesktopIconsConfig(mode=MODE_RING)
        cls.cfg.slots = [IconSlot(i, c.id) for i, c in enumerate(cls.cats)]
        cls.placements = LayoutEngine.compute(cls.cfg, cls.cats, [FakeScreen()])

    def _window(self) -> RingWindow:
        window = RingWindow(self.cats, FakeCache(), 64)
        window.set_placements(self.placements)
        self.addCleanup(window.close)
        return window

    def test_all_eight_sectors_share_one_window(self) -> None:
        window = self._window()
        window.show()
        self.app.processEvents()
        self.assertEqual(len(window._placements), 8)
        self.assertEqual(len(window._paths), 8)
        self.assertFalse(window.mask().isEmpty())
        self.assertFalse(window.grab().isNull())

    def test_each_icon_hit_area_matches_its_sector(self) -> None:
        window = self._window()
        for placed in self.placements:
            icon_rect, _ = window._content_rects(placed)
            center = icon_rect.center()
            self.assertEqual(window._hit(center), placed.cat_id)

    def test_glass_background_repaints_and_transparent_removes_fill(self) -> None:
        window = self._window()
        placed = self.placements[0]
        mid_r = placed.inner_radius + (placed.outer_radius - placed.inner_radius) * 0.12
        local = QPoint(
            int(placed.shape_cx + placed.x - window._origin.x() + mid_r * math.cos(placed.angle)),
            int(placed.shape_cy + placed.y - window._origin.y() + mid_r * math.sin(placed.angle)),
        )
        window.set_background("glass", "#FF0000", 80)
        window.show()
        self.app.processEvents()
        image = window.grab().toImage()
        red = image.pixelColor(local)
        self.assertGreater(red.alpha(), 0, "玻璃背景必须实际绘制")
        self.assertGreater(red.red(), red.green())

        window.set_background("transparent", "#FF0000", 80)
        self.app.processEvents()
        image = window.grab().toImage()
        self.assertEqual(image.pixelColor(local).alpha(), 0, "透明背景必须清除填充")

    def test_overlay_ring_uses_single_host_not_overlapping_icon_windows(self) -> None:
        ctrl = type("Ctrl", (), {"cfg": type("Cfg", (), {"categories": self.cats})()})()
        overlay = DesktopIconOverlay(ctrl, self.cfg, FakeCache())
        overlay._categories = self.cats
        overlay._embedded = False
        self.addCleanup(overlay.stop)
        overlay.apply_layout()
        self.assertIsNotNone(overlay._ring_window)
        self.assertEqual(overlay.windows, {})
        self.assertEqual(len(overlay._placements), 8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
