"""图标设置浮窗「左键长按任意位置拖动面板」测试。

行为约定：
- 按下不立刻拖，先等 350ms（DRAG_LONG_PRESS_MS）；
- 长按触发后，鼠标移动多少窗口就挪多少；
- 长按期间没移动就松手 = 普通点击，窗口不动、按钮照常响应；
- 拖动中的鼠标移动与松手被吞掉，避免顺带触发按钮（例如误删图标）。
"""

from __future__ import annotations

import unittest

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from app.config import CategoryConfig
from app.desktop_icons import quick_settings as qs
from app.desktop_icons.config import DesktopIconsConfig
from app.desktop_icons.quick_settings import IconQuickSettings

_app = QApplication.instance() or QApplication([])


def _mouse(kind, local: QPoint, glob: QPoint, button=Qt.MouseButton.LeftButton,
           buttons=Qt.MouseButton.LeftButton) -> QMouseEvent:
    return QMouseEvent(
        kind, QPointF(local), QPointF(glob), button, buttons, Qt.KeyboardModifier.NoModifier
    )


class PopupDragTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = DesktopIconsConfig()
        self.cat = CategoryConfig(id="cat_drag", dir="演示", label="演示")
        self.cfg.ensure_slot(self.cat.id)
        self.panel = IconQuickSettings(
            self.cat.id, self.cat.label, self.cfg, [self.cat], lambda a, v: None
        )
        self.panel.move(200, 200)
        self.panel.show()
        self.panel._force_press = True

    def tearDown(self) -> None:
        self.panel.close()

    def _press(self, at: QPoint) -> None:
        QApplication.sendEvent(
            self.panel, _mouse(QEvent.Type.MouseButtonPress, at, at)
        )

    def _move(self, local: QPoint, glob: QPoint) -> bool:
        return self.panel.eventFilter(
            self.panel, _mouse(QEvent.Type.MouseMove, local, glob, Qt.MouseButton.NoButton,
                               Qt.MouseButton.LeftButton)
        )

    def _release(self, at: QPoint) -> bool:
        return self.panel.eventFilter(
            self.panel,
            _mouse(QEvent.Type.MouseButtonRelease, at, at, Qt.MouseButton.LeftButton,
                   Qt.MouseButton.NoButton),
        )

    def test_long_press_then_move_moves_window(self) -> None:
        origin = self.panel.pos()
        self._press(QPoint(30, 40))
        self.assertTrue(self.panel._press_global is not None, "按下应当记下起点")

        self.panel._on_long_press()          # 模拟 350ms 计时到点
        self.assertTrue(self.panel._dragging)

        start = self.panel._press_global
        consumed = self._move(QPoint(70, 65), start + QPoint(40, 25))
        self.assertTrue(consumed, "拖动中的移动要吞掉，别让控件跟着滑")
        self.assertEqual(self.panel.pos(), origin + QPoint(40, 25))

        self.assertTrue(self._release(QPoint(70, 65)), "拖完那一下松手不能再触发按钮")
        self.assertFalse(self.panel._dragging)
        self.assertIsNone(self.panel._press_global)

    def test_quick_click_does_not_move_window(self) -> None:
        origin = self.panel.pos()
        self._press(QPoint(30, 40))
        self.assertFalse(self._release(QPoint(30, 40)), "普通点击的松手要放行给按钮")
        self.assertEqual(self.panel.pos(), origin)
        self.assertFalse(self.panel._dragging)

    def test_move_before_threshold_cancels_long_press(self) -> None:
        self._press(QPoint(30, 40))
        self.assertTrue(self.panel._long_press.isActive())
        start = self.panel._press_global
        # 超过系统的拖拽阈值（默认 10px）→ 判定在拖滑块 / 选文字
        self._move(QPoint(60, 60), start + QPoint(40, 40))
        self.assertFalse(self.panel._long_press.isActive(), "移动过阈值应取消长按计时")
        self.panel._on_long_press()
        self.assertFalse(self.panel._dragging, "取消后不该再进入拖动")

    def test_slider_is_not_a_drag_target(self) -> None:
        """滑块不参与长按拖面板：它按下就跳值，必须留给它自己。"""
        sliders = self.panel.findChildren(qs.QSlider)
        self.assertTrue(sliders, "设置面板里应当有滑块")
        QApplication.sendEvent(
            sliders[0], _mouse(QEvent.Type.MouseButtonPress, QPoint(5, 5), QPoint(5, 5))
        )
        self.assertFalse(
            self.panel._long_press.isActive(), "滑块上的按下不该启动长按拖面板"
        )

    def test_long_press_starts_without_mouse_state(self) -> None:
        self._press(QPoint(10, 10))
        self.panel._on_long_press()
        self.assertTrue(self.panel._dragging)
        self._release(QPoint(10, 10))


if __name__ == "__main__":
    unittest.main()
