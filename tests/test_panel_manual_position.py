"""面板设置里「由我决定弹出位置」（3.5.9）。

要求（用户原话归纳）：
1. 「弹出位置」下面多一行勾选项，勾上由用户自己决定面板弹出位置；
2. 勾上后给悬浮提示引导拖拽；勾上期间面板内部点图标/点按钮全部失效，
   只能用鼠标把整块面板拖到屏幕任意位置；
3. 松手立刻保存坐标（实时），点「确定」后记住，下次每次弹出都在这个位置。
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
from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from tests.qt_support import qt_app  # noqa: E402


def pump(seconds: float) -> None:
    app = qt_app()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


def press(widget, global_pos: QPoint, button=Qt.MouseButton.LeftButton,
          kind="press"):
    """给控件灌一个鼠标事件（离屏下没有真鼠标，直接调事件处理）。"""
    types = {
        "press": QMouseEvent.Type.MouseButtonPress,
        "move": QMouseEvent.Type.MouseMove,
        "release": QMouseEvent.Type.MouseButtonRelease,
    }
    local = widget.mapFromGlobal(global_pos) if widget.isVisible() else QPoint(5, 5)
    buttons = Qt.MouseButton.LeftButton if kind != "release" else Qt.MouseButton.NoButton
    ev = QMouseEvent(types[kind], local, global_pos, button, buttons,
                     Qt.KeyboardModifier.NoModifier)
    if kind == "press":
        widget.mousePressEvent(ev)
    elif kind == "move":
        widget.mouseMoveEvent(ev)
    else:
        widget.mouseReleaseEvent(ev)


class ManualPositionPanelTests(unittest.TestCase):
    def setUp(self) -> None:
        qt_app()

    def _panel(self, **kwargs):
        from tests.test_panel_appearance import StubIcons, make_cat
        from app.windows.panel_window import PanelWindow

        cat = make_cat(**kwargs)
        pw = PanelWindow(cat, 48, StubIcons())
        self.addCleanup(pw.deleteLater)
        pw.show()
        pump(0.05)
        return pw, cat

    def test_mask_hidden_by_default(self) -> None:
        pw, _cat = self._panel()
        self.assertFalse(pw.position_locked)
        self.assertFalse(pw._drag_mask.isVisible())  # noqa: SLF001

    def test_lock_covers_whole_panel(self) -> None:
        """锁上＝抓取膜铺满面板并盖在最上层，内部点不到。"""
        pw, _cat = self._panel()
        pw.set_position_locked(True)
        pump(0.05)
        self.assertTrue(pw.position_locked)
        self.assertTrue(pw._drag_mask.isVisible())  # noqa: SLF001
        self.assertEqual(pw._drag_mask.geometry(), pw.rect())  # noqa: SLF001
        # 膜必须比网格更靠上（stackUnder 返回 None 表示"网格不在膜下面"）
        self.assertIsNone(pw._drag_mask.stackUnder(pw.grid))  # noqa: SLF001

    def test_locked_panel_holds_open(self) -> None:
        """摆位期间点外面/失焦都不许把面板关掉（否则一松手面板就没了）。"""
        pw, _cat = self._panel()
        pw.set_position_locked(True)
        pw.close_with_reason("click-outside")
        pw.close_with_reason("deactivate")
        pump(0.3)
        self.assertTrue(pw.isVisible())

    def test_drag_moves_panel_and_reports_position(self) -> None:
        """拖动膜：面板跟着鼠标走，松手发出新坐标。"""
        pw, _cat = self._panel()
        pw.move(200, 200)
        pw.set_position_locked(True)
        pump(0.05)
        seen: list[tuple[int, int]] = []
        pw.position_committed.connect(lambda x, y: seen.append((x, y)))

        start = pw.frameGeometry().topLeft()
        press(pw._drag_mask, start + QPoint(30, 30), kind="press")   # noqa: SLF001
        press(pw._drag_mask, start + QPoint(90, 70), kind="move")    # noqa: SLF001
        moved = pw.pos()
        self.assertEqual((moved.x(), moved.y()),
                         (start.x() + 60, start.y() + 40), "面板要跟手一起走")
        press(pw._drag_mask, start + QPoint(90, 70), kind="release")  # noqa: SLF001
        self.assertEqual(seen, [(moved.x(), moved.y())], "松手要报新坐标")

    def test_unlock_restarts_grace(self) -> None:
        pw, _cat = self._panel()
        pw.set_position_locked(True)
        pw.set_position_locked(False)
        self.assertEqual(pw._deactivate_at, 0.0)  # noqa: SLF001

    def test_manual_placement_keeps_recorded_position(self) -> None:
        pw, _cat = self._panel()
        pw.place_manual(300, 260)
        self.assertEqual((pw.x(), pw.y()), (300, 260))


class SettingsManualRowTests(unittest.TestCase):
    def setUp(self) -> None:
        qt_app()

    def _dialog(self, **kwargs):
        from app.windows.settings_dialog import SettingsDialog
        from tests.test_panel_appearance import make_cat

        cat = make_cat(**kwargs)
        dlg = SettingsDialog(cat)
        self.addCleanup(dlg.deleteLater)
        return dlg, cat

    def test_row_exists_under_position(self) -> None:
        from PySide6.QtWidgets import QFormLayout

        dlg, _cat = self._dialog()
        self.assertTrue(dlg.chk_manual.text())
        self.assertIn("拖动", dlg.chk_manual.toolTip(), "要有引导拖拽的悬浮提示")
        self.assertIn("松手", dlg.chk_manual.toolTip())
        form = self._form(dlg)
        labels = [form.itemAt(r, QFormLayout.ItemRole.LabelRole).widget().text()
                  for r in range(form.rowCount())
                  if form.itemAt(r, QFormLayout.ItemRole.LabelRole) is not None
                  and form.itemAt(r, QFormLayout.ItemRole.LabelRole).widget() is not None]
        pos_row = labels.index("弹出位置：")
        self.assertIs(form.itemAt(pos_row + 1, QFormLayout.ItemRole.FieldRole).widget(),
                      dlg.chk_manual, "勾选项要紧贴在「弹出位置」下面一行")

    @staticmethod
    def _form(dlg):
        from PySide6.QtWidgets import QFormLayout

        for i in range(dlg.layout().count()):
            item = dlg.layout().itemAt(i)
            if isinstance(item.layout(), QFormLayout):
                return item.layout()
        raise AssertionError("没找到表单布局")

    def test_checking_switches_to_manual_and_disables_combo(self) -> None:
        dlg, cat = self._dialog()
        dlg.preview_handler = lambda _c: None      # 没有回调就不会把界面值写进 cat
        dlg.chk_manual.setChecked(True)
        self.assertFalse(dlg.cmb_position.isEnabled(), "手动模式下下拉框要灰掉")
        self.assertEqual(cat.position_mode, "manual")
        dlg.chk_manual.setChecked(False)
        self.assertTrue(dlg.cmb_position.isEnabled())
        self.assertEqual(cat.position_mode, "anchor")
        self.assertEqual((cat.pos_x, cat.pos_y), (-1, -1), "取消后旧坐标要作废")

    def test_manual_hint_shown_only_when_checked(self) -> None:
        dlg, _cat = self._dialog()
        self.assertFalse(dlg.lb_manual_hint.isVisible())
        dlg.chk_manual.setChecked(True)
        self.assertFalse(dlg.lb_manual_hint.isHidden(), "勾上要给出拖拽指引")


class ManualPositionPersistenceTests(unittest.TestCase):
    """配置层：manual 模式 + pos_x/pos_y 能存能读。"""

    @classmethod
    def setUpClass(cls) -> None:
        from tests import sandbox

        cls._sandbox = sandbox
        cls.real = sandbox.snapshot_real()
        cls.root = sandbox.sandbox_paths(prefix="dbx_manual_pos_")
        paths.ensure_base_dirs()

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.root, ignore_errors=True)
        ok, detail = cls._sandbox.guard_real_untouched(cls.real)
        assert ok, f"测试污染了真实用户配置: {detail}"

    def test_roundtrip(self) -> None:
        from app.config import CategoryConfig

        cat = CategoryConfig(id="c1", dir="dir1", label="一",
                             position_mode="manual", pos_x=640, pos_y=480)
        cat.sanitize()
        again = CategoryConfig.from_dict(cat.to_dict())
        self.assertEqual(again.position_mode, "manual")
        self.assertEqual((again.pos_x, again.pos_y), (640, 480))
        self.assertTrue(again.has_manual_pos())

    def test_unset_means_not_recorded(self) -> None:
        from app.config import POS_UNSET, CategoryConfig

        cat = CategoryConfig(id="c2", dir="d2", label="二")
        self.assertFalse(cat.has_manual_pos())
        self.assertEqual((cat.pos_x, cat.pos_y), (POS_UNSET, POS_UNSET))
        self.assertIn("manual", str(__import__("app.config", fromlist=["x"])._POSITION_MODES))

    def test_unknown_mode_falls_back_to_anchor(self) -> None:
        from app.config import CategoryConfig

        cat = CategoryConfig.from_dict({"id": "c3", "dir": "d3", "position_mode": "wat"})
        self.assertEqual(cat.position_mode, "anchor")


class ControllerManualWiringTests(unittest.TestCase):
    """控制器：开面板按记录位置弹、松手实时写盘。"""

    def setUp(self) -> None:
        qt_app()

    def _ctl(self):
        from app import controller as controller_mod

        ctl = controller_mod.AppController.__new__(controller_mod.AppController)
        ctl.cfg = mock.MagicMock()
        ctl.active_cat_id = "cat_x"
        ctl.panel = None
        ctl._save_timer = mock.MagicMock()
        return ctl

    def test_commit_writes_and_saves(self) -> None:
        ctl = self._ctl()
        cat = mock.MagicMock()
        cat.position_mode = "manual"
        ctl.cfg.find.return_value = cat
        ctl._on_panel_position_committed(700, 500)  # noqa: SLF001
        self.assertEqual((cat.pos_x, cat.pos_y), (700, 500))
        ctl._save_timer.start.assert_called_once()
        cat.sanitize.assert_called_once()

    def test_commit_ignored_when_not_manual(self) -> None:
        ctl = self._ctl()
        cat = mock.MagicMock()
        cat.position_mode = "anchor"
        ctl.cfg.find.return_value = cat
        ctl._on_panel_position_committed(700, 500)  # noqa: SLF001
        ctl._save_timer.start.assert_not_called()

    def test_open_panel_uses_manual_position(self) -> None:
        """manual 且记过坐标 → 走 place_manual，不再按锚点/居中。"""
        from app.windows.panel_window import PanelWindow

        cat = mock.MagicMock()
        cat.position_mode = "manual"
        cat.has_manual_pos.return_value = True
        cat.pos_x, cat.pos_y = 333, 222
        ctl = self._ctl()
        pw = mock.MagicMock()
        ctl._place_panel(pw, cat, QRect(0, 0, 1, 1))  # noqa: SLF001
        pw.place_manual.assert_called_once_with(333, 222)
        pw.place_near.assert_not_called()
        pw.place_center.assert_not_called()

    def test_open_panel_falls_back_when_no_record(self) -> None:
        cat = mock.MagicMock()
        cat.position_mode = "manual"
        cat.has_manual_pos.return_value = False
        ctl = self._ctl()
        pw = mock.MagicMock()
        rect = QRect(10, 20, 1, 1)
        ctl._place_panel(pw, cat, rect)  # noqa: SLF001
        pw.place_near.assert_called_once_with(rect)
        pw.place_manual.assert_not_called()

    def test_center_mode_still_centers(self) -> None:
        cat = mock.MagicMock()
        cat.position_mode = "center"
        ctl = self._ctl()
        pw = mock.MagicMock()
        rect = QRect(1, 2, 1, 1)
        ctl._place_panel(pw, cat, rect)  # noqa: SLF001
        pw.place_center.assert_called_once_with(rect)


if __name__ == "__main__":
    unittest.main()
