"""图标右键菜单真实构建 / 分发测试（离屏 Qt，不用真实桌面）。

重点回归主理人抽查发现的 Bug：ContextMenuBuilder.build 的 parent 参数是
QObject（DesktopIconOverlay），绝不能传给 QMenu 构造函数（只接受 QWidget|None）。
本测试真正调用 build() 并遍历子菜单触发 action，而不是只测信号是否发出。
"""

from __future__ import annotations

import os
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu  # noqa: E402

from app.desktop_icons import MODE_FREE  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.context_menu import ContextMenuBuilder  # noqa: E402


@dataclass
class Cat:
    id: str
    label: str
    dir: str = ""


class ContextMenuBuildTests(unittest.TestCase):
    """真实构建菜单 + 触发动作，验证动作分发与 QObject parent 兼容。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self) -> None:
        self.parent = QObject()  # 模拟 DesktopIconOverlay（QObject，不是 QWidget）
        self.cats = [Cat("cat_a", "分类A"), Cat("cat_b", "分类B"), Cat("cat_c", "分类C")]
        self.config = DesktopIconsConfig(mode=MODE_FREE)
        self.config.slots = [
            IconSlot(index=0, cat_id="cat_a", x=48, y=48),
            IconSlot(index=1, cat_id="cat_b", hidden=True, x=148, y=48),
            IconSlot(index=2, cat_id="cat_c", x=248, y=48),
        ]
        self.dispatched: list[tuple[str, object]] = []
        self.menu = ContextMenuBuilder.build(
            self.parent, "cat_a", self.config, self.cats,
            lambda action, value: self.dispatched.append((action, value)),
        )

    @staticmethod
    def _submenu(menu: QMenu, title: str) -> QMenu:
        for action in menu.actions():
            child = action.menu()
            if child is not None and action.text() == title:
                return child
        raise AssertionError(f"找不到子菜单: {title}")

    @staticmethod
    def _action(menu: QMenu, text: str):
        for action in menu.actions():
            if action.text() == text:
                return action
        raise AssertionError(f"找不到菜单项: {text}")

    def test_build_accepts_qobject_parent(self) -> None:
        """回归：parent 是 QObject 时 build() 不得抛 TypeError。"""
        self.assertIsInstance(self.menu, QMenu)
        titles = [a.text() for a in self.menu.actions()]
        self.assertIn("布局", titles)
        self.assertNotIn("圆环中心", titles)
        self.assertIn("隐藏当前图标", titles)
        self.assertIn("恢复被隐藏图标", titles)

    def test_mode_actions_dispatch(self) -> None:
        mode_menu = self._submenu(self.menu, "布局")
        self.assertEqual(
            [a.text() for a in mode_menu.actions()],
            ["横向长条", "竖向长条", "圆环"],
        )
        self._action(mode_menu, "圆环").trigger()
        self.assertEqual(self.dispatched[-1], (ContextMenuBuilder.ACTION_SET_MODE, "ring"))

    def test_lock_layout_action_dispatch_and_state(self) -> None:
        lock = self._action(self.menu, "锁定布局")
        self.assertTrue(lock.isCheckable())
        self.assertFalse(lock.isChecked())
        lock.trigger()
        self.assertTrue(lock.isChecked())
        self.assertEqual(self.dispatched[-1], (ContextMenuBuilder.ACTION_SET_LOCKED, True))

    def test_background_actions_dispatch(self) -> None:
        background = self._submenu(self.menu, "图标背景")
        self._action(background, "透明").trigger()
        self.assertEqual(
            self.dispatched[-1],
            (ContextMenuBuilder.ACTION_SET_BACKGROUND, {"style": "transparent", "opacity": 0}),
        )
        self._action(background, "玻璃").trigger()
        self.assertEqual(
            self.dispatched[-1],
            (ContextMenuBuilder.ACTION_SET_BACKGROUND, {"style": "glass", "opacity": 55}),
        )
        opacity = self._submenu(background, "背景透明度")
        self._action(opacity, "75%").trigger()
        self.assertEqual(
            self.dispatched[-1],
            (ContextMenuBuilder.ACTION_SET_BACKGROUND, {"style": "glass", "opacity": 75}),
        )

    def test_ring_center_menu_is_removed_in_every_mode(self) -> None:
        """圆环中心已改为默认行为，任何模式下都不再出现该菜单项。"""
        from app.desktop_icons import MODE_RING
        for current in (MODE_FREE, MODE_RING):
            self.config.mode = current
            menu = ContextMenuBuilder.build(
                self.parent, "cat_a", self.config, self.cats,
                lambda action, value: self.dispatched.append((action, value)),
            )
            titles = [a.text() for a in menu.actions()]
            self.assertNotIn("圆环中心", titles)
            for action in menu.actions():
                child = action.menu()
                if child is not None:
                    self.assertNotIn("圆环中心", [a.text() for a in child.actions()])

    def test_hide_action_dispatch(self) -> None:
        self._action(self.menu, "隐藏当前图标").trigger()
        self.assertEqual(self.dispatched[-1], (ContextMenuBuilder.ACTION_HIDE, "cat_a"))

    def test_restore_submenu_lists_hidden_only(self) -> None:
        restore_menu = self._submenu(self.menu, "恢复被隐藏图标")
        self.assertEqual([a.text() for a in restore_menu.actions()], ["分类B"])
        restore_menu.actions()[0].trigger()
        self.assertEqual(self.dispatched[-1], (ContextMenuBuilder.ACTION_RESTORE, "cat_b"))

    def test_hide_action_disabled_when_only_one_visible(self) -> None:
        """可恢复性：仅剩 1 个可见图标时隐藏入口置灰。"""
        self.config.slots[1].hidden = True
        self.config.slots[2].cat_id = None  # 删除分类的空位
        menu = ContextMenuBuilder.build(
            self.parent, "cat_a", self.config, self.cats,
            lambda action, value: self.dispatched.append((action, value)),
        )
        hide_action = self._action(menu, "隐藏当前图标")
        self.assertFalse(hide_action.isEnabled())

        # 恢复第二个可见图标后应重新可用
        self.config.slots[1].hidden = False
        menu2 = ContextMenuBuilder.build(
            self.parent, "cat_a", self.config, self.cats,
            lambda action, value: self.dispatched.append((action, value)),
        )
        self.assertTrue(self._action(menu2, "隐藏当前图标").isEnabled())

    def test_no_hidden_slot_shows_disabled_placeholder(self) -> None:
        for slot in self.config.slots:
            slot.hidden = False
        menu = ContextMenuBuilder.build(
            self.parent, "cat_a", self.config, self.cats,
            lambda action, value: self.dispatched.append((action, value)),
        )
        restore_menu = self._submenu(menu, "恢复被隐藏图标")
        self.assertEqual([a.text() for a in restore_menu.actions()], ["（无被隐藏图标）"])
        self.assertFalse(restore_menu.actions()[0].isEnabled())


if __name__ == "__main__":
    unittest.main(verbosity=2)
