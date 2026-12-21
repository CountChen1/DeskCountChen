"""面板图标单击启动回归：完整 PanelWindow 链路与残留手势清理。"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import CategoryConfig
from app.folder_model import Entry
from app.panel_model import PanelModel
from app.windows.panel_window import PanelWindow
from tests.qt_support import qt_app


class StubIcons:
    def pixmap(self, path, px: int):
        from PySide6.QtGui import QColor, QPixmap

        pm = QPixmap(int(px), int(px))
        pm.fill(QColor("#4C8DFF"))
        return pm

    def default_icon(self, px: int):
        return self.pixmap("", px)

    def invalidate_dir(self, directory) -> None:
        return None


def pump(app: QApplication, seconds: float = 0.05) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def send_mouse(grid, etype, local, buttons=Qt.MouseButton.LeftButton) -> None:
    viewport = grid.viewport()
    glob = viewport.mapToGlobal(local.toPoint())
    ev = QMouseEvent(
        etype, local, QPointF(glob), Qt.MouseButton.LeftButton, buttons,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(viewport, ev)


class PanelClickTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = qt_app()
        self.app.setQuitOnLastWindowClosed(False)
        self.entries = [
            Entry(name=f"item{i}.lnk", path=Path(rf"C:\nonexistent\item{i}.lnk"),
                  kind="link", norm=f"item{i}.lnk")
            for i in range(3)
        ]
        self.icons = StubIcons()
        self.panel = PanelWindow(
            CategoryConfig(id="cat_test", dir="test", label="Test", material="solid"),
            item_px=48,
            icon_cache=self.icons,
        )
        self.model = PanelModel()
        self.model.build(self.entries, self.icons, 48)
        self.panel.set_model(self.model)
        self.panel.show()
        self.panel.activateWindow()
        pump(self.app)
        self.launched: list[str] = []
        self.panel.grid.launch_requested.connect(lambda entry: self.launched.append(entry.name))

    def tearDown(self) -> None:
        self.panel.close()
        self.panel.deleteLater()
        pump(self.app)

    def point(self, row: int) -> QPointF:
        rect = self.panel.grid.visualRect(self.model.model.index(row, 0))
        return QPointF(rect.center())

    def test_click_launches_once(self) -> None:
        QTest.mouseClick(self.panel.grid.viewport(), Qt.MouseButton.LeftButton,
                         pos=self.point(0).toPoint())
        pump(self.app)
        self.assertEqual(self.launched, ["item0.lnk"])

    def test_edit_mode_click_does_not_launch(self) -> None:
        self.panel.grid.enter_edit_mode(select_row=0)
        QTest.mouseClick(self.panel.grid.viewport(), Qt.MouseButton.LeftButton,
                         pos=self.point(1).toPoint())
        pump(self.app)
        self.assertEqual(self.launched, [])

    def test_model_refresh_between_press_and_release_still_launches(self) -> None:
        pos = self.point(0)
        send_mouse(self.panel.grid, QEvent.Type.MouseButtonPress, pos)
        # 目录监听可能在按下后重建模型；启动不能依赖旧 QModelIndex 仍有效。
        self.panel.grid.reload_entries(self.entries)
        pump(self.app, 0.01)
        send_mouse(self.panel.grid, QEvent.Type.MouseButtonRelease, pos,
                   Qt.MouseButton.NoButton)
        pump(self.app)
        self.assertEqual(self.launched, ["item0.lnk"])

    def test_stale_press_does_not_turn_hover_into_drag(self) -> None:
        pos = self.point(0)
        send_mouse(self.panel.grid, QEvent.Type.MouseButtonPress, pos)
        # 模拟释放事件漏派：旧 press_index 仍在，但左键已经抬起。
        send_mouse(self.panel.grid, QEvent.Type.MouseMove, pos + QPointF(20, 0),
                   Qt.MouseButton.NoButton)
        self.assertFalse(self.panel.grid._press_index.isValid())
        self.assertFalse(self.panel.grid._suppress_release)


if __name__ == "__main__":
    unittest.main()
