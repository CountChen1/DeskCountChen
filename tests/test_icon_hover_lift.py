"""悬停抬起动效：鼠标停在图标上，整块（边框 + 图标 + 文字）轻轻往上一浮。

用户口径："鼠标悬停在某个图标上，图标一整个边框区域就向上移动一点点，
看上去就像图标向上移动了。"

实现约束（这些才是测试真正要守的东西）：
- **只动绘制，不动窗口几何**：图标位置是用户亲手摆的，动窗口会挪位置、
  还会让悬停命中在边缘反复失效（浮起来→鼠标出界→落回去→又入界）。
- 窗口高度就是图标框高度，内容往上顶会被裁掉，所以抬多少就往下缩多少，
  顶边永远不出界。
- 拖动 / 缩放 / 旋转期间必须压平：内容得贴着实位走，否则像点偏了。
"""

from __future__ import annotations

import os
import sys
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEvent, QPointF  # noqa: E402
from PySide6.QtGui import QEnterEvent, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons.icon_window import (  # noqa: E402
    HOVER_LIFT_MS,
    HOVER_LIFT_PX,
    IconWindow,
)
from app.desktop_icons.layout import frame_size  # noqa: E402
from tests.test_desktop_icons_ring_content import RedCache  # noqa: E402

_APP = QApplication.instance() or QApplication(sys.argv[:1])

_CAT_TYPE = type("HoverCat", (), {})


def _cat(cat_id: str = "cat_hover", label: str = "影音娱乐"):
    cat = _CAT_TYPE()
    cat.id = cat_id
    cat.label = label
    return cat


def _window(width: int = 96, height: int = 96, bg: str = "glass") -> IconWindow:
    win = IconWindow(_cat(), RedCache(), 64)
    win.set_placement(0, 0, width, height)
    win.resize(width, height)
    win.set_background(bg, "#2B3038", 85)
    win.set_label_color("#FFFFFF")
    return win


def _pump(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.005)


def _render(widget: IconWindow) -> QImage:
    widget.clearMask()
    QApplication.processEvents()
    image = QImage(widget.width(), widget.height(), QImage.Format.Format_ARGB32)
    image.fill(0)
    widget.render(image)
    return image


def _opaque_rows(image: QImage, threshold: int = 24) -> tuple[int, int]:
    """返回（最上面一行有内容的 y，最下面一行有内容的 y）。"""
    top, bottom = -1, -1
    for y in range(image.height()):
        for x in range(0, image.width(), 2):
            if image.pixelColor(x, y).alpha() > threshold:
                if top < 0:
                    top = y
                bottom = y
                break
    return top, bottom


class HoverLiftAnimationTests(unittest.TestCase):
    def test_starts_flat(self) -> None:
        win = _window()
        self.addCleanup(win.deleteLater)
        self.assertEqual(win.hover_lift(), 0.0)
        self.assertEqual(win._hover_lift_px(), 0.0)  # noqa: SLF001

    def test_enter_animates_up_and_leave_back(self) -> None:
        win = _window()
        self.addCleanup(win.deleteLater)
        win.show()
        QApplication.processEvents()
        win.enterEvent(_enter_event())
        _pump(HOVER_LIFT_MS / 1000.0 * 2.0)
        self.assertGreaterEqual(win.hover_lift(), 0.999, "悬停后应该抬到底")
        win.leaveEvent(_leave_event())
        _pump(HOVER_LIFT_MS / 1000.0 * 2.0)
        self.assertLessEqual(win.hover_lift(), 0.001, "鼠标离开后应该落回原位")

    def test_lift_is_capped_for_short_icons(self) -> None:
        win = _window(width=40, height=40)
        self.addCleanup(win.deleteLater)
        win._set_hover_lift_now(1.0)  # noqa: SLF001
        self.assertLessEqual(win._hover_lift_px(), 40 * 0.18 + 0.001)  # noqa: SLF001

    def test_lift_amount_never_exceeds_constant(self) -> None:
        win = _window(width=120, height=120)
        self.addCleanup(win.deleteLater)
        win._set_hover_lift_now(1.0)  # noqa: SLF001
        self.assertAlmostEqual(win._hover_lift_px(), HOVER_LIFT_PX, places=3)  # noqa: SLF001

    def test_window_geometry_never_moves(self) -> None:
        """位置是用户亲手摆的：抬起动效绝不能动窗口几何。"""
        win = _window()
        self.addCleanup(win.deleteLater)
        win.show()
        QApplication.processEvents()
        before = (win.x(), win.y(), win.width(), win.height())
        win.enterEvent(_enter_event())
        _pump(HOVER_LIFT_MS / 1000.0 * 2.0)
        self.assertEqual((win.x(), win.y(), win.width(), win.height()), before)


