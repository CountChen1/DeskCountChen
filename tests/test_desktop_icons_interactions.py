"""桌面图标层新增交互回归：单图标缩放 / Ctrl 旋转 / 圆环换位 / 菜单外部点击关闭。"""

from __future__ import annotations

import os
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import MODE_RING, MODE_ROW  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.icon_window import IconWindow, ROTATION_HINT  # noqa: E402
from app.desktop_icons.layout import LayoutEngine, icon_size  # noqa: E402
from app.desktop_icons.menu_dismiss import MenuDismissWatcher  # noqa: E402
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


class FakeEv:
    """duck-typed 鼠标事件，躲开 PySide6 各版本 QMouseEvent 构造差异。"""

    @staticmethod
    def _point(value) -> QPointF:
        if isinstance(value, QPointF):
            return value
        if isinstance(value, QPoint):
            return QPointF(value)
        return QPointF(value[0], value[1])

    def __init__(self, local, glob, button=Qt.MouseButton.LeftButton,
                 modifiers=Qt.KeyboardModifier.NoModifier) -> None:
        self._local = self._point(local)
        self._global = self._point(glob)
        self._button = button
        self._mods = modifiers

    def button(self):
        return self._button

    def position(self):
        return self._local

    def globalPosition(self):
        return self._global

    def modifiers(self):
        return self._mods

    def accept(self):
        pass

    def ignore(self):
        pass


class PersonalStyleTests(unittest.TestCase):
    """单图标尺寸 / 角度配置的持久化与布局透传。"""

    def test_slot_style_roundtrip_and_clamp(self) -> None:
        cfg = DesktopIconsConfig()
        cfg.slots = [IconSlot(0, "cat_a")]
        cfg.set_icon_style("cat_a", size_px=96, rotation=405.0)
        self.assertEqual(cfg.slots[0].size_px, 96)
        self.assertEqual(cfg.slots[0].rotation, 45.0)
        cfg.set_icon_style("cat_a", size_px=999, rotation=-90.0)
        self.assertEqual(cfg.slots[0].size_px, 0, "非法尺寸回退全局")
        self.assertEqual(cfg.slots[0].rotation, 270.0)
        raw = cfg.to_dict()
        reloaded = DesktopIconsConfig.from_dict(raw)
        self.assertEqual(reloaded.slots[0].size_px, 0)
        self.assertEqual(reloaded.slots[0].rotation, 270.0)

    def test_row_layout_uses_per_slot_size(self) -> None:
        cats = [Cat("cat_a", "A"), Cat("cat_b", "B")]
        cfg = DesktopIconsConfig(mode=MODE_ROW)
        cfg.slots = [IconSlot(0, "cat_a"), IconSlot(1, "cat_b")]
        cfg.set_icon_style("cat_a", size_px=96)
        placed = {p.cat_id: p for p in LayoutEngine.compute(cfg, cats, [FakeScreen()])}
        self.assertEqual((placed["cat_a"].w, placed["cat_a"].h), icon_size(96))
        self.assertEqual((placed["cat_b"].w, placed["cat_b"].h), icon_size(64))
        self.assertEqual(placed["cat_a"].size_px, 96)
        self.assertEqual(placed["cat_a"].rotation, 0.0)

    def test_swap_categories_moves_style_with_category(self) -> None:
        cfg = DesktopIconsConfig(mode=MODE_RING)
        cfg.slots = [IconSlot(0, "cat_a"), IconSlot(1, "cat_b")]
        cfg.set_icon_style("cat_a", size_px=96, rotation=30.0)
        self.assertTrue(cfg.swap_categories("cat_a", "cat_b"))
        self.assertEqual(cfg.slots[0].cat_id, "cat_b")
        self.assertEqual(cfg.slots[1].cat_id, "cat_a")
        self.assertEqual(cfg.slots[1].size_px, 96)
        self.assertEqual(cfg.slots[1].rotation, 30.0)
        self.assertFalse(cfg.swap_categories("cat_a", "missing"))

    def test_ring_center_defaults_and_follows_swap(self) -> None:
        cats = [Cat("cat_a", "A"), Cat("cat_b", "B"), Cat("cat_c", "C")]
        cfg = DesktopIconsConfig(mode=MODE_RING)
        cfg.slots = [IconSlot(i, c.id) for i, c in enumerate(cats)]
        self.assertEqual(cfg.ensure_ring_center(cats), "cat_a")
        # 中心拖到 cat_b：cat_b 接管中心，cat_a 落到 cat_b 的槽位（变扇形）。
        cfg.swap_categories("cat_a", "cat_b")
        cfg.set_ring_center("cat_b")
        placed = {p.cat_id: p for p in LayoutEngine.compute(cfg, cats, [FakeScreen()])}
        self.assertTrue(placed["cat_b"].is_center)
        self.assertFalse(placed["cat_a"].is_center)
        self.assertEqual(placed["cat_a"].shape, "ring_sector")


