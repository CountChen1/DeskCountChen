"""分类图标编辑器：选好图片后裁剪 / 放大缩小 / 旋转，保存为方形或圆形图标。

交互（和常见头像裁剪框一致）：
- 正方形编辑区里显示的就是最终图标；
- 「形状」可以选「正方形」或「圆形」：选圆形时编辑区按圆裁剪，保存出来的
  PNG 四角是透明的，桌面上就是一个圆图标（不用再自己抠图）；
- 「缩放」拉条放大缩小图片；「旋转」拉条任意角度，另有左转 / 右转 90°；
- 在编辑区里按住鼠标拖动，可以移动图片位置（配合缩放即可实现裁剪）；
- 「保存」把编辑区内容渲染成 512×512 的 PNG（框外 / 圆外的部分被裁掉）。
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

CANVAS_PX = 320            # 编辑区边长（逻辑像素）
OUTPUT_PX = 512            # 保存出的图标边长
MAX_SOURCE_PX = 2048       # 过大的原图先缩小，拖动才流畅
ZOOM_MIN, ZOOM_MAX = 10, 400     # 相对"刚好铺满编辑区"的百分比
ROTATE_MIN, ROTATE_MAX = -180, 180

SHAPE_SQUARE = "square"
SHAPE_CIRCLE = "circle"

_CHECKER_A = QColor("#1B1F26")
_CHECKER_B = QColor("#242A33")


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def circle_clip_path(rect: QRectF) -> QPainterPath:
    """``rect`` 的内切圆（圆形图标就是按这条路径裁剪）。"""
    path = QPainterPath()
    path.addEllipse(rect)
    return path


def looks_circular(image: QImage) -> bool:
    """四角都是透明 → 认为这张图本来就是圆形图标（再次编辑时沿用圆形）。"""
    if image.isNull():
        return False
    width, height = image.width(), image.height()
    probes = ((1, 1), (width - 2, 1), (1, height - 2), (width - 2, height - 2))
    for x, y in probes:
        if x < 0 or y < 0 or x >= width or y >= height:
            return False
        if image.pixelColor(x, y).alpha() > 24:
            return False
    return True


class IconCanvas(QWidget):
    """正方形编辑区：显示图片的缩放 / 旋转 / 平移结果；鼠标拖动可移动图片。

    ``shape`` 只影响裁剪：``square`` 用方框，``circle`` 用内切圆（四角透明）。
    """

    def __init__(self, image: QImage, shape: str = SHAPE_SQUARE,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._image = image
        self._zoom = 1.0          # 1.0 = 图片短边刚好铺满编辑区
        self._rotation = 0.0      # 顺时针角度
        self._offset = QPointF(0, 0)
        self._drag_start: QPoint | None = None
        self._offset_start = QPointF(0, 0)
        self._base_scale = CANVAS_PX / float(max(1, min(image.width(), image.height())))
        self._shape = SHAPE_CIRCLE if str(shape) == SHAPE_CIRCLE else SHAPE_SQUARE
        self.setFixedSize(CANVAS_PX, CANVAS_PX)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("按住鼠标拖动，可以移动图片位置")

    # -- 状态 -----------------------------------------------------------------

    @property
    def zoom(self) -> float:
        return self._zoom

    @property
    def rotation(self) -> float:
        return self._rotation

    @property
    def shape(self) -> str:
        return self._shape

    def set_shape(self, shape: str) -> None:
        """正方形 / 圆形：只改裁剪形状，不动旋转；圆形要求图片盖满裁剪圈。"""
        normalized = SHAPE_CIRCLE if str(shape) == SHAPE_CIRCLE else SHAPE_SQUARE
        if normalized == self._shape:
            return
        self._shape = normalized
        if self._shape == SHAPE_CIRCLE and self._zoom < 1.0:
            # 圆形必须被图片完整盖住，缩小到"短边不满一圈"会把圆切出空口子
            self._zoom = 1.0
        self._clamp_offset()
        self.update()

    def set_zoom(self, zoom: float) -> None:
        value = _clamp(float(zoom), ZOOM_MIN / 100.0, ZOOM_MAX / 100.0)
        if self._shape == SHAPE_CIRCLE:
            value = max(1.0, value)   # 圆形：不允许缩到图片盖不住裁剪圈
        self._zoom = value
        self._clamp_offset()
        self.update()

    def set_rotation(self, degrees: float) -> None:
        self._rotation = _clamp(float(degrees), ROTATE_MIN, ROTATE_MAX)
        self._clamp_offset()
        self.update()

    def reset(self) -> None:
        self._zoom = 1.0
        self._rotation = 0.0
        self._offset = QPointF(0, 0)
        self.update()

    def _clamp_offset(self) -> None:
        """拖动范围跟着缩放走，但圆形裁剪永远不许把图片拖出圈外留下空白。

        旧实现上限取 ``max(半个画布, 显示尺寸/2)``：图片只要比画布大一点，就能一路拖到
        "图片上边缘正好压在画布中线"的位置，圆形裁出来就是**上半圈全透明、只有下半圈有图**，
        贴到桌面上看着就是"图片歪在边框下半截"。
        圆形：上限 = ``(显示尺寸 - 画布) / 2``，即最多把图片边缘拖到裁剪圈边缘，绝不露白；
        正方形：保留原来的宽松范围（小图可以自由摆放）。
        """
        extent_w, extent_h = self._display_extent()
        half = CANVAS_PX / 2.0
        if self._shape == SHAPE_CIRCLE:
            limit_x = max(0.0, extent_w / 2.0 - half)
            limit_y = max(0.0, extent_h / 2.0 - half)
        else:
            limit_x = max(half, extent_w / 2.0)
            limit_y = max(half, extent_h / 2.0)
        self._offset = QPointF(_clamp(self._offset.x(), -limit_x, limit_x),
                               _clamp(self._offset.y(), -limit_y, limit_y))

    def _display_extent(self) -> tuple[float, float]:
        """图片在编辑区里的实际显示尺寸（考虑缩放与旋转的包围盒）。"""
        scale = self._base_scale * self._zoom
        width = self._image.width() * scale
        height = self._image.height() * scale
        radians = abs(self._rotation) * math.pi / 180.0
        cos_a, sin_a = abs(math.cos(radians)), abs(math.sin(radians))
        return (width * cos_a + height * sin_a, width * sin_a + height * cos_a)

    # -- 鼠标 -----------------------------------------------------------------

    def _pos(self, ev) -> QPoint:
        getter = getattr(ev, "position", None)
        if callable(getter):
            point = getter()
            return QPoint(int(point.x()), int(point.y()))
        return ev.pos()

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.MouseButton.LeftButton:
            self._drag_start = self._pos(ev)
            self._offset_start = QPointF(self._offset)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        if self._drag_start is not None:
            now = self._pos(ev)
            self._offset = self._offset_start + QPointF(now - self._drag_start)
            self._clamp_offset()
            self.update()
        ev.accept()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        self._drag_start = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        ev.accept()

    # -- 绘制 -----------------------------------------------------------------

    def _shape_rect(self) -> QRectF:
        return QRectF(self.rect())

    def paintEvent(self, ev) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = self.rect()
        cell = 16
        for y in range(0, rect.height(), cell):     # 棋盘格 = 透明区域
            for x in range(0, rect.width(), cell):
                painter.fillRect(x, y, cell, cell,
                                 _CHECKER_A if ((x // cell + y // cell) % 2 == 0) else _CHECKER_B)
        painter.save()
        shape_rect = self._shape_rect()
        if self._shape == SHAPE_CIRCLE:
            painter.setClipPath(circle_clip_path(shape_rect))
        else:
            painter.setClipRect(rect)
        painter.translate(QPointF(rect.center()) + self._offset)
        painter.rotate(self._rotation)
        scale = self._base_scale * self._zoom
        painter.scale(scale, scale)
        painter.drawImage(QPointF(-self._image.width() / 2.0, -self._image.height() / 2.0), self._image)
        painter.restore()
        # 圆形模式：圆外的部分压暗，明确"拖到这里会被裁掉"，方便把主体挪进圈内
        if self._shape == SHAPE_CIRCLE:
            scrim = QPainterPath()
            scrim.addRect(QRectF(rect))
            scrim = scrim.subtracted(circle_clip_path(shape_rect))
            painter.setBrush(QColor(0, 0, 0, 120))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPath(scrim)
        # 形状边界提示：方形实线框，圆形画一圈虚线圈（方便看出哪里会被裁掉）
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._shape == SHAPE_CIRCLE:
            pen = QPen(QColor(255, 255, 255, 150), 1)
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawEllipse(shape_rect.adjusted(0.5, 0.5, -0.5, -0.5))
        else:
            painter.setPen(QPen(QColor(255, 255, 255, 130), 1))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
        painter.end()

    def render(self, size: int = OUTPUT_PX) -> QImage:
        """把编辑区内容渲染成 ``size × size`` 的透明底图片（最终图标）。"""
        image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        if self._shape == SHAPE_CIRCLE:
            painter.setClipPath(circle_clip_path(QRectF(0, 0, size, size)))
        factor = size / float(CANVAS_PX)
        painter.translate(size / 2.0 + self._offset.x() * factor, size / 2.0 + self._offset.y() * factor)
        painter.rotate(self._rotation)
        scale = self._base_scale * self._zoom * factor
        painter.scale(scale, scale)
        painter.drawImage(QPointF(-self._image.width() / 2.0, -self._image.height() / 2.0), self._image)
        painter.end()
        return image


class IconEditorDialog(QDialog):
    """图标编辑对话框：``exec()`` 返回 Accepted 后用 :meth:`result_image` 取结果。"""

    def __init__(self, image: QImage, title: str = "编辑图标图片",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setModal(True)
        self._result: QImage | None = None
        # 原本就是圆形的图片（四角透明）再次编辑时默认沿用圆形
        initial_shape = SHAPE_CIRCLE if looks_circular(image) else SHAPE_SQUARE

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(14)
        self._canvas = IconCanvas(image, initial_shape)
        layout.addWidget(self._canvas, 0, Qt.AlignmentFlag.AlignTop)

        side = QVBoxLayout()
        side.setSpacing(10)
        heading = QLabel("裁剪 / 放大缩小 / 旋转")
        style = heading.styleSheet()
        heading.setStyleSheet(style + "font-weight: 600;")
        side.addWidget(heading)

        shape_row = QHBoxLayout()
        shape_name = QLabel("形状")
        shape_name.setMinimumWidth(34)
        self._shape_group = QButtonGroup(self)
        self._shape_group.setExclusive(True)
        self._square_button = QPushButton("正方形")
        self._circle_button = QPushButton("圆形")
        for index, button in enumerate((self._square_button, self._circle_button)):
            button.setCheckable(True)
            self._shape_group.addButton(button, index)
            shape_row.addWidget(button)
        shape_row.addStretch(1)
        self._shape_group.idClicked.connect(self._on_shape_clicked)
        side.addLayout(shape_row)
        self._sync_shape_buttons()

        self._zoom_label = QLabel()
        self._zoom = self._slider(ZOOM_MIN, ZOOM_MAX, 100, self._on_zoom)
        side.addLayout(self._row("缩放", self._zoom, self._zoom_label, "%"))

        self._rotate_label = QLabel()
        self._rotate = self._slider(ROTATE_MIN, ROTATE_MAX, 0, self._on_rotate)
        side.addLayout(self._row("旋转", self._rotate, self._rotate_label, "°"))

        turn_row = QHBoxLayout()
        left = QPushButton("左转 90°")
        left.clicked.connect(lambda: self._turn(-90))
        right = QPushButton("右转 90°")
        right.clicked.connect(lambda: self._turn(90))
        fit = QPushButton("适应窗口")
        fit.clicked.connect(self._fit)
        for btn in (left, right, fit):
            turn_row.addWidget(btn)
        side.addLayout(turn_row)

        self._tip = QLabel()
        self._tip.setWordWrap(True)
        side.addWidget(self._tip)
        side.addStretch(1)

        buttons = QHBoxLayout()
        save = QPushButton("保存")
        save.setDefault(True)
        save.clicked.connect(self.accept)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(save)
        buttons.addWidget(cancel)
        side.addLayout(buttons)
        layout.addLayout(side)
        self._update_tip()
        self._sync_zoom_range()

    # -- 形状 -----------------------------------------------------------------

    @property
    def shape(self) -> str:
        return self._canvas.shape

    def _sync_shape_buttons(self) -> None:
        circle = self._canvas.shape == SHAPE_CIRCLE
        self._circle_button.setChecked(circle)
        self._square_button.setChecked(not circle)

    def _on_shape_clicked(self, index: int) -> None:
        self.set_shape(SHAPE_CIRCLE if index == 1 else SHAPE_SQUARE)

    def set_shape(self, shape: str) -> None:
        self._canvas.set_shape(shape)
        self._sync_shape_buttons()
        self._sync_zoom_range()
        self._update_tip()

    def _sync_zoom_range(self) -> None:
        """圆形时缩放下限锁到 100%：再缩小图片就盖不满裁剪圈，会切出空白。"""
        low = 100 if self._canvas.shape == SHAPE_CIRCLE else ZOOM_MIN
        self._zoom.setMinimum(low)
        if self._zoom.value() < low:
            self._zoom.setValue(low)
        self._zoom_label.setText(f"{self._zoom.value()}%")

    def _update_tip(self) -> None:
        if self._canvas.shape == SHAPE_CIRCLE:
            self._tip.setText("现在是圆形图标：虚线圈里才是保存后显示的部分；\n"
                              "在编辑区里拖动图片可移动位置（图片会一直盖满整个圆），圆外会被裁掉。")
        else:
            self._tip.setText("现在是正方形图标：在左边方框里拖动图片可移动位置；\n"
                              "方框里的内容就是保存后的图标。")

    # -- 内部 -----------------------------------------------------------------

    @staticmethod
    def _slider(low: int, high: int, value: int, handler) -> QSlider:
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(low, high)
        slider.setValue(value)
        slider.setMinimumWidth(190)
        slider.valueChanged.connect(handler)
        return slider

    @staticmethod
    def _row(title: str, slider: QSlider, label: QLabel, unit: str) -> QHBoxLayout:
        row = QHBoxLayout()
        name = QLabel(title)
        name.setMinimumWidth(34)
        label.setMinimumWidth(52)
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        label.setText(f"{slider.value()}{unit}")
        row.addWidget(name)
        row.addWidget(slider)
        row.addWidget(label)
        return row

    def _on_zoom(self, value: int) -> None:
        self._zoom_label.setText(f"{value}%")
        self._canvas.set_zoom(value / 100.0)

    def _on_rotate(self, value: int) -> None:
        self._rotate_label.setText(f"{value}°")
        self._canvas.set_rotation(value)

    def _turn(self, degrees: int) -> None:
        """左转 / 右转 90°：换算到拉条的 -180 ~ 180 范围里。"""
        rotated = self._canvas.rotation + degrees
        rotated = ((rotated + 180.0) % 360.0) - 180.0
        self._rotate.setValue(int(round(rotated)))

    def _fit(self) -> None:
        self._canvas.reset()
        self._zoom.blockSignals(True)
        self._zoom.setValue(100)
        self._zoom.blockSignals(False)
        self._zoom_label.setText("100%")
        self._rotate.blockSignals(True)
        self._rotate.setValue(0)
        self._rotate.blockSignals(False)
        self._rotate_label.setText("0°")

    def result_image(self) -> QImage | None:
        return self._result

    def accept(self) -> None:  # noqa: N802
        try:
            self._result = self._canvas.render()
        except Exception:  # noqa: BLE001 - 渲染失败就不保存，交给调用方提示
            self._result = None
        super().accept()
