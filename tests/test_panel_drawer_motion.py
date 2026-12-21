"""抽屉面板唤出过程：动画期间不出滚动条、不逐帧重排（掉帧修复回归）。

用户原话：
1. "面板从小到大扩散…扩散到一半的时候，图标过多会出现一个上下滚动条…
   面板完全展开时不需要滚动就不需要滚动条，从小到大这个过程中它也不要出现滚动条。"
2. "从小到大这个过程中它是感觉有点掉帧或者说卡顿的，图标显示在面板上这个过程
   我能很清晰地感知到会卡顿一下。"

做法：``prepare_show`` 先按"展开后"的几何把网格排一次并钉住（+ 预热一帧绘制），
动画期间窗口只是长大、内容被裁剪；动画结束后解除钉住，只有在"真的装不下"时
才让一条 6px 细滚动条出现。
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QRect, Qt  # noqa: E402

from app.config import MATERIAL_SOLID  # noqa: E402
from app.panel_model import PanelModel  # noqa: E402
from app.windows.panel_window import FADE_IN_MS, PanelWindow  # noqa: E402
from tests.qt_support import qt_app  # noqa: E402
from tests.test_panel_appearance import (  # noqa: E402
    StubIcons,
    make_cat,
    make_entries,
    pump,
)

SMALL = (320, 220)      # 面板尺寸：装不下很多图标
ROOMY = (360, 900)      # 面板尺寸：一屏能放下


class DrawerMotionTests(unittest.TestCase):
    def _panel(self, count: int, size: tuple[int, int]) -> PanelWindow:
        qt_app()
        pw = PanelWindow(make_cat(material=MATERIAL_SOLID, panel_w=size[0],
                                  panel_h=size[1]), 48, StubIcons())
        model = PanelModel()
        model.build(make_entries(count), StubIcons(), 48)
        pw.set_model(model)
        pw.setGeometry(QRect(200, 200, size[0], size[1]))
        self.addCleanup(pw.deleteLater)
        self.addCleanup(pw.close)
        return pw

    # -- 1) 动画期间：网格被钉住、滚动条强制关闭 --------------------------------

    def test_prepare_show_freezes_grid_and_hides_scrollbar(self) -> None:
        pw = self._panel(24, SMALL)
        target = QRect(pw.geometry())
        pw.prepare_show(QRect(target.center().x(), target.center().y(), 1, 1))

        self.assertTrue(pw._grid_frozen)                       # noqa: SLF001
        self.assertEqual(pw.grid.minimumSize(), pw.grid.maximumSize(),
                         "动画期间网格尺寸必须钉死，否则每帧都会重排")
        self.assertFalse(pw.grid.scroll_indicator_visible())
        self.assertEqual(pw.grid.verticalScrollBarPolicy(),
                         Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.assertLess(pw.width(), target.width(), "面板仍要从小往大扩散")

    def test_grid_size_does_not_change_while_growing(self) -> None:
        """扩散过程中网格尺寸一动不动 = 动画期间没有任何重排。"""
        pw = self._panel(24, SMALL)
        target = QRect(pw.geometry())
        pw.prepare_show(QRect(target.center().x(), target.center().y(), 1, 1))
        frozen = pw.grid.size()
        pw.show()
        pw.animate_show()
        sizes = []
        for _ in range(6):
            pump(0.01)
            sizes.append(pw.grid.size())
            self.assertEqual(pw.grid.verticalScrollBarPolicy(),
                             Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
                             "从小到大过程中不许冒出滚动条")
        self.assertTrue(all(s == frozen for s in sizes), sizes)

    # -- 2) 动画结束：解除钉住，按是否真装不下决定滚动条 -----------------------

    def test_overflowing_panel_gets_scrollbar_after_animation(self) -> None:
        pw = self._panel(24, SMALL)
        target = QRect(pw.geometry())
        pw.prepare_show(QRect(target.center().x(), target.center().y(), 1, 1))
        pw.show()
        pw.animate_show()
        pump(FADE_IN_MS / 1000.0 + 0.2)

        self.assertFalse(pw._grid_frozen)                      # noqa: SLF001
        self.assertEqual(pw.grid.maximumSize().width(), 16777215, "解冻后尺寸自由")
        self.assertTrue(pw.grid.scroll_indicator_visible(),
                        "展开后确实装不下才允许滚动条")
        self.assertEqual(pw.grid.verticalScrollBarPolicy(),
                         Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    def test_roomy_panel_never_shows_scrollbar(self) -> None:
        pw = self._panel(3, ROOMY)
        target = QRect(pw.geometry())
        pw.prepare_show(QRect(target.center().x(), target.center().y(), 1, 1))
        pw.show()
        pw.animate_show()
        pump(FADE_IN_MS / 1000.0 + 0.2)

        self.assertFalse(pw.grid.scroll_indicator_visible(), "图标装得下就别出滚动条")
        self.assertEqual(pw.grid.verticalScrollBarPolicy(),
                         Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def test_scrollbar_style_is_thin(self) -> None:
        pw = self._panel(3, ROOMY)
        style = pw.grid.styleSheet()
        self.assertIn("QScrollBar:vertical", style)
        self.assertIn("width: 6px", style, "滚动条必须是 6px 细条，不能是系统粗条")

    # -- 3) 没有底图/纯色路径也要能正常工作 -------------------------------------

    def test_show_without_prepare_keeps_grid_flexible(self) -> None:
        pw = self._panel(3, ROOMY)
        pw.show()
        self.assertFalse(pw._grid_frozen)                      # noqa: SLF001
        pw.animate_show()          # 未 prepare：直接把背景画满 + 解冻（幂等）
        self.assertEqual(pw.fade, 1.0)
        self.assertEqual(pw.grid.maximumSize().width(), 16777215)


    # -- 4) 打开速度：0.7 倍速、靠"更多帧"而不是"跳帧" --------------------------

    def test_open_animation_is_seventy_percent_speed(self) -> None:
        """用户要求：打开速度约为原来的 0.7 倍（140ms → 140/0.7 = 200ms）。"""
        self.assertEqual(FADE_IN_MS, 200)
        self.assertAlmostEqual(140 / FADE_IN_MS, 0.7, places=2)
        pw = self._panel(3, ROOMY)
        self.assertEqual(pw._geom_anim.duration(), FADE_IN_MS)   # noqa: SLF001
        self.assertEqual(pw._fade_anim.duration(), FADE_IN_MS)   # noqa: SLF001

    def test_growth_is_many_small_steps_not_a_few_jumps(self) -> None:
        """放慢必须靠更多帧，不能靠跳帧：展开过程中要看到足够多的中间尺寸。"""
        pw = self._panel(24, SMALL)
        target = QRect(pw.geometry())
        pw.prepare_show(QRect(target.center().x(), target.center().y(), 1, 1))
        pw.show()
        pw.animate_show()
        widths = set()
        deadline = time.monotonic() + FADE_IN_MS / 1000.0 + 0.2
        while time.monotonic() < deadline:
            qt_app().processEvents()
            widths.add(pw.width())
            time.sleep(0.008)
        self.assertGreaterEqual(len(widths), 6,
                                f"中间帧太少（{sorted(widths)}）= 用跳帧换慢速")
        self.assertEqual(pw.geometry(), target)


if __name__ == "__main__":
    unittest.main()
