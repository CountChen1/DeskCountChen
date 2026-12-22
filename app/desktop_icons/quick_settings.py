"""桌面图标"右键设置"浮窗（替代桌面上的 QMenu）。

为什么不用 QMenu：图标层是嵌进桌面 WorkerW 的子窗口，弹出的 QMenu 落在桌面
分层表面里，只有第一次能画上去，之后要么是"残影"（看到的菜单停在旧位置、
点它却落在桌面上直接关掉），要么被 SysListView32 压住收不到鼠标移动 ——
这正是"点了没反应 / 选项不生效"的根因。

这里改成和分类面板同一套做法：一个有焦点、置顶、无边框的普通顶层窗口。
和桌面空白处的右键菜单一样，**点到浮窗以外的任何地方就关闭**（由 overlay 的
MenuDismissWatcher 负责），所以这里只提供"关闭"按钮作为补充。

交互约定：
- 布局切换 / 隐藏 / 恢复：一击生效并关闭浮窗（图标层会重建）；
- 图标大小、文字大小、背景、透明度、图片：即时生效，浮窗保持打开，方便连续调整；
  其中"图标大小 / 文字大小"只改内容、绝不改边框；边框另有"边框大小"拉条
  （按比例缩放整个边框）与鼠标拖边框缩放两条路，内容超出边框的部分绘制时裁剪；
- 「应用至全局」勾选框管**图标大小、图标下方文字大小、图标透明度、图标背景、
  背景透明度、文字颜色、边框颜色、无边框、边框大小**：不勾 = 只改当前这个图标；
  勾上 = 一起应用到全部分类。
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSlider,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app.desktop_icons import (
    LAYOUT_MODES,
    MODE_LABELS,
    MODE_RING,
)
from app.desktop_icons import capacity
from app.desktop_icons.config import (
    DEFAULT_BACKGROUND_COLOR,
    DEFAULT_BACKGROUND_OPACITY,
    FONT_MAX_PX,
    FONT_MIN_PX,
)
from app.desktop_icons.context_menu import ContextMenuBuilder
from app.desktop_icons.layout import (
    DEFAULT_FONT_PX,
    DEFAULT_ICON_PX,
    ICON_PADDING_PX,
    LABEL_SIDE_DEFAULT,
    MAX_ICON_PX,
    MIN_ICON_PX,
    RING_SLOT_CAPACITY,
    frame_size,
    label_height,
    slot_content,
    slot_font,
    slot_h,
    slot_pad,
    slot_px,
)

logger = logging.getLogger(__name__)

PANEL_WIDTH = 400
# 右键设置浮窗与被调图标之间留的空隙（逻辑像素）
POPUP_GAP_PX = 12
# 左键长按多久才开始拖面板（毫秒）。低于这个时长的点击照常交给按钮/输入框，
# 滑块这种"按下就跳值"的控件仍然拖自己的拇指。
DRAG_LONG_PRESS_MS = 350
# 「边框大小」拉条：0% = 图标区能缩到的最小边框，100% = 能放到最大边框。
# 两端都直接取 MIN_ICON_PX / MAX_ICON_PX 换算出来的外框，滑到底就是真的到头，
# 不会出现"拉到 190% 之后拖不动"的空行程。
FRAME_SCALE_MIN_PCT = 0
FRAME_SCALE_MAX_PCT = 100

_BTN_QSS = """
QPushButton {
    background: rgba(255,255,255,0.06);
    border: 1px solid rgba(255,255,255,0.14);
    border-radius: 7px;
    padding: 5px 10px;
    color: #EDF1F7;
    font-size: 12px;
}
QPushButton:hover { background: rgba(255,255,255,0.16); }
QPushButton:checked {
    background: #6265FF;
    border-color: #8E90FF;
    color: #FFFFFF;
}
QPushButton:disabled { color: rgba(237,241,247,0.35); }
"""

_EDIT_QSS = """
QLineEdit {
    background: rgba(0,0,0,0.28);
    border: 1px solid rgba(255,255,255,0.18);
    border-radius: 7px;
    padding: 4px 8px;
    color: #FFFFFF;
    font-size: 12px;
    selection-background-color: #6265FF;
}
QLineEdit:focus { border: 1px solid #6265FF; }
"""

_PANEL_QSS = """
QFrame#panel {
    background: #22262E;
    border: 1px solid rgba(255,255,255,0.18);
    border-radius: 12px;
}
QLabel#title { color: #FFFFFF; font-size: 13px; font-weight: 600; }
QLabel#section { color: rgba(237,241,247,0.55); font-size: 11px; }
QLabel#row { color: #EDF1F7; font-size: 12px; }
QLabel#value { color: #EDF1F7; font-size: 12px; }
QLabel#hint { color: #FFB3A7; font-size: 11px; }
QCheckBox { color: #EDF1F7; font-size: 12px; }
QSlider::groove:horizontal {
    height: 6px;
    background: rgba(255,255,255,0.14);
    border-radius: 3px;
}
QSlider::sub-page:horizontal { background: #6265FF; border-radius: 3px; }
QSlider::handle:horizontal {
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
    background: #A5A7FF;
}
QSlider::handle:horizontal:hover { background: #FFFFFF; }
"""

IMAGE_FILTER = "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp);;所有文件 (*.*)"


class IconQuickSettings(QWidget):
    """桌面图标右键设置浮窗。"""

    closed = Signal()

    def __init__(
        self,
        cat_id: str,
        cat_label: str,
        config: Any,
        categories: list[Any],
        dispatch: Callable[[str, Any], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self._cat_id = str(cat_id)
        self._config = config
        self._categories = categories
        self._dispatch = dispatch
        # 由 overlay 注入：打开系统文件选择框等"非 Qt 窗口"期间暂停"点外面关闭"
        self.pause_dismiss: Callable[[bool], None] | None = None
        # 单测注入：弹提示改成记录文案（真机写在面板内的提示条里）
        self.warn_handler: Callable[[str], None] | None = None
        self._syncing = False
        self._slider_labels: dict[QSlider, QLabel] = {}
        # 风格选择浮窗（点「风格选择」才创建；面板关闭时一起关掉）
        self._style_picker: Any = None
        # 左键长按面板任意位置拖动整个浮窗（见 _setup_dragging）
        self._dragging = False
        self._press_global: QPoint | None = None
        self._press_widget: QWidget | None = None
        # 本次按下是否已被判定为"不是长按"（拖滑块 / 选文字）；防止计时器
        # 恰好卡在阈值上还触发一次拖动
        self._press_cancelled = False
        self._drag_origin_global = QPoint()
        self._drag_origin_pos = QPoint()
        self._long_press = QTimer(self)
        self._long_press.setSingleShot(True)
        self._long_press.setInterval(DRAG_LONG_PRESS_MS)
        self._long_press.timeout.connect(self._on_long_press)
        self.setWindowTitle("图标设置")
        self.setStyleSheet(_PANEL_QSS)
        self.setFixedWidth(PANEL_WIDTH)

        panel = QFrame(self)
        panel.setObjectName("panel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(panel)
        self._body = QVBoxLayout(panel)
        # 精简：内边距与行距都收一点，同样的内容整体更矮
        self._body.setContentsMargins(12, 10, 12, 10)
        self._body.setSpacing(6)
        body = self._body

        # -- 第一行：分类名称（点右边「重命名」后原地变输入框） ------------------
        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        self._name_label = QLabel(cat_label or "图标设置")
        self._name_label.setObjectName("title")
        name_row.addWidget(self._name_label, 1)
        self._rename_edit = QLineEdit(cat_label or "")
        self._rename_edit.setMaxLength(20)
        self._rename_edit.setStyleSheet(_EDIT_QSS)
        self._rename_edit.setToolTip("改完点右边的「保存重命名」")
        self._rename_edit.setVisible(False)
        self._rename_edit.returnPressed.connect(self._rename_category)
        name_row.addWidget(self._rename_edit, 1)
        self._rename_btn = QPushButton("重命名")
        self._rename_btn.setToolTip(
            "点一下：左边的名字原地变成输入框（保留原来的字，自己改）；"
            "改完点「保存重命名」。图标下方文字与指向的文件夹会一起改"
        )
        self._rename_btn.setStyleSheet(_BTN_QSS)
        self._rename_btn.clicked.connect(self._on_rename_clicked)
        name_row.addWidget(self._rename_btn)
        body.addLayout(name_row)
        slot = config.slot_for(self._cat_id)

        # -- 布局（「锁定布局」按钮就在标题行右边） -----------------------------
        lock_btn = QPushButton("锁定布局")
        lock_btn.setCheckable(True)
        lock_btn.setChecked(bool(getattr(config, "layout_locked", False)))
        lock_btn.setToolTip("锁定后禁止拖动与缩放图标，位置保持不变")
        lock_btn.setStyleSheet(_BTN_QSS)
        lock_btn.clicked.connect(self._on_lock_toggled)
        body.addLayout(
            self._section_row("布局（切换后图标与边框尺寸恢复默认）", [lock_btn])
        )

        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        current_mode = str(getattr(config, "mode", ""))
        for mode in LAYOUT_MODES:
            btn = QPushButton(MODE_LABELS.get(mode, mode))
            btn.setCheckable(True)
            btn.setChecked(mode == current_mode)
            btn.setStyleSheet(_BTN_QSS)
            btn.clicked.connect(
                lambda _checked=False, m=mode: self._apply_and_close(
                    ContextMenuBuilder.ACTION_SET_MODE, m
                )
            )
            mode_row.addWidget(btn)
        body.addLayout(mode_row)

        # -- 图标图片：标题那四个字改成「风格选择」按钮，点开风格浮窗 --------------
        style_btn = QPushButton("风格选择")
        style_btn.setToolTip(
            "打开风格浮窗：先挑一套风格，再单击一张图就直接换掉这个图标"
        )
        style_btn.setStyleSheet(_BTN_QSS)
        style_btn.clicked.connect(self._open_style_picker)
        pick = QPushButton("选择图片")
        pick.setToolTip("选一张图片，裁剪 / 放大缩小 / 旋转后保存，即成为这个分类的图标")
        pick.setStyleSheet(_BTN_QSS)
        pick.clicked.connect(self._choose_image)
        reset_image = QPushButton("恢复默认图标")
        reset_image.setToolTip("图标图片换回内置的默认图标")
        reset_image.setStyleSheet(_BTN_QSS)
        reset_image.clicked.connect(self._reset_image)
        reset_icon = QPushButton("恢复图标默认参数")
        reset_icon.setToolTip("恢复图标大小、图标透明度的默认设置")
        reset_icon.setStyleSheet(_BTN_QSS)
        reset_icon.clicked.connect(self._reset_icon_defaults)
        image_row = QHBoxLayout()
        image_row.setSpacing(6)
        for widget in (style_btn, pick, reset_image, reset_icon):
            image_row.addWidget(widget)
        image_row.addStretch(1)
        body.addLayout(image_row)

        # -- 图标大小 -----------------------------------------------------------
        content_now = slot_content(slot, int(getattr(config, "icon_px", DEFAULT_ICON_PX) or DEFAULT_ICON_PX))
        if not content_now:
            content_now = slot_px(slot, int(getattr(config, "icon_px", DEFAULT_ICON_PX) or DEFAULT_ICON_PX))
        self._pad_slider = self._slider_row(
            "图标大小", MIN_ICON_PX, MAX_ICON_PX, int(content_now), self._on_icon_size_changed
        )
        self._pad_slider.setToolTip(
            "只缩放图标本体，边框大小不变；超出边框的部分自动裁掉。\n"
            "边框想放大缩小：把鼠标移到图标边框上再拖动。"
        )
        if current_mode == MODE_RING:
            # 扇形是楔形：图标只在扇形内缩放，扇形大小请拖外弧 / Ctrl 整环缩放
            self._pad_slider.setToolTip(
                "只缩放扇形里的图标，扇形大小不变（超出扇形的部分自动收在扇形内）。\n"
                "圆环整体大小：把鼠标移到扇形边框上按住 Ctrl 拖动。"
            )

        # -- 图标透明度（只作用于图标图片，与下面的背景透明度无关）----------------
        self._icon_opacity_slider = self._slider_row(
            "图标透明度", 0, 100, int(config.icon_opacity(self._cat_id)),
            self._on_icon_opacity_changed
        )
        self._icon_opacity_slider.setToolTip(
            "只调节图标图片本身的不透明度（0 = 看不见，100 = 完全不透明），"
            "不改背景、不改文字"
        )

        # -- 图标背景（透明 / 玻璃 / 设置颜色 都在标题行右边） -------------------
        style, color, opacity = config.icon_background(self._cat_id)
        self._style_buttons: dict[str, QPushButton] = {}
        bg_widgets: list[QWidget] = []
        for label, name in (("透明", "transparent"), ("玻璃", "glass")):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(style == name)
            btn.setStyleSheet(_BTN_QSS)
            btn.clicked.connect(
                lambda _checked=False, n=name: self._set_style(n)
            )
            self._style_buttons[name] = btn
            bg_widgets.append(btn)

        # 背景颜色：不再铺预设色块（用户要求），一个按钮直接进取色器
        pick_color = QPushButton("设置颜色…")
        pick_color.setToolTip("打开取色器选择图标背景颜色（玻璃样式的底色）")
        pick_color.setStyleSheet(_BTN_QSS)
        pick_color.clicked.connect(self._choose_color)
        bg_widgets.append(pick_color)

        reset_bg = QPushButton("恢复默认背景")
        reset_bg.setToolTip("把图标背景恢复成默认的玻璃样式、默认颜色与默认透明度")
        reset_bg.setStyleSheet(_BTN_QSS)
        reset_bg.clicked.connect(self._reset_background)
        bg_widgets.append(reset_bg)

        self._color_name = QLabel("")
        self._color_name.setObjectName("value")
        bg_widgets.append(self._color_name)
        body.addLayout(self._section_row("图标背景", bg_widgets))

        self._opacity_slider = self._slider_row(
            "背景透明度", 0, 100, opacity, self._on_opacity_changed
        )

        # -- 图标文字（文字颜色 / 自动颜色 在标题行右边，文字透明度在下方） -------
        label_color_btn = QPushButton("文字颜色…")
        label_color_btn.setToolTip("打开取色器设置图标下方文字颜色")
        label_color_btn.setStyleSheet(_BTN_QSS)
        label_color_btn.clicked.connect(self._choose_label_color)
        auto_label = QPushButton("自动颜色")
        auto_label.setToolTip("跟随背景亮度自动取深色 / 浅色文字")
        auto_label.setStyleSheet(_BTN_QSS)
        auto_label.clicked.connect(lambda _checked=False: self._set_label_color(None))
        reset_label = QPushButton("恢复默认文字颜色")
        reset_label.setToolTip("文字颜色恢复自动，并把文字透明度一起恢复成 100%")
        reset_label.setStyleSheet(_BTN_QSS)
        reset_label.clicked.connect(self._reset_label_color)
        self._label_color_name = QLabel("")
        self._label_color_name.setObjectName("value")
        body.addLayout(
            self._section_row(
                "图标文字", [label_color_btn, auto_label, reset_label, self._label_color_name]
            )
        )

        # 文字透明度：只作用于文字本身
        self._label_opacity_slider = self._slider_row(
            "文字透明度", 0, 100, int(config.icon_label_opacity(self._cat_id)),
            self._on_label_opacity_changed
        )
        self._label_opacity_slider.setToolTip(
            "只调节图标下方文字的不透明度（0 = 看不见，100 = 完全不透明），"
            "不改图标、不改背景"
        )

        # 文字大小：改的是图标下方文字，所以放在图标文字区的最下方（用户指定位置）
        font_now = slot.font_px if slot is not None and slot.font_px is not None else DEFAULT_FONT_PX
        self._font_slider = self._slider_row(
            "文字大小", FONT_MIN_PX, FONT_MAX_PX, font_now, self._on_font_changed
        )
        self._font_slider.setToolTip("只改文字字号，边框高度不变；超出文字行的部分自动裁掉。")

        # -- 文字显示位置（放在「边框设置」上方一行，用户指定） ------------------
        # 上方 / 下方 = 横排文字；左边 / 右边 = 竖排文字（四个里同时只有一个生效）
        self._label_side_group = QButtonGroup(self)
        self._label_side_group.setExclusive(True)
        self._label_side_btns: dict[str, QPushButton] = {}
        side_now = str(config.icon_label_side(self._cat_id) or LABEL_SIDE_DEFAULT)
        for side, text, tip in (
            ("top", "上方", "文字横排显示在图标上方"),
            ("bottom", "下方", "文字横排显示在图标下方"),
            ("left", "左边", "文字竖排显示在图标左边"),
            ("right", "右边", "文字竖排显示在图标右边"),
        ):
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setChecked(side == side_now)
            btn.setToolTip(tip + "；超出边框的部分自动裁掉，不显示")
            btn.setStyleSheet(_BTN_QSS)
            self._label_side_group.addButton(btn)
            btn.toggled.connect(
                lambda checked, value=side: self._on_label_side_toggled(value, checked)
            )
            self._label_side_btns[side] = btn
        body.addLayout(
            self._section_row("文字显示位置", list(self._label_side_btns.values()))
        )

        # -- 边框设置（整节放在「文字大小」拉条下面，用户指定） ------------------
        self._border_color_btn = QPushButton("边框颜色…")
        self._border_color_btn.setToolTip("打开取色器设置图标边框描边颜色")
        self._border_color_btn.setStyleSheet(_BTN_QSS)
        self._border_color_btn.clicked.connect(self._choose_border_color)

        self._reset_border_btn = QPushButton("恢复默认边框")
        self._reset_border_btn.setToolTip(
            "边框的全部参数恢复默认：边框尺寸、边框颜色、无边框模式都回到初始状态"
        )
        self._reset_border_btn.setStyleSheet(_BTN_QSS)
        self._reset_border_btn.clicked.connect(self._reset_border)

        # 无边框模式：原来是勾选框，用户要求改成按钮（按下 = 已隐藏边框描边）
        self._borderless = QPushButton("无边框模式")
        self._borderless.setCheckable(True)
        self._borderless.setChecked(bool(config.icon_borderless(self._cat_id)))
        self._borderless.setToolTip("按下后只隐藏边框描边，背景与文字照常显示")
        self._borderless.setStyleSheet(_BTN_QSS)
        self._borderless.toggled.connect(self._on_borderless_toggled)

        body.addLayout(
            self._section_row(
                "边框设置",
                [self._border_color_btn, self._reset_border_btn, self._borderless],
            )
        )
        self._sync_border_color_ui()

        # 边框大小：0% = 最小边框，100% = 最大边框（默认大小落在中间某处）
        self._frame_slider = self._slider_row(
            "边框大小",
            FRAME_SCALE_MIN_PCT,
            FRAME_SCALE_MAX_PCT,
            self._frame_scale(),
            self._on_frame_scale_changed,
            suffix="%",
        )
        self._frame_slider.setToolTip(
            "0% 是图标能缩到的最小边框，100% 是能放到最大边框，"
            f"默认大小约 {self._default_frame_pct()}%。\n"
            "只改边框，图标与文字尺寸不变；也可以直接把鼠标移到图标边框上拖动。"
        )

        # 勾选框文字只留短标题：原来那一长串选项在 400px 宽里画不全，
        # 详细范围放在下面的说明行（自动换行）与 tooltip 里。
        self._apply_all = QCheckBox("应用至全局")
        self._apply_all.setToolTip(
            "不勾：只改当前这个图标。\n"
            "勾上：图标大小、图标下方文字大小、文字显示位置、图标透明度、文字透明度、"
            "图标背景、背景透明度、文字颜色、边框颜色、无边框、边框大小，全部应用到所有分类的图标。"
        )
        self._apply_all.toggled.connect(self._on_apply_all_toggled)
        body.addWidget(self._apply_all)

        # -- 隐藏 / 恢复 ---------------------------------------------------------
        body.addWidget(self._section("图标"))
        icon_row = QHBoxLayout()
        icon_row.setSpacing(6)
        hide_btn = QPushButton("隐藏当前图标")
        hide_btn.setStyleSheet(_BTN_QSS)
        hide_btn.setEnabled(self._visible_icon_count() > 1)
        hide_btn.clicked.connect(
            lambda _checked=False: self._apply_and_close(
                ContextMenuBuilder.ACTION_HIDE, self._cat_id
            )
        )
        icon_row.addWidget(hide_btn)

        restore_btn = QPushButton("恢复全部隐藏图标")
        restore_btn.setStyleSheet(_BTN_QSS)
        hidden = self._hidden_ids()
        restore_btn.setEnabled(bool(hidden))
        restore_btn.clicked.connect(lambda _checked=False: self._restore_all())
        icon_row.addWidget(restore_btn)
        body.addLayout(icon_row)

        # -- 指向的文件夹（重命名已上移到第一行） --------------------------------
        body.addWidget(self._section("指向的文件夹"))

        # 面板内提示条：被拦住 / 输入为空时直接写在面板里，不依赖弹窗
        self._hint = QLabel("")
        self._hint.setObjectName("hint")
        self._hint.setWordWrap(True)
        self._hint.setVisible(False)
        body.addWidget(self._hint)

        path_row = QHBoxLayout()
        path_row.setSpacing(6)
        add_path_btn = QPushButton("新增图标指向路径…")
        add_path_btn.setToolTip(
            "在桌面上新建一个图标：选择一个文件夹，"
            "则该图标打开的抽屉面板显示该文件夹里的文件"
        )
        add_path_btn.setStyleSheet(_BTN_QSS)
        add_path_btn.clicked.connect(self._add_category_from_path)
        path_row.addWidget(add_path_btn)

        delete_btn = QPushButton("删除当前图标")
        delete_btn.setToolTip(
            "把这个图标连同边框一起删掉：不是隐藏，也不删文件夹。"
            "删错了可以用「新增图标指向路径」把它加回来"
        )
        delete_btn.setStyleSheet(_BTN_QSS)
        delete_btn.setEnabled(len(self._categories) > 1)
        delete_btn.clicked.connect(self._delete_current)
        path_row.addWidget(delete_btn)
        body.addLayout(path_row)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.setStyleSheet(_BTN_QSS)
        close_btn.clicked.connect(self.close)
        close_row.addWidget(close_btn)
        body.addLayout(close_row)

        self._setup_dragging()

    # -- 对外 ---------------------------------------------------------------

    def popup_at(self, pos: QPoint) -> None:
        """在 ``pos``（全局逻辑坐标）处弹出（旧接口，不带图标位置时用）。"""
        self.popup_near(None, pos)

    def popup_near(
        self, anchor: QRect | None, cursor: QPoint, avoid: list[QRect] | None = None
    ) -> None:
        """贴着 ``anchor``（被右键的那个图标，全局矩形）弹出，绝不压在它身上。

        历史行为是从鼠标点开始往右下铺，浮窗一大半盖住正在调的图标，用户改完
        尺寸 / 背景看不到效果。现在的挑法：先按"上 → 右 → 左 → 下"生成四种摆法，
        只保留完整落在屏幕可用区域内、且与 ``anchor`` 完全不相交的；再按
        ``avoid``（全部图标的矩形）算遮挡数量与面积，取最小的那个。
        都不行才退回鼠标处，并把浮窗整体推到图标外侧。
        """
        self.adjustSize()
        screen = QGuiApplication.screenAt(cursor) or QGuiApplication.primaryScreen()
        area: QRect = screen.availableGeometry()
        width, height = self.width(), self.height()
        gap = POPUP_GAP_PX
        if anchor is not None and not anchor.isNull():
            candidates = (
                QPoint(anchor.center().x() - width // 2, anchor.top() - gap - height),   # 上
                QPoint(anchor.right() + 1 + gap, anchor.center().y() - height // 2),     # 右
                QPoint(anchor.left() - gap - width, anchor.center().y() - height // 2),  # 左
                QPoint(anchor.center().x() - width // 2, anchor.bottom() + 1 + gap),     # 下
            )
            others = [r for r in (avoid or []) if r is not None and not r.isNull()]
            best: tuple[tuple[int, int, int], QPoint] | None = None
            for order, point in enumerate(candidates):
                # 先把候选位 clamp 进屏幕，再判定会不会压到图标：贴边收紧后往往就避开了
                x = min(max(area.left() + 4, point.x()), area.right() - width - 4)
                y = min(max(area.top() + 4, point.y()), area.bottom() - height - 4)
                rect = QRect(QPoint(x, y), QSize(width, height))
                if rect.intersects(anchor):
                    continue
                hits = [rect.intersected(r) for r in others if rect.intersects(r)]
                score = (len(hits), sum(h.width() * h.height() for h in hits), order)
                if best is None or score < best[0]:
                    best = (score, rect.topLeft())
            if best is not None:
                self.move(best[1])
            else:
                # 屏幕太挤：从鼠标处铺，但整体挪到图标外面
                self.move(*self._outside_point(cursor, anchor, area, width, height))
        else:
            x = min(max(area.left() + 4, cursor.x()), area.right() - width - 4)
            y = min(max(area.top() + 4, cursor.y()), area.bottom() - height - 4)
            self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()

    @staticmethod
    def _outside_point(
        cursor: QPoint, anchor: QRect, area: QRect, width: int, height: int
    ) -> tuple[int, int]:
        """兜底：四种摆法都放不下时，把浮窗挪到图标外侧但仍在屏幕内。

        左右两侧哪边空间大多用哪边，纵向沿图标中线摆；最后整体 clamp 回屏幕，
        宁可贴边也不压住正在调的图标。
        """
        right_space = area.right() - anchor.right()
        left_space = anchor.left() - area.left()
        if right_space >= left_space:
            x = max(anchor.right() + POPUP_GAP_PX, min(cursor.x(), area.right() - width - 4))
        else:
            x = min(anchor.left() - POPUP_GAP_PX - width, max(cursor.x(), area.left() + 4))
        x = min(max(area.left() + 4, x), area.right() - width - 4)
        y = min(max(area.top() + 4, anchor.center().y() - height // 2), area.bottom() - height - 4)
        return x, y

    # -- 左键长按拖动整个浮窗 ---------------------------------------------------

    def _setup_dragging(self) -> None:
        """给面板里每个控件装事件过滤器，实现"左键长按任意位置拖动浮窗"。

        为什么不是简单的 mousePressEvent：面板上按下去的多半是按钮 / 滑块 /
        输入框，事件先被它们吃掉，父窗口根本收不到。所以装过滤器旁听，
        同时**不改它们的正常行为**：
        - 按下先只记位置，起一个 350ms 的长按计时；
        - 350ms 内鼠标移动超过拖拽阈值 → 判定"在拖滑块 / 选文字"，放弃长按；
        - 长按触发且左键还按着 → 进入拖拽态，后续移动整体搬窗口；
        - 拖拽态下的松开被吞掉，避免"长按挪面板"顺带触发按钮（如删除图标）。
        滑块（QAbstractSlider）不参与长按：它按下就跳值，让它专心干自己的事。
        """
        targets = [self, *self.findChildren(QWidget)]
        for widget in targets:
            if isinstance(widget, QAbstractSlider):
                continue
            widget.installEventFilter(self)

    def eventFilter(self, obj, ev) -> bool:  # noqa: N802
        etype = ev.type()
        if etype == QEvent.Type.MouseButtonPress and isinstance(ev, QMouseEvent):
            if ev.button() == Qt.MouseButton.LeftButton and not self._dragging:
                self._press_global = ev.globalPosition().toPoint()
                self._press_widget = obj if isinstance(obj, QWidget) else None
                self._press_cancelled = False
                self._long_press.start()
            return False  # 不拦，按钮/输入框照常响应

        if etype == QEvent.Type.MouseMove and isinstance(ev, QMouseEvent):
            point = ev.globalPosition().toPoint()
            if self._dragging:
                delta = point - self._drag_origin_global
                self.move(self._drag_origin_pos + delta)
                return True  # 拖动中吞掉，别让下面的控件跟着滑
            if self._press_global is not None:
                moved = point - self._press_global
                if moved.manhattanLength() > QApplication.startDragDistance():
                    # 用户是在拖滑块 / 框选文字，别当成"长按拖面板"
                    self._press_cancelled = True
                    self._long_press.stop()
            return False

        if etype == QEvent.Type.MouseButtonRelease and isinstance(ev, QMouseEvent):
            if ev.button() != Qt.MouseButton.LeftButton:
                return False
            self._long_press.stop()
            was_dragging = self._dragging
            self._finish_drag()
            return was_dragging  # 拖完的那一下松开不再触发按钮

        return False

    def _on_long_press(self) -> None:
        """长按到点：左键还按着才真的开始拖。"""
        held = bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
        # 单测里没有真实按键状态，用 _force_press 顶一下（仅测试用）
        if not (held or getattr(self, "_force_press", False)) or self._press_global is None:
            return
        if self._press_cancelled:
            return
        self._dragging = True
        self._drag_origin_global = self._press_global
        self._drag_origin_pos = self.pos()
        button = self._press_widget
        if isinstance(button, QAbstractButton):
            # 按钮已被按下（视觉上凹着），进入拖动就撤掉，免得松手时像"点了"
            button.setDown(False)
        if callable(self.pause_dismiss):
            self.pause_dismiss(True)  # 拖动期间别因为"鼠标一抖到外面"就把浮窗关掉

    def _finish_drag(self) -> None:
        self._dragging = False
        self._press_global = None
        self._press_widget = None
        self._press_cancelled = False
        if callable(self.pause_dismiss):
            self.pause_dismiss(False)

    def keyPressEvent(self, ev: QKeyEvent) -> None:  # noqa: N802
        if ev.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(ev)

    def closeEvent(self, ev) -> None:  # noqa: N802
        self._close_style_picker()  # 面板关了，风格浮窗不能还挂在桌面上
        self._exit_rename()   # 下次打开从"名字 + 重命名"的初始状态开始
        self.closed.emit()
        super().closeEvent(ev)

    # -- 内部：通用 -----------------------------------------------------------

    def _section(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("section")
        return label

    def _section_row(self, text: str, widgets: list[QWidget]) -> QHBoxLayout:
        """一节标题 + 紧跟其后的按钮（精简面板高度用；按钮靠左排，不推到最右）。"""
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self._section(text))
        for widget in widgets:
            row.addWidget(widget)
        row.addStretch(1)
        return row

    # -- 内部：第一行的「重命名 / 保存重命名」 ---------------------------------

    def _on_rename_clicked(self, _checked: bool = False) -> None:
        """第一行按钮：第一次点进入编辑态，第二次点保存。

        进入编辑态时把分类名原地换成输入框，并保留原来的文字（不自动清空、
        光标停在末尾），让用户自己改。
        """
        if not self._rename_edit.isVisible():
            self._rename_edit.setText(self._cat_label() or self._name_label.text())
            self._name_label.setVisible(False)
            self._rename_edit.setVisible(True)
            self._rename_btn.setText("保存重命名")
            self._rename_edit.setFocus()
            self._rename_edit.setCursorPosition(len(self._rename_edit.text()))
            self.adjustSize()
            return
        self._rename_category()

    def _exit_rename(self) -> None:
        """退出编辑态（改名成功后 / 面板关闭时恢复成名字标签）。"""
        self._rename_edit.setVisible(False)
        self._name_label.setVisible(True)
        self._rename_btn.setText("重命名")

    def _apply_and_close(self, action: str, value: Any) -> None:
        try:
            self._dispatch(action, value)
        finally:
            self.close()

    def _live(self, action: str, value: Any) -> None:
        """即时生效，浮窗不关闭。"""
        self._dispatch(action, value)

    def _pause_dismiss(self, paused: bool) -> None:
        if self.pause_dismiss is not None:
            self.pause_dismiss(paused)

    def _slider_row(self, title: str, low: int, high: int, value: int,
                    handler: Callable[[int], None], suffix: str = "") -> QSlider:
        """一行「名称 ——拉条—— 数值」；拖动过程中每变一格就生效一次。"""
        row = QHBoxLayout()
        row.setSpacing(8)
        name = QLabel(title)
        name.setObjectName("row")
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(low, high)
        slider.setValue(value)
        slider.setSingleStep(1)
        slider.setPageStep(5)
        value_label = QLabel(f"{slider.value()}{suffix}")
        value_label.setObjectName("value")
        value_label.setMinimumWidth(34)
        value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def _changed(new_value: int) -> None:
            if self._syncing:
                return
            value_label.setText(f"{new_value}{suffix}")
            handler(new_value)

        slider.valueChanged.connect(_changed)
        self._slider_labels[slider] = value_label
        row.addWidget(name)
        row.addWidget(slider, 1)
        row.addWidget(value_label)
        self._body.addLayout(row)
        return slider

    def _set_slider(self, slider: QSlider, value: int, text: str) -> None:
        """程序回填滑条位置（不算用户操作，不触发生效）。"""
        self._syncing = True
        try:
            slider.setValue(value)
        finally:
            self._syncing = False
        self._slider_labels[slider].setText(text)

    # -- 内部：布局 / 图片 -----------------------------------------------------

    def _on_lock_toggled(self, checked: bool = False) -> None:
        self._live(ContextMenuBuilder.ACTION_SET_LOCKED, bool(checked))

    def _choose_image(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        self._pause_dismiss(True)
        try:
            path, _filter = QFileDialog.getOpenFileName(self, "选择图标图片", "", IMAGE_FILTER)
        finally:
            self._pause_dismiss(False)
        if path:
            self._live(
                ContextMenuBuilder.ACTION_SET_ICON_IMAGE,
                {"cat_id": self._cat_id, "path": path},
            )

    def _reset_image(self) -> None:
        self._live(ContextMenuBuilder.ACTION_RESET_ICON_IMAGE, {"cat_id": self._cat_id})

    # -- 内部：风格浮窗 --------------------------------------------------------

    def _open_style_picker(self) -> None:
        """「风格选择」：在旁边弹风格浮窗，单击一张图就换图标。"""
        from app.desktop_icons import preset_icons
        from app.desktop_icons.style_picker import IconStylePicker

        if not preset_icons.available():
            self._warn("这一版没带上内置图标素材，请先用「选择图片」。")
            return
        picker = self._style_picker
        if picker is not None and picker.isVisible():
            picker.close()
            return
        picker = IconStylePicker(self._cat_label(), None)
        picker.picked.connect(self._apply_preset)
        # 面板若在自己拖动/移动，风格浮窗跟着它走，别飘在原地
        self._style_picker = picker
        picker.popup_left_of(self.geometry())

    def _label_text(self) -> str:
        """当前分类名（浮窗靠它标出"本类"那张图）。"""
        return self._name_label.text() if self._name_label is not None else ""

    def _apply_preset(self, path: str) -> None:
        """单击风格图：直接把这张图设为当前分类的图标（不进裁剪编辑器）。"""
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_PRESET,
            {"cat_id": self._cat_id, "path": str(path)},
        )
        self._show_hint("已换成这张图。")

    def _close_style_picker(self) -> None:
        picker = self._style_picker
        self._style_picker = None
        if picker is not None:
            try:
                picker.close()
                picker.deleteLater()
            except Exception:  # noqa: BLE001 - 窗口已在销毁
                pass

    # -- 内部：边距 / 文字 ------------------------------------------------------

    def _on_icon_size_changed(self, value: int) -> None:
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_METRICS,
            {
                "cat_id": self._cat_id,
                "icon_px": int(value),
                "apply_all": self._apply_all.isChecked(),
            },
        )

    def _on_font_changed(self, value: int) -> None:
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_METRICS,
            {
                "cat_id": self._cat_id,
                "font_px": int(value),
                "apply_all": self._apply_all.isChecked(),
            },
        )

    def _on_icon_opacity_changed(self, value: int) -> None:
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_OPACITY,
            {
                "cat_id": self._cat_id,
                "opacity": int(value),
                "apply_all": self._apply_all.isChecked(),
            },
        )

    def _reset_icon_defaults(self) -> None:
        """「恢复图标默认参数」：图标大小与图标透明度回到默认，文字不动。"""
        slot = self._config.slot_for(self._cat_id)
        icon_default = slot_px(
            slot, int(getattr(self._config, "icon_px", DEFAULT_ICON_PX) or DEFAULT_ICON_PX)
        )
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_METRICS,
            {
                "cat_id": self._cat_id,
                "icon_px": int(icon_default),
                "apply_all": self._apply_all.isChecked(),
            },
        )
        self._set_slider(self._pad_slider, int(icon_default), f"{int(icon_default)}")
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_OPACITY,
            {
                "cat_id": self._cat_id,
                "opacity": 100,
                "apply_all": self._apply_all.isChecked(),
            },
        )
        self._set_slider(self._icon_opacity_slider, 100, "100")

    # -- 内部：背景 / 透明度 ----------------------------------------------------

    def _background_payload(self, payload: dict) -> dict[str, Any]:
        payload["cat_id"] = self._cat_id
        payload["apply_all"] = self._apply_all.isChecked()
        return payload

    def _set_style(self, style: str) -> None:
        _style, _color, opacity = self._config.icon_background(self._cat_id)
        if style == "transparent":
            self._set_background({"style": "transparent", "opacity": 0})
        else:
            self._set_background({"style": "glass", "opacity": int(opacity) or 55})

    def _set_color(self, hex_value: str) -> None:
        self._set_background({"style": "glass", "color": hex_value})

    def _on_opacity_changed(self, value: int) -> None:
        if value <= 0:
            self._set_background({"style": "transparent", "opacity": 0}, keep_slider=True)
        else:
            self._set_background({"style": "glass", "opacity": int(value)}, keep_slider=True)

    def _on_apply_all_toggled(self, checked: bool) -> None:
        """勾上「应用至全局」：立刻把当前图标的效果推给全部分类，之后的调整也一起生效。

        覆盖范围（用户明确要求）：图标大小、图标下方文字大小、图标透明度、图标背景、
        背景透明度、图标文字颜色、边框颜色、无边框、**边框大小（缩放比例）**。
        前两项只改内容，不会动任何边框尺寸；边框大小是唯一会改外框的一项。
        """
        if not checked:
            return
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_METRICS,
            {
                "cat_id": self._cat_id,
                "icon_px": int(self._pad_slider.value()),
                "font_px": int(self._font_slider.value()),
                "apply_all": True,
            },
        )
        style, color, opacity = self._config.icon_background(self._cat_id)
        self._set_background({"style": style, "color": color, "opacity": int(opacity)})
        self._set_label_color(self._config.icon_label_color(self._cat_id))
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_OPACITY,
            {
                "cat_id": self._cat_id,
                "opacity": int(self._icon_opacity_slider.value()),
                "apply_all": True,
            },
        )
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_LABEL_OPACITY,
            {
                "cat_id": self._cat_id,
                "opacity": int(self._label_opacity_slider.value()),
                "apply_all": True,
            },
        )
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_BORDER_COLOR,
            {
                "cat_id": self._cat_id,
                "color": self._config.icon_border_color(self._cat_id),
                "apply_all": True,
            },
        )
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_BORDERLESS,
            {
                "cat_id": self._cat_id,
                "borderless": bool(self._config.icon_borderless(self._cat_id)),
                "apply_all": True,
            },
        )
        width, height = self._frame_metrics(int(self._frame_slider.value()))
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_FRAME,
            {
                "cat_id": self._cat_id,
                "width": width,
                "height": height,
                "apply_all": True,
            },
        )

    def _set_background(self, payload: dict, keep_slider: bool = False) -> None:
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_BACKGROUND,
            self._background_payload(dict(payload)),
        )
        self._sync_background(keep_slider)

    def _sync_background(self, keep_slider: bool = False) -> None:
        """把控件回填成当前实际生效的背景（例如透明度拉到 0 → 「透明」按钮亮起）。"""
        style, color, opacity = self._config.icon_background(self._cat_id)
        self._syncing = True
        try:
            for name, btn in self._style_buttons.items():
                btn.setChecked(style == name)
        finally:
            self._syncing = False
        if not keep_slider:
            self._set_slider(self._opacity_slider, int(opacity), f"{int(opacity)}%")
        else:
            self._slider_labels[self._opacity_slider].setText(f"{int(opacity)}%")
        current = QColor(str(color))
        self._color_name.setText(current.name().upper() if current.isValid() else "")
        self._borderless.setChecked(bool(self._config.icon_borderless(self._cat_id)))
        label_color = self._config.icon_label_color(self._cat_id)
        self._label_color_name.setText(str(label_color).upper() if label_color else "")
        self._set_slider(
            self._label_opacity_slider,
            int(self._config.icon_label_opacity(self._cat_id)),
            f"{int(self._config.icon_label_opacity(self._cat_id))}%",
        )
        self._sync_border_color_ui()

    def _pick_color(self, title: str, current_hex: str | None) -> str | None:
        """自建置顶取色框（系统对话框在桌面层会跑到屏幕底部）。

        界面文字由 Qt 自带的简体中文翻译提供（main.py 启动时加载）。
        """
        from PySide6.QtWidgets import QColorDialog

        current = QColor(str(current_hex or ""))
        if not current.isValid():
            current = QColor("#202630")
        dialog = QColorDialog(current)
        dialog.setWindowTitle(title)
        dialog.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        dialog.setWindowFlag(Qt.WindowType.Tool, True)
        # 必须在 show() 之前设成模态：Qt 只给"显示时已是模态"的对话框登记为活动模态窗口，
        # 之后 exec() 才会真正拦住对本程序其他窗口（包括本浮窗）的输入，避免重入。
        dialog.setModal(True)
        screen = QGuiApplication.screenAt(self.frameGeometry().center())
        area = (screen or QGuiApplication.primaryScreen()).availableGeometry()
        dialog.adjustSize()
        dialog.move(
            area.center().x() - dialog.width() // 2,
            area.center().y() - dialog.height() // 2,
        )
        dialog.show()
        dialog.raise_()
        accepted = dialog.exec() == QColorDialog.DialogCode.Accepted
        chosen = dialog.currentColor()
        dialog.deleteLater()
        if accepted and chosen.isValid():
            return chosen.name()
        return None

    def _choose_color(self) -> None:
        """图标背景颜色：直接进取色器。"""
        _style, current_hex, _opacity = self._config.icon_background(self._cat_id)
        chosen = self._pick_color("选择图标背景颜色", current_hex)
        if chosen:
            self._set_color(chosen)

    def _reset_background(self) -> None:
        """「恢复默认背景」：样式 / 颜色 / 透明度都回到程序默认（玻璃 + 默认色 + 55%）。"""
        config = self._config
        style = str(getattr(config, "background_style", "glass") or "glass")
        color = str(getattr(config, "background_color", DEFAULT_BACKGROUND_COLOR) or DEFAULT_BACKGROUND_COLOR)
        opacity = int(getattr(config, "background_opacity", DEFAULT_BACKGROUND_OPACITY) or DEFAULT_BACKGROUND_OPACITY)
        self._set_background({"style": style, "color": color, "opacity": opacity})

    def _default_frame(self) -> tuple[int, int]:
        """默认外框（宽, 高）：整组图标大小 + 默认边距与文字行。"""
        base = int(getattr(self._config, "icon_px", DEFAULT_ICON_PX) or DEFAULT_ICON_PX)
        return frame_size(base, base, ICON_PADDING_PX, DEFAULT_FONT_PX)

    def _frame_bounds(self) -> tuple[tuple[int, int], tuple[int, int]]:
        """拉条两端的真实外框（最小, 最大）：直接由图标区尺寸上下限换算。

        图标区能缩到 MIN_ICON_PX、放到 MAX_ICON_PX，外框就是这两个尺寸加默认
        边距与文字行——拉条 0% / 100% 正好顶到这两头，中间没有拉不动的空行程。
        """
        return (
            frame_size(MIN_ICON_PX, MIN_ICON_PX, ICON_PADDING_PX, DEFAULT_FONT_PX),
            frame_size(MAX_ICON_PX, MAX_ICON_PX, ICON_PADDING_PX, DEFAULT_FONT_PX),
        )

    def _scale_of_width(self, width: int) -> int:
        """外框宽度 → 拉条百分比（0% = 最小边框，100% = 最大边框）。"""
        (min_w, _min_h), (max_w, _max_h) = self._frame_bounds()
        if max_w <= min_w:
            return FRAME_SCALE_MAX_PCT
        pct = int(round((int(width) - min_w) * 100 / (max_w - min_w)))
        return max(FRAME_SCALE_MIN_PCT, min(FRAME_SCALE_MAX_PCT, pct))

    def _default_frame_pct(self) -> int:
        """默认边框在拉条上的位置（图标尺寸是默认值时的百分比）。"""
        base_width, _base_height = self._default_frame()
        return self._scale_of_width(base_width)

    def _frame_scale(self) -> int:
        """当前边框在拉条上的百分比（0 = 最小，100 = 最大）。"""
        slot = self._config.slot_for(self._cat_id)
        base = int(getattr(self._config, "icon_px", DEFAULT_ICON_PX) or DEFAULT_ICON_PX)
        width, _height = frame_size(
            slot_px(slot, base), slot_h(slot, base), slot_pad(slot), slot_font(slot)
        )
        return self._scale_of_width(width)

    def _frame_metrics(self, value: int) -> tuple[int, int]:
        """拉条百分比 → 图标区宽高（宽高各按自己的上下限线性插值）。"""
        (min_w, min_h), (max_w, max_h) = self._frame_bounds()
        pct = max(0, min(100, int(value)))
        frame_w = min_w + (max_w - min_w) * pct / 100.0
        frame_h = min_h + (max_h - min_h) * pct / 100.0
        width = int(round(frame_w)) - 2 * ICON_PADDING_PX
        height = int(round(frame_h)) - 2 * ICON_PADDING_PX - label_height(DEFAULT_FONT_PX)
        width = max(MIN_ICON_PX, min(MAX_ICON_PX, width))
        height = max(MIN_ICON_PX, min(MAX_ICON_PX, height))
        return width, height

    def _on_frame_scale_changed(self, value: int) -> None:
        """拉条改边框大小：换算成图标区宽高下发。"""
        width, height = self._frame_metrics(int(value))
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_FRAME,
            {
                "cat_id": self._cat_id,
                "width": width,
                "height": height,
                "apply_all": self._apply_all.isChecked(),
            },
        )

    def _reset_border(self) -> None:
        """「恢复默认边框」：尺寸、颜色、无边框模式一起回默认。"""
        self._live(
            ContextMenuBuilder.ACTION_RESET_ICON_BORDER,
            {"cat_id": self._cat_id, "apply_all": self._apply_all.isChecked()},
        )
        self._sync_border_color_ui()
        self._syncing = True
        try:
            self._borderless.setChecked(False)
        finally:
            self._syncing = False
        self._set_slider(self._frame_slider, self._default_frame_pct(),
                         f"{self._default_frame_pct()}%")
        self._show_hint("边框已恢复默认。")

    def _choose_label_color(self) -> None:
        """图标下方文字颜色：直接进取色器。"""
        current = self._config.icon_label_color(self._cat_id)
        chosen = self._pick_color("选择图标文字颜色", current)
        if chosen:
            self._set_label_color(chosen)

    def _set_label_color(self, color: str | None) -> None:
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_LABEL_COLOR,
            {"cat_id": self._cat_id, "color": color, "apply_all": self._apply_all.isChecked()},
        )
        label_color = self._config.icon_label_color(self._cat_id)
        # 自动（跟随背景亮度）时不写任何字样，只在选了具体颜色时显示色值
        self._label_color_name.setText(str(label_color).upper() if label_color else "")

    def _reset_label_color(self) -> None:
        """「恢复默认文字颜色」：颜色回自动，并把文字透明度一起恢复成 100%。"""
        self._set_label_color(None)
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_LABEL_OPACITY,
            {"cat_id": self._cat_id, "opacity": 100, "apply_all": self._apply_all.isChecked()},
        )
        self._set_slider(self._label_opacity_slider, 100, "100%")

    def _on_label_opacity_changed(self, value: int) -> None:
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_LABEL_OPACITY,
            {
                "cat_id": self._cat_id,
                "opacity": int(value),
                "apply_all": self._apply_all.isChecked(),
            },
        )

    def _choose_border_color(self) -> None:
        """图标边框描边颜色：直接进取色器。"""
        current = self._config.icon_border_color(self._cat_id)
        if not current:
            _style, current, _opacity = self._config.icon_background(self._cat_id)
        chosen = self._pick_color("选择图标边框颜色", current)
        if chosen:
            self._set_border_color(chosen)

    def _set_border_color(self, color: str | None) -> None:
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_BORDER_COLOR,
            {"cat_id": self._cat_id, "color": color, "apply_all": self._apply_all.isChecked()},
        )
        self._sync_border_color_ui()

    def _sync_border_color_ui(self) -> None:
        color = self._config.icon_border_color(self._cat_id)
        self._border_color_btn.setText(color.upper() if color else "边框颜色…")
        self._border_color_btn.setToolTip(
            f"当前边框颜色 {color.upper()}，点击打开取色器" if color
            else "打开取色器设置图标边框描边颜色"
        )

    def _on_label_side_toggled(self, side: str, checked: bool) -> None:
        """文字显示位置：上 / 下横排，左 / 右竖排（互斥，未选中不派发）。"""
        if self._syncing or not checked:
            return
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_LABEL_SIDE,
            {
                "cat_id": self._cat_id,
                "side": side,
                "apply_all": self._apply_all.isChecked(),
            },
        )

    def _on_borderless_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._live(
            ContextMenuBuilder.ACTION_SET_ICON_BORDERLESS,
            {
                "cat_id": self._cat_id,
                "borderless": bool(checked),
                "apply_all": self._apply_all.isChecked(),
            },
        )

    # -- 内部：隐藏 / 恢复 ------------------------------------------------------

    def _restore_all(self) -> None:
        hidden = self._hidden_ids()
        if not hidden:
            return
        if self._ring_restore_blocked():
            self._warn(self._ring_full_message())
            return
        for cid in hidden:
            self._dispatch(ContextMenuBuilder.ACTION_RESTORE, cid)
        self.close()

    def _hidden_ids(self) -> list[str]:
        found: list[str] = []
        for slot in getattr(self._config, "slots", []) or []:
            if not bool(getattr(slot, "hidden", False)):
                continue
            cid = getattr(slot, "cat_id", None)
            if cid and cid not in found:
                found.append(str(cid))
        return found

    def _visible_icon_count(self) -> int:
        ids = {
            ContextMenuBuilder._cat_id(c)
            for c in self._categories
            if ContextMenuBuilder._cat_id(c)
        }
        return sum(
            1
            for slot in getattr(self._config, "slots", []) or []
            if getattr(slot, "cat_id", None) in ids
            and not bool(getattr(slot, "hidden", False))
        )

    # -- 内部：圆环图标栏容量（第 7 批） -----------------------------------------

    def _is_ring(self) -> bool:
        return capacity.is_ring(self._config)

    def _ring_used_slots(self) -> int:
        """圆环里已被分类占用的位置数（隐藏图标也算：它们恢复时要用回原位）。"""
        return capacity.ring_used_slots(self._config)

    def _ring_capacity(self) -> int:
        """圆环的物理位置数：默认 8（1 中心 + 7 扇形），已有更多槽位时以实际为准。"""
        return capacity.ring_capacity(self._config)

    def _ring_add_blocked(self) -> bool:
        """圆环要不要拒绝"新增图标"：位置占满或可见图标已满。

        口径与托盘「新建图标指向路径…」共用 ``app.desktop_icons.capacity``。
        """
        return capacity.ring_add_blocked(self._config, self._categories)

    def _ring_restore_blocked(self) -> bool:
        """圆环要不要拒绝"恢复全部隐藏图标"：屏幕上已经摆满 8 个图标。

        按用户口径：圆环就 8 个位置，屏幕已满时再恢复就会出现放不下的图标，
        所以直接提示"图标栏已满"并且不动配置。
        """
        return capacity.ring_restore_blocked(self._config, self._categories)

    def _ring_full_message(self) -> str:
        return capacity.RING_FULL_MESSAGE

    # -- 内部：面板内提示 -------------------------------------------------------

    def _show_hint(self, text: str) -> None:
        """把提示写进面板里（不弹窗：桌面图标层里模态框会被压在下面）。"""
        hint = getattr(self, "_hint", None)
        if hint is None:
            return
        hint.setText(" ".join(str(text or "").split()))
        hint.setVisible(bool(hint.text()))
        self.adjustSize()

    def _warn(self, text: str) -> None:
        if self.warn_handler is not None:
            self.warn_handler(text)
            return
        self._show_hint(text)

    # -- 内部：重命名 / 删除 / 新增指向路径（第 7 批） ---------------------------

    def _cat_label(self) -> str:
        cat = next(
            (c for c in self._categories
             if ContextMenuBuilder._cat_id(c) == self._cat_id),
            None,
        )
        return ContextMenuBuilder._label(cat) if cat is not None else ""

    def _rename_category(self) -> None:
        """把第一行输入框里的名字应用上去（图标名 + 指向的文件夹一起改）。"""
        current = self._cat_label()
        label = str(self._rename_edit.text() or "").strip()[:20]
        if not label:
            self._warn("名字不能为空：写上新的名字，再点「保存重命名」。")
            self._rename_edit.setFocus()
            return
        if label == current:
            self._warn("新名字和现在的一样，没有做任何改动。")
            return
        self._exit_rename()
        self._apply_and_close(
            ContextMenuBuilder.ACTION_RENAME, {"cat_id": self._cat_id, "label": label}
        )

    def _delete_current(self) -> None:
        if len(self._categories) <= 1:
            self._warn("至少要保留一个图标，否则桌面上就没有入口了。")
            return
        self._apply_and_close(ContextMenuBuilder.ACTION_DELETE, self._cat_id)

    def _add_category_from_path(self) -> None:
        if self._ring_add_blocked():
            self._warn(self._ring_full_message())
            return
        from PySide6.QtWidgets import QFileDialog

        self._pause_dismiss(True)
        try:
            path = QFileDialog.getExistingDirectory(self, "选择图标指向的文件夹", "")
        finally:
            self._pause_dismiss(False)
        if not path:
            return
        self._apply_and_close(ContextMenuBuilder.ACTION_ADD_CATEGORY, {"path": path})


def ring_center_cat(config: Any) -> str | None:
    """保留旧接口：当前圆环不需要额外中心配置。"""
    if str(getattr(config, "mode", "")) == MODE_RING:
        return None
    return None


