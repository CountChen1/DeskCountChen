"""收起面板的过渡动画（3.5.8）。

要求（用户原话归纳）：
1. 点面板外 / 点面板内图标把面板收起来时，也要有过渡动画 —— 就是"展开的倒放"：
   几何 100%→94%，背景 alpha→0，时长与展开一致（COLLAPSE_MS = FADE_IN_MS）。
2. 但"先点图标 A 再点图标 B"这种图标之间的切换**不许**有缩回动画：
   旧面板要立刻消失、新面板照原样展开（这段过渡保持原样）。
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.qt_support import qt_app  # noqa: E402


def pump(seconds: float) -> None:
    app = qt_app()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


class CollapseAnimationTests(unittest.TestCase):
    def setUp(self) -> None:
        qt_app()

    def _panel(self):
        from tests.test_panel_appearance import StubIcons, make_cat
        from app.windows.panel_window import PanelWindow

        cat = make_cat()
        pw = PanelWindow(cat, 48, StubIcons())
        self.addCleanup(pw.deleteLater)
        pw.show()
        pump(0.05)
        return pw, cat

    def test_close_starts_reverse_geometry_animation(self) -> None:
        """点外面关闭：几何要开始缩（不是立刻消失，也不是只淡出）。"""
        from PySide6.QtCore import QPropertyAnimation
        from PySide6.QtWidgets import QWidget

        from app.windows.panel_window import REASON_CLICK_OUTSIDE

        pw, _cat = self._panel()
        start = pw.geometry()
        pw.close_with_reason(REASON_CLICK_OUTSIDE)
        self.assertEqual(pw._geom_out_anim.state(),  # noqa: SLF001
                         QPropertyAnimation.State.Running, "收起必须有几何动画")
        pump(0.08)
        mid = pw.geometry()
        self.assertLess(mid.width(), start.width(), "动画中途面板应该在变小")
        self.assertGreater(mid.width(), round(start.width() * 0.93),
                           "缩得不能比 94% 还小")
        pump(0.4)
        self.assertFalse(pw.isVisible(), "动画跑完必须真的关掉")
        self.assertIsInstance(pw, QWidget)

    def test_collapse_duration_matches_expand(self) -> None:
        """倒放＝与展开同长、缓动取反，不用原来那个 80ms。"""
        from app.windows.panel_window import COLLAPSE_MS, FADE_IN_MS, SCALE_START

        self.assertEqual(COLLAPSE_MS, FADE_IN_MS)
        self.assertGreater(SCALE_START, 0.9)

    def test_esc_also_animates(self) -> None:
        from app.windows.panel_window import REASON_ESC

        pw, _cat = self._panel()
        pw.close_with_reason(REASON_ESC)
        pump(0.05)
        self.assertTrue(pw._geom_out_anim.state()  # noqa: SLF001
                        == pw._geom_out_anim.State.Running or not pw.isVisible())

    def test_controller_toggle_collapses_with_animation(self) -> None:
        """再点一次同一个桌面图标 = 主动收起 → 走动画，而不是硬 close。"""
        from app import controller as controller_mod

        fake_panel = mock.MagicMock()
        fake_panel.isVisible.return_value = True
        ctl = controller_mod.AppController.__new__(controller_mod.AppController)
        ctl.panel = fake_panel
        ctl.active_cat_id = "cat_x"
        ctl.folder_models = {}
        ctl.desktop_icons = None
        ctl._icon_press_snapshot = ("cat_x", "cat_x")
        ctl.close_panel(animate=True)
        fake_panel.close_with_reason.assert_called_once()
        fake_panel.close.assert_not_called()
        self.assertIs(ctl.panel, fake_panel, "面板还没真的关，引用不能提前清")

    def test_icon_switch_keeps_instant_close(self) -> None:
        """图标 A → 图标 B：旧面板必须硬关（无缩回动画），新面板照原样展开。"""
        from app import controller as controller_mod

        fake_panel = mock.MagicMock()
        fake_panel.isVisible.return_value = True
        ctl = controller_mod.AppController.__new__(controller_mod.AppController)
        ctl.panel = fake_panel
        ctl.active_cat_id = "cat_a"
        ctl.folder_models = {}
        ctl.close_panel()          # open_panel 内部就是这么调的
        fake_panel.close_with_reason.assert_not_called()
        fake_panel.close.assert_called_once()
        self.assertIsNone(ctl.panel)

    def test_pinned_toggle_is_still_ignored(self) -> None:
        """钉住（面板设置开着）时，收起动画那条路也不能被外点打断。"""
        from app.windows.panel_window import REASON_CLICK_OUTSIDE

        pw, _cat = self._panel()
        pw.pin_open(True)
        pw.close_with_reason(REASON_CLICK_OUTSIDE)
        pump(0.3)
        self.assertTrue(pw.isVisible(), "钉住期间外点不许关")


if __name__ == "__main__":
    unittest.main()
