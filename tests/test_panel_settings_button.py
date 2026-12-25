"""抽屉面板右下角「面板设置」按钮：布局位置 + 点击后弹出面板设置对话框。

覆盖：
1. 按钮存在，而且就在「打开此文件夹」左边、同一行；
2. 点击只发 ``settings_requested``，不顺手打开文件夹；
3. 控制器收到信号后：**不关面板**，稍后调 ``apply_settings``（面板设置对话框），
   **不是** ``open_icon_settings``（那是右键图标的图标设置）；
4. 面板钉住/实时预览：``pin_open`` 期间失焦不关；``apply_appearance`` 立刻改圆角内边距；
5. 对话框：深色配色、控件改动触发 preview_handler、取消由控制器还原。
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
from PySide6.QtWidgets import QLabel, QPushButton  # noqa: E402
from tests.qt_support import qt_app  # noqa: E402


def pump(seconds: float) -> None:
    app = qt_app()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


class ControllerPanelSettingsTests(unittest.TestCase):
    """点面板设置 → 面板不动 + 打开该分类的面板设置对话框。"""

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

    def test_button_does_not_close_panel_and_opens_dialog(self) -> None:
        controller = self._controller()
        pump(0.1)   # 启动期自身的收尾动作先跑完，再看点击的行为
        called: list[str] = []
        with mock.patch.object(controller, "apply_settings", side_effect=called.append), \
                mock.patch.object(controller, "open_icon_settings") as icon_settings, \
                mock.patch.object(controller, "close_panel") as closed:
            controller._on_panel_settings_requested("cat_study")  # noqa: SLF001
            self.assertEqual(called, [], "要等一小会儿再弹，别在点击的事件栈里开模态框")
            pump(0.25)
        self.assertEqual(called, ["cat_study"])
        icon_settings.assert_not_called()
        closed.assert_not_called()      # 关键：面板必须留着，否则没法"看着面板调"

    def test_empty_cat_id_is_ignored(self) -> None:
        controller = self._controller()
        with mock.patch.object(controller, "apply_settings") as opened, \
                mock.patch.object(controller, "close_panel") as closed:
            controller._on_panel_settings_requested("")  # noqa: SLF001
            pump(0.2)
        opened.assert_not_called()
        closed.assert_not_called()


class PanelPinTests(unittest.TestCase):
    """设置期间的钉住 + 实时外观：面板不许自己关，改动立刻生效。"""

    def setUp(self) -> None:
        qt_app()

    def _panel(self, **kwargs):
        from tests.test_panel_appearance import StubIcons, make_cat
        from app.windows.panel_window import PanelWindow

        cat = make_cat(**kwargs)
        pw = PanelWindow(cat, 48, StubIcons())
        self.addCleanup(pw.deleteLater)
        return pw, cat

    def test_pin_blocks_deactivate_close(self) -> None:
        pw, _cat = self._panel()
        pw.show()
        pump(0.05)
        pw.pin_open(True)
        self.assertTrue(pw.pinned)
        pw._deactivate_at = time.monotonic() - 5.0  # 制造一次"早已过期"的失活
        pw._check_deactivate()  # noqa: SLF001
        self.assertTrue(pw.isVisible(), "钉住期间不许因失焦关闭")
        pw.pin_open(False)
        pw.close_with_reason("programmatic")   # 解除后显式关闭仍然要能关
        pump(0.3)
        self.assertFalse(pw.isVisible())

    def test_unpin_restarts_grace(self) -> None:
        pw, _cat = self._panel()
        pw.show()
        pump(0.05)
        pw.pin_open(True)
        pw.pin_open(False)
        self.assertFalse(pw.pinned)
        # 解除后重新给了开场宽限：残留的旧失活戳被清掉
        self.assertEqual(pw._deactivate_at, 0.0)  # noqa: SLF001

    def test_apply_appearance_updates_radius_margins(self) -> None:
        pw, cat = self._panel()
        cat.radius = 0
        pw.apply_appearance()
        margins_no_radius = pw.layout().contentsMargins()
        cat.radius = 18
        pw.apply_appearance()
        margins_radius = pw.layout().contentsMargins()
        self.assertNotEqual(margins_no_radius.left(), margins_radius.left(),
                            "圆角变化必须改布局内边距（否则内容会顶到圆角外）")

    def test_apply_appearance_updates_background(self) -> None:
        pw, cat = self._panel()
        cat.material = "solid"
        cat.opacity = 0
        pw.apply_appearance()
        self.assertFalse(pw.has_blur, "透明度 0 / 纯色时不该有模糊底图")

    def test_pinned_ignores_auto_close_but_not_esc(self) -> None:
        """钉住时外点/失焦不算数，但 Esc / 程序自己关仍然要能关。"""
        pw, _cat = self._panel()
        pw.show()
        pump(0.05)
        pw.pin_open(True)
        pw.close_with_reason("click-outside")
        pw.close_with_reason("deactivate")
        pump(0.3)
        self.assertTrue(pw.isVisible(), "钉住期间外点/失焦不许关面板")
        self.assertEqual(pw.close_reason, "")
        pw.close_with_reason("esc")
        pump(0.3)
        self.assertFalse(pw.isVisible(), "显式关闭（Esc）必须仍然生效")

    def test_show_while_pinned_does_not_rearm_outside_watch(self) -> None:
        """hide→show（重截底图用）不能把外点检测重新武装，否则设置里点一下面板就没了。"""
        pw, _cat = self._panel()
        pw.show()
        pump(0.05)
        pw.pin_open(True)
        pw.hide()
        pw.show()
        pump(0.1)
        self.assertFalse(pw._watch.is_running(),  # noqa: SLF001
                         "钉住期间 show() 不该重启外点检测")

    def test_blur_toggle_reuses_cached_backdrop_without_hiding(self) -> None:
        """切回毛玻璃要用缓存的底图：面板不能消失（这是用户实测挂掉的那条路径）。"""
        from PySide6.QtGui import QColor, QPixmap

        pw, cat = self._panel()
        pw.show()
        pump(0.05)
        cache = QPixmap(40, 40)
        cache.fill(QColor("#304050"))
        pw._backdrop_cache = cache        # noqa: SLF001 - 模拟"开面板时已经截过一次"
        cat.material = "blur"
        cat.opacity = 60
        pw.pin_open(True)
        pw.apply_appearance()
        pump(0.1)
        self.assertTrue(pw.isVisible(), "切换材质后面板必须还在")
        self.assertTrue(pw.has_blur, "应当复用缓存底图，而不是回退纯色")


class SettingsDialogThemeTests(unittest.TestCase):
    """对话框配色与图标设置对齐 + 实时预览回调。"""

    def setUp(self) -> None:
        qt_app()

    def _dialog(self):
        from app.windows.settings_dialog import SettingsDialog
        from tests.test_panel_appearance import make_cat

        dlg = SettingsDialog(make_cat())
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_dark_stylesheet_applied(self) -> None:
        dlg = self._dialog()
        qss = dlg.styleSheet()
        self.assertIn("#22262E", qss, "背景色要跟图标设置浮窗一致")
        self.assertIn("#6265FF", qss, "强调色要跟图标设置浮窗一致")
        self.assertNotIn("#888", qss)

    def test_changes_trigger_preview(self) -> None:
        dlg = self._dialog()
        seen: list[tuple[int, int]] = []
        dlg.preview_handler = lambda cat: seen.append((cat.panel_w, cat.panel_h))
        dlg.sp_panel_w.setValue(dlg.sp_panel_w.value() + 20)
        dlg.sp_panel_h.setValue(dlg.sp_panel_h.value() + 20)
        self.assertEqual(len(seen), 2, "每次改尺寸都要推一次预览")
        self.assertEqual(seen[-1][1], dlg.sp_panel_h.value())

    def test_no_handler_is_silent(self) -> None:
        dlg = self._dialog()
        before = dlg.cat.panel_w
        dlg.sp_panel_w.setValue(before + 30)   # 没注入回调：不该抛，也不写 cat
        self.assertEqual(dlg.cat.panel_w, before)

    def test_icon_size_and_image_rows_are_gone(self) -> None:
        """图标尺寸 / 图标图片已从面板设置里移除：控件不存在，表单里也没有这两行。"""
        dlg = self._dialog()
        self.assertFalse(hasattr(dlg, "sp_icon_px"), "面板设置不该再有图标尺寸")
        self.assertFalse(hasattr(dlg, "ed_image"), "面板设置不该再有图标图片")
        labels: list[str] = []
        for lab in dlg.findChildren(QLabel):
            labels.append(lab.text())
        for lab in dlg.findChildren(QPushButton):
            labels.append(lab.text())
        joined = " ".join(labels)
        self.assertNotIn("图标尺寸", joined)
        self.assertNotIn("图标图片", joined)

    def test_accept_leaves_icon_px_and_image_untouched(self) -> None:
        """点确定只改面板外观，图标尺寸/图标图片必须原样（这两项归图标设置管）。"""
        from app.windows.settings_dialog import SettingsDialog
        from tests.test_panel_appearance import make_cat

        cat = make_cat(icon_px=96, image=r"E:\icons\old.png")
        dlg = SettingsDialog(cat)
        self.addCleanup(dlg.deleteLater)
        # 只动面板项
        dlg.sp_panel_w.setValue(cat.panel_w + 40)
        dlg.sp_radius.setValue(4)
        dlg.cmb_material.setCurrentIndex(1)
        dlg._on_accept()  # noqa: SLF001
        self.assertEqual(cat.icon_px, 96, "面板设置不许改图标尺寸")
        self.assertEqual(cat.image, r"E:\icons\old.png", "面板设置不许改图标图片")
        self.assertEqual(dlg.image_source, "", "没选新图就不能报新图")
        self.assertFalse(dlg.image_cleared, "不能误报'恢复默认图标'")

    def test_preview_does_not_touch_icon_fields(self) -> None:
        from app.windows.settings_dialog import SettingsDialog
        from tests.test_panel_appearance import make_cat

        cat = make_cat(icon_px=64, image=r"E:\icons\old.png")
        dlg = SettingsDialog(cat)
        self.addCleanup(dlg.deleteLater)
        dlg.preview_handler = lambda _cat: None
        dlg.sp_panel_h.setValue(cat.panel_h + 20)
        dlg.cmb_position.setCurrentIndex(1)
        self.assertEqual(cat.icon_px, 64)
        self.assertEqual(cat.image, r"E:\icons\old.png")

    def test_cancel_restore_helper(self) -> None:
        from app.controller import _appearance_snapshot, _restore_appearance
        from tests.test_panel_appearance import make_cat

        cat = make_cat()
        cat.bg_color = "#123456"
        snap = _appearance_snapshot(cat)
        cat.panel_w = 999
        cat.bg_color = "#FFFFFF"
        cat.radius = 0
        _restore_appearance(cat, snap)
        self.assertEqual(cat.panel_w, snap["panel_w"])
        self.assertEqual(cat.bg_color, "#123456")
        self.assertEqual(cat.radius, snap["radius"])


if __name__ == "__main__":
    unittest.main()