class IconInteractionTests(unittest.TestCase):
    """边框缩放箭头 + 提示 + Ctrl 旋转。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _window(self):
        window = IconWindow(Cat("cat_a", "分类A"), FakeCache(), 64)
        window.set_placement(100, 100, *icon_size(64))
        self.addCleanup(window.close)
        return window

    def test_hover_near_border_shows_resize_cursor(self) -> None:
        window = self._window()
        w, h = window.width(), window.height()
        window.mouseMoveEvent(FakeEv((w - 2, h - 2), (100 + w - 2, 100 + h - 2)))
        self.assertEqual(window.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)
        window.mouseMoveEvent(FakeEv((w // 2, h // 2), (100 + w // 2, 100 + h // 2)))
        self.assertEqual(window.cursor().shape(), Qt.CursorShape.ArrowCursor)

    def test_resize_emits_hint_and_new_size(self) -> None:
        window = self._window()
        window.set_draggable(True)
        hints, sizes = [], []
        window.operation_hint.connect(lambda text, pos: hints.append(text))
        window.resize_finished.connect(lambda cat, px: sizes.append(px))
        w, h = window.width(), window.height()
        start = QPoint(100 + w - 2, 100 + h - 2)
        window.mousePressEvent(FakeEv((w - 2, h - 2), start))
        self.assertEqual(hints, [ROTATION_HINT], "缩放一开始就要提示 Ctrl 旋转")
        window.mouseMoveEvent(FakeEv((w - 2, h - 2), start + QPoint(20, 20)))
        window.mouseReleaseEvent(FakeEv((w - 2, h - 2), start + QPoint(20, 20)))
        self.assertEqual(len(sizes), 1)
        self.assertGreater(sizes[0], 64)
        self.assertEqual(hints[-1], "")

    def test_ctrl_drag_rotates_icon(self) -> None:
        window = self._window()
        window.set_draggable(True)
        angles = []
        window.rotate_finished.connect(lambda cat, angle: angles.append(angle))
        w, h = window.width(), window.height()
        center = QPoint(100 + w // 2, 100 + h // 2)
        window.mousePressEvent(FakeEv((w // 2, h // 2), center,
                                      modifiers=Qt.KeyboardModifier.ControlModifier))
        window.mouseMoveEvent(FakeEv((w // 2, h // 2), center + QPoint(0, -40)))
        window.mouseReleaseEvent(FakeEv((w // 2, h // 2), center + QPoint(0, -40)))
        self.assertEqual(len(angles), 1)
        self.assertNotAlmostEqual(angles[0], 0.0, places=1)

    def test_locked_layout_disables_resize_and_rotate(self) -> None:
        window = self._window()  # _draggable=False 表示“锁定布局”
        hints, sizes, angles = [], [], []
        window.operation_hint.connect(lambda text, pos: hints.append(text))
        window.resize_finished.connect(lambda cat, px: sizes.append(px))
        window.rotate_finished.connect(lambda cat, angle: angles.append(angle))
        w, h = window.width(), window.height()
        center = QPoint(100 + w // 2, 100 + h // 2)
        window.mousePressEvent(FakeEv((w - 2, h - 2), QPoint(100 + w - 2, 100 + h - 2)))
        window.mouseMoveEvent(FakeEv((w - 2, h - 2), QPoint(100 + w + 20, 100 + h + 20)))
        window.mouseReleaseEvent(FakeEv((w - 2, h - 2), QPoint(100 + w + 20, 100 + h + 20)))
        window.mousePressEvent(FakeEv((w // 2, h // 2), center,
                                      modifiers=Qt.KeyboardModifier.ControlModifier))
        window.mouseReleaseEvent(FakeEv((w // 2, h // 2), center))
        self.assertEqual(hints, [])
        self.assertEqual(sizes, [])
        self.assertEqual(angles, [])

    def test_normal_drag_still_emits_drag_finished(self) -> None:
        window = self._window()
        window.set_draggable(True)
        drops = []
        window.drag_finished.connect(lambda cat, x, y: drops.append((x, y)))
        w, h = window.width(), window.height()
        center = QPoint(100 + w // 2, 100 + h // 2)
        window.mousePressEvent(FakeEv((w // 2, h // 2), center))
        window.mouseMoveEvent(FakeEv((w // 2, h // 2), center + QPoint(40, 0)))
        window.mouseReleaseEvent(FakeEv((w // 2, h // 2), center + QPoint(40, 0)))
        self.assertEqual(len(drops), 1)
        self.assertEqual(drops[0][0], 140)


class RingInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)
        cls.cats = [Cat("cat_a", "A"), Cat("cat_b", "B"), Cat("cat_c", "C")]

    def _window(self):
        cfg = DesktopIconsConfig(mode=MODE_RING)
        cfg.slots = [IconSlot(i, c.id) for i, c in enumerate(self.cats)]
        placements = LayoutEngine.compute(cfg, self.cats, [FakeScreen()])
        window = RingWindow(self.cats, FakeCache(), 64)
        window.set_placements(placements)
        self.addCleanup(window.close)
        return window

    def test_drop_on_another_icon_emits_swap_target(self) -> None:
        window = self._window()
        window.set_draggable(True)
        drops = []
        window.ring_drop.connect(lambda cat, target, pos: drops.append((cat, target)))
        sector = [p for p in window._placements if p.shape == "ring_sector"]
        src, dst = sector[0], sector[1]
        src_rect, _ = window._content_rects(src)
        dst_rect, _ = window._content_rects(dst)
        start = window._origin + src_rect.center()
        end = window._origin + dst_rect.center()
        window.mousePressEvent(FakeEv(src_rect.center(), start))
        window.mouseMoveEvent(FakeEv(src_rect.center(), end))
        window.mouseReleaseEvent(FakeEv(dst_rect.center(), end))
        self.assertEqual(drops, [(src.cat_id, dst.cat_id)])

    def test_drop_on_empty_area_cancels_without_offset(self) -> None:
        window = self._window()
        window.set_draggable(True)
        drops = []
        window.ring_drop.connect(lambda cat, target, pos: drops.append((cat, target)))
        sector = next(p for p in window._placements if p.shape == "ring_sector")
        rect, _ = window._content_rects(sector)
        start = window._origin + rect.center()
        window.mousePressEvent(FakeEv(rect.center(), start))
        window.mouseMoveEvent(FakeEv(rect.center(), start + QPoint(400, 400)))
        window.mouseReleaseEvent(FakeEv(rect.center(), start + QPoint(400, 400)))
        self.assertEqual(drops, [(sector.cat_id, None)])


class OverlayRingDropTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)
        cls.cats = [Cat("cat_a", "A"), Cat("cat_b", "B"), Cat("cat_c", "C")]

    def _overlay(self):
        cfg = DesktopIconsConfig(mode=MODE_RING)
        cfg.slots = [IconSlot(i, c.id) for i, c in enumerate(self.cats)]
        cfg.ensure_ring_center(self.cats)
        ctrl = type("Ctrl", (), {"cfg": type("Cfg", (), {"categories": self.cats})()})()
        overlay = DesktopIconOverlay(ctrl, cfg, FakeCache())
        overlay._categories = self.cats
        overlay._embedded = False
        self.addCleanup(overlay.stop)
        overlay.apply_layout()
        return overlay

    def test_center_dropped_on_empty_area_becomes_sector(self) -> None:
        overlay = self._overlay()
        old_center = overlay.config.ring_center.cat_id
        # 落点取第一个扇形的全局中心，确保能算出最近扇形
        sector = next(p for p in overlay._placements.values() if p.shape == "ring_sector")
        pos = QPoint(sector.x + sector.w // 2, sector.y + sector.h // 2)
        overlay._on_ring_drop(old_center, None, pos)
        new_center = overlay.config.ring_center.cat_id
        self.assertNotEqual(new_center, old_center)
        placed = {p.cat_id: p for p in overlay._placements.values()}
        self.assertTrue(placed[new_center].is_center)
        self.assertEqual(placed[old_center].shape, "ring_sector")

    def test_sector_dropped_on_empty_area_cancels(self) -> None:
        overlay = self._overlay()
        center = overlay.config.ring_center.cat_id
        sector = next(c for c in ("cat_a", "cat_b", "cat_c") if c != center)
        overlay._on_ring_drop(sector, None, QPoint(1500, 100))
        self.assertEqual(overlay.config.ring_center.cat_id, center)
        self.assertEqual([s.cat_id for s in overlay.config.slots], ["cat_a", "cat_b", "cat_c"])


class FakeMenu:
    def __init__(self, rect: QRect) -> None:
        self._rect = rect

    def isVisible(self) -> bool:
        return True

    def geometry(self) -> QRect:
        return self._rect


class FakeSource:
    def __init__(self, down: bool, pressed_since: bool, pos: QPoint) -> None:
        self.down = down
        self.pressed_since = pressed_since
        self.pos = pos

    def left_button_state(self):
        return self.down, self.pressed_since

    def cursor_pos(self):
        return self.pos


class MenuDismissTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _watcher(self, source):
        watcher = MenuDismissWatcher(lambda: [FakeMenu(QRect(100, 100, 200, 100))], source)
        watcher.grace_ms = 0
        watcher._grace_until = 0.0
        watcher._prev_down = False
        self.addCleanup(watcher.stop)
        return watcher

    def test_outside_press_dismisses(self) -> None:
        watcher = self._watcher(FakeSource(True, True, QPoint(800, 800)))
        self.assertTrue(watcher.poll_once(now=10.0))

    def test_inside_press_keeps_menu_open(self) -> None:
        watcher = self._watcher(FakeSource(True, True, QPoint(200, 150)))
        self.assertFalse(watcher.poll_once(now=10.0))

    def test_grace_period_ignores_opening_click(self) -> None:
        watcher = self._watcher(FakeSource(True, True, QPoint(800, 800)))
        watcher._grace_until = 20.0
        self.assertFalse(watcher.poll_once(now=10.0))


class SyncRepaintTests(unittest.TestCase):
    """嵌入 WorkerW 的桌面子窗口：所有交互刷新必须是同步 repaint。

    ``update()`` 在这类窗口上异步重绘会被吞掉，正是"配置已保存但画面不变 /
    拖动后图标消失"的统一根因。用 Paint 事件计数验证同步性。
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_icon_personal_style_repaints_immediately(self) -> None:
        from unittest.mock import patch

        window = IconWindow(Cat("cat_a", "分类A"), FakeCache(), 64)
        window.set_placement(100, 100, *icon_size(64))
        self.addCleanup(window.close)
        with patch.object(IconWindow, "repaint") as repaint, \
                patch.object(IconWindow, "update") as update:
            window.set_personal(96, 45.0)
            self.assertEqual(repaint.call_count, 1, "set_personal 必须同步重绘")
            self.assertEqual(update.call_count, 0, "不能依赖异步 update")
        self.assertEqual(window._px, 96)
        self.assertAlmostEqual(window._rotation, 45.0)

    def test_icon_resize_preview_repaints_immediately(self) -> None:
        from unittest.mock import patch

        window = IconWindow(Cat("cat_a", "分类A"), FakeCache(), 64)
        window.set_placement(100, 100, *icon_size(64))
        window.set_draggable(True)
        self.addCleanup(window.close)
        w, h = window.width(), window.height()
        start = QPoint(100 + w - 2, 100 + h - 2)
        window.mousePressEvent(FakeEv((w - 2, h - 2), start))
        with patch.object(IconWindow, "repaint") as repaint, \
                patch.object(IconWindow, "update") as update:
            window.mouseMoveEvent(FakeEv((w - 2, h - 2), start + QPoint(24, 24)))
            self.assertGreaterEqual(repaint.call_count, 1, "缩放预览必须同步重绘")
            self.assertEqual(update.call_count, 0)
        window.mouseReleaseEvent(FakeEv((w - 2, h - 2), start + QPoint(24, 24)))

    def test_ring_styles_repaint_immediately(self) -> None:
        from unittest.mock import patch

        cfg = DesktopIconsConfig(mode=MODE_RING)
        cats = [Cat("cat_a", "A"), Cat("cat_b", "B"), Cat("cat_c", "C")]
        cfg.slots = [IconSlot(i, c.id) for i, c in enumerate(cats)]
        window = RingWindow(cats, FakeCache(), 64)
        window.set_placements(LayoutEngine.compute(cfg, cats, [FakeScreen()]))
        self.addCleanup(window.close)
        with patch.object(RingWindow, "repaint") as repaint, \
                patch.object(RingWindow, "update") as update:
            window.set_styles({"cat_a": (96, 30.0)})
            self.assertEqual(repaint.call_count, 1, "set_styles 必须同步重绘")
            self.assertEqual(update.call_count, 0)

    def test_ctrl_fallback_without_qt_modifiers(self) -> None:
        from unittest.mock import patch

        window = IconWindow(Cat("cat_a", "分类A"), FakeCache(), 64)
        window.set_placement(100, 100, *icon_size(64))
        window.set_draggable(True)
        self.addCleanup(window.close)
        angles = []
        window.rotate_finished.connect(lambda cat, angle: angles.append(angle))
        center = QPoint(100 + 38, 100 + 49)
        # Qt modifiers 为空，只有 Win32 GetAsyncKeyState 兜底能识别 Ctrl。
        with patch("app.desktop_icons.icon_window.control_key_down", return_value=True):
            window.mousePressEvent(FakeEv((38, 49), center))
            window.mouseMoveEvent(FakeEv((38, 49), center + QPoint(0, -40)))
            window.mouseReleaseEvent(FakeEv((38, 49), center + QPoint(0, -40)))
        self.assertEqual(len(angles), 1)
        self.assertNotAlmostEqual(angles[0], 0.0, places=1)


