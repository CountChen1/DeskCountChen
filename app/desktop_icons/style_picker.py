"""图标风格选择浮窗（右键设置 → 「风格选择」按钮弹出来的那个）。

两种做法里选了"独立浮窗"：面板里那行按钮本来就挤，风格 + 12 张图塞进去会把
右键菜单拉得比屏幕还高。浮窗是 ``QDialog``（非模态、无边框、置顶），这样
``MenuDismissWatcher`` 会自动把它算作"菜单内部"（它把可见的顶层 QDialog 一律
视作菜单的一部分），点它不会把设置面板关掉，点它以外的地方两边一起关。

交互：
- 顶部五套风格按钮，点一下切换下面那组图；
- 中间是该风格的 12 张分类图（4 列 × 3 行），**单击一张就换掉当前图标**，
  不经过裁剪编辑器；当前分类对应的那张带高亮框与「本类」角标；
- Esc / 点浮窗外面 关闭。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication, QIcon, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.desktop_icons import preset_icons

logger = logging.getLogger(__name__)

PANEL_WIDTH = 384
THUMB_PX = 72
GRID_COLUMNS = 4
#: 风格按钮一行放几个（现在有 8 套风格，一行放不下，必须换行排）
STYLE_COLUMNS = 4
#: 浮窗与被它"跟着"的设置面板之间留的空隙
PICKER_GAP_PX = 10

_BTN_QSS = """
QPushButton {
    background: rgba(255,255,255,0.06);
    border: 1px solid rgba(255,255,255,0.14);
    border-radius: 7px;
    padding: 5px 8px;
    color: #EDF1F7;
    font-size: 12px;
}
QPushButton:hover { background: rgba(255,255,255,0.16); }
QPushButton:checked {
    background: #6265FF;
    border-color: #8E90FF;
    color: #FFFFFF;
}
"""

_PANEL_QSS = """
QFrame#picker_panel {
    background: #22262E;
    border: 1px solid rgba(255,255,255,0.18);
    border-radius: 12px;
}
QLabel#picker_title { color: #FFFFFF; font-size: 13px; font-weight: 600; }
QLabel#picker_hint { color: rgba(237,241,247,0.55); font-size: 11px; }
QLabel#thumb_caption { color: rgba(237,241,247,0.75); font-size: 10px; }
QToolButton {
    background: transparent;
    border: 2px solid transparent;
    border-radius: 10px;
    padding: 2px;
}
QToolButton:hover { border-color: rgba(255,255,255,0.35); background: rgba(255,255,255,0.08); }
QToolButton[current="true"] { border-color: #6265FF; background: rgba(98,101,255,0.18); }
QScrollArea { background: transparent; border: none; }
"""


class IconStylePicker(QDialog):
    """风格选择浮窗：八套风格，每套按各自覆盖的分类出图（老五套 12 张，新三套 7 张）。"""

    #: 用户单击了某张图：参数是该图片的绝对路径
    picked = Signal(str)

    def __init__(self, cat_label: str = "", parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setWindowTitle("风格选择")
        self.setStyleSheet(_PANEL_QSS)
        self.setFixedWidth(PANEL_WIDTH)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)

        self._cat_label = str(cat_label or "")
        self._current_slug = preset_icons.slug_for_label(self._cat_label)
        self._style = preset_icons.STYLE_IDS[0] if preset_icons.STYLE_IDS else ""
        self._style_buttons: dict[str, QPushButton] = {}
        self._thumb_buttons: list[QToolButton] = []

        panel = QFrame(self)
        panel.setObjectName("picker_panel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(panel)
        body = QVBoxLayout(panel)
        body.setContentsMargins(12, 10, 12, 10)
        body.setSpacing(8)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title = QLabel("风格选择")
        title.setObjectName("picker_title")
        title_row.addWidget(title)
        hint = QLabel("单击图片直接换成这个图标")
        hint.setObjectName("picker_hint")
        title_row.addWidget(hint)
        title_row.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.setStyleSheet(_BTN_QSS)
        close_btn.setToolTip("关掉风格浮窗（图标设置面板保持打开）")
        close_btn.clicked.connect(self.close)
        title_row.addWidget(close_btn)
        body.addLayout(title_row)

        style_row = QGridLayout()
        style_row.setSpacing(6)
        for index, (style_id, name) in enumerate(preset_icons.STYLES):
            btn = QPushButton(name)
            btn.setCheckable(True)
            btn.setChecked(style_id == self._style)
            btn.setStyleSheet(_BTN_QSS)
            btn.setToolTip(f"看「{name}」这套的全部图标")
            btn.clicked.connect(lambda _checked=False, s=style_id: self.set_style(s))
            self._style_buttons[style_id] = btn
            style_row.addWidget(btn, index // STYLE_COLUMNS, index % STYLE_COLUMNS)
        body.addLayout(style_row)

        self._grid_host = QWidget()
        self._grid = QGridLayout(self._grid_host)
        self._grid.setSpacing(6)
        self._grid.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(self._grid_host)
        scroll.setFixedHeight(self._grid_height())
        self._scroll = scroll
        body.addWidget(scroll)

        self._rebuild_grid()

    # -- 对外 ---------------------------------------------------------------

    def style(self) -> str:
        return self._style

    def set_style(self, style_id: str) -> None:
        """切换风格（同步按钮选中态、重建图片区、按新格数调整高度）。"""
        if style_id not in preset_icons.STYLE_NAMES or style_id == self._style:
            return
        self._style = style_id
        for key, btn in self._style_buttons.items():
            btn.setChecked(key == style_id)
        self._rebuild_grid()
        self._apply_grid_height()

    def thumbs(self) -> list[QToolButton]:
        """当前风格下的图片按钮（单测用）。"""
        return list(self._thumb_buttons)

    def popup_left_of(self, anchor: QRect) -> None:
        """贴着 ``anchor``（设置面板的屏幕矩形）左侧弹出，放不下就摆到右侧。"""
        self.adjustSize()
        width, height = self.width(), max(self.height(), self.sizeHint().height())
        screen = QGuiApplication.screenAt(anchor.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        x = anchor.left() - width - PICKER_GAP_PX
        if x < area.left():
            x = anchor.right() + PICKER_GAP_PX
        x = max(area.left(), min(x, area.right() - width))
        y = max(area.top(), min(anchor.top(), area.bottom() - height))
        self.move(QPoint(int(x), int(y)))
        self.show()
        self.raise_()

    # -- 内部 ---------------------------------------------------------------

    def _grid_height(self) -> int:
        """图片区高度：按**当前风格实际有几张图**算行数（每套覆盖张数不再固定）。"""
        count = len(preset_icons.icons_in_style(self._style))
        rows = max(1, (count + GRID_COLUMNS - 1) // GRID_COLUMNS)
        cell = THUMB_PX + 26  # 图 + 分类名
        return rows * cell + (rows - 1) * 6 + 4

    def _apply_grid_height(self) -> None:
        """换风格后图片区张数可能变（12 → 7），高度跟着重算并让浮窗收紧。"""
        scroll = getattr(self, "_scroll", None)
        if scroll is None:
            return
        scroll.setFixedHeight(self._grid_height())
        if self.isVisible():
            self.adjustSize()

    def _rebuild_grid(self) -> None:
        """按当前风格重排图片区。"""
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._thumb_buttons = []

        for pos, (slug, name, path) in enumerate(preset_icons.icons_in_style(self._style)):
            cell = QWidget()
            cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(2)

            btn = QToolButton()
            btn.setIcon(QIcon(QPixmap(str(path))))
            btn.setIconSize(QSize(THUMB_PX, THUMB_PX))
            btn.setFixedSize(QSize(THUMB_PX + 8, THUMB_PX + 8))
            caption = name
            if self._current_slug is not None and slug == self._current_slug:
                btn.setProperty("current", "true")
                caption = f"{name}（本类）"
            btn.setToolTip(f"{caption} · {preset_icons.STYLE_NAMES.get(self._style, '')}\n单击立即换图标")
            btn.clicked.connect(lambda _checked=False, p=str(path): self._on_pick(p))
            self._thumb_buttons.append(btn)

            label = QLabel(caption)
            label.setObjectName("thumb_caption")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)

            cell_layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)
            cell_layout.addWidget(label, 0, Qt.AlignmentFlag.AlignHCenter)
            self._grid.addWidget(cell, pos // GRID_COLUMNS, pos % GRID_COLUMNS)

        self._grid.setRowStretch(self._grid.rowCount(), 1)

    def _on_pick(self, path: str) -> None:
        logger.info("风格图标被选中: %s（当前分类 %s）", path, self._cat_label or "-")
        self.picked.emit(path)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)