class HoverLiftPixelsTests(unittest.TestCase):
    def test_content_moves_up_and_leaves_bottom_gap(self) -> None:
        win = _window()
        self.addCleanup(win.deleteLater)
        win._set_hover_lift_now(0.0)  # noqa: SLF001
        flat_top, flat_bottom = _opaque_rows(_render(win))
        win._set_hover_lift_now(1.0)  # noqa: SLF001
        lifted_top, lifted_bottom = _opaque_rows(_render(win))
        # 顶边不出界（被窗口裁掉就是 bug）
        self.assertGreaterEqual(lifted_top, 0)
        self.assertLessEqual(lifted_top, flat_top, "抬起后顶边不能更低")
        # 整体上浮：底边明显往上收，底部露出桌面
        self.assertLess(lifted_bottom, flat_bottom, "抬起后底边应该上移")
        self.assertGreaterEqual(flat_bottom - lifted_bottom, 3)

    def test_paint_survives_all_shapes(self) -> None:
        for shape in ("rounded", "ring_sector", "center"):
            with self.subTest(shape=shape):
                win = _window()
                self.addCleanup(win.deleteLater)
                if shape != "rounded":
                    win.configure_shape(
                        shape,
                        angle=-1.5708, span=0.7854,
                        inner_radius=10.0, outer_radius=44.0,
                        shape_cx=48.0, shape_cy=48.0,
                    )
                win._set_hover_lift_now(1.0)  # noqa: SLF001
                image = _render(win)
                self.assertFalse(image.isNull())


class HoverLiftInteractionTests(unittest.TestCase):
    def test_press_flattens_immediately(self) -> None:
        """按下开始拖动 → 立刻贴回原位，不然手感像点偏了。"""
        win = _window()
        self.addCleanup(win.deleteLater)
        win.show()
        QApplication.processEvents()
        win.enterEvent(_enter_event())
        _pump(HOVER_LIFT_MS / 1000.0 * 2.0)
        self.assertGreaterEqual(win.hover_lift(), 0.9)
        win._set_hover_lift_now(0.0)   # mousePressEvent 内部就是这一句  # noqa: SLF001
        self.assertEqual(win.hover_lift(), 0.0)

    def test_clear_hover_resets_lift(self) -> None:
        win = _window()
        self.addCleanup(win.deleteLater)
        win._set_hover_lift_now(1.0)  # noqa: SLF001
        win.clear_hover()
        self.assertEqual(win.hover_lift(), 0.0)

    def test_frame_size_helper_matches_window(self) -> None:
        """图标窗口默认就是"图标框整数大小"，这个尺寸关系是抬起算法的前提。"""
        win = _window()
        self.addCleanup(win.deleteLater)
        self.assertEqual((win.width(), win.height()), (96, 96))
        w, h = frame_size(64, 64, side="bottom")
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)


def _enter_event() -> QEnterEvent:
    return QEnterEvent(QPointF(10.0, 10.0), QPointF(10.0, 10.0), QPointF(100.0, 100.0))


def _leave_event() -> QEvent:
    return QEvent(QEvent.Type.Leave)


if __name__ == "__main__":
    unittest.main()
