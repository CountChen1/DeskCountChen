"""图标右键菜单构建（布局 / 锁定 / 背景 / 隐藏 / 恢复）。

菜单只构建并回调 ``dispatch(action, value)``，不直接改配置或窗口，
保持与 overlay 的低耦合；QMenu 由调用方强引用到 exec 结束。
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor, QCursor, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QColorDialog, QDialog, QMenu

from app.desktop_icons import LAYOUT_MODES, MODE_LABELS

# 图标背景常用色（菜单里带色块图标，点一下即生效，不必走取色对话框）。
PRESET_COLORS: tuple[tuple[str, str], ...] = (
    ("靛蓝", "#6265FF"),
    ("天青", "#3BA7FF"),
    ("青碧", "#2FD3B5"),
    ("草绿", "#57C15A"),
    ("明黄", "#F2C14E"),
    ("活力橙", "#FF8A3D"),
    ("玫红", "#FF5C8A"),
    ("紫罗兰", "#A46BFF"),
    ("石墨", "#2B2F36"),
    ("银灰", "#C9CED6"),
)

SWATCH_PX = 16


def _swatch_icon(hex_value: str) -> QIcon:
    """生成颜色小方块图标（带一圈浅边框，深色皮肤下也看得清）。"""
    pixmap = QPixmap(SWATCH_PX, SWATCH_PX)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    color = QColor(hex_value)
    if not color.isValid():
        color = QColor(32, 38, 48)
    painter.setBrush(color)
    painter.setPen(QColor(255, 255, 255, 120))
    painter.drawRoundedRect(1, 1, SWATCH_PX - 2, SWATCH_PX - 2, 3, 3)
    painter.end()
    return QIcon(pixmap)


class ContextMenuBuilder:
    """构造右键菜单（全部动作以字符串 action 分发）。"""

    ACTION_SET_MODE = "set_mode"
    ACTION_SET_LOCKED = "set_locked"
    ACTION_SET_BACKGROUND = "set_background"
    ACTION_HIDE = "hide_icon"
    ACTION_RESTORE = "restore_icon"
    # 右键设置浮窗（quick_settings.py）专用：只作用于当前这个图标的设置
    ACTION_SET_ICON_BACKGROUND = "set_icon_background"
    ACTION_SET_ICON_METRICS = "set_icon_metrics"
    ACTION_SET_ICON_IMAGE = "set_icon_image"
    # 风格浮窗里单击一张内置素材：直接换图标，不经过裁剪编辑器
    ACTION_SET_ICON_PRESET = "set_icon_preset"
    ACTION_RESET_ICON_IMAGE = "reset_icon_image"
    ACTION_SET_ICON_LABEL_COLOR = "set_icon_label_color"
    ACTION_SET_ICON_LABEL_OPACITY = "set_icon_label_opacity"
    # 文字显示位置：上方 / 下方（横排）、左边 / 右边（竖排）
    ACTION_SET_ICON_LABEL_SIDE = "set_icon_label_side"
    ACTION_SET_ICON_BORDER_COLOR = "set_icon_border_color"
    ACTION_SET_ICON_BORDERLESS = "set_icon_borderless"
    # 「边框大小」拉条：按比例换算好的边框宽高（0/0 = 默认）
    ACTION_SET_ICON_FRAME = "set_icon_frame"
    # 「恢复默认边框」：尺寸 + 颜色 + 无边框模式一起回默认
    ACTION_RESET_ICON_BORDER = "reset_icon_border"
    # 边框尺寸回到默认（宽高都回整组正方形），别的图标不动
    ACTION_RESET_ICON_FRAME = "reset_icon_frame"
    ACTION_SET_ICON_OPACITY = "set_icon_opacity"
    # 第 7 批：重命名 / 删除这个图标（不是隐藏）/ 新增一个指向任意文件夹的图标
    ACTION_RENAME = "rename_category"
    ACTION_DELETE = "delete_icon"
    ACTION_ADD_CATEGORY = "add_category_path"

    @staticmethod
    def _label(cat: Any) -> str:
        if isinstance(cat, str):
            return cat
        if isinstance(cat, dict):
            return str(cat.get("label") or cat.get("dir") or cat.get("id") or "")
        return str(getattr(cat, "label", "") or getattr(cat, "dir", "") or getattr(cat, "id", ""))

    @staticmethod
    def _cat_id(cat: Any) -> str | None:
        if isinstance(cat, str):
            return cat
        if isinstance(cat, dict):
            value = cat.get("id")
        else:
            value = getattr(cat, "id", None)
        return str(value) if value else None

    @staticmethod
    def _choose_color(config: Any, dispatch: Callable[[str, Any], None], parent=None) -> None:
        current = QColor(str(getattr(config, "background_color", "#202630")))
        if not current.isValid():
            current = QColor(32, 38, 48)
        # 图标窗嵌在桌面层里不抢焦点：静态 getColor 的原生对话框会被压在桌面下，
        # 表现为"点了背景颜色…什么都没发生"。这里自建对话框、钉成 topmost，并
        # 居中摆放（跟随菜单会贴到屏幕底部，确定/取消按钮被挤到屏幕外）。
        dialog = QColorDialog(current)
        dialog.setWindowTitle("选择图标背景颜色")
        dialog.setOption(QColorDialog.ColorDialogOption.DontUseNativeDialog, True)
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        dialog.setWindowFlag(Qt.WindowType.Tool, True)
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            dialog.adjustSize()
            dialog.move(
                available.center().x() - dialog.width() // 2,
                available.center().y() - dialog.height() // 2,
            )
        dialog.show()
        dialog.raise_()
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        chosen = dialog.currentColor()
        dialog.deleteLater()
        if accepted and chosen.isValid():
            dispatch(
                ContextMenuBuilder.ACTION_SET_BACKGROUND,
                {"style": "glass", "color": chosen.name()},
            )

    @staticmethod
    def build(
        parent,
        cat_id: str,
        config: Any,
        categories: list[Any],
        dispatch: Callable[[str, Any], None],
    ) -> QMenu:
        """构建菜单；所有子菜单项发出 ``dispatch(action, value)``。"""
        # 不能写 QMenu(parent)：overlay 传入的 parent 是 QObject（DesktopIconOverlay），
        # 而 QMenu 只接受 QWidget|None，PySide6 会直接 TypeError。菜单生命周期由
        # overlay._menu 强引用到 exec 结束，这里显式传 None 即可。
        menu = QMenu()
        menu.setTitle(ContextMenuBuilder._label(next(
            (c for c in categories if ContextMenuBuilder._cat_id(c) == cat_id), cat_id
        )))

        # 1) 整组布局（单选）；自由拖动不再是布局，而是由锁定开关控制。
        mode_menu = menu.addMenu("布局")
        current_mode = str(getattr(config, "mode", ""))
        for mode in LAYOUT_MODES:
            action = QAction(MODE_LABELS.get(mode, mode), mode_menu)
            action.setCheckable(True)
            action.setChecked(mode == current_mode)
            action.triggered.connect(
                lambda _checked=False, m=mode: dispatch(ContextMenuBuilder.ACTION_SET_MODE, m)
            )
            mode_menu.addAction(action)

        lock_action = QAction("锁定布局", menu)
        lock_action.setCheckable(True)
        lock_action.setChecked(bool(getattr(config, "layout_locked", False)))
        lock_action.triggered.connect(
            lambda checked=False: dispatch(ContextMenuBuilder.ACTION_SET_LOCKED, bool(checked))
        )
        menu.addAction(lock_action)

        # 2) 图标背景：透明 / 玻璃 / 颜色 / 透明度。
        background_menu = menu.addMenu("图标背景")
        current_style = str(getattr(config, "background_style", "glass"))
        transparent_action = QAction("透明", background_menu)
        transparent_action.setCheckable(True)
        transparent_action.setChecked(current_style == "transparent")
        transparent_action.triggered.connect(
            lambda _checked=False: dispatch(
                ContextMenuBuilder.ACTION_SET_BACKGROUND,
                {"style": "transparent", "opacity": 0},
            )
        )
        background_menu.addAction(transparent_action)

        glass_action = QAction("玻璃", background_menu)
        glass_action.setCheckable(True)
        glass_action.setChecked(current_style == "glass")
        glass_action.triggered.connect(
            lambda _checked=False: dispatch(
                ContextMenuBuilder.ACTION_SET_BACKGROUND,
                {"style": "glass", "opacity": int(getattr(config, "background_opacity", 55)) or 55},
            )
        )
        background_menu.addAction(glass_action)

        # 背景颜色：不再铺预设色块（用户要求），直接进取色器一步到位。
        background_menu.addSeparator()
        custom_action = QAction("设置颜色…", background_menu)
        custom_action.triggered.connect(
            lambda _checked=False: ContextMenuBuilder._choose_color(config, dispatch, menu)
        )
        background_menu.addAction(custom_action)
        background_menu.addSeparator()

        opacity_menu = background_menu.addMenu("背景透明度")
        current_opacity = int(getattr(config, "background_opacity", 55))
        for value in (0, 25, 50, 75, 100):
            action = QAction(f"{value}%", opacity_menu)
            action.setCheckable(True)
            action.setChecked(current_opacity == value)
            action.triggered.connect(
                lambda _checked=False, v=value: dispatch(
                    ContextMenuBuilder.ACTION_SET_BACKGROUND,
                    {"style": "glass" if v else "transparent", "opacity": v},
                )
            )
            opacity_menu.addAction(action)

        menu.addSeparator()

        # 3) 隐藏当前图标（槽位保留）
        hide_action = QAction("隐藏当前图标", menu)
        hide_action.triggered.connect(
            lambda _checked=False: dispatch(ContextMenuBuilder.ACTION_HIDE, cat_id)
        )
        # 可恢复性：全部隐藏后桌面没有图标可右键呼出"恢复"子菜单，
        # 因此仅剩 1 个可见图标时置灰，始终保留至少一个恢复入口。
        category_ids = {
            cid for cid in (ContextMenuBuilder._cat_id(c) for c in categories) if cid
        }
        visible_count = sum(
            1 for slot in getattr(config, "slots", []) or []
            if getattr(slot, "cat_id", None) in category_ids
            and not bool(getattr(slot, "hidden", False))
        )
        hide_action.setEnabled(visible_count > 1)
        menu.addAction(hide_action)

        # 4) 恢复被隐藏图标（子菜单列出 hidden 且仍有 cat_id 的槽位）
        restore_menu = menu.addMenu("恢复被隐藏图标")
        hidden_ids: list[str] = []
        for slot in getattr(config, "slots", []) or []:
            if not bool(getattr(slot, "hidden", False)):
                continue
            hidden_cat = getattr(slot, "cat_id", None)
            if hidden_cat and hidden_cat not in hidden_ids:
                hidden_ids.append(str(hidden_cat))
        if hidden_ids:
            for cid in hidden_ids:
                label = next(
                    (ContextMenuBuilder._label(c) for c in categories
                     if ContextMenuBuilder._cat_id(c) == cid),
                    cid,
                )
                action = QAction(label, restore_menu)
                action.triggered.connect(
                    lambda _checked=False, c=cid: dispatch(ContextMenuBuilder.ACTION_RESTORE, c)
                )
                restore_menu.addAction(action)
        else:
            empty = QAction("（无被隐藏图标）", restore_menu)
            empty.setEnabled(False)
            restore_menu.addAction(empty)

        return menu
