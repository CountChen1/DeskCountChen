"""面板关闭/启动时序回归（3.4.8，2026-12-24 Qt6Widgets 原生崩溃）。

现场：用户点面板里的条目 → 面板随即被外部点击判定关闭 → 约 0.3s 后进程以
0xc0000005 崩在 Qt6Widgets（偏移落在 QAbstractItemView::mouseReleaseEvent
一带）。根因是"在视图自己的事件处理链里把视图所在的窗口销毁"，外加
ShellExecute 在输入同步调用里发起 COM 调用。

这里锁死三条：
1. 启动条目不再同步调 Shell，而是排到下一轮事件循环；
2. 面板进入关闭流程后，点条目不再启动；
3. 关掉的面板延时销毁，不当场 deleteLater。
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from app import controller as controller_mod
from app.config import CategoryConfig
from app.folder_model import Entry
from app.panel_model import PanelModel
from app.windows.panel_window import PanelWindow
from tests.qt_support import qt_app
from tests.test_panel_click import StubIcons, pump, send_mouse


def _entry(name: str, path: str) -> Entry:
    return Entry(name=name, path=Path(path), kind="link", norm=name.casefold())


def _panel(edit_ms: int = 400) -> PanelWindow:
    category = CategoryConfig(id="cat_test", dir="测试分类", label="测试分类")
    panel = PanelWindow(category, 48, StubIcons(), edit_press_ms=edit_ms)
    model = PanelModel(strip_extensions=True)
    entries = [
        _entry("甲.lnk", "C:/tmp/a.lnk"),
        _entry("乙.lnk", "C:/tmp/b.lnk"),
    ]
    model.build_slots([0, 1], entries, StubIcons(), 48)
    panel.set_model(model)
    return panel


class LaunchDeferredTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = qt_app()

    def setUp(self) -> None:
        self.app.setQuitOnLastWindowClosed(False)

    def test_launch_is_deferred_out_of_mouse_event(self) -> None:
        """点条目当场不调 Shell，事件循环转起来之后才调。"""
        called: list[str] = []
        original = controller_mod.window_ops.shell_open
        controller_mod.window_ops.shell_open = lambda p: called.append(str(p)) or True
        self.addCleanup(setattr, controller_mod.window_ops, "shell_open", original)

        class FakeController:
            _launch_entry = controller_mod.AppController._launch_entry
            _do_launch = controller_mod.AppController._do_launch

        ctrl = FakeController()
        ctrl._launch_entry(_entry("甲.lnk", "C:/tmp/a.lnk"))
        self.assertEqual(called, [], "Shell 不能在鼠标事件处理链里同步调用")
        pump(self.app, 0.15)
        self.assertEqual(len(called), 1)
        self.assertTrue(Path(called[0]).name == "a.lnk", called)

    def test_open_folder_is_deferred_too(self) -> None:
        called: list[str] = []
        original = controller_mod.window_ops.shell_open
        controller_mod.window_ops.shell_open = lambda p: called.append(str(p)) or True
        self.addCleanup(setattr, controller_mod.window_ops, "shell_open", original)

        class FakeController:
            _do_launch = controller_mod.AppController._do_launch

        ctrl = FakeController()
        ctrl._do_launch("C:/tmp/dir")
        self.assertEqual(called, ["C:/tmp/dir"])


class ClosingPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = qt_app()

    def setUp(self) -> None:
        self.app.setQuitOnLastWindowClosed(False)

    def test_closing_panel_refuses_new_launches(self) -> None:
        panel = _panel()
        self.addCleanup(panel.deleteLater)
        panel.show()
        pump(self.app, 0.05)
        launched: list[Entry] = []
        panel.grid.launch_requested.connect(launched.append)

        panel.close_with_reason("click-outside")
        self.assertFalse(panel.grid.launches_enabled, "关闭途中必须锁定启动")
        before = len(launched)
        panel.grid._maybe_launch(panel.grid.panel_model.entry_at(0))
        self.assertEqual(len(launched), before, "淡出途中不许再启动条目")

    def test_click_after_close_started_does_not_launch(self) -> None:
        panel = _panel()
        self.addCleanup(panel.deleteLater)
        panel.show()
        pump(self.app, 0.05)
        launched: list[Entry] = []
        panel.grid.launch_requested.connect(launched.append)
        panel.close_with_reason("esc")
        viewport = panel.grid.viewport()
        act = panel.grid.visualRect(panel.grid.panel_model.model.index(0, 0))
        send_mouse(panel.grid, QMouseEvent.Type.MouseButtonPress, QPointF(act.center()))
        send_mouse(panel.grid, QMouseEvent.Type.MouseButtonRelease, QPointF(act.center()))
        pump(self.app, 0.05)
        self.assertEqual(launched, [], "窗口正在关闭时的一次点击不应启动任何条目")

    def test_retire_panel_destroys_later_not_now(self) -> None:
        """close_panel 之后面板对象仍然活着（延时销毁），不是当场 deleteLater。"""
        panel = _panel()
        panel.show()
        pump(self.app, 0.05)

        ctrl = type(
            "FakeController",
            (),
            {
                "panel": panel,
                "active_cat_id": "cat_test",
                "folder_models": {},
                "_retire_panel": controller_mod.AppController._retire_panel,
                "_on_panel_closed": controller_mod.AppController._on_panel_closed,
            },
        )()
        controller_mod.AppController.close_panel(ctrl)
        self.assertFalse(panel.isVisible(), "关掉之后要立刻藏起来")
        pump(self.app, 0.2)
        self.assertTrue(panel.width() > 0, "延时窗口内仍不应被销毁")
        panel.deleteLater()


if __name__ == "__main__":
    unittest.main()


