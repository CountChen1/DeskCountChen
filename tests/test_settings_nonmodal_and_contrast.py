"""3.5.10：设置窗口非模态（面板拖动得了）+ 深底浅字对比度。

用户实测反馈：
1. 深色背景配黑字看不清 —— 设置对话框里新加的勾选框是系统默认黑字；
   抽屉面板开了毛玻璃、桌面偏深时，浅色背景色的面板实际是深底，黑字也糊了。
2. 勾上「由我决定弹出位置」后拖不动面板，鼠标点/长按面板内部只有系统提示音
   —— 因为设置对话框用 ``exec_()`` 是应用级模态，把同进程的面板一起禁掉了。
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
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor, QPixmap  # noqa: E402
from tests.qt_support import qt_app  # noqa: E402


def pump(seconds: float) -> None:
    app = qt_app()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


class SettingsDialogNotModalTests(unittest.TestCase):
    """设置对话框必须是非模态：面板要能被拖、被点。"""

    @classmethod
    def setUpClass(cls) -> None:
        from tests import sandbox

        cls._sandbox = sandbox
        cls.real = sandbox.snapshot_real()
        cls.root = sandbox.sandbox_paths(prefix="dbx_nonmodal_")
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
        dlg = getattr(controller, "_settings_dlg", None)
        if dlg is not None:
            dlg.close()
        controller.close_panel()
        controller._save_timer.stop()  # noqa: SLF001
        controller.deleteLater()

    def test_dialog_is_non_modal(self) -> None:
        """关键：绝对不能是模态（模态会把抽屉面板一起禁掉 → 拖不动 + 叮一声）。"""
        controller = self._controller()
        pump(0.1)
        controller.apply_settings("cat_study")
        pump(0.1)
        dlg = controller._settings_dlg  # noqa: SLF001
        self.assertIsNotNone(dlg, "应当拿到设置窗口引用")
        self.assertTrue(dlg.isVisible())
        self.assertFalse(dlg.isModal(), "设置窗口不能是模态")
        self.assertEqual(dlg.windowModality(), Qt.WindowModality.NonModal)

    def test_accept_runs_finish_and_releases_dialog(self) -> None:
        controller = self._controller()
        pump(0.1)
        with mock.patch.object(controller, "_after_categories_changed") as changed:
            controller.apply_settings("cat_study")
            pump(0.05)
            dlg = controller._settings_dlg  # noqa: SLF001
            dlg.accept()
            pump(0.05)
        changed.assert_called_once()
        self.assertIsNone(controller._settings_dlg)  # noqa: SLF001

    def test_second_open_reuses_existing_dialog(self) -> None:
        controller = self._controller()
        pump(0.1)
        controller.apply_settings("cat_study")
        pump(0.05)
        first = controller._settings_dlg  # noqa: SLF001
        controller.apply_settings("cat_study")
        pump(0.05)
        self.assertIs(controller._settings_dlg, first, "不许叠第二个设置窗口")

    def test_panel_stays_unlocked_after_dialog_closes(self) -> None:
        controller = self._controller()
        pump(0.1)
        with mock.patch.object(controller, "_after_categories_changed"):
            controller.apply_settings("cat_study")
            pump(0.05)
            controller._settings_dlg.reject()  # noqa: SLF001
            pump(0.05)
        self.assertIsNone(controller._settings_dlg)  # noqa: SLF001


class DialogCheckboxContrastTests(unittest.TestCase):
    def setUp(self) -> None:
        qt_app()

    def test_checkbox_has_light_text_rule(self) -> None:
        from app.windows.settings_dialog import _DIALOG_QSS

        self.assertIn("QCheckBox", _DIALOG_QSS, "勾选框必须单独给颜色，否则黑字")
        self.assertIn("color: #EDF1F7", _DIALOG_QSS)

    def test_checkbox_widget_uses_light_palette(self) -> None:
        from app.windows.settings_dialog import SettingsDialog
        from tests.test_panel_appearance import make_cat

        dlg = SettingsDialog(make_cat())
        self.addCleanup(dlg.deleteLater)
        dlg.show()
        pump(0.05)
        # 样式表生效后，勾选框文字颜色应当接近浅色（不是默认黑）
        color = dlg.chk_manual.palette().color(dlg.chk_manual.foregroundRole())
        self.assertGreaterEqual(color.lightness(), 120,
                                f"勾选框文字太暗: {color.name()}")


class PanelTextContrastTests(unittest.TestCase):
    """抽屉面板文字颜色要按"看上去的底色"选，不能只看背景色。"""

    def setUp(self) -> None:
        qt_app()

    def _panel(self, **kwargs):
        from tests.test_panel_appearance import StubIcons, make_cat
        from app.windows.panel_window import PanelWindow

        cat = make_cat(**kwargs)
        pw = PanelWindow(cat, 48, StubIcons())
        self.addCleanup(pw.deleteLater)
        return pw, cat

    @staticmethod
    def _pixmap(color: str) -> QPixmap:
        pm = QPixmap(32, 32)
        pm.fill(QColor(color))
        return pm

    def test_light_bg_dark_desktop_gets_light_text(self) -> None:
        """浅色背景 + 深色模糊底图 → 实际是深底，字必须是浅的。"""
        pw, _cat = self._panel(bg_color="#F5F6F8", opacity=30, material="blur")
        pw._backdrop = self._pixmap("#101418")   # noqa: SLF001 - 模拟深色桌面
        pw._backdrop_lum_cache = None            # noqa: SLF001
        pw._apply_text_colors()                  # noqa: SLF001
        self.assertGreaterEqual(pw.grid.normal_text_color.lightness(), 200)

    def test_light_bg_solid_keeps_dark_text(self) -> None:
        pw, _cat = self._panel(bg_color="#F5F6F8", opacity=100, material="solid")
        pw._apply_text_colors()  # noqa: SLF001
        self.assertLessEqual(pw.grid.normal_text_color.lightness(), 80)

    def test_dark_bg_gets_white_text(self) -> None:
        pw, _cat = self._panel(bg_color="#1B1F27", opacity=100, material="solid")
        pw._apply_text_colors()  # noqa: SLF001
        self.assertGreaterEqual(pw.grid.normal_text_color.lightness(), 200)

    def test_bright_backdrop_with_transparent_bg_gets_dark_text(self) -> None:
        """浅色桌面 + 很透明的浅色面板 → 当作浅底，用深字。"""
        pw, _cat = self._panel(bg_color="#F5F6F8", opacity=10, material="blur")
        pw._backdrop = self._pixmap("#FFFFFF")   # noqa: SLF001
        pw._backdrop_lum_cache = None            # noqa: SLF001
        pw._apply_text_colors()                  # noqa: SLF001
        self.assertLessEqual(pw.grid.normal_text_color.lightness(), 80)


if __name__ == "__main__":
    unittest.main()
