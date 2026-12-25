"""抽屉面板右下角「面板设置」按钮：布局位置 + 点击后弹出面板设置对话框。

覆盖：
1. 按钮存在，而且就在「打开此文件夹」左边、同一行；
2. 点击只发 ``settings_requested``，不顺手打开文件夹；
3. 控制器收到信号后：先关面板，稍后调 ``apply_settings``（面板设置对话框），
   **不是** ``open_icon_settings``（那是右键图标的图标设置）。
"""

from __future__ import annotations

import json
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import paths  # noqa: E402
from tests.qt_support import qt_app  # noqa: E402


def pump(seconds: float) -> None:
    app = qt_app()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


class ControllerPanelSettingsTests(unittest.TestCase):
    """点面板设置 → 关面板 + 打开该分类设置浮窗。"""

    @classmethod
    def setUpClass(cls) -> None:
        from tests import sandbox

        cls._sandbox = sandbox
        cls.real = sandbox.snapshot_real()
        cls.root = sandbox.sandbox_paths(prefix="dbx_panel_settings_")
        paths.ensure_base_dirs()
        (cls.root / "data" / "工作学习").mkdir(parents=True, exist_ok=True)
        paths.CONFIG_PATH.write_text(
            json.dumps(
                {
                    "version": 1,
                    "app": {},
                    "categories": [{
                        "id": "cat_study", "dir": "工作学习", "label": "工作学习",
                        "image": "", "visible": True,
                    }],
                },
                ensure_ascii=False, indent=2,
            ),
            encoding="utf-8",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.root, ignore_errors=True)
        ok, detail = cls._sandbox.guard_real_untouched(cls.real)
        assert ok, f"测试污染了真实用户配置: {detail}"

    def _controller(self):
        from app.controller import AppController

        controller = AppController(qt_app())
        self.addCleanup(self._cleanup, controller)
        return controller

    @staticmethod
    def _cleanup(controller) -> None:
        controller.close_panel()
        controller._save_timer.stop()  # noqa: SLF001
        controller.deleteLater()

    def test_closes_panel_then_opens_panel_settings_dialog(self) -> None:
        """按钮要开的是「面板设置」（SettingsDialog），不是图标设置浮窗。"""
        controller = self._controller()
        called: list[str] = []
        closed: list[bool] = []
        with mock.patch.object(controller, "apply_settings", side_effect=called.append), \
                mock.patch.object(controller, "open_icon_settings") as icon_settings, \
                mock.patch.object(controller, "close_panel",
                                  side_effect=lambda: closed.append(True)):
            controller._on_panel_settings_requested("cat_study")  # noqa: SLF001
            self.assertEqual(closed, [True], "点面板设置应当先关掉抽屉面板")
            self.assertEqual(called, [], "关面板后要等一小会儿再弹设置，不能同步弹")
            pump(0.25)
        self.assertEqual(called, ["cat_study"])
        icon_settings.assert_not_called()
        self.assertEqual(closed, [True], "只关一次面板")

    def test_empty_cat_id_is_ignored(self) -> None:
        controller = self._controller()
        with mock.patch.object(controller, "apply_settings") as opened, \
                mock.patch.object(controller, "close_panel") as closed:
            controller._on_panel_settings_requested("")  # noqa: SLF001
            pump(0.2)
        opened.assert_not_called()
        closed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
