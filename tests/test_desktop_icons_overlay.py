"""DesktopIconOverlay 生命周期 / 连接幂等 / 可恢复性守卫测试（离屏 Qt）。"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt  # noqa: E402
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import MODE_COLUMN, MODE_RING, MODE_ROW  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.overlay import DesktopIconOverlay  # noqa: E402


@dataclass
class Cat:
    id: str
    label: str
    dir: str = ""


class FakeCache:
    def category_pixmap(self, cat, px: int) -> QPixmap:
        pm = QPixmap(px, px)
        pm.fill(Qt.GlobalColor.gray)
        return pm

    def default_icon(self, px: int) -> QPixmap:
        pm = QPixmap(px, px)
        pm.fill(Qt.GlobalColor.gray)
        return pm


class StubController(QObject):
    def __init__(self, categories: list[Cat]) -> None:
        super().__init__()
        self.cfg = type("Cfg", (), {"categories": categories})()


class OverlayGuardsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _overlay(self, slots: list[IconSlot], cats: list[Cat]) -> DesktopIconOverlay:
        ctrl = StubController(cats)
        cfg = DesktopIconsConfig()
        cfg.slots = slots
        overlay = DesktopIconOverlay(ctrl, cfg, FakeCache(), ctrl)
        overlay._categories = cats  # 正常由 start() 从 controller.cfg 注入
        self.addCleanup(overlay.stop)
        return overlay

    def test_app_screen_signals_connect_only_once(self) -> None:
        overlay = self._overlay([], [])
        overlay._connect_screen_signals()
        overlay._connect_screen_signals()
        overlay._connect_screen_signals()
        self.assertTrue(overlay._app_signals_connected, "应用级屏幕信号应已连接")
        overlay._disconnect_screen_signals()
        self.assertFalse(overlay._app_signals_connected)
        overlay._connect_screen_signals()
        self.assertTrue(overlay._app_signals_connected, "断开后应能重新连接")

    def test_geometry_change_reconnect_is_idempotent(self) -> None:
        overlay = self._overlay([IconSlot(0, "cat_a", 48, 48)], [Cat("cat_a", "分类A")])
        overlay._connect_screen_signals()
        overlay.on_geometry_change()
        overlay._apply_after_geometry()
        self.assertTrue(overlay._app_signals_connected)
        self.assertEqual(overlay._connected_screens,
                         {overlay._screen_key(s) for s in overlay._screens()})

    def test_stop_without_connect_has_no_disconnect_warning(self) -> None:
        """从未 connect 就 stop：不得对屏幕信号做无效 disconnect（无 RuntimeWarning）。"""
        ctrl = StubController([])
        overlay = DesktopIconOverlay(ctrl, DesktopIconsConfig(), FakeCache(), ctrl)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            overlay.stop()
        self.assertNotIn("Failed to disconnect", stderr.getvalue())
        self.assertFalse(overlay._app_signals_connected)
        self.assertEqual(overlay._connected_screens, set())

    def test_group_layout_drag_is_enabled_unless_locked(self) -> None:
        cats = [Cat("cat_a", "分类A"), Cat("cat_b", "分类B")]
        slots = [
            IconSlot(index=0, cat_id="cat_a", x=48, y=48, has_pos=True),
            IconSlot(index=1, cat_id="cat_b", x=148, y=48, has_pos=True),
        ]
        overlay = self._overlay(slots, cats)
        overlay.config.mode = MODE_ROW
        overlay.apply_layout()
        self.assertTrue(overlay.windows["cat_a"]._draggable)
        overlay.set_layout_locked(True)
        self.assertFalse(overlay.windows["cat_a"]._draggable)
        overlay.set_layout_locked(False)
        self.assertTrue(overlay.windows["cat_a"]._draggable)

    def test_drag_in_row_mode_persists_offset_and_replays(self) -> None:
        cats = [Cat("cat_a", "分类A"), Cat("cat_b", "分类B")]
        slots = [
            IconSlot(index=0, cat_id="cat_a", x=48, y=48, has_pos=True),
            IconSlot(index=1, cat_id="cat_b", x=148, y=48, has_pos=True),
        ]
        overlay = self._overlay(slots, cats)
        overlay.config.mode = MODE_ROW
        overlay.apply_layout()
        base = overlay._base_placements["cat_a"]
        overlay._on_drag_finished("cat_a", base.x + 30, base.y + 12)
        self.assertTrue(slots[0].has_offset)
        self.assertEqual((slots[0].offset_x, slots[0].offset_y), (30, 12))
        self.assertEqual(
            (overlay._placements["cat_a"].x, overlay._placements["cat_a"].y),
            (base.x + 30, base.y + 12),
        )

    def test_hide_icon_rejects_last_visible(self) -> None:
        cats = [Cat("cat_a", "分类A"), Cat("cat_b", "分类B")]
        slots = [
            IconSlot(index=0, cat_id="cat_a", x=48, y=48, has_pos=True),
            IconSlot(index=1, cat_id="cat_b", x=148, y=48, hidden=True, has_pos=True),
        ]
        overlay = self._overlay(slots, cats)
        overlay.hide_icon("cat_a")
        self.assertFalse(overlay.config.slots[0].hidden, "最后一个可见图标不得被隐藏")

        overlay.config.slots[1].hidden = False
        overlay.hide_icon("cat_b")
        self.assertTrue(overlay.config.slots[1].hidden, "有多个可见图标时允许隐藏")
        self.assertFalse(overlay.config.slots[0].hidden)

    def test_set_mode_resets_icon_sizes_and_borders(self) -> None:
        """三种内置布局互切：单图标尺寸 / 边框尺寸 / 旋转一律回到默认且彼此一致。"""
        cats = [Cat("cat_a", "分类A"), Cat("cat_b", "分类B"), Cat("cat_c", "分类C")]
        slots = [
            IconSlot(index=0, cat_id="cat_a", x=48, y=48, size_px=128, rotation=51.5, has_pos=True),
            IconSlot(index=1, cat_id="cat_b", x=148, y=48, size_px=96, has_pos=True),
            IconSlot(index=2, cat_id="cat_c", x=248, y=48, size_px=105, has_pos=True),
        ]
        overlay = self._overlay(slots, cats)
        overlay.config.mode = MODE_ROW
        overlay.apply_layout()
        for mode in (MODE_COLUMN, MODE_RING, MODE_ROW):
            overlay.set_mode(mode)
            self.assertTrue(
                all(slot.size_px == 0 for slot in slots),
                f"切到 {mode} 后槽位个性化尺寸应清零",
            )
            self.assertTrue(
                all(slot.rotation == 0.0 for slot in slots),
                f"切到 {mode} 后槽位旋转角度应清零（带着角度切布局整组会不一致）",
            )
            placed = [p for p in overlay._placements.values() if not p.is_center]
            self.assertTrue(placed)
            self.assertEqual(
                len({p.size_px for p in placed}), 1,
                f"切到 {mode} 后所有图标尺寸必须一致",
            )
            self.assertEqual(placed[0].size_px, overlay.config.icon_px)
            self.assertEqual(
                len({(p.w, p.h) for p in placed}), 1,
                f"切到 {mode} 后图标窗口 / 边框尺寸必须一致",
            )
            self.assertTrue(
                all(p.rotation == 0.0 for p in placed),
                f"切到 {mode} 后落位的旋转角度应全部为 0",
            )

    def test_lock_keeps_dragged_positions(self) -> None:
        """打开"锁定布局"只冻结拖动与缩放，不得把图标送回基准位置。"""
        cats = [Cat("cat_a", "分类A"), Cat("cat_b", "分类B")]
        slots = [
            IconSlot(index=0, cat_id="cat_a", x=48, y=48, has_pos=True),
            IconSlot(index=1, cat_id="cat_b", x=148, y=48, has_pos=True),
        ]
        overlay = self._overlay(slots, cats)
        overlay.config.mode = MODE_ROW
        overlay.apply_layout()
        base = overlay._base_placements["cat_a"]
        overlay._on_drag_finished("cat_a", base.x + 30, base.y + 12)
        before = {cid: (p.x, p.y) for cid, p in overlay._placements.items()}
        overlay.set_layout_locked(True)
        after = {cid: (p.x, p.y) for cid, p in overlay._placements.items()}
        self.assertEqual(after, before, "锁定后图标位置必须保持不变")
        self.assertFalse(overlay.windows["cat_a"]._draggable, "锁定后仍应禁止拖动")


if __name__ == "__main__":
    unittest.main(verbosity=2)
