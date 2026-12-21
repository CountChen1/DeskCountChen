"""右键浮窗第 7 批：重命名 / 删除这个图标 / 新增指向路径 / 圆环图标栏已满。

同时覆盖圆环"只在悬停的那个图标上显示分类名"的绘制行为。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QPalette  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import MODE_RING, MODE_ROW  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.context_menu import ContextMenuBuilder  # noqa: E402
from app.desktop_icons.layout import RING_SLOT_CAPACITY, compute  # noqa: E402
from app.desktop_icons.quick_settings import IconQuickSettings  # noqa: E402
from app.desktop_icons.ring_window import RingWindow  # noqa: E402
from tests.test_desktop_icons_layout import PRIMARY, _config, _slot  # noqa: E402
from tests.test_desktop_icons_ring_content import RedCache, _ring_window, _render  # noqa: E402

_APP = QApplication.instance() or QApplication(sys.argv[:1])

_CAT_TYPE = type("Cat", (), {})


def _cats(*ids: str) -> list:
    return [type("Cat", (), {"id": cid, "label": cid.upper(), "dir": cid, "image": ""})()
            for cid in ids]


def _widget(mode: str, ids: list[str], hidden: set[str] | None = None):
    cats = _cats(*ids)
    cfg = DesktopIconsConfig()
    cfg.mode = mode
    cfg.slots = [IconSlot(index=i, cat_id=cid) for i, cid in enumerate(ids)]
    for slot in cfg.slots:
        if hidden and slot.cat_id in hidden:
            slot.hidden = True
    calls: list[tuple[str, object]] = []
    closed: list[int] = []
    widget = IconQuickSettings(ids[0], ids[0].upper(), cfg, cats,
                               lambda action, value: calls.append((action, value)))
    warnings: list[str] = []
    widget.warn_handler = warnings.append
    widget.closed.connect(lambda: closed.append(1))
    widget.show()
    return widget, cfg, cats, calls, warnings, closed


class RingCapacityGuardTests(unittest.TestCase):
    def _ids(self, n: int) -> list[str]:
        return [f"cat_{i}" for i in range(n)]

    def test_full_ring_blocks_restore_and_add(self) -> None:
        ids = self._ids(RING_SLOT_CAPACITY + 1)  # 8 个摆满 + 1 个隐藏 = 9 个位置
        widget, cfg, _cats_, calls, warnings, closed = _widget(
            MODE_RING, ids, hidden={"cat_8"}
        )
        self.addCleanup(widget.close)
        self.assertTrue(widget._ring_restore_blocked())
        self.assertTrue(widget._ring_add_blocked())
        widget._restore_all()
        self.assertEqual(calls, [], "图标栏已满时不得执行任何恢复动作")
        self.assertEqual(closed, [], "被拦住时浮窗保持打开，方便用户换布局")
        self.assertTrue(warnings and "已满" in warnings[0])

    def test_overfull_ring_slots_raise_the_limit(self) -> None:
        """历史上已经超过 8 个槽位时，以实际槽位数为上限，不能再加第 10 个。"""
        ids = self._ids(RING_SLOT_CAPACITY + 1)
        widget, _cfg, _cats_, _calls, _warnings, _closed = _widget(MODE_RING, ids)
        self.addCleanup(widget.close)
        self.assertEqual(widget._ring_capacity(), RING_SLOT_CAPACITY + 1)
        self.assertTrue(widget._ring_add_blocked())

    def test_not_full_ring_allows_restore(self) -> None:
        ids = self._ids(RING_SLOT_CAPACITY)  # 7 可见 + 1 隐藏
        widget, _cfg, _cats_, calls, warnings, _closed = _widget(
            MODE_RING, ids, hidden={"cat_7"}
        )
        self.addCleanup(widget.close)
        self.assertFalse(widget._ring_restore_blocked())
        self.assertTrue(widget._ring_add_blocked(), "8 个位置都占了，再加就需要第 9 个位置")
        widget._restore_all()
        self.assertEqual(calls, [(ContextMenuBuilder.ACTION_RESTORE, "cat_7")])
        self.assertEqual(warnings, [])

    def test_ring_with_free_slot_allows_add(self) -> None:
        ids = self._ids(RING_SLOT_CAPACITY - 1)  # 7 个位置已占，还剩 1 个空位
        widget, _cfg, _cats_, _calls, _warnings, _closed = _widget(MODE_RING, ids)
        self.addCleanup(widget.close)
        self.assertFalse(widget._ring_add_blocked())
        self.assertFalse(widget._ring_restore_blocked())

    def test_line_layout_never_blocked(self) -> None:
        ids = self._ids(RING_SLOT_CAPACITY + 4)
        widget, _cfg, _cats_, _calls, _warnings, _closed = _widget(MODE_ROW, ids)
        self.addCleanup(widget.close)
        self.assertFalse(widget._ring_add_blocked())
        self.assertFalse(widget._ring_restore_blocked())

    def test_add_is_blocked_without_opening_dialog(self) -> None:
        ids = self._ids(RING_SLOT_CAPACITY + 1)
        widget, _cfg, _cats_, calls, warnings, closed = _widget(
            MODE_RING, ids, hidden={"cat_8"}
        )
        self.addCleanup(widget.close)
        widget._add_category_from_path()
        self.assertEqual(calls, [])
        self.assertEqual(closed, [])
        self.assertTrue(warnings and "已满" in warnings[0])


class RenameAndDeleteTests(unittest.TestCase):
    def test_rename_reads_the_inline_edit_and_closes(self) -> None:
        widget, _cfg, _cats_, calls, _warnings, closed = _widget(MODE_ROW, ["cat_a", "cat_b"])
        self.addCleanup(widget.close)
        widget._rename_edit.setText("  新名字  ")
        widget._rename_category()
        self.assertEqual(calls, [
            (ContextMenuBuilder.ACTION_RENAME, {"cat_id": "cat_a", "label": "新名字"})
        ])
        self.assertEqual(closed, [1], "重命名后浮窗应关闭（图标名 / 文件夹都会变）")

    def test_rename_with_empty_input_warns(self) -> None:
        widget, _cfg, _cats_, calls, warnings, closed = _widget(MODE_ROW, ["cat_a", "cat_b"])
        self.addCleanup(widget.close)
        widget._rename_edit.setText("   ")
        widget._rename_category()
        self.assertEqual(calls, [])
        self.assertEqual(closed, [])
        self.assertTrue(warnings and "名字不能为空" in warnings[0])

    def test_rename_without_change_does_nothing(self) -> None:
        widget, _cfg, _cats_, calls, warnings, closed = _widget(MODE_ROW, ["cat_a", "cat_b"])
        self.addCleanup(widget.close)
        widget._rename_edit.setText("CAT_A")
        widget._rename_category()
        self.assertEqual(calls, [])
        self.assertEqual(closed, [])
        self.assertTrue(warnings and "一样" in warnings[0])

    def test_rename_button_turns_name_into_edit_and_keeps_text(self) -> None:
        """点「重命名」：名称原地变输入框、保留原文、按钮变「保存重命名」。"""
        from PySide6.QtWidgets import QPushButton

        widget, _cfg, _cats_, calls, _warnings, closed = _widget(MODE_ROW, ["cat_a", "cat_b"])
        self.addCleanup(widget.close)
        button = next(b for b in widget.findChildren(QPushButton) if b.text() == "重命名")
        self.assertTrue(widget._rename_edit.isHidden(), "初始状态只显示名字，不显示输入框")
        button.click()
        self.assertTrue(widget._rename_edit.isVisible(), "点一下就在原位置上变成输入框")
        self.assertEqual(
            widget._rename_edit.text(), widget._name_label.text(), "原文不能被清空"
        )
        self.assertTrue(widget._name_label.isHidden(), "输入框顶替名字标签的位置")
        self.assertEqual(button.text(), "保存重命名")
        self.assertEqual(calls, [], "第一次点只是进入编辑态，不提交")
        self.assertEqual(closed, [])

    def test_second_click_saves_the_rename(self) -> None:
        from PySide6.QtWidgets import QPushButton

        widget, _cfg, _cats_, calls, _warnings, closed = _widget(MODE_ROW, ["cat_a", "cat_b"])
        self.addCleanup(widget.close)
        button = next(b for b in widget.findChildren(QPushButton) if b.text() == "重命名")
        button.click()
        widget._rename_edit.setText("新名字")
        button.click()
        self.assertEqual(calls, [
            (ContextMenuBuilder.ACTION_RENAME, {"cat_id": "cat_a", "label": "新名字"})
        ])
        self.assertEqual(closed, [1])

    def test_delete_dispatches_and_closes(self) -> None:
        widget, _cfg, _cats_, calls, _warnings, closed = _widget(MODE_ROW, ["cat_a", "cat_b"])
        self.addCleanup(widget.close)
        widget._delete_current()
        self.assertEqual(calls, [(ContextMenuBuilder.ACTION_DELETE, "cat_a")])
        self.assertEqual(closed, [1])

    def test_delete_button_disabled_for_last_icon(self) -> None:
        widget, _cfg, _cats_, calls, _warnings, _closed = _widget(MODE_ROW, ["cat_a"])
        self.addCleanup(widget.close)
        from PySide6.QtWidgets import QPushButton

        button = next(btn for btn in widget.findChildren(QPushButton)
                      if btn.text() == "删除当前图标")
        self.assertFalse(button.isEnabled())
        widget._delete_current()
        self.assertEqual(calls, [])


class OverlayRoutingTests(unittest.TestCase):
    def test_actions_are_routed_to_controller_signals(self) -> None:
        from tests.test_desktop_icon_personalization import _make_overlay

        overlay, _cfg, _cats_ = _make_overlay(MODE_ROW, "cat_a", "cat_b")
        self.addCleanup(overlay.stop)
        renamed: list[tuple[str, str]] = []
        deleted: list[str] = []
        added: list[str] = []
        overlay.category_rename_requested.connect(lambda cid, label: renamed.append((cid, label)))
        overlay.category_delete_requested.connect(deleted.append)
        overlay.category_add_requested.connect(added.append)

        overlay._dispatch_menu(ContextMenuBuilder.ACTION_RENAME,
                               {"cat_id": "cat_a", "label": "新名字"})
        overlay._dispatch_menu(ContextMenuBuilder.ACTION_DELETE, "cat_b")
        overlay._dispatch_menu(ContextMenuBuilder.ACTION_ADD_CATEGORY, {"path": r"C:\Temp"})
        self.assertEqual(renamed, [("cat_a", "新名字")])
        self.assertEqual(deleted, ["cat_b"])
        self.assertEqual(added, [r"C:\Temp"])


class RingHoverLabelTests(unittest.TestCase):
    """圆环取消常显文字：悬停分类名交给独立置顶提示窗（浮在图标层之上，不被裁）。"""

    @staticmethod
    def _labelled_ring():
        """带分类名（label 非空）的 8 槽圆环：置顶/置底的测试分类没有 label。"""
        cats = [
            type("Cat", (), {"id": f"ring_{i}", "label": f"分类{i}", "dir": "", "image": ""})()
            for i in range(RING_SLOT_CAPACITY)
        ]
        cfg = _config(MODE_RING, slots=[_slot(i, cat.id) for i, cat in enumerate(cats)])
        placed = compute(cfg, cats, [PRIMARY])
        window = RingWindow(cats, RedCache(), 64)
        window.set_placements(placed)
        return window, placed

    def test_label_hidden_until_hover(self) -> None:
        window, placed = self._labelled_ring()
        window.show()
        self.addCleanup(window.close)
        QApplication.processEvents()
        self.assertEqual(len(_tip_hits(_render(window))), 0, "没有悬停时圆环不画任何文字")
        self.assertFalse(window._hover_tip.isVisible(), "没悬停时提示窗不显示")
        window._hover_cat = placed[0].cat_id
        window._update_hover_tip()
        QApplication.processEvents()
        self.assertTrue(window._hover_tip.isVisible(), "悬停后提示窗要浮出来")
        self.assertEqual(window._hover_tip._text, window._label_of(placed[0].cat_id))
        self.assertEqual(len(_tip_hits(_render(window))), 0, "文字不再画在圆环窗口里")

    def test_tip_is_own_tooltip_window_above_icons(self) -> None:
        """提示必须自成顶层 ToolTip 窗口，才能浮在图标层上方、不被扇形区域裁断。"""
        window, _placed = self._labelled_ring()
        self.addCleanup(window.close)
        tip = window._hover_tip
        self.assertTrue(tip.isWindow(), "提示必须是独立顶层窗口")
        flags = tip.windowFlags()
        self.assertTrue(flags & Qt.WindowType.ToolTip)
        self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(flags & Qt.WindowType.WindowTransparentForInput, "提示不能吃鼠标")
        self.assertTrue(tip.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))

    def test_hint_uses_tooltip_colors(self) -> None:
        """提示框用的是系统 tooltip 配色（和面板里按钮说明同一套观感）。"""
        window, _placed = self._labelled_ring()
        self.addCleanup(window.close)
        base, text, border = window._hover_tip_colors()
        self.assertEqual((base, text), (QGuiApplication.palette().color(QPalette.ColorRole.ToolTipBase),
                                       QGuiApplication.palette().color(QPalette.ColorRole.ToolTipText)))
        self.assertLess(border.alpha(), base.alpha() + 1)
        self.assertEqual(window._hover_label_font().pixelSize(), 12,
                         "提示字保持 tooltip 的小字号，不跟图标字号走")

    def test_window_region_does_not_grow_on_hover(self) -> None:
        """提示搬走后，窗口区域只剩扇形：悬停不再需要并进提示矩形。"""
        window, placed = self._labelled_ring()
        self.addCleanup(window.close)
        base = window._region_from_paths(1.0)
        window._hover_cat = placed[1].cat_id
        window._update_hover_tip()
        self.assertEqual(window._region_from_paths(1.0), base, "悬停不应改变窗口区域")

    def test_tip_sits_outside_the_icon_border(self) -> None:
        """提示框贴在图标边框之外（默认下方；顶到屏幕底才翻到上方），且不越出屏幕。"""
        window, placed = self._labelled_ring()
        window.show()
        self.addCleanup(window.close)
        QApplication.processEvents()
        window._hover_cat = placed[1].cat_id
        window._update_hover_tip()
        QApplication.processEvents()
        tip = window._hover_tip
        below, above = window._hover_anchors(placed[1])
        rect = tip.geometry()
        area = (QGuiApplication.screenAt(below) or QGuiApplication.primaryScreen()).availableGeometry()
        self.assertLessEqual(tip.width(), 200, f"提示框太宽（{tip.width()}px）")
        self.assertLessEqual(tip.height(), 40, f"提示框太高（{tip.height()}px）")
        below_mode = rect.top() >= below.y() - 1          # 挂在图标下边框外侧
        above_mode = rect.bottom() <= above.y() + 1       # 翻到图标上边框外侧
        self.assertTrue(below_mode or above_mode,
                        f"提示没贴到图标边框外侧：tip={rect} below={below} above={above}")
        self.assertGreaterEqual(rect.left(), area.left())
        self.assertLessEqual(rect.right(), area.right())
        desired = below.x() - tip.width() // 2
        if area.left() + 2 <= desired and desired + tip.width() <= area.right() - 2:
            self.assertLessEqual(abs(rect.center().x() - below.x()), 4, "提示应居中贴着图标")

    def test_tip_hides_on_leave_and_on_press(self) -> None:
        window, placed = self._labelled_ring()
        window.show()
        self.addCleanup(window.close)
        QApplication.processEvents()
        window._hover_cat = placed[0].cat_id
        window._update_hover_tip()
        self.assertTrue(window._hover_tip.isVisible())
        window.leaveEvent(QEvent(QEvent.Type.Leave))
        QApplication.processEvents()
        self.assertFalse(window._hover_tip.isVisible(), "鼠标离开要收起提示")
        window._hover_cat = placed[0].cat_id
        window._update_hover_tip()
        self.assertTrue(window._hover_tip.isVisible())
        window._drag_cat = placed[0].cat_id
        window._update_hover_tip()
        self.assertFalse(window._hover_tip.isVisible(), "开始拖动要收起提示")
        window._drag_cat = None


def _tip_hits(image) -> list[tuple[int, int]]:
    """找出与系统 tooltip 底色一致的像素（提示框本体）。"""
    base = QGuiApplication.palette().color(QPalette.ColorRole.ToolTipBase)
    hits: list[tuple[int, int]] = []
    for y in range(0, image.height(), 2):
        for x in range(0, image.width(), 2):
            color = QColor(image.pixelColor(x, y))
            if color.alpha() < 200:
                continue
            if (abs(color.red() - base.red()) <= 6
                    and abs(color.green() - base.green()) <= 6
                    and abs(color.blue() - base.blue()) <= 6):
                hits.append((x, y))
    return hits


if __name__ == "__main__":
    unittest.main()
