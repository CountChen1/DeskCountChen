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

    def test_swap_categories_keeps_size_at_position(self) -> None:
        """换位后尺寸留在位置：圆环里中心圆拖到扇形位不会把扇形撑成圆的尺寸。"""
        cfg = DesktopIconsConfig(mode=MODE_RING)
        cfg.slots = [IconSlot(0, "cat_a"), IconSlot(1, "cat_b")]
        cfg.set_icon_style("cat_a", size_px=96, rotation=30.0)
        self.assertTrue(cfg.swap_categories("cat_a", "cat_b"))
        self.assertEqual(cfg.slots[0].cat_id, "cat_b")
        self.assertEqual(cfg.slots[1].cat_id, "cat_a")
        self.assertEqual(cfg.slots[1].size_px, 0, "cat_a 的尺寸留在 0 号槽位")
        self.assertEqual(cfg.slots[0].size_px, 96, "1 号槽位原本的尺寸留在 1 号槽位")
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
        window.set_draggable(True)  # 未锁定：边框可缩放
        w, h = window.width(), window.height()
        window.mouseMoveEvent(FakeEv((w - 2, h - 2), (100 + w - 2, 100 + h - 2)))
        self.assertEqual(window.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)
        window.mouseMoveEvent(FakeEv((w // 2, h // 2), (100 + w // 2, 100 + h // 2)))
        self.assertEqual(window.cursor().shape(), Qt.CursorShape.ArrowCursor)

    def test_locked_layout_keeps_arrow_cursor_on_border(self) -> None:
        """锁定布局时缩放被禁用，边框上不应显示缩放箭头误导用户。"""
        window = self._window()  # _draggable=False 表示"锁定布局"
        w, h = window.width(), window.height()
        window.mouseMoveEvent(FakeEv((w - 2, h - 2), (100 + w - 2, 100 + h - 2)))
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
        self.assertEqual(len(hints), 1, "缩放一开始就要给出提示")
        self.assertIn(ROTATION_HINT, hints[0], "缩放提示必须包含 Ctrl 旋转指引")
        window.mouseMoveEvent(FakeEv((w - 2, h - 2), start + QPoint(20, 20)))
        self.assertIn(ROTATION_HINT, hints[-1], "缩放过程中持续提示")
        self.assertIn("84 px", hints[-1], "提示里要显示当前尺寸")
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
        # 落点取远离圆环的空白处（3 个分类时每个扇形很宽，近处落点会命中邻居）
        window.mousePressEvent(FakeEv(rect.center(), start))
        window.mouseMoveEvent(FakeEv(rect.center(), start + QPoint(2000, 2000)))
        window.mouseReleaseEvent(FakeEv(rect.center(), start + QPoint(2000, 2000)))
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


class WindowLikeResizeTests(unittest.TestCase):
    """像普通窗口一样缩放：左右边只改宽、上下边只改高、四角两者都改（不按比例）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _window(self, rotation: float = 0.0):
        window = IconWindow(Cat("cat_a", "分类A"), FakeCache(), 64)
        window.set_placement(100, 100, *icon_size(64))  # 外框 76×98，左上角 (100,100)
        window.set_personal(64, rotation)
        window.set_draggable(True)
        self.addCleanup(window.close)
        return window

    def _drag(self, window, local: QPoint, delta: QPoint):
        """按下 → 移动 → 松开；返回 ``(预览矩形, 图标区宽高)``。"""
        previews, sizes, hints = [], [], []
        window.set_geometry_callback(lambda cat, x, y, w, h: previews.append((x, y, w, h)))
        window.size_changed.connect(lambda cat, w, h: sizes.append((w, h)))
        window.operation_hint.connect(lambda text, pos: hints.append(text))
        start = QPoint(100, 100) + local
        window.mousePressEvent(FakeEv(local, start))
        window.mouseMoveEvent(FakeEv(local, start + delta))
        window.mouseReleaseEvent(FakeEv(local, start + delta))
        return previews[-1], sizes[-1], hints[-2]

    def test_right_edge_changes_width_only(self) -> None:
        window = self._window()
        preview, size, _ = self._drag(window, QPoint(74, 49), QPoint(20, 7))
        self.assertEqual(size, (84, 64), "拖右边框：只有宽度变，鼠标的纵向位移不生效")
        self.assertEqual(preview, (100, 100, 96, 98), "左边与上下都不动")

    def test_left_edge_changes_width_only_and_keeps_right_edge(self) -> None:
        window = self._window()
        preview, size, _ = self._drag(window, QPoint(2, 49), QPoint(-20, 0))
        self.assertEqual(size, (84, 64))
        self.assertEqual(preview, (80, 100, 96, 98), "向左长：右边不动")

    def test_top_edge_changes_height_only(self) -> None:
        window = self._window()
        preview, size, _ = self._drag(window, QPoint(38, 2), QPoint(9, -15))
        self.assertEqual(size, (64, 79), "拖上边框：只有高度变")
        self.assertEqual(preview, (100, 85, 76, 113), "向上长：下边不动")

    def test_bottom_edge_changes_height_only(self) -> None:
        window = self._window()
        preview, size, _ = self._drag(window, QPoint(38, 96), QPoint(0, 10))
        self.assertEqual(size, (64, 74))
        self.assertEqual(preview, (100, 100, 76, 108))

    def test_corner_changes_both_without_ratio(self) -> None:
        window = self._window()
        preview, size, hint = self._drag(window, QPoint(74, 2), QPoint(20, -10))
        self.assertEqual(size, (84, 74), "右上角：向右长 20、向上长 10，各算各的")
        self.assertEqual(preview, (100, 90, 96, 108))
        from app.desktop_icons.icon_window import resize_hint_text
        self.assertEqual(hint, resize_hint_text(84, 74))
        self.assertIn("84 × 74 px", hint, "宽高不同时提示显示 宽 × 高")

    def test_limits_stop_growth_and_shrink(self) -> None:
        window = self._window()
        _, size, _ = self._drag(window, QPoint(74, 49), QPoint(500, 0))
        self.assertEqual(size[0], 128, "图标区最大 128：到限后不再放大")
        preview, size, _ = self._drag(window, QPoint(74, 49), QPoint(-500, 0))
        self.assertEqual(size[0], 32, "图标区最小 32：到限后不再缩小")
        self.assertEqual(preview[0], 100, "拖右边框向左缩：左边不动")

    def test_resize_is_rotation_aware(self) -> None:
        """旋转过的图标：拖它在屏幕上的右边，宽度 / 高度的算法仍然成立。"""
        window = self._window(rotation=90.0)
        _, size, _ = self._drag(window, QPoint(74, 49), QPoint(20, 0))
        self.assertEqual(size[0], 64)
        self.assertGreater(size[1], 64, "旋转 90° 后，屏幕上的右边对应未旋转坐标系的另一条边")

    def test_icon_size_changes_content_only(self) -> None:
        """调"图标大小"：外框尺寸与图标区口径都不变，只换内容尺寸。"""
        window = self._window()
        self.assertEqual(window._image_area(), (64, 64))
        window.set_personal(64, 0.0, 64, pad_px=16, content_px=40)
        self.assertEqual((window.width(), window.height()), (76, 98), "外框不动（边距设置不参与几何）")
        self.assertEqual(window._image_area(), (64, 64), "图标区口径不动")
        self.assertEqual(window._content_px, 40, "内容尺寸 = 图标大小")

    def test_font_size_never_grows_the_frame(self) -> None:
        window = self._window()
        base_label = window._content_rects()[1].height()
        base_icon = window._content_rects()[0].height()
        window.set_personal(64, 0.0, 64, font_px=20)
        self.assertEqual(window._content_rects()[1].height(), base_label,
                         "字号变大不许把文字行撑高（超出部分裁剪）")
        self.assertEqual(window._content_rects()[0].height(), base_icon, "图标区也不动")
        self.assertEqual((window.width(), window.height()), (76, 98), "外框高度不动")

    def test_icon_is_always_centered_in_its_frame(self) -> None:
        """拖边框改尺寸时，图片必须一直在边框正中间（水平、垂直都居中）。"""
        window = self._window()
        for width, height in ((76, 98), (120, 140), (200, 180), (76, 120)):
            window.set_placement(100, 100, width, height)
            icon_rect, label_rect = window._content_rects()
            frame = window.rect()
            self.assertLessEqual(abs(icon_rect.center().x() - frame.center().x()), 1,
                                 f"{width}x{height}: 图片要水平居中")
            self.assertLessEqual(abs(icon_rect.center().y() - frame.center().y()), 1,
                                 f"{width}x{height}: 图片要垂直居中")
            # 文字条贴着底边、但要让开边框描边（见 test_icon_label_side）
            self.assertGreaterEqual(label_rect.bottom(), height - 5,
                                    "文字行要贴边框底边，别把图片挤偏")

    def test_icon_center_matches_frame_center_when_icon_is_big(self) -> None:
        """图片比边框还大（会被裁掉）时，露出来的部分依然上下左右对称。"""
        window = self._window()
        window.set_placement(100, 100, 76, 98)
        window.set_personal(64, 0.0, 128)          # 图标大小 128 > 边框 76×98
        icon_rect, _label = window._content_rects()
        frame = window.rect()
        self.assertEqual(icon_rect.center(), frame.center())
        self.assertEqual(icon_rect.top(), -icon_rect.bottom() + (frame.height() - 1),
                         "上下裁掉的高度要一样（负坐标对称）")

    @staticmethod
    def _magenta_box(image) -> tuple[int, int, int, int]:
        """位图里"纯品红"区域的包围盒（用一张纯色测试图量图片实际画到了哪）。"""
        xs: list[int] = []
        ys: list[int] = []
        for y in range(image.height()):
            for x in range(image.width()):
                pixel = image.pixelColor(x, y)
                if pixel.red() > 200 and pixel.blue() > 200 and pixel.green() < 60:
                    xs.append(x)
                    ys.append(y)
        if not xs:
            raise AssertionError("画面上找不到测试图：图片根本没画出来")
        return min(xs), max(xs), min(ys), max(ys)

    def test_centered_pixmap_keeps_physical_resolution(self) -> None:
        """上屏采样必须是 1:1：64 逻辑像素在 125% 屏上要用 80 个真实像素画，不能放大。"""
        from PySide6.QtGui import QColor

        from app.desktop_icons.painting import centered_pixmap

        source = QPixmap(512, 512)
        source.fill(QColor("#FF00FF"))
        for dpr in (1.0, 1.25, 1.5, 2.0):
            with self.subTest(dpr=dpr):
                target, pos = centered_pixmap(source, QRect(0, 0, 64, 64), dpr)
                self.assertEqual(target.width(), int(round(64 * dpr)),
                                 f"dpr={dpr}: 位图要备到 64×dpr 个物理像素")
                self.assertAlmostEqual(target.devicePixelRatio(), dpr)
                self.assertAlmostEqual(target.deviceIndependentSize().width(), 64.0)
                self.assertEqual((pos.x(), pos.y()), (0, 0), "64 的盒子铺满时原地对齐")

    def test_centered_pixmap_centers_non_square_source(self) -> None:
        """非正方形图（如竖版照片）水平居中：左右间距相等。"""
        from PySide6.QtGui import QColor

        from app.desktop_icons.painting import centered_pixmap

        source = QPixmap(512, 1024)
        source.fill(QColor("#FF00FF"))
        target, pos = centered_pixmap(source, QRect(10, 20, 100, 100), 1.25)
        self.assertEqual(target.width(), target.height() // 2, "保持原始宽高比")
        self.assertEqual(target.height(), 125, "高度方向铺满 100 逻辑像素 = 125 真实像素")
        width = target.deviceIndependentSize().width()
        left_gap = pos.x() - 10
        right_gap = 100 - left_gap - width
        self.assertLessEqual(abs(left_gap - right_gap), 1, "左右间距要相等")
        self.assertEqual(pos.y(), 20)

    def test_icon_image_draws_with_device_pixels(self) -> None:
        """整条绘制链路：125% 屏上拿到的位图宽度不能小于上屏物理像素数。"""
        from PySide6.QtGui import QColor

        window = self._window()
        window.set_placement(100, 100, 104, 101)
        window.set_personal(92, 0.0, 67)
        high_res = QPixmap(230, 230)
        high_res.fill(QColor("#FF00FF"))
        window.set_icon(high_res)
        window.devicePixelRatioF = lambda: 1.25  # 模拟 125% 屏
        image = window.grab().toImage()
        left, right, _top, _bottom = self._magenta_box(image)
        drawn = right - left + 1
        self.assertEqual(drawn, 64, "图标大小 64 就占 64 逻辑像素")
        self.assertLessEqual(abs(left - (image.width() - 1 - right)), 1, "左右间距仍要相等")

    def test_high_dpi_pixmap_is_drawn_centered(self) -> None:
        """各种缩放比例下给的位图：图片左右间距必须相等。

        ``QIcon(path).pixmap(size)`` 在 125% / 150% / 200% 缩放下返回的是
        dpr=1.25 / 1.5 / 2.0 的位图，``scaled()`` 会把这个比例带到绘制上，Qt
        于是把图缩小、锚在盒子左上角，用户看到的就是"上传的图片在框里歪、
        右边留一大块空白"。所以每种 dpr 都必须归一化后再画。
        """
        from PySide6.QtGui import QColor

        for dpr in (1.25, 1.5, 1.75, 2.0):
            with self.subTest(dpr=dpr):
                window = self._window()
                window.set_placement(100, 100, 104, 101)
                window.set_personal(92, 0.0, 67)
                pixmap = QPixmap(int(round(92 * dpr)), int(round(92 * dpr)))
                pixmap.fill(QColor("#FF00FF"))
                pixmap.setDevicePixelRatio(dpr)
                window.set_icon(pixmap)
                self.assertAlmostEqual(window._pixmap.devicePixelRatio(), 1.0,
                                       msg="进绘制前必须把位图归一化成 dpr=1")

                image = window.grab().toImage()
                left, right, top, bottom = self._magenta_box(image)
                self.assertLessEqual(
                    abs(left - (image.width() - 1 - right)), 1,
                    f"dpr={dpr}: 左右间距要相等：左 {left} / 右 {image.width() - 1 - right}")
                self.assertLessEqual(
                    abs(top - (image.height() - 1 - bottom)), 1,
                    f"dpr={dpr}: 上下间距要相等：上 {top} / 下 {image.height() - 1 - bottom}")
                self.assertEqual(right - left + 1, 64, f"dpr={dpr}: 图标大小 64 就要画成 64 像素宽")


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
