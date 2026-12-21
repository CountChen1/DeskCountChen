"""右键菜单 / 设置浮窗"点击外面自动关闭"兜底轮询。

图标层窗口被 ``SetParent`` 到 WorkerW，本身不抢焦点；QMenu 或设置浮窗弹出后，
点击 Windows 桌面属于原生窗口点击，Qt 收不到对应的激活/失焦事件，菜单不会自己关。
这里复用面板验证过的方案：高频轮询 ``GetAsyncKeyState`` 高位，检测“抬起→按下”
的瞬间；若落点不在菜单 / 浮窗（含子菜单、从里面打开的对话框）内，就判定为外部
点击并请求关闭——和桌面空白处右键菜单"点别处就关"一致。

判据与红线：
- 宽限期 250ms：忽略打开菜单的那一下点击；
- 落点在菜单 / 浮窗 / 子菜单 / 对话框内一律不关；
- 任何一步判定失败按"在菜单内"处理，宁可不关绝不误关。
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Protocol

from PySide6.QtCore import QObject, QPoint, QRect, QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QDialog, QMenu

from app.win32 import input_watch

logger = logging.getLogger(__name__)

CLICK_POLL_MS = 40
GRACE_MS = 250


class MenuInputSource(Protocol):
    def left_button_state(self) -> tuple[bool, bool]: ...

    def cursor_pos(self) -> QPoint: ...


class SystemMenuInputSource:
    """系统输入源：按键走 Win32，坐标走 Qt（逻辑坐标，与 QMenu 同一坐标系）。"""

    def left_button_state(self) -> tuple[bool, bool]:
        return input_watch.left_button_state()

    def cursor_pos(self) -> QPoint:
        return QCursor.pos()


class MenuDismissWatcher(QObject):
    """菜单 / 设置浮窗可见期间的外部点击轮询器。"""

    dismissed = Signal()

    def __init__(
        self,
        menus_provider: Callable[[], list[Any]],
        source: MenuInputSource | None = None,
        parent: QObject | None = None,
        interval_ms: int = CLICK_POLL_MS,
        grace_ms: int = GRACE_MS,
    ) -> None:
        super().__init__(parent)
        self._menus_provider = menus_provider
        self.source = source or SystemMenuInputSource()
        self.interval_ms = max(20, int(interval_ms))
        self.grace_ms = max(0, int(grace_ms))
        self._timer = QTimer(self)
        self._timer.setInterval(self.interval_ms)
        self._timer.timeout.connect(self._tick)
        self._prev_down = False
        self._grace_until = 0.0
        self._fired = False

    def start(self) -> None:
        self._fired = False
        self._grace_until = time.monotonic() + self.grace_ms / 1000.0
        try:
            down, _ = self.source.left_button_state()
        except Exception:  # noqa: BLE001
            down = False
        self._prev_down = bool(down)
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def is_running(self) -> bool:
        return self._timer.isActive()

    def _tick(self) -> None:
        if self.poll_once():
            self._fired = True
            self.stop()
            self.dismissed.emit()

    def poll_once(self, now: float | None = None) -> bool:
        """做一次判定；返回 True 表示应当关闭菜单。"""
        if self._fired:
            return False
        now = time.monotonic() if now is None else float(now)
        try:
            down, pressed_since = self.source.left_button_state()
        except Exception as exc:  # noqa: BLE001
            logger.debug("读取鼠标按键状态失败: %s", exc)
            down, pressed_since = False, False
        pressed = bool(pressed_since or (down and not self._prev_down))
        self._prev_down = bool(down)
        if now < self._grace_until:
            return False
        return bool(pressed and not self._point_inside_menus())

    def _visible_menus(self) -> list[Any]:
        """本次判定视为"菜单内部"的全部控件。

        - 调用方指定的本体（QMenu 或右键设置浮窗）；
        - 任何可见的 QMenu（子菜单是独立顶层窗口）；
        - 从菜单 / 浮窗里打开的对话框（取色框、图标编辑器……）：这些是同一次操作的
          一部分，在里面点击不能把菜单关掉。
        判定失败按"在菜单内"处理，宁可不关绝不误关。
        """
        widgets: list[Any] = []
        try:
            widgets = [widget for widget in (self._menus_provider() or []) if widget is not None]
        except Exception:  # noqa: BLE001
            widgets = []
        try:
            modal = QApplication.activeModalWidget()
            if modal is not None and modal not in widgets:
                widgets.append(modal)
            for widget in QApplication.topLevelWidgets():
                if widget.isVisible() and isinstance(widget, (QMenu, QDialog)) and widget not in widgets:
                    widgets.append(widget)
        except Exception:  # noqa: BLE001
            pass
        return [widget for widget in widgets if widget.isVisible()]

    def _point_inside_menus(self) -> bool:
        """落点在任何"菜单内部"控件内则视为内部操作；判定失败按"在菜单内"。"""
        try:
            pos = self.source.cursor_pos()
            widgets = self._visible_menus()
            if not widgets:
                return True
            for widget in widgets:
                rect: QRect = widget.geometry()
                if rect.isValid() and rect.contains(pos):
                    return True
            return False
        except Exception as exc:  # noqa: BLE001
            logger.debug("菜单落点判定失败（按菜单内处理）: %s", exc)
            return True