class RingMaskInteractionTests(unittest.TestCase):
    """交互期间必须解除 mask，否则拖动中的图标被窗口级 region 裁掉而"消失"。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)
        cls.cats = [Cat("cat_a", "A"), Cat("cat_b", "B"), Cat("cat_c", "C")]

    def _window(self):
        cfg = DesktopIconsConfig(mode=MODE_RING)
        cfg.slots = [IconSlot(i, c.id) for i, c in enumerate(self.cats)]
        window = RingWindow(self.cats, FakeCache(), 64)
        window.set_placements(LayoutEngine.compute(cfg, self.cats, [FakeScreen()]))
        self.addCleanup(window.close)
        return window

    def test_mask_disabled_during_interaction_and_restored_on_release(self) -> None:
        window = self._window()
        window.set_draggable(True)
        self.assertFalse(window._mask_disabled)
        self.assertFalse(window.mask().isEmpty(), "静止时必须有扇形 mask 保证点击穿透")
        sector = next(p for p in window._placements if p.shape == "ring_sector")
        rect, _ = window._content_rects(sector)
        start = window._origin + rect.center()
        window.mousePressEvent(FakeEv(rect.center(), start))
        self.assertTrue(window._mask_disabled)
        self.assertTrue(window.mask().isEmpty(), "交互中必须解除 mask，图标才不会被裁")
        window.mouseMoveEvent(FakeEv(rect.center(), start + QPoint(40, 40)))
        self.assertTrue(window._mask_disabled)
        window.mouseReleaseEvent(FakeEv(rect.center(), start + QPoint(40, 40)))
        self.assertFalse(window._mask_disabled)
        self.assertFalse(window.mask().isEmpty(), "释放后恢复扇形间隙穿透")

    def test_cancelled_drag_restores_mask_and_paints(self) -> None:
        from unittest.mock import patch

        window = self._window()
        window.set_draggable(True)
        sector = next(p for p in window._placements if p.shape == "ring_sector")
        rect, _ = window._content_rects(sector)
        start = window._origin + rect.center()
        window.mousePressEvent(FakeEv(rect.center(), start))
        window.mouseMoveEvent(FakeEv(rect.center(), start + QPoint(400, 400)))
        # 落点空白 → overlay 不重排，窗口必须自己恢复并同步重绘
        with patch.object(RingWindow, "repaint") as repaint:
            window.mouseReleaseEvent(FakeEv(rect.center(), start + QPoint(400, 400)))
            self.assertGreaterEqual(repaint.call_count, 1,
                                    "取消拖动后必须同步重绘，图标不能消失")
        self.assertFalse(window._mask_disabled)
        self.assertFalse(window.mask().isEmpty())

    def test_set_placements_restores_mask(self) -> None:
        window = self._window()
        window._set_mask_enabled(False)
        self.assertTrue(window._mask_disabled)
        cfg = DesktopIconsConfig(mode=MODE_RING)
        cfg.slots = [IconSlot(i, c.id) for i, c in enumerate(self.cats)]
        window.set_placements(LayoutEngine.compute(cfg, self.cats, [FakeScreen()]))
        self.assertFalse(window._mask_disabled)
        self.assertFalse(window.mask().isEmpty())


if __name__ == "__main__":
    unittest.main(verbosity=2)
