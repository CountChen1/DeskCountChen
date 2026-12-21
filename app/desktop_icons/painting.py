"""嵌入桌面的半透明窗口：刷新自愈（"改了配置屏幕却不变"的统一根因）。

真机矩阵探针（tests/probe_embed_matrix.py，Win10 19045 + PySide6 6.12）结论：

- 不透明窗口 ``SetParent`` 进桌面 WorkerW 后 ``QWindow.isExposed()==True``，
  ``repaint()`` / ``update()`` 正常进入 ``paintEvent``；
- 半透明（``WA_TranslucentBackground``）窗口 ``show()`` 之后再 ``SetParent``，
  ``isExposed()==False``：Qt 认为窗口不可见，``repaint()`` / ``update()``
  直接空转，**连 paintEvent 都不进**——拖动 / 旋转 / 缩放 / 背景设置的代码
  全都执行、配置全都落盘，屏幕却一个像素都不变；
- 有无 mask 无关；``place_child`` / ``raise_child`` / Win+D 都不改变该状态；
- ``hide()`` → ``show()`` 一次后 Qt 重新 exposed，之后 ``repaint()`` 持续有效。

桌面图标层的所有窗口都是半透明的，因此每次刷新前都要自检：Qt 拒绝绘制时先
恢复 exposed，再重绘。恢复动作（hide → show → 重新落位）由 overlay 注入，窗口类
自身不关心桌面层细节。
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QWidget


def centered_pixmap(pixmap: QPixmap, box: QRect, dpr: float) -> tuple[QPixmap, QPoint]:
    """把图片备到"物理像素够用"的分辨率，并算出它在 ``box`` 里居中的位置。

    为什么要按 dpr 备像素（2026-12-21 用户反馈"上传的图片保存后很模糊"）：
    图标窗口的尺寸是逻辑像素，125% 屏上 64 逻辑像素要占 80 个物理像素。如果只把
    512 的图缩到 64（逻辑）再交给 Qt 放大 1.25 倍上屏，等于用 64 个采样点铺满
    80 个像素，画面就是糊的。这里先缩到 ``box.w * dpr``（80 个真实像素），再打上
    ``dpr`` 标记让 Qt 按逻辑尺寸摆放——采样比 1:1，清晰度回到原始图该有的水平。

    Args:
        pixmap: 源图（任意分辨率、任意 dpr）。
        box: 目标盒子（逻辑坐标）。
        dpr: 屏幕缩放（``widget.devicePixelRatioF()``，最小按 1 处理）。

    Returns:
        ``(target, pos)``：``target`` 已按 dpr 备好像素并带 dpr 标记；``pos`` 是
        逻辑坐标下按整数对齐的左上角（左右间距用同一个整数算，保证对称）。
    """
    if pixmap is None or pixmap.isNull() or box.width() <= 0 or box.height() <= 0:
        return pixmap, box.topLeft()
    scale = max(1.0, float(dpr or 1.0))
    dev_w = max(1, int(round(box.width() * scale)))
    dev_h = max(1, int(round(box.height() * scale)))
    target = pixmap.scaled(
        dev_w, dev_h,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    target.setDevicePixelRatio(scale)
    size = target.deviceIndependentSize()
    width = int(round(size.width()))
    height = int(round(size.height()))
    pos = QPoint(
        box.x() + (box.width() - width) // 2,
        box.y() + (box.height() - height) // 2,
    )
    return target, pos


def paint_dead(widget: QWidget) -> bool:
    """Qt 是否正在拒绝为该窗口绘制（可见但未 exposed）。"""
    try:
        if not widget.isVisible():
            return False
        handle = widget.windowHandle()
        return handle is not None and not handle.isExposed()
    except RuntimeError:
        # C++ 对象已销毁（deleteLater 之后仍收到排队事件）
        return False
    except Exception:  # noqa: BLE001 - 任何查询失败都按"可绘制"处理，不阻断重绘
        return False


def refresh(widget: QWidget, recovery: Callable[[], None] | None) -> None:
    """带自愈的同步重绘：Qt 拒绝绘制时先恢复 exposed，再 ``repaint()``。"""
    if recovery is not None and paint_dead(widget):
        recovery()
    widget.repaint()
