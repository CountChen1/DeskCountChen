"""设置对话框：单个分类的**面板**设置（改动只影响该分类）。

可调项（均为分类独立外观）：
显示文字 / 面板宽高 / 圆角 0–24 / 背景色 / 透明度 0–100 /
弹出位置模式（贴合鼠标落点 / 屏幕居中）/ 面板材质（毛玻璃 / 纯色）。

v3.5.7 说明：**图标尺寸、图标图片这两项已经从本对话框移除**——它们在
「图标设置」浮窗里已经有，两处都能改容易改乱。本对话框现在只管面板本身，
打开、点确定都不会碰分类的 icon_px / image。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
)

from app.config import (
    MATERIAL_BLUR,
    MATERIAL_SOLID,
    CategoryConfig,
    LABEL_MAX_CHARS,
    MIN_PANEL_H,
    MIN_PANEL_W,
    OPACITY_MAX,
    OPACITY_MIN,
    POS_UNSET,
    RADIUS_MAX,
    RADIUS_MIN,
)

# 注意：这里**不要**写 `from app.paths import ICONS_DIR`。那是导入期的值拷贝，
# 一旦 paths.set_data_root() / 测试沙箱重定向，模块里留着的仍是旧路径。
# 需要路径时统一 `from app import paths` 再 `paths.ICONS_DIR`（动态读取）。

logger = logging.getLogger(__name__)

APPLY_ALL_FEEDBACK_MS = 2000     # 按钮文案"已应用到 N 个分类"的停留时长
INVALID_FILENAME_CHARS = '\\/:*?"<>|'

#: 配色跟"图标设置"浮窗对齐（深色 #22262E + 淡描边 + #6265FF 强调色），
#: 免得同一套设置里两个窗口一深一浅像两个软件。
_DIALOG_QSS = """
QDialog { background: #22262E; }
QLabel { color: #EDF1F7; font-size: 12px; }
QLabel#hint { color: rgba(237,241,247,0.55); font-size: 11px; }
QLineEdit, QSpinBox, QComboBox {
    background: rgba(0,0,0,0.28);
    border: 1px solid rgba(255,255,255,0.18);
    border-radius: 7px;
    padding: 4px 8px;
    color: #FFFFFF;
    font-size: 12px;
    selection-background-color: #6265FF;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus { border: 1px solid #6265FF; }
/* 勾选框：不写这条就是系统默认调色板（黑字），在 #22262E 深底上根本看不清。
   小方框本身不自定义——系统默认的白底深勾在深色对话框里最清楚。 */
QCheckBox { color: #EDF1F7; font-size: 12px; spacing: 7px; }
QCheckBox:disabled { color: rgba(237,241,247,0.35); }
QSpinBox::up-button, QSpinBox::down-button {
    width: 15px;
    background: rgba(255,255,255,0.10);
    border: none;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {
    background: rgba(255,255,255,0.22);
}
QComboBox QAbstractItemView {
    background: #22262E;
    color: #EDF1F7;
    border: 1px solid rgba(255,255,255,0.18);
    selection-background-color: #6265FF;
}
QPushButton {
    background: rgba(255,255,255,0.06);
    border: 1px solid rgba(255,255,255,0.14);
    border-radius: 7px;
    padding: 5px 10px;
    color: #EDF1F7;
    font-size: 12px;
}
QPushButton:hover { background: rgba(255,255,255,0.16); }
QPushButton:pressed { background: rgba(255,255,255,0.24); }
QPushButton:disabled { color: rgba(237,241,247,0.35); }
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


class SettingsDialog(QDialog):
    """单分类皮肤设置。OK 后直接写回 cat（sanitize 保证约束）。"""

    settings_applied = Signal()            # 任意设置已写回 cat
    category_renamed = Signal(str)         # cat_id（label 有变化时）
    open_folder_requested = Signal(str)    # cat_id（"打开此分类文件夹"按钮）

    def __init__(self, cat: CategoryConfig, parent=None) -> None:
        super().__init__(parent)
        self.cat = cat
        self._image_source = ""      # 用户新选的原图路径；""=不变
        self._image_cleared = False  # 用户清空图片=恢复默认
        self._bg_color = cat.bg_color
        self._old_label = cat.label
        # 「应用到全部分类」的落地回调：Callable[[cat_id], int] → 受影响分类数。
        # 由 AppController 注入（controller.apply_to_all_categories 的包装）；
        # 未注入时按钮禁用（对话框单独使用/单测场景）。
        self.apply_all_handler = None
        # 实时预览回调：Callable[[CategoryConfig], None]。面板正开着时由控制器注入，
        # 每改一个控件就把最新外观刷到那个面板上（用户要"看着面板调"）。
        self.preview_handler = None
        self._apply_all_default_text = "应用到全部分类"
        self.setWindowTitle(f"面板设置 - {cat.label}")
        self.setMinimumWidth(380)
        self.setStyleSheet(_DIALOG_QSS)
        self._build_ui()

    # -- UI ----------------------------------------------------------------

    def _build_ui(self) -> None:
        self.ed_label = QLineEdit(self.cat.label)
        self.ed_label.setMaxLength(LABEL_MAX_CHARS)

        # 图标尺寸 / 图标图片：已移到「图标设置」浮窗，这里不再提供，也不改 cat 的对应字段
        self.sp_panel_w = QSpinBox()
        self.sp_panel_w.setRange(MIN_PANEL_W, 4000)
        self.sp_panel_w.setSingleStep(10)
        self.sp_panel_w.setValue(self.cat.panel_w)

        self.sp_panel_h = QSpinBox()
        self.sp_panel_h.setRange(MIN_PANEL_H, 3000)
        self.sp_panel_h.setSingleStep(10)
        self.sp_panel_h.setValue(self.cat.panel_h)

        self.sp_radius = QSpinBox()
        self.sp_radius.setRange(RADIUS_MIN, RADIUS_MAX)
        self.sp_radius.setValue(self.cat.radius)
        self.sp_radius.setSuffix(" px")

        self.btn_color = QPushButton(self._bg_color)
        self._update_color_button()
        self.btn_color.clicked.connect(self._on_pick_color)

        self.sl_opacity = QSlider()
        self.sl_opacity.setOrientation(Qt.Orientation.Horizontal)
        self.sl_opacity.setRange(OPACITY_MIN, OPACITY_MAX)
        self.sl_opacity.setValue(self.cat.opacity)
        self.lb_opacity = QLineEdit(str(self.cat.opacity))
        self.lb_opacity.setFixedWidth(48)
        self.sl_opacity.valueChanged.connect(lambda v: self.lb_opacity.setText(str(v)))
        opacity_row = QHBoxLayout()
        opacity_row.addWidget(self.sl_opacity, 1)
        opacity_row.addWidget(self.lb_opacity)

        self.cmb_position = QComboBox()
        self.cmb_position.addItem("贴合鼠标落点", "anchor")
        self.cmb_position.addItem("屏幕居中", "center")
        idx = 0 if self.cat.position_mode == "anchor" else 1
        self.cmb_position.setCurrentIndex(idx)

        # 手动摆位：勾上后抽屉面板变成"只能拖"的板子，拖到哪就记哪
        self.chk_manual = QCheckBox("由我决定弹出位置（直接拖动面板）")
        self.chk_manual.setToolTip(
            "勾上之后，抽屉面板里点图标、点按钮全部暂时失效，\n"
            "整块面板只能用鼠标拖动：拖到屏幕任意位置松手即保存，\n"
            "点「确定」后记住这里，以后每次弹出都开在这个位置。"
        )
        self.chk_manual.setChecked(self.cat.position_mode == "manual")
        self.chk_manual.toggled.connect(self._on_manual_toggled)

        self.cmb_material = QComboBox()
        self.cmb_material.addItem("毛玻璃（截屏模糊）", MATERIAL_BLUR)
        self.cmb_material.addItem("纯色（无模糊）", MATERIAL_SOLID)
        idx_material = 0 if self.cat.material != MATERIAL_SOLID else 1
        self.cmb_material.setCurrentIndex(idx_material)
        self.cmb_material.setToolTip(
            "毛玻璃 = 截屏后模糊作为面板背景（Win10 上比系统亚克力流畅得多）；\n"
            "纯色 = 只用背景色填充（v1.4 行为）。"
        )

        form = QFormLayout()
        form.addRow("显示文字：", self.ed_label)
        form.addRow("面板宽度：", self.sp_panel_w)
        form.addRow("面板高度：", self.sp_panel_h)
        form.addRow("面板圆角：", self.sp_radius)
        form.addRow("背景色：", self.btn_color)
        form.addRow("透明度：", opacity_row)
        form.addRow("弹出位置：", self.cmb_position)
        form.addRow("", self.chk_manual)
        form.addRow("面板材质：", self.cmb_material)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)

        btn_open_folder = QPushButton("打开此分类文件夹")
        btn_open_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open_folder.clicked.connect(
            lambda: self.open_folder_requested.emit(self.cat.id)
        )

        # 「应用到全部分类」：把当前界面上的皮肤复制到所有分类（v1.5）
        self.btn_apply_all = QPushButton(self._apply_all_default_text)
        self.btn_apply_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply_all.setToolTip(
            "把当前的面板宽高 / 圆角 / 背景色 / 透明度 / 弹出位置 / 材质\n"
            "复制到全部分类（显示文字与图标保持各自独立）。"
        )
        self.btn_apply_all.clicked.connect(self._on_apply_all)
        self.btn_apply_all.setEnabled(self.apply_all_handler is not None)
        self._apply_all_timer = QTimer(self)
        self._apply_all_timer.setSingleShot(True)
        self._apply_all_timer.setInterval(APPLY_ALL_FEEDBACK_MS)
        self._apply_all_timer.timeout.connect(self._reset_apply_all_text)

        self.lb_apply_hint = QLabel(
            "改动会实时反映到已打开的面板上；点「确定」才写进配置（取消＝还原）。"
        )
        self.lb_apply_hint.setObjectName("hint")
        self.lb_apply_hint.setWordWrap(True)

        # 勾上手动摆位时多给一句操作指引（提示的"悬浮提示"已经在 checkbox 上，
        # 这里再放一条常驻文字，免得用户勾完不知道下一步该干什么）
        self.lb_manual_hint = QLabel(
            "现在可以直接用鼠标把抽屉面板拖到任意位置，松手即保存；"
            "这期间面板里的图标和按钮暂时点不了。"
        )
        self.lb_manual_hint.setObjectName("hint")
        self.lb_manual_hint.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.lb_manual_hint)
        layout.addWidget(btn_open_folder)
        layout.addWidget(self.btn_apply_all)
        layout.addWidget(self.lb_apply_hint)
        layout.addWidget(buttons)

        # 实时预览：这些控件一变就把最新外观推给面板（见 _emit_preview）
        self.sp_panel_w.valueChanged.connect(self._emit_preview)
        self.sp_panel_h.valueChanged.connect(self._emit_preview)
        self.sp_radius.valueChanged.connect(self._emit_preview)
        self.sl_opacity.valueChanged.connect(self._emit_preview)
        self.cmb_position.currentIndexChanged.connect(self._emit_preview)
        self.cmb_material.currentIndexChanged.connect(self._emit_preview)
        self._sync_manual_widgets()

    def _on_manual_toggled(self, checked: bool) -> None:
        """勾/取消「由我决定弹出位置」：下拉框跟着失效/恢复，并立刻推一次预览。"""
        self._sync_manual_widgets()
        self._emit_preview()

    def _sync_manual_widgets(self) -> None:
        manual = self.chk_manual.isChecked()
        # 手动模式下"贴合落点/居中"没有意义，灰掉比留着让人误点好
        self.cmb_position.setEnabled(not manual)
        self.cmb_position.setToolTip(
            "已由你决定位置：取消勾选「由我决定弹出位置」后这里才生效。" if manual else ""
        )
        if manual:
            self.lb_manual_hint.show()
        else:
            self.lb_manual_hint.hide()

    def _update_color_button(self) -> None:
        self.btn_color.setStyleSheet(
            f"QPushButton {{ background: {self._bg_color}; color: #222; "
            f"border: 1px solid #888; border-radius: 4px; padding: 3px 16px; }}"
        )
        self.btn_color.setText(self._bg_color)

    # -- 交互 ----------------------------------------------------------------

    def _on_pick_color(self) -> None:
        color = QColorDialog.getColor(QColor(self._bg_color), self, "选择面板背景色")
        if color.isValid():
            self._bg_color = color.name().upper()
            self._update_color_button()
            self._emit_preview()

    # -- 实时预览 --------------------------------------------------------------

    def _emit_preview(self) -> None:
        """把界面值落到 cat 并交给控制器刷到正在打开的面板上。

        没有面板/没注入回调时静默跳过（对话框单独用、托盘里改的时候仍是
        「确定后才生效」的老行为）。
        """
        handler = self.preview_handler
        if handler is None:
            return
        self._collect_into_cat()
        try:
            handler(self.cat)
        except Exception as exc:  # noqa: BLE001 - 预览失败不能让对话框崩
            logger.warning("面板实时预览失败: %s", exc)

    # -- 收集 ----------------------------------------------------------------

    def _collect_into_cat(self) -> None:
        """把界面上的值写回 ``self.cat``（不 accept、不发信号）。

        OK 与「应用到全部分类」共用同一段收集逻辑：后者要先把当前界面值
        落到源分类，controller 才能从源分类复制到其余分类。
        """
        cat = self.cat
        label = self.ed_label.text().strip()
        cat.label = (label or cat.label)[:LABEL_MAX_CHARS]
        # icon_px 与 image **不动**：它们归「图标设置」浮窗管，这里碰一下就会把
        # 图标设置里的选择冲掉（用户明确要求两处不重叠）。
        cat.panel_w = self.sp_panel_w.value()
        cat.panel_h = self.sp_panel_h.value()
        cat.radius = self.sp_radius.value()
        cat.bg_color = self._bg_color
        cat.opacity = self.sl_opacity.value()
        if self.chk_manual.isChecked():
            # 勾了「由我决定」→ manual；坐标由拖拽松手时实时写、确定时再确认一次
            cat.position_mode = "manual"
        else:
            cat.position_mode = self.cmb_position.currentData() or "anchor"
            # 取消勾选又选了贴合落点/居中 → 旧的手动坐标作废，别留着下次误用
            cat.pos_x = cat.pos_y = POS_UNSET
        cat.material = self.cmb_material.currentData() or MATERIAL_BLUR
        # 永远"不改图标图片"：controller 拿到这两个值后什么都不做
        self._image_source = ""
        self._image_cleared = False
        cat.sanitize()

    def _on_apply_all(self) -> None:
        """「应用到全部分类」：先收集当前界面值到源分类，再回调 controller。"""
        handler = self.apply_all_handler
        if handler is None:
            return
        self._collect_into_cat()
        try:
            count = int(handler(self.cat.id) or 0)
        except Exception as exc:  # noqa: BLE001 - 反馈失败不能让对话框崩
            logger.warning("应用到全部分类失败: %s", exc)
            count = 0
        self.btn_apply_all.setText(f"已应用到 {count} 个分类")
        self._apply_all_timer.start()

    def _reset_apply_all_text(self) -> None:
        self.btn_apply_all.setText(self._apply_all_default_text)

    def _on_accept(self) -> None:
        self._collect_into_cat()
        if self._old_label != self.cat.label:
            self.category_renamed.emit(self.cat.id)
        self.settings_applied.emit()
        self.accept()

    # -- 对外属性 -------------------------------------------------------------

    def showEvent(self, event) -> None:  # noqa: N802
        """显示时再同步按钮可用性：controller 是在构造之后才注入回调的。"""
        self.btn_apply_all.setEnabled(self.apply_all_handler is not None)
        super().showEvent(event)

    @property
    def image_source(self) -> str:
        """用户新选的原图路径（""=不变）；controller 负责复制到 .icons。"""
        return self._image_source

    @property
    def image_cleared(self) -> bool:
        """用户是否选择恢复默认图标。"""
        return self._image_cleared

    def exec_(self) -> int:
        """兼容命名的 exec 别名。"""
        return self.exec()
