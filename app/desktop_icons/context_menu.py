"""图标右键菜单构建（布局 / 圆环中心 / 隐藏 / 恢复）。

菜单只构建并回调 ``dispatch(action, value)``，不直接改配置或窗口，
保持与 overlay 的低耦合；QMenu 由调用方强引用到 exec 结束。
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import QColorDialog, QMenu

from app.desktop_icons import LAYOUT_MODES, MODE_LABELS, MODE_RING


class ContextMenuBuilder:
    """构造右键菜单（全部动作以字符串 action 分发）。"""

    ACTION_SET_MODE = "set_mode"
    ACTION_SET_LOCKED = "set_locked"
    ACTION_SET_BACKGROUND = "set_background"
    ACTION_RING_CENTER = "ring_center"
    ACTION_HIDE = "hide_icon"
    ACTION_RESTORE = "restore_icon"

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
    def _choose_color(config: Any, dispatch: Callable[[str, Any], None]) -> None:
        current = QColor(str(getattr(config, "background_color", "#202630")))
        if not current.isValid():
            current = QColor(32, 38, 48)
        chosen = QColorDialog.getColor(current, None, "选择图标背景颜色")
        if chosen.isValid():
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

        color_action = QAction("背景颜色...", background_menu)
        color_action.triggered.connect(
            lambda _checked=False: ContextMenuBuilder._choose_color(config, dispatch)
        )
        background_menu.addAction(color_action)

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

        # 3) 圆环中心（不放 + 全部分类，单选）
        center_menu = menu.addMenu("圆环中心")
        center_menu.setEnabled(current_mode == MODE_RING)
        center = getattr(config, "ring_center", None)
        center_enabled = bool(getattr(center, "enabled", False))
        center_cat = getattr(center, "cat_id", None)

        none_action = QAction("不放", center_menu)
        none_action.setCheckable(True)
        none_action.setChecked(not center_enabled or not center_cat)
        none_action.triggered.connect(
            lambda _checked=False: dispatch(ContextMenuBuilder.ACTION_RING_CENTER, None)
        )
        center_menu.addAction(none_action)

        for cat in categories:
            cid = ContextMenuBuilder._cat_id(cat)
            if not cid:
                continue
            action = QAction(ContextMenuBuilder._label(cat) or cid, center_menu)
            action.setCheckable(True)
            action.setChecked(center_enabled and center_cat == cid)
            action.triggered.connect(
                lambda _checked=False, c=cid: dispatch(ContextMenuBuilder.ACTION_RING_CENTER, c)
            )
            center_menu.addAction(action)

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
