"""右键设置浮窗的弹出位置：绝不能压在正在编辑的那个图标上。

用户反馈：浮窗从鼠标点开始铺，正好把要调的图标盖掉一半，改大小 / 背景时看不到
效果。这里的约定是——先按"上 → 右 → 左 → 下"生成候选位，clamp 进屏幕后剔除
压住被右键图标的，再挑挡到其它图标最少的那个。
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPoint, QRect  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import MODE_RING  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.quick_settings import IconQuickSettings  # noqa: E402
from tests.test_desktop_icons_ring_content import _ring_window  # noqa: E402

_APP = QApplication.instance() or QApplication(sys.argv[:1])

_AREA = QGuiApplication.primaryScreen().availableGeometry()
_CATS = ("cat_a", "cat_b", "cat_c")


def _panel(width: int = 320, height: int = 300) -> IconQuickSettings:
    """造一个尺寸可控的浮窗（adjustSize 会还原真实布局，这里锁死尺寸）。"""
    cats = [
        type("Cat", (), {"id": cid, "label": cid.upper(), "dir": cid, "image": ""})()
        for cid in _CATS
    ]
    cfg = DesktopIconsConfig()
    cfg.mode = MODE_RING
    cfg.slots = [IconSlot(index=i, cat_id=cid) for i, cid in enumerate(_CATS)]
    widget = IconQuickSettings(_CATS[0], "A", cfg, cats, lambda action, value: None)
    widget.adjustSize = lambda: None  # type: ignore[method-assign]
    widget.resize(width, height)
    # show() 会让布局按 sizeHint 重新撑开窗口，几何就不再是这里定的尺寸；
    # 落位算法本身只跟 resize 后的尺寸有关，所以把三个窗口副作用都掐掉。
    widget.show = lambda: None  # type: ignore[method-assign]
    widget.raise_ = lambda: None  # type: ignore[method-assign]
    widget.activateWindow = lambda: None  # type: ignore[method-assign]
    return widget


def _rect(widget: IconQuickSettings) -> QRect:
    return QRect(widget.pos(), widget.size())


class PopupAvoidsAnchorTests(unittest.TestCase):
    def _popup(self, anchor: QRect, avoid: list[QRect], width: int = 320, height: int = 300):
        widget = _panel(width, height)
        self.addCleanup(widget.close)
        widget.popup_near(anchor, anchor.center(), avoid)
        return _rect(widget)

    def test_bottom_row_icon_gets_panel_above_without_covering_row(self) -> None:
        row_y = _AREA.bottom() - 120
        row = [QRect(x, row_y, 100, 100) for x in range(60, _AREA.right() - 60, 170)]
        for anchor in row:
            rect = self._popup(anchor, row)
            self.assertFalse(rect.intersects(anchor), f"压住了被右键图标：{rect} vs {anchor}")
            self.assertTrue(_AREA.contains(rect), f"浮窗跑到屏幕外：{rect}")
            covered = [r for r in row if r != anchor and rect.intersects(r)]
            self.assertEqual(covered, [], f"挡住了同一行的其它图标：{covered}")

    def test_right_edge_icon_flips_panel_to_the_left(self) -> None:
        anchor = QRect(_AREA.right() - 110, _AREA.center().y(), 100, 100)
        rect = self._popup(anchor, [anchor])
        self.assertFalse(rect.intersects(anchor))
        self.assertLess(rect.x(), anchor.x(), "右边没地方时应翻到左侧")

    def test_left_edge_icon_keeps_panel_on_the_right(self) -> None:
        anchor = QRect(_AREA.left() + 10, _AREA.center().y(), 100, 100)
        rect = self._popup(anchor, [anchor])
        self.assertFalse(rect.intersects(anchor))
        self.assertGreater(rect.right(), anchor.right())

    def test_center_icon_never_covered(self) -> None:
        anchor = QRect(_AREA.center().x() - 50, _AREA.center().y() - 50, 100, 100)
        rect = self._popup(anchor, [anchor], width=260, height=260)
        self.assertFalse(rect.intersects(anchor))
        self.assertTrue(_AREA.contains(rect))

    def test_tall_panel_still_avoids_anchor(self) -> None:
        """真实面板接近整屏高度（实测 400x668），也不能压在图标上。

        面板宽度是 setFixedWidth(400)，屏幕窄到左右都放不下时就只能接受重叠，
        所以这里按真实场景取靠右的图标：应该翻到它左侧。
        """
        anchor = QRect(_AREA.right() - 140, _AREA.bottom() - 150, 120, 120)
        height = min(668, _AREA.height() - 40)
        rect = self._popup(anchor, [anchor], width=400, height=height)
        self.assertFalse(rect.intersects(anchor))
        self.assertTrue(_AREA.contains(rect))

    def test_impossible_screen_falls_back_inside_screen(self) -> None:
        """浮窗比屏幕还大时不许崩溃、位置必须落在屏幕内。"""
        anchor = QRect(_AREA.center().x() - 40, _AREA.center().y() - 40, 80, 80)
        rect = self._popup(anchor, [anchor], width=_AREA.width() - 20, height=_AREA.height() - 20)
        self.assertTrue(_AREA.contains(rect))

    def test_legacy_popup_at_still_hugs_the_cursor(self) -> None:
        widget = _panel(200, 160)
        self.addCleanup(widget.close)
        cursor = QPoint(_AREA.center().x(), _AREA.center().y())
        widget.popup_at(cursor)
        self.assertLessEqual(abs(widget.pos().x() - cursor.x()), 4)
        self.assertLessEqual(abs(widget.pos().y() - cursor.y()), 4)


class AnchorRectTests(unittest.TestCase):
    def test_ring_anchor_matches_the_sector_box(self) -> None:
        window, placed = _ring_window()
        self.addCleanup(window.close)
        window.resize(800, 700)
        window.move(0, 0)
        first = placed[0]
        rect = window.anchor_global_rect(first.cat_id)
        self.assertFalse(rect.isNull(), "圆环里也要能定位到被右键的图标")
        expected = window._local_path(first).boundingRect().toRect()
        self.assertEqual(rect.size(), expected.size())
        self.assertEqual(rect.topLeft(), window.mapToGlobal(QPoint(0, 0)) + expected.topLeft())

    def test_ring_anchor_unknown_cat_is_empty(self) -> None:
        window, _placed = _ring_window()
        self.addCleanup(window.close)
        self.assertTrue(window.anchor_global_rect("cat_not_here").isNull())

    def test_ring_anchor_list_covers_all_placements(self) -> None:
        window, placed = _ring_window()
        self.addCleanup(window.close)
        rects = window.anchor_global_rects()
        self.assertEqual(len(rects), len(placed))
        self.assertTrue(all(not r.isNull() for r in rects))


if __name__ == "__main__":
    unittest.main()
