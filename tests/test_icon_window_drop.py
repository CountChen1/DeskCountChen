"""分类图标接收拖放（2026-12-22）。

用户口径：抽屉面板点一下就失焦消失、当不了拖放目标，所以落点是**桌面分类图标**。
拖动经过图标时整圈亮蓝；松手把本地路径通过 ``files_dropped`` 交给 controller。
只声明 CopyAction——真正的移动 / 建快捷方式由 controller 自己做，让系统再替我们
搬一次会把源文件删掉。

注：这里用鸭子类型的假事件驱动 ``dragEnterEvent`` / ``dropEvent``——Qt 里手工
构造 QDragEnterEvent 已被标记 deprecated（dropAction 语义也不可控），而真实
OLE 拖放要在真实桌面上才有。假事件覆盖的是我们自己的判断逻辑。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QMimeData, Qt, QUrl  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons.icon_window import IconWindow  # noqa: E402


class _Cat:
    id = "cat_a"
    label = "社交通讯"
    dir = "社交通讯"
    visible = True


class _Cache:
    """IconWindow 只用到这两个入口；给 None 表示"没图，画默认图标"。"""

    def category_pixmap(self, *_a, **_k):
        return None

    def default_icon(self, *_a, **_k):
        return None

    def invalidate(self, *_a, **_k):
        pass

    def invalidate_dir(self, *_a, **_k):
        pass


class _Event:
    """假拖放事件：只实现 IconWindow 用到的那几个方法。"""

    def __init__(self, mime=None) -> None:
        self._mime = mime
        self.accepted = None
        self.action = None

    def mimeData(self):  # noqa: N802 - 对齐 Qt 命名
        return self._mime

    def setDropAction(self, action) -> None:  # noqa: N802
        self.action = action

    def accept(self) -> None:
        self.accepted = True

    def ignore(self) -> None:
        self.accepted = False


def _mime(*paths) -> QMimeData:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    return mime


_APP = QApplication.instance() or QApplication(sys.argv[:1])


class DropOnIconTests(unittest.TestCase):
    def setUp(self) -> None:
        self.win = IconWindow(_Cat(), _Cache(), 64, None)
        self.win.resize(96, 120)

    def tearDown(self) -> None:
        self.win.deleteLater()

    def test_accepts_drops(self) -> None:
        self.assertTrue(self.win.acceptDrops(), "图标必须是合法拖放目标")

    def test_drag_enter_highlights_and_requests_copy(self) -> None:
        ev = _Event(_mime("C:/x/微信.lnk"))
        self.win.dragEnterEvent(ev)
        self.assertTrue(ev.accepted)
        self.assertEqual(ev.action, Qt.DropAction.CopyAction,
                         "只声明复制：移动由 controller 自己做，别让系统再搬一次")
        self.assertTrue(self.win._drop_active, "悬停时要亮起来")

    def test_drag_move_keeps_accepting(self) -> None:
        ev = _Event(_mime("C:/x/微信.lnk"))
        self.win.dragMoveEvent(ev)
        self.assertTrue(ev.accepted)

    def test_drag_leave_clears_highlight(self) -> None:
        self.win.dragEnterEvent(_Event(_mime("C:/x/微信.lnk")))
        self.win.dragLeaveEvent(_Event())
        self.assertFalse(self.win._drop_active)

    def test_drop_emits_paths_and_clears_highlight(self) -> None:
        got: list[tuple[str, list[str]]] = []
        self.win.files_dropped.connect(lambda cid, paths: got.append((cid, list(paths))))
        ev = _Event(_mime("C:/x/微信.lnk", "C:/x/报表.xlsx"))
        self.win.dragEnterEvent(ev)
        self.win.dropEvent(ev)
        self.assertTrue(ev.accepted)
        self.assertEqual(got, [("cat_a", ["C:/x/微信.lnk", "C:/x/报表.xlsx"])])
        self.assertFalse(self.win._drop_active, "松手后要取消高亮")

    def test_drop_without_urls_is_ignored(self) -> None:
        got = []
        self.win.files_dropped.connect(lambda cid, paths: got.append(cid))
        mime = QMimeData()
        mime.setText("纯文本，不是文件")
        ev = _Event(mime)
        self.win.dropEvent(ev)
        self.assertFalse(ev.accepted)
        self.assertEqual(got, [])

    def test_remote_urls_are_ignored(self) -> None:
        mime = QMimeData()
        mime.setUrls([QUrl("https://example.com/a.png")])
        ev = _Event(mime)
        self.win.dragEnterEvent(ev)
        self.assertFalse(ev.accepted)
        self.assertFalse(self.win._drop_active)

    def test_empty_mime_is_ignored(self) -> None:
        ev = _Event(None)
        self.win.dragEnterEvent(ev)
        self.assertFalse(ev.accepted)


if __name__ == "__main__":
    unittest.main()
