"""托盘菜单构建（动作以 dispatch 回调交给 controller）。

v1.2 变更：
- 桌面图标已改为 Windows 真实 .lnk 快捷方式，**右键菜单入口随之取消**
  （右键桌面快捷方式由系统负责：打开/属性/删除，我们不再接管）；
- 因此所有分类级操作（打开面板 / 设置 / 打开此文件夹 / 隐藏或显示）都搬到
  **托盘菜单里每个分类的子菜单**，保证功能不丢；
- 托盘菜单结构：``<分类子菜单...> ｜ 新建分类 ｜ 打开数据目录 ｜ 退出``。

v1.4 变更（入口改为 SAO Utils 2 的 HUD 图标）：
- 桌面不再有我们的图标，新增「打开启动器目录（供 SAO 引用）」：
  SAO 的 "Change Action" 要从这里挑 ``启动-<分类>.lnk``。

v1.8 变更（分享给别人的第一上手步骤）：
- 托盘原来的「新建分类」只输入名字、在数据根下建同名空文件夹，对新人来说
  "建完还是空的、也没法指向自己的文件夹"；改成「新建图标指向路径…」：
  先浏览已有文件夹，确定即登记成图标并指向它（``TRAY_ACTION_NEW_ICON``）。

v3.2.9 变更（面板设置回到分类直选）：
- 第二条入口定名「面板设置 ▸」，下一级**直接列分类**，点分类就弹出该分类的
  面板设置对话框（面板宽高 / 圆角 / 背景 / 透明度 / 弹出位置 / 面板材质、
  以及图标尺寸与图标图片）；中间那层「显示分类图标」取消。
- 「隐藏（删除启动器快捷方式）」「重命名…」「打开此文件夹」仍不在托盘出现。
"""

from __future__ import annotations

from typing import Callable, Iterable

from PySide6.QtWidgets import QMenu

from app import brand

# 分类级动作键
CAT_ACTION_OPEN_PANEL = "open_panel"
CAT_ACTION_OPEN_FOLDER = "open_folder"
CAT_ACTION_RENAME = "rename"
CAT_ACTION_SETTINGS = "settings"
CAT_ACTION_HIDE = "hide"      # 隐藏 = 删除快捷方式
CAT_ACTION_SHOW = "show"      # 显示 = 重新创建快捷方式

# 托盘菜单全局动作键
TRAY_ACTION_NEW_ICON = "new_icon"              # 浏览文件夹 → 新建指向它的图标
TRAY_ACTION_NEW_CATEGORY = "new_category"      # 旧口径：只输名字、建空文件夹（保留兼容）
TRAY_ACTION_OPEN_DATA_DIR = "open_data_dir"
TRAY_ACTION_OPEN_LAUNCHERS = "open_launchers"
TRAY_ACTION_ABOUT = "about"
TRAY_ACTION_HELP = "help"                      # 打开随包「使用说明.txt」
TRAY_ACTION_AUTOSTART = "autostart"            # 开机自启动（登录 Windows 后自动运行）开关
TRAY_ACTION_EXIT = "exit"

__all__ = [
    "CAT_ACTION_OPEN_PANEL",
    "CAT_ACTION_OPEN_FOLDER",
    "CAT_ACTION_RENAME",
    "CAT_ACTION_SETTINGS",
    "CAT_ACTION_HIDE",
    "CAT_ACTION_SHOW",
    "TRAY_ACTION_NEW_ICON",
    "TRAY_ACTION_NEW_CATEGORY",
    "TRAY_ACTION_OPEN_DATA_DIR",
    "TRAY_ACTION_OPEN_LAUNCHERS",
    "TRAY_ACTION_ABOUT",
    "TRAY_ACTION_HELP",
    "TRAY_ACTION_AUTOSTART",
    "TRAY_ACTION_EXIT",
    "OPEN_PANEL_MENU_TITLE",
    "SETTINGS_MENU_TITLE",
    "build_open_panel_menu",
    "build_settings_menu",
    "build_tray_menu",
]

Dispatch = Callable[[str, "str | None"], None]

