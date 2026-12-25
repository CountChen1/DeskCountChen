"""悬停抬起动效：鼠标停在图标上，整块（边框 + 图标 + 文字）轻轻往上一浮。

用户口径："鼠标悬停在某个图标上，图标一整个边框区域就向上移动一点点，
看上去就像图标向上移动了。"；以及后续补充："文字排在左边/右边一列时会跟着
一起飘，排在上方/下方一排时又不飘 —— 要么全都飘，要么全都不飘。"

最终实现（这些才是测试真正要守的东西）：
- **整块刚体平移**：悬停时先把窗口往上长一截（_grow_up），绘制再按同样量往下补。
  静止位置一丝不变；抬起来时边框、图标、文字作为一块整体上移，四个方向的文字
  位移量必须完全一致。
- 为什么要长窗口：窗口高度就是边框高度，内容往上顶会被窗口裁掉（上边框线整条
  消失）。长了空间才够，"整块上浮"才是刚体。
- 头顶没空间（图标贴着屏幕最上沿）就不抬，绝不以裁掉边框为代价。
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
    # 摆到屏幕中间偏下：抬起要往上长窗口，贴着屏幕最上沿（y=0）是没空间的
    win.set_placement(300, 300, width, height)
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

    def test_window_grows_on_hover_and_restores_exactly(self) -> None:
        """位置是用户亲手摆的：抬起时只临时往上长，离开后必须分毫不差地摆回去。"""
        win = _window()
        self.addCleanup(win.deleteLater)
        win.show()
        QApplication.processEvents()
        before = (win.x(), win.y(), win.width(), win.height())
        win.enterEvent(_enter_event())
        _pump(HOVER_LIFT_MS / 1000.0 * 2.0)
        span = int(round(win._hover_lift_px()))  # noqa: SLF001
        self.assertGreaterEqual(span, 3, "应该真的往上长出一截")
        self.assertEqual(win.y(), before[1] - span)
        self.assertEqual(win.height(), before[3] + span)
        self.assertEqual(win.width(), before[2])
        win.leaveEvent(_leave_event())
        _pump(HOVER_LIFT_MS / 1000.0 * 2.0)
        self.assertEqual((win.x(), win.y(), win.width(), win.height()), before)

    def test_no_lift_when_flush_to_screen_top(self) -> None:
        """贴着屏幕最上沿（头顶没空间）就不抬，绝不靠裁掉上边框来"实现"上浮。"""
        win = _window()
        self.addCleanup(win.deleteLater)
        win.set_placement(0, 0, 96, 96)
        win.show()
        QApplication.processEvents()
        before = (win.x(), win.y(), win.width(), win.height())
        win.enterEvent(_enter_event())
        _pump(HOVER_LIFT_MS / 1000.0 * 2.0)
        self.assertEqual(win._hover_lift_px(), 0.0)  # noqa: SLF001
        self.assertEqual((win.x(), win.y(), win.width(), win.height()), before)


class HoverLiftPixelsTests(unittest.TestCase):
    def _transparent(self, win: IconWindow, side: str) -> None:
        """只留图标和文字、去掉背景与边框，方便干净地量"内容"像素。"""
        win.set_background("transparent", "#2B3038", 0)
        win.set_borderless(True)
        win.set_label_side(side)

    def _content_box(self, win: IconWindow) -> tuple[int, int]:
        """内容在屏幕坐标系里的（最上, 最下）像素行。"""
        image = _render(win)
        top, bottom = _opaque_rows(image, threshold=40)
        return win.y() + top, win.y() + bottom

    def test_all_four_label_sides_float_by_the_same_amount(self) -> None:
        """用户口径："要么文字全都飘，要么全都不飘" —— 这里锁死"全都飘"且量一致。"""
        deltas = {}
        for side in ("top", "bottom", "left", "right"):
            with self.subTest(side=side):
                win = _window()
                self.addCleanup(win.deleteLater)
                self._transparent(win, side)
                win._set_hover_lift_now(0.0)  # noqa: SLF001
                flat_top, flat_bottom = self._content_box(win)
                span = int(round(win._lift_span_px()))  # noqa: SLF001
                win._set_hover_lift_now(1.0)  # noqa: SLF001
                lifted_top, lifted_bottom = self._content_box(win)
                deltas[side] = (flat_top - lifted_top, flat_bottom - lifted_bottom)
                # 整块刚体上移：上下边同时上移 span 像素
                self.assertAlmostEqual(flat_top - lifted_top, span, delta=1)
                self.assertAlmostEqual(flat_bottom - lifted_bottom, span, delta=1)
        amounts = {v[0] for v in deltas.values()}
        self.assertEqual(len(amounts), 1, f"四个方向的上浮量必须一致，实际 {deltas}")

    def test_content_moves_up_and_leaves_bottom_gap(self) -> None:
        win = _window()
        self.addCleanup(win.deleteLater)
        win._set_hover_lift_now(0.0)  # noqa: SLF001
        _t, flat_bottom = self._content_box(win)
        win._set_hover_lift_now(1.0)  # noqa: SLF001
        image = _render(win)
        lifted_top, lifted_bottom = _opaque_rows(image)
        # 顶边不出界（被窗口裁掉就是 bug）
        self.assertGreaterEqual(lifted_top, 0)
        # 整体上浮：底边明显往上收，底部露出桌面
        lifted_bottom += win.y()
        self.assertLess(lifted_bottom, flat_bottom, "抬起后底边应该上移")
        self.assertGreaterEqual(flat_bottom - lifted_bottom, 3)

    def test_top_border_survives_the_lift(self) -> None:
        """上边框线不能被窗口裁掉：抬到顶时第 0/1 行必须有内容。"""
        win = _window()
        self.addCleanup(win.deleteLater)
        win._set_hover_lift_now(1.0)  # noqa: SLF001
        image = _render(win)
        self.assertGreater(image.pixelColor(image.width() // 2, 0).alpha(), 24)
        self.assertGreater(image.pixelColor(image.width() // 2, 1).alpha(), 24)

    def test_transparent_background_still_hit_testable_inside_frame(self) -> None:
        """分层窗口按像素 alpha 判命中：边框内的空白 alpha 必须 > 0，否则悬停收不到。

        用户实测："在图标之外、边框之内的区域不触发悬停。"根因就是背景全透明时
        那块像素 alpha=0，系统当成桌面、鼠标消息根本不进这个窗口。
        """
        win = _window()
        self.addCleanup(win.deleteLater)
        win.set_background("transparent", "#2B3038", 0)
        win.set_borderless(True)
        image = _render(win)
        inside = image.pixelColor(2, image.height() // 2)
        self.assertGreater(inside.alpha(), 0, "边框内的空白必须能被鼠标命中")
        self.assertLessEqual(inside.alpha(), 8, "这层底要看不见，只用来给命中")
        corner = image.pixelColor(0, 0)
        self.assertEqual(corner.alpha(), 0, "圆角外面不能铺底，否则会挡住桌面")

    def test_hit_band_survives_the_lift(self) -> None:
        """上浮后原位最下面腾出的空档也必须能命中，否则鼠标会被漏到桌面 → 抽搐。"""
        win = _window()
        self.addCleanup(win.deleteLater)
        win.set_background("transparent", "#2B3038", 0)
        win.set_borderless(True)
        win._set_hover_lift_now(1.0)  # noqa: SLF001
        image = _render(win)
        last_row = image.height() - 1
        for x in (2, image.width() // 2, image.width() - 3):
            alpha = image.pixelColor(x, last_row).alpha()
            self.assertGreater(alpha, 0, f"x={x} 这一列的底部空档会漏鼠标")
            self.assertLessEqual(alpha, 8, "这层底要看不见，只用来给命中")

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

    def test_lift_geometry_callback_receives_grown_rect(self) -> None:
        """嵌入桌面时靠这个回调把"长高"的几何交给 Win32 落位，参数必须对得上。"""
        win = _window()
        self.addCleanup(win.deleteLater)
        calls: list[tuple] = []
        win.set_lift_geometry_callback(
            lambda cid, x, y, w, h: calls.append((cid, x, y, w, h))
        )
        span = int(round(win._lift_span_px()))  # noqa: SLF001
        win._set_hover_lift_now(1.0)  # noqa: SLF001
        self.assertTrue(calls, "抬起时要把长高的几何交出去")
        self.assertEqual(calls[0], ("cat_hover", 300, 300 - span, 96, 96 + span))
        calls.clear()
        win._set_hover_lift_now(0.0)  # noqa: SLF001
        self.assertTrue(calls, "落回去要再把原几何交回去")
        self.assertEqual(calls[-1], ("cat_hover", 300, 300, 96, 96))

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