# 菜单文案（测试与界面共用，避免两边各写一份字符串）
OPEN_PANEL_MENU_TITLE = "打开面板"
SETTINGS_MENU_TITLE = "面板设置"
EMPTY_CATEGORIES_HINT = "（还没有分类）"


def _cat_label(cat) -> str:
    """分类在菜单里显示的名字：优先显示名，退回落盘的文件夹名。"""
    label = str(getattr(cat, "label", "") or getattr(cat, "dir", "") or "").strip()
    label = label or "分类"
    if not bool(getattr(cat, "visible", True)):
        label = f"{label}（已隐藏）"
    return label


def _cat_id(cat) -> str:
    return str(getattr(cat, "id", "") or "")


def build_open_panel_menu(parent, dispatch: Dispatch, categories: Iterable = ()) -> QMenu:
    """「打开面板 ▸」：下一级直接列出各分类，点分类即打开它的抽屉面板。"""
    menu = QMenu(OPEN_PANEL_MENU_TITLE, parent)
    cats = list(categories)
    if not cats:
        empty = menu.addAction(EMPTY_CATEGORIES_HINT)
        empty.setEnabled(False)
        return menu
    for cat in cats:
        cat_id = _cat_id(cat)
        menu.addAction(
            _cat_label(cat),
            lambda _checked=False, cid=cat_id: dispatch(CAT_ACTION_OPEN_PANEL, cid),
        )
    return menu


def build_settings_menu(parent, dispatch: Dispatch, categories: Iterable = ()) -> QMenu:
    """「面板设置 ▸」：下一级直接列分类，点分类弹出该分类的面板设置对话框。

    刻意只放分类：托盘这边保持短菜单，其它开关都在图标右键设置浮窗里。
    后续要加全局设置项，往这里按行加即可。
    """
    menu = QMenu(SETTINGS_MENU_TITLE, parent)
    cats = list(categories)
    if not cats:
        empty = menu.addAction(EMPTY_CATEGORIES_HINT)
        empty.setEnabled(False)
        return menu
    for cat in cats:
        cat_id = _cat_id(cat)
        menu.addAction(
            _cat_label(cat),
            lambda _checked=False, cid=cat_id: dispatch(CAT_ACTION_SETTINGS, cid),
        )
    return menu


def build_tray_menu(parent, dispatch: Dispatch,
                    categories: Iterable = (),
                    autostart_on: bool = False) -> QMenu:
    """托盘菜单：两条分类入口（打开面板 / 设置）+ 全局项。

    Args:
        categories: 可迭代的分类配置对象（需要 .id / .label / .visible）。
        autostart_on: 开机自启动当前是否已写入系统启动项（决定勾选状态）。
    """
    menu = QMenu(parent)
    menu.addMenu(build_open_panel_menu(menu, dispatch, categories))
    menu.addMenu(build_settings_menu(menu, dispatch, categories))
    menu.addSeparator()
    menu.addAction("新建图标指向路径…", lambda: dispatch(TRAY_ACTION_NEW_ICON, None))
    menu.addAction("打开数据目录", lambda: dispatch(TRAY_ACTION_OPEN_DATA_DIR, None))
    menu.addAction("打开启动器目录（供 SAO 引用）",
                   lambda: dispatch(TRAY_ACTION_OPEN_LAUNCHERS, None))
    menu.addSeparator()
    menu.addAction(f"关于 {brand.PRODUCT_NAME}",
                   lambda: dispatch(TRAY_ACTION_ABOUT, None))
    # 开机自启动：勾上 = 写入当前用户注册表启动项，取消 = 删除该项
    autostart_action = menu.addAction("开机自启动")
    autostart_action.setCheckable(True)
    autostart_action.setChecked(bool(autostart_on))
    autostart_action.setToolTip("登录 Windows 后自动运行本程序")
    autostart_action.triggered.connect(
        lambda _checked=False: dispatch(TRAY_ACTION_AUTOSTART, None)
    )
    # 使用说明：打开随包 TXT（第一次用的人照着做就能跑起来）；放最下面、退出之上
    menu.addAction("使用说明", lambda: dispatch(TRAY_ACTION_HELP, None))
    menu.addAction("退出", lambda: dispatch(TRAY_ACTION_EXIT, None))
    return menu
