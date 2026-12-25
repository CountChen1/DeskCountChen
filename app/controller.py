"""AppController：总装配（唯一控制器，视图之间不互相引用）。

职责：
- 配置加载 / 分类登记（含未登记目录自动注册、空库自动建"常用"）；
- 桌面图标 = Windows 真实 .lnk 快捷方式（DesktopShortcutManager 维护），
  **不再有自绘悬浮窗**，因此也没有看门狗、置底、坐标持久化；
- 同时至多一个 PanelWindow：生命周期（开/关/切换）、目录实时刷新调度、
  拖拽排序回写（200ms 去抖）；
- 托盘（每个分类一个子菜单）、配置 400ms 去抖落盘（唯一写入口）；
- 单实例唤醒入口 ``open_panel_for_dir``（由 main.py 的 QLocalServer 转发）。

v1.2 架构变更（用户实测反馈："Win+D 图标消失没解决，那把图标直接放在桌面，
不要悬浮窗了"）：
- 桌面图标由 Windows 管理 → Win+D、位置、排序、双击启动全部是系统原生行为，
  原来"Win+D 把自绘窗口藏起来"的缺陷在此方案下自然消失；
- 分类的桌面视图 = ``<桌面>\\<label>.lnk`` → ``pythonw.exe main.py --open <dir>``；
- "隐藏分类"= 删除桌面 .lnk（分类与面板仍可从托盘访问）。

v1.4 架构变更（入口交给 SAO Utils 2 的 HUD 图标）：
- 数据根可配置（``app.data_root``，默认 ``%USERPROFILE%\\DeskCountChen``），
  本模块所有路径一律走 ``paths.DATA_ROOT``（程序目录 ``paths.APP_DIR`` 不漂移）；
- 自动登记分类时跳过 ``app.category_exclude`` 里的目录名、点开头目录，
  以及"登记过但新数据根里不存在"的旧分类（标 visible=False，保留皮肤不删配置）；
- 快捷方式落点由 ``app.shortcut_mode`` 决定（默认 launcher = 私有启动器目录，
  绝不碰桌面），供 SAO 引用 → 单击 → 第二实例唤醒 → 弹面板。
"""

from __future__ import annotations

import logging
import shutil
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication, QIcon, QImage
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    QSystemTrayIcon,
)

from app import (
    autostart,
    brand,
    category_cleanup,
    category_ops,
    drop_intake,
    paths,
    shortcut_tips,
    user_guide,
)
from app.config import AppConfig, CategoryConfig
from app.desktop_icons import capacity as desktop_capacity
from app.desktop_icons.icon_editor import MAX_SOURCE_PX, IconEditorDialog
from app.desktop_icons.overlay import DesktopIconOverlay
from app.desktop_shortcuts import DesktopShortcutManager
from app.folder_model import Entry, FolderModel
from app.icon_provider import IconCache
from app.panel_model import PanelModel
from app.win32 import input_watch, recycle, window_ops
from app.windows import menus
from app.windows.panel_window import REASON_TOGGLE, PanelWindow
from app.windows.settings_dialog import SettingsDialog

logger = logging.getLogger(__name__)

ORDER_SAVE_DEBOUNCE_MS = 200
SAVE_DEBOUNCE_MS = 400
# 关掉的面板延时销毁：必须晚于"它自己的事件处理 + 排队的 Shell 调用"结束，
# 否则会在 QListView 的事件栈里把视图删掉（Qt6Widgets 访问冲突，2026-12-24）
PANEL_DISPOSE_DELAY_MS = 1500

# 设置对话框与抽屉面板之间留的空隙（避开面板，别盖住它）
DIALOG_GAP_PX = 16

# 实时预览要能回滚的字段：对话框里改了什么，取消时就得还原什么
_APPEARANCE_FIELDS = (
    "label",
    "icon_px",
    "panel_w",
    "panel_h",
    "radius",
    "bg_color",
    "opacity",
    "position_mode",
    "material",
    # 手动摆位：取消时要连坐标一起还原，否则"勾了又取消"会留下没被确认的位置
    "pos_x",
    "pos_y",
)


def _appearance_snapshot(cat: CategoryConfig) -> dict:
    """记下外观现值：对话框取消时用来还原（预览已经把 cat 改脏了）。"""
    return {name: getattr(cat, name) for name in _APPEARANCE_FIELDS}


def _restore_appearance(cat: CategoryConfig, snapshot: dict) -> None:
    for name, value in snapshot.items():
        setattr(cat, name, value)

# 「应用到全部分类」唯一的字段白名单（v1.5）。
# 刻意不含 label / image / icon_px：它们是"身份/图标"，各分类必须保持独立；
# 也不含 visible / dir / id：那是数据域，不是皮肤。
SKIN_FIELDS = (
    "panel_w",
    "panel_h",
    "radius",
    "bg_color",
    "opacity",
    "position_mode",
    "material",
)
TRAY_ICON_PX = 32
INVALID_FILENAME_CHARS = '\\/:*?"<>|'


class AppController(QObject):
    """控制器与装配点。"""

    def __init__(self, app: QApplication, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.app = app
        self.cfg = AppConfig.load(paths.CONFIG_PATH)
        # 图标缓存开关跟着配置走（去"快捷方式"小箭头；False = v1.3 老逻辑）
        self.icon_cache = IconCache(
            strip_shortcut_overlay=self.cfg.app.strip_shortcut_overlay
        )
        self.shortcuts = DesktopShortcutManager(
            icon_cache=self.icon_cache,
            ico_dir=paths.ICO_DIR,
            state_path=paths.LNK_STATE_PATH,
            project_root=paths.APP_ROOT,
            mode=self.cfg.app.shortcut_mode,
            launcher_dir=paths.LAUNCHERS_DIR,
        )
        self.folder_models: dict[str, FolderModel] = {}
        self.panel: PanelWindow | None = None
        self.active_cat_id: str | None = None
        self.tray: QSystemTrayIcon | None = None
        self._tray_menu = None            # QMenu 必须强引用，否则被 GC（托盘菜单消失）
        # 桌面分类悬浮图标层（L3 失败时为 None，程序其余功能不受影响）
        self.desktop_icons: DesktopIconOverlay | None = None
        # 按下瞬间 (cat_id, active_cat_id) 快照：化解 panel_watch 40ms 关闭竞态
        self._icon_press_snapshot: tuple[str, str | None] | None = None

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self._do_save)

        self._order_timer = QTimer(self)
        self._order_timer.setSingleShot(True)
        self._order_timer.setInterval(ORDER_SAVE_DEBOUNCE_MS)
        self._order_timer.timeout.connect(self._do_save_order)
        self._pending_order_cat: str | None = None
        self._pending_order_names: list[str | None] = []

    # -- 启动 / 退出 ---------------------------------------------------------

    def start(self) -> None:
        """装配托盘与桌面快捷方式（视图按需创建，启动即完成）。"""
        paths.ensure_base_dirs()
        self._ensure_categories()
        self._setup_tray()
        self._sync_shortcuts()
        self._setup_desktop_icons()
        self._schedule_save()
        self._setup_shortcut_tips()
        logger.info("%s 启动完成：%d 个分类", brand.PRODUCT_NAME, len(self.cfg.categories))

    def shutdown(self) -> None:
        """退出前清理（幂等）。桌面 .lnk 保留（下次启动继续用）。"""
        try:
            self.close_panel()
            self._stop_desktop_icons()
            for fm in self.folder_models.values():
                fm.stop_watch()
            self.folder_models.clear()
            if self.tray is not None:
                self.tray.hide()
            self.cfg.save()
            window_ops.release_single_instance_mutex()
            logger.info("%s 已退出", brand.PRODUCT_NAME)
        except Exception as exc:  # noqa: BLE001
            logger.warning("shutdown 异常: %s", exc)

    # -- 分类登记 -----------------------------------------------------------

    def _ensure_categories(self) -> None:
        """扫描数据根下未登记的子目录 → 自动登记；空库则建"常用"。

        v1.4 三条排除规则（顺序敏感）：
        1. ``app.category_exclude`` 里的名字（默认 ``快捷方式/桌面/z全部``，
           大小写不敏感）—— 6 个 SAO 目录里有 3 个不是分类；
        2. 以 "." 开头的隐藏目录（.logs 等程序目录不能变成分类）；
        3. 已登记但**在新数据根里不存在**的旧分类 → 只把 ``visible`` 置 False
           并记日志：不删配置、不动皮肤、不碰磁盘。这样换数据根回退时
           用户原来的皮肤/尺寸调不丢。
        """
        added = False
        try:
            existing = {
                p.name
                for p in paths.DATA_ROOT.iterdir()
                if p.is_dir() and not p.name.startswith(".")
            }
        except OSError as exc:
            logger.warning("扫描数据根目录失败 %s: %s", paths.DATA_ROOT, exc)
            existing = set()
        registered = {c.dir for c in self.cfg.categories}
        # 绝对路径登记过的文件夹，启动扫描时不能再按"同名目录"登记一遍
        # （否则会出现两个指向同一文件夹的图标）
        registered_keys = category_ops.registered_folder_keys(self.cfg.categories, paths.DATA_ROOT)
        for dir_name in sorted(existing - registered):
            key = category_ops.folder_key(paths.DATA_ROOT / dir_name)
            if key is not None and self.cfg.is_dir_deleted(str(key)):
                # 删除图标 = 摘登记、保留文件夹；不记这一笔的话下次启动
                # 会把文件夹重新登记成图标（用户实测："删了的图标又回来了"）
                logger.info("跳过已手动删除的图标目录: %s", dir_name)
                continue
            if key is not None and key in registered_keys:
                logger.info("跳过已登记文件夹（已有绝对路径分类）: %s", dir_name)
                continue
            if self.cfg.app.is_dir_excluded(dir_name):
                logger.info("跳过目录（在 category_exclude 名单里）: %s", dir_name)
                continue
            cat = self.cfg.add_category(dir_name, dir_name)
            logger.info("自动登记分类: %s (%s)", dir_name, cat.id)
            added = True

        # 已登记但数据根本地不存在的分类：标隐藏（保留配置与皮肤）。
        # 关键防御：**根目录本身不可用**（E 盘没插 / 网络盘断线）时不做任何标记——
        # 否则一次临时掉盘就会把所有分类永久改成隐藏，插回磁盘还得逐个点"显示"。
        root_ready = False
        try:
            root_ready = paths.DATA_ROOT.is_dir()
        except OSError:
            root_ready = False
        if not root_ready:
            logger.warning("数据根当前不可用，本次不调整分类可见性: %s", paths.DATA_ROOT)
        else:
            for cat in self.cfg.categories:
                try:
                    exists = (paths.DATA_ROOT / cat.dir).is_dir()
                except OSError:
                    exists = False
                if not exists and cat.visible:
                    cat.visible = False
                    logger.warning(
                        "分类目录在数据根中不存在，已标记为隐藏（配置与皮肤保留）: "
                        "dir=%s root=%s", cat.dir, paths.DATA_ROOT,
                    )
                    added = True

        if not self.cfg.categories:
            paths.ensure_category_dir("常用")
            cat = self.cfg.add_category("常用", "常用")
            logger.info("首次启动创建默认分类: 常用 (%s)", cat.id)
            added = True
        if added:
            self._schedule_save()

    # -- 桌面快捷方式 ---------------------------------------------------------

    def _sync_shortcuts(self) -> None:
        """把启动器 .lnk 同步到配置状态（幂等；失败不影响程序其余功能）。"""
        try:
            self.shortcuts.sync(self.cfg.categories)
        except Exception as exc:  # noqa: BLE001 - COM/文件系统问题不得拖垮主流程
            logger.warning("同步启动器快捷方式失败: %s", exc)

    # -- 托盘 ---------------------------------------------------------------

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(QIcon(self.icon_cache.default_icon(TRAY_ICON_PX)), self)
        self.tray.setToolTip(f"{brand.PRODUCT_NAME} {brand.TAGLINE}")
        self.tray.setContextMenu(self._build_tray_menu())
        self.tray.show()

    def _build_tray_menu(self):
        """构建（或重建）托盘菜单；分类增删改后必须重建才能反映新状态。"""
        menu = menus.build_tray_menu(
            None, self._dispatch_tray, self.cfg.categories,
            autostart_on=autostart.is_enabled(),
        )
        self._tray_menu = menu
        return menu

    def _rebuild_tray_menu(self) -> None:
        if self.tray is not None:
            self._build_tray_menu()
            self.tray.setContextMenu(self._tray_menu)

    def _dispatch_tray(self, action: str, cat_id: str | None = None) -> None:
        """托盘菜单动作分发（分类级动作带 cat_id，全局动作不带）。"""
        if action == menus.TRAY_ACTION_NEW_ICON:
            self._new_icon_from_path()
        elif action == menus.TRAY_ACTION_NEW_CATEGORY:
            self._new_category()
        elif action == menus.TRAY_ACTION_OPEN_DATA_DIR:
            window_ops.shell_open(paths.DATA_ROOT)
        elif action == menus.TRAY_ACTION_OPEN_LAUNCHERS:
            # 启动器目录可能还没被 sync 创建过（新装 / 刚切模式），先确保存在
            paths.ensure_base_dirs()
            window_ops.shell_open(paths.LAUNCHERS_DIR)
        elif action == menus.TRAY_ACTION_ABOUT:
            # 版本 / 构建指纹 / 版权：用户与转发者据此核对是否为官方版本
            QMessageBox.about(
                None, f"关于 {brand.PRODUCT_NAME}", brand.about_text()
            )
        elif action == menus.TRAY_ACTION_AUTOSTART:
            self._toggle_autostart()
        elif action == menus.TRAY_ACTION_HELP:
            # 使用说明：用系统默认程序打开随包的 TXT（缺失时按内置文案补写）
            ok, message = user_guide.open_guide()
            if not ok:
                QMessageBox.warning(None, brand.PRODUCT_NAME, message)
        elif action == menus.TRAY_ACTION_EXIT:
            self.app.quit()
        elif cat_id:
            self._category_action(cat_id, action)

    def _toggle_autostart(self) -> None:
        """托盘「开机自启动」：读当前真实状态取反，写完重建菜单反映结果。"""
        want = not autostart.is_enabled()
        real = autostart.set_enabled(want)
        logger.info("开机自启动：想设为 %s，实际 %s", want, real)
        self._rebuild_tray_menu()
        if real != want:
            QMessageBox.warning(
                None, brand.PRODUCT_NAME,
                "开机自启动没设置成功：当前用户注册表启动项写入被拒绝"
                "（可能有安全软件 / 组策略拦截），系统设置未改变。",
            )
            return
        if self.tray is not None:
            self.tray.showMessage(
                brand.PRODUCT_NAME,
                "已开启开机自启动：下次登录 Windows 会自动运行本程序"
                if real else "已关闭开机自启动：启动项已从系统里删除",
                QSystemTrayIcon.MessageIcon.Information, 4000,
            )

    # -- 「建桌面快捷方式」提示（共三次） --------------------------------------

    def _setup_shortcut_tips(self) -> None:
        """启动后查一次；程序一直开着的话每小时再查一次（一周 / 一个月才到期）。"""
        self._tip_timer = QTimer(self)
        self._tip_timer.setInterval(60 * 60 * 1000)
        self._tip_timer.timeout.connect(self._maybe_show_shortcut_tip)
        self._tip_timer.start()
        # 延后 3 秒：等托盘图标出来再弹，免得对话框先把界面挡住
        QTimer.singleShot(3000, self._maybe_show_shortcut_tip)

    def _tip_count(self) -> int:
        return int(getattr(self.cfg.app, "shortcut_tip_count", 0) or 0)

    def _set_tip_count(self, value: int) -> None:
        self.cfg.app.shortcut_tip_count = max(0, min(shortcut_tips.TIP_COUNT_MAX, int(value)))
        self.cfg.save()

    def _maybe_show_shortcut_tip(self) -> None:
        """到期就弹一次；弹过就记次数（是/否都算一次），满三次永不再弹。

        每次运行最多弹一次：老用户升级上来时目录创建时间早就过了一周 / 一个月，
        否则同一小时里会连弹三次。
        """
        try:
            if getattr(self, "_tip_shown_this_run", False):
                return
            count = self._tip_count()
            if count >= shortcut_tips.TIP_COUNT_MAX:
                if getattr(self, "_tip_timer", None) is not None:
                    self._tip_timer.stop()
                return
            created = shortcut_tips.dir_created_at(shortcut_tips.program_dir())
            if not shortcut_tips.count_due(count, created):
                return
            logger.info("弹出桌面快捷方式提示（第 %d 次）", count + 1)
            self._tip_shown_this_run = True
            box = QMessageBox(None)
            box.setWindowTitle(brand.PRODUCT_NAME)
            box.setIcon(QMessageBox.Icon.Information)
            box.setText(shortcut_tips.TIP_TITLE)
            box.setInformativeText(shortcut_tips.TIP_TEXT)
            yes = box.addButton("是", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("否", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(yes)
            box.exec()
            clicked_yes = box.clickedButton() is yes
            # 先记次数再动手：就算建快捷方式失败也不该反复骚扰
            self._set_tip_count(count + 1)
            if not clicked_yes:
                logger.info("用户选择不建桌面快捷方式")
                return
            dest = shortcut_tips.ensure_desktop_shortcut()
            if self.tray is not None:
                self.tray.showMessage(
                    brand.PRODUCT_NAME,
                    f"已在桌面创建快捷方式：{dest.name}" if dest
                    else "桌面快捷方式创建失败，可以按程序目录手动打开本程序",
                    QSystemTrayIcon.MessageIcon.Information, 4000,
                )
        except Exception as exc:  # noqa: BLE001 - 提示失败不该影响程序运行
            logger.warning("桌面快捷方式提示异常: %s", exc)

    def _new_icon_from_path(self) -> None:
        """托盘「新建图标指向路径…」：先浏览已有文件夹，确定后登记成图标。
        和图标右键浮窗里的「新增图标指向路径…」是同一件事、同一套容量口径：
        圆环 8 个位置满了就提示并中止，横竖条放不下会自动加一排，永不拦。
        """
        try:
            blocked = self._desktop_ring_blocked()
        except Exception as exc:  # noqa: BLE001 - 容量判断失败不该挡住新增
            logger.debug("容量判断失败，按可新增处理: %s", exc)
            blocked = False
        if blocked:
            QMessageBox.information(
                None, brand.PRODUCT_NAME, desktop_capacity.RING_FULL_MESSAGE
            )
            return
        path = QFileDialog.getExistingDirectory(None, "选择图标指向的文件夹", "")
        if not path:
            logger.info("托盘新建图标：用户取消了文件夹选择")
            return
        logger.info("托盘新建图标指向: %s", path)
        self.add_category_from_path(path)

    def _desktop_ring_blocked(self) -> bool:
        """圆环已满（托盘新增图标前用）；桌面图标层没起来时按可新增处理。"""
        overlay = getattr(self, "desktop_icons", None)
        config = getattr(overlay, "config", None)
        if overlay is None or config is None:
            return False
        return desktop_capacity.ring_add_blocked(config, self.cfg.categories)

    def _new_category(self) -> None:
        name, ok = QInputDialog.getText(None, "新建分类", "分类名称（将创建同名文件夹）：")
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        if any(ch in name for ch in INVALID_FILENAME_CHARS):
            QMessageBox.warning(
            None, brand.PRODUCT_NAME,
            "名称不能包含以下字符：" + INVALID_FILENAME_CHARS,
        )
            return
        # dir 冲突不报错、不覆盖：追加 -2/-3（label 保持用户输入）
        candidate = name
        suffix = 2
        while self.cfg.find_by_dir(candidate) is not None or (paths.DATA_ROOT / candidate).exists():
            candidate = f"{name}-{suffix}"
            suffix += 1
        paths.ensure_category_dir(candidate)
        cat = self.cfg.add_category(candidate, name)
        logger.info("新建分类: label=%s dir=%s (%s)", name, candidate, cat.id)
        self._after_categories_changed()

    def _after_categories_changed(self) -> None:
        """分类集合/名称/可见性变化后的统一收尾：重建托盘 + 同步快捷方式 + 落盘。"""
        self._rebuild_tray_menu()
        self._sync_shortcuts()
        self._sync_desktop_icons()
        self._schedule_save()

    # -- 桌面分类图标层（独立悬浮层，不改面板） --------------------------------

    def _setup_desktop_icons(self) -> None:
        """装配桌面图标层；任何失败都只记日志（L3），不影响托盘与面板。"""
        try:
            overlay = DesktopIconOverlay(self, None, self.icon_cache, self)
            if overlay.start():
                overlay.icon_pressed.connect(self.on_icon_pressed)
                overlay.icon_clicked.connect(self.on_icon_clicked)
                overlay.icon_image_edit_requested.connect(self.edit_category_image)
                overlay.icon_image_reset_requested.connect(self.reset_category_image)
                overlay.icon_preset_requested.connect(self.apply_preset_category_image)
                overlay.category_rename_requested.connect(self.rename_category_to)
                overlay.category_delete_requested.connect(self.delete_category)
                overlay.category_add_requested.connect(self.add_category_from_path)
                overlay.category_files_dropped.connect(self.accept_dropped_files)
                self.desktop_icons = overlay
                logger.info("桌面图标层已装配：%d 个图标", overlay.icon_count())
            else:
                overlay.stop()
                logger.warning("桌面图标层启动失败，已关闭（托盘/面板不受影响）")
        except Exception as exc:  # noqa: BLE001 - L3 绝不拖垮主流程
            logger.error("桌面图标层装配异常: %s", exc)
            self.desktop_icons = None

    def _sync_desktop_icons(self) -> None:
        if self.desktop_icons is not None:
            try:
                self.desktop_icons.sync_categories(self.cfg.categories)
            except Exception as exc:  # noqa: BLE001
                logger.warning("桌面图标层分类同步失败: %s", exc)

    def _stop_desktop_icons(self) -> None:
        if self.desktop_icons is not None:
            try:
                self.desktop_icons.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("桌面图标层停止失败: %s", exc)
            self.desktop_icons = None

    def on_icon_pressed(self, cat_id: str) -> None:
        """记录按下瞬间的 active_cat_id 快照（关键：不能用抬起时的实时值）。"""
        self._icon_press_snapshot = (str(cat_id), self.active_cat_id)

    def on_icon_clicked(self, cat_id: str) -> None:
        """单击分类图标：同分类收起，其它分类打开 / 切换（面板零改动）。"""
        cat_id = str(cat_id)
        snapshot = self._icon_press_snapshot
        self._icon_press_snapshot = None
        active_at_press = snapshot[1] if snapshot is not None and snapshot[0] == cat_id else None
        if active_at_press == cat_id:
            # 用户主动收起：要看到"展开的倒放"（缩回去）
            self.close_panel(animate=True)
            return
        anchor = None
        if self.desktop_icons is not None:
            try:
                anchor = self.desktop_icons.icon_center(cat_id)
                if anchor is not None and anchor.x() == 0 and anchor.y() == 0:
                    anchor = None
            except Exception as exc:  # noqa: BLE001
                logger.debug("获取图标锚点失败: %s", exc)
        self.open_panel(cat_id, anchor)

    # -- 面板生命周期 ---------------------------------------------------------

    def open_panel(self, cat_id: str, anchor: QPoint | None = None) -> None:
        """为分类打开面板（内部先关旧面板）。

        Args:
            cat_id: 分类 id。
            anchor: 面板锚点（全局坐标）。桌面快捷方式双击时是鼠标落点；
                托盘打开时为 None → 用当前鼠标位置。
        """
        cat = self.cfg.find(cat_id)
        if cat is None:
            logger.warning("打开面板失败：分类不存在 %s", cat_id)
            return
        self.close_panel()

        fm = self._folder_model(cat)
        entries = fm.reload()

        panel_model = PanelModel(strip_extensions=self.cfg.app.strip_extensions)
        # 按顺序构建（v1.3 密集语义；fm.slots 已由 FolderModel 归一化，无空位）
        panel_model.build_slots(fm.slots, entries, self.icon_cache, self.cfg.app.panel_item_px)

        pw = PanelWindow(
            cat,
            self.cfg.app.panel_item_px,
            self.icon_cache,
            edit_press_ms=self.cfg.app.edit_press_ms,
        )
        pw.set_model(panel_model)
        pw.closed.connect(self._on_panel_closed)
        pw.open_folder_requested.connect(self._on_open_folder)
        pw.settings_requested.connect(self._on_panel_settings_requested)
        pw.resized.connect(self._on_panel_resized)
        pw.position_committed.connect(self._on_panel_position_committed)
        pw.grid.order_changed.connect(self._on_order_changed)
        pw.grid.launch_requested.connect(self._launch_entry)

        anchor_rect = self._anchor_rect(anchor)
        self._place_panel(pw, cat, anchor_rect)

        # v1.5：模糊底图必须在 show() 之前截（否则会把面板自己截进去），
        # 同时把几何缩到 94% 作为缩放动画的起点。
        pw.prepare_show(anchor_rect)
        pw.show()
        pw.activateWindow()  # 面板需要焦点以支持 Esc / 失焦关闭
        # 94%→100% + 背景 alpha 0→目标（140ms OutCubic；不用窗口透明度）
        pw.animate_show()

        fm.start_watch()
        self.panel = pw
        self.active_cat_id = cat_id
        logger.info("面板已打开: %s（%d 条目）", cat.dir, len(entries))

    def open_panel_for_dir(self, dir_name: str, x: int = 0, y: int = 0) -> None:
        """外部唤醒入口：按分类**目录名**打开面板，锚点为传来的鼠标落点。

        由 main.py 的 SingleInstanceServer（第二实例双击桌面 .lnk）调用，
        也用于"由 .lnk 首次拉起主实例"的场景。
        """
        cat = self.cfg.find_by_dir(dir_name)
        if cat is None:
            logger.warning("收到唤醒请求但分类未登记: dir=%s", dir_name)
            return
        if not cat.visible:
            # 桌面 .lnk 已删时不该有请求；手动启动的兜底：照样能开面板
            logger.info("分类 %s 处于隐藏状态，仍按请求打开面板", cat.dir)
        self.open_panel(cat.id, QPoint(int(x), int(y)))

    @staticmethod
    def _place_panel(pw, cat, anchor_rect: QRect) -> None:
        """按分类的弹出位置模式把面板摆好（三种模式集中在这里，便于单测）。"""
        if cat.position_mode == "manual" and cat.has_manual_pos():
            # 「由我决定弹出位置」：每次都开在用户上次拖好的地方
            pw.place_manual(cat.pos_x, cat.pos_y)
        elif cat.position_mode == "center":
            pw.place_center(anchor_rect)
        else:
            pw.place_near(anchor_rect)

    @staticmethod
    def _anchor_rect(anchor: QPoint | None) -> QRect:
        """把锚点转成 1×1 的矩形（PanelWindow.place_near 需要矩形）。"""
        point = anchor if anchor is not None else QCursor.pos()
        return QRect(point.x(), point.y(), 1, 1)

    def close_panel(self, animate: bool = False) -> None:
        """关闭面板并停止目录监听（幂等）。

        Args:
            animate: True 时走面板自己的收起动画（100%→94% + 淡出，展开的倒放）。
                只有"用户主动收起"才传 True（再点一次同一个桌面图标）。
                **切换图标时绝不能传 True**：那时旧面板要立刻消失，新面板同时在
                展开，两块一起动会看到两片面片互飞（用户明确要求这段过渡不变）。
        """
        pw, cat_id = self.panel, self.active_cat_id
        if pw is None:
            return
        if animate and pw.isVisible():
            # 交给面板走动画；真正关掉后由 closed → _on_panel_closed 统一收尾
            logger.info("收起面板（倒放动画）: %s", cat_id)
            pw.close_with_reason(REASON_TOGGLE)
            return
        self.panel = None
        self.active_cat_id = None
        try:
            pw.closed.disconnect(self._on_panel_closed)
        except (RuntimeError, TypeError):
            pass
        pw.close()
        self._retire_panel(pw)
        if cat_id:
            fm = self.folder_models.get(cat_id)
            if fm is not None:
                fm.stop_watch()

    def _on_panel_closed(self, cat_id: str) -> None:
        """面板自行关闭（失焦 / Esc）后的清理。

        这里记一条 info 日志：面板"开→自关"在外部（跨进程唤醒连发、失焦竞态）
        只能靠日志观测，没有这条就无法区分"打开了但立刻自关"和"一直开着"。
        仅可观测性，不改变任何行为。
        """
        pw_sender = self.sender()
        reason = str(getattr(pw_sender, "close_reason", "") or "unknown")
        # 具体原因已由 PanelWindow.closeEvent 记 info 日志（deactivate /
        # click-outside / focus-lost / esc），这里只补一条回调侧的 debug 轨迹。
        logger.debug("面板关闭回调: %s（原因=%s）", cat_id, reason)
        if self.panel is not None and self.active_cat_id == cat_id:
            self.panel = None
            self.active_cat_id = None
            fm = self.folder_models.get(cat_id)
            if fm is not None:
                fm.stop_watch()
        pw = self.sender()
        if pw is not None:
            self._retire_panel(pw)

    def _retire_panel(self, pw) -> None:
        """把关闭的面板先藏起来，等事件处理彻底结束后再真正销毁。

        为什么不能当场 ``deleteLater()``（2026-12-24 定位到 Qt6Widgets 崩溃）：
        面板的关闭常常发生在**它自己的视图事件处理链里**（点条目 → 启动 → 外部点击
        判定 → 关窗），ShellExecute 这类调用还会顺带把消息队列抽一遍，于是排队的
        ``deleteLater`` 当场执行、QListView 在 ``mouseReleaseEvent`` 里被删掉，
        返回后继续访问已释放的对象 → 访问冲突（错误模块 Qt6Widgets，偏移落在
        ``QAbstractItemView::mouseReleaseEvent`` 一带）。改成延时销毁后，销毁时机
        一定在事件栈之外。
        """
        try:
            pw.hide()
        except RuntimeError:
            return

        def _dispose() -> None:
            try:
                pw.deleteLater()
            except RuntimeError:  # noqa: BLE001 - 已被别的路径销毁
                pass

        QTimer.singleShot(PANEL_DISPOSE_DELAY_MS, _dispose)

    def _folder_model(self, cat: CategoryConfig) -> FolderModel:
        fm = self.folder_models.get(cat.id)
        if fm is None:
            fm = FolderModel(cat.dir_path(paths.DATA_ROOT), poll_ms=self.cfg.app.watch_poll_ms)
            fm.changed.connect(lambda cat_id=cat.id: self._on_folder_changed(cat_id))
            self.folder_models[cat.id] = fm
        return fm

    # -- 目录实时刷新 ---------------------------------------------------------

    def refresh_category(self, cat_id: str) -> None:
        """重新加载分类数据；面板开着则重建（保留选中）。"""
        cat = self.cfg.find(cat_id)
        if cat is None:
            return
        fm = self._folder_model(cat)
        fm.reload()
        self.icon_cache.invalidate_dir(cat.dir_path(paths.DATA_ROOT))
        if self.panel is not None and self.active_cat_id == cat_id:
            selected = self.panel.grid.selected_names()
            self.panel.grid.reload_entries(fm.entries, selected, slots=fm.slots)

    def _on_folder_changed(self, cat_id: str) -> None:
        """目录内容变化：面板开着 → 重建模型；未开 → 缓存即可（下次打开用）。"""
        fm = self.folder_models.get(cat_id)
        if fm is None:
            return
        entries = fm.reload()
        if self.panel is not None and self.active_cat_id == cat_id:
            selected = self.panel.grid.selected_names()
            self.panel.grid.reload_entries(entries, selected, slots=fm.slots)
            logger.info("面板实时刷新: %s（%d 条目）", cat_id, len(entries))

    # -- 分类级动作（托盘转发） -----------------------------------------------

    def _category_action(self, cat_id: str, action: str) -> None:
        cat = self.cfg.find(cat_id)
        if cat is None:
            return
        if action == menus.CAT_ACTION_OPEN_PANEL:
            self.open_panel(cat_id)
        elif action == menus.CAT_ACTION_OPEN_FOLDER:
            window_ops.shell_open(cat.dir_path(paths.DATA_ROOT))
        elif action == menus.CAT_ACTION_RENAME:
            self._rename_category(cat)
        elif action == menus.CAT_ACTION_SETTINGS:
            self.apply_settings(cat_id)
        elif action == menus.CAT_ACTION_HIDE:
            self._hide_category(cat)
        elif action == menus.CAT_ACTION_SHOW:
            self._show_category(cat)

    def _rename_category(self, cat: CategoryConfig) -> None:
        text, ok = QInputDialog.getText(
            None, "重命名", "新的显示名称（指向的文件夹会同步改成同名）：", text=cat.label
        )
        if not ok:
            return
        self.rename_category_to(cat.id, text)

    def rename_category_to(self, cat_id: str, new_label: str) -> None:
        """右键浮窗「重命名」：改显示名，并同步把指向的文件夹改成同名。"""
        cat = self.cfg.find(str(cat_id or ""))
        if cat is None:
            return
        label = str(new_label or "").strip()[:20]
        if not label or label == cat.label:
            return
        old_dir = cat.dir
        cat.label = label
        cat.sanitize()
        note = ""
        try:
            new_dir, note = category_ops.rename_category_dir(cat.dir, paths.DATA_ROOT, cat.label)
        except OSError as exc:
            logger.warning("分类文件夹改名失败（只改显示名）: %s", exc)
            new_dir, note = cat.dir, f"文件夹改名失败（可能被占用或没有权限）：{exc}"
        if new_dir != old_dir:
            stale = self.folder_models.pop(cat.id, None)
            if stale is not None:
                stale.stop_watch()
            try:
                self.icon_cache.invalidate_dir(
                    category_ops.resolve_category_dir(old_dir, paths.DATA_ROOT)
                )
            except Exception:  # noqa: BLE001 - 缓存失效失败不影响改名结果
                pass
            cat.dir = new_dir
            logger.info("分类文件夹同步改名: %s → %s", old_dir, new_dir)
        logger.info("分类重命名: %s → %s", cat.dir, cat.label)
        self._after_categories_changed()
        if self.panel is not None and self.active_cat_id == cat.id:
            self.close_panel()
        if note:
            QMessageBox.information(None, brand.PRODUCT_NAME, note)

    def delete_category(self, cat_id: str) -> None:
        """删除桌面图标：看指向文件夹里装的是什么，再决定文件夹删不删。

        用户口径（2026-12-22）：文件夹**清一色快捷方式或为空** → 整目录进回收站；
        只要含一个非快捷方式（含子文件夹）→ 只摘图标，文件夹一个字节都不动，
        并提示用户自己去看。与文件夹在哪个盘、哪个位置无关，只看内容；
        盘符根 / 系统目录 / 用户主目录这种位置例外，直接拒绝整目录删除。
        """
        cat = self.cfg.find(str(cat_id or ""))
        if cat is None:
            return
        if len(self.cfg.categories) <= 1:
            logger.warning("拒绝删除唯一分类（会没有桌面入口）: %s", cat.label)
            return

        folder = category_ops.resolve_category_dir(cat.dir, paths.DATA_ROOT)
        verdict, others = category_cleanup.classify_folder(folder)
        blocked = category_cleanup.protected_reason(folder)
        logger.info(
            "删除图标前检查: label=%s dir=%s 结论=%s 其他内容=%s 禁区=%s",
            cat.label, folder, verdict, others[:10], blocked or "无",
        )

        # ① 只摘图标、保留文件夹的三种情况
        keep_folder = verdict in (category_cleanup.VERDICT_MIXED,
                                  category_cleanup.VERDICT_UNKNOWN) or bool(blocked)
        if keep_folder:
            self._remove_category_entry(cat)
            # 文件夹还在 → 记一笔，启动扫描不许再把它登记回图标
            key = category_ops.folder_key(folder)
            if key is not None:
                self.cfg.mark_deleted_dir(str(key))
            if verdict == category_cleanup.VERDICT_MIXED:
                detail = "、".join(others[:5]) + ("…" if len(others) > 5 else "")
                QMessageBox.information(
                    None, brand.PRODUCT_NAME,
                    f"{category_cleanup.MIXED_NOTICE}\n\n"
                    f"（该文件夹里这些不是快捷方式：{detail}）\n\n"
                    f"{category_cleanup.MIXED_NOTICE_FOOTNOTE}",
                )
            elif verdict == category_cleanup.VERDICT_UNKNOWN:
                QMessageBox.warning(
                    None, brand.PRODUCT_NAME,
                    f"读不了这个文件夹（可能没有权限或磁盘暂时不在线）：\n{folder}\n\n"
                    "本操作只删除了这个面板，文件夹没有动。",
                )
            else:
                QMessageBox.warning(
                    None, brand.PRODUCT_NAME,
                    f"{blocked}\n\n为避免误删系统内容，本操作只删除了这个面板，"
                    "文件夹没有动。",
                )
            return

        # ② 全是快捷方式 / 空目录 → 整目录进回收站
        ok, reason = recycle.recycle(folder)
        if not ok:
            logger.warning("分类文件夹移入回收站失败: %s (%s)", folder, reason)
            QMessageBox.warning(
                None, brand.PRODUCT_NAME,
                f"这个文件夹没能移入回收站（{reason}）：\n{folder}\n\n"
                "图标已保留，你可以先手动关掉占用它的程序再删一次。",
            )
            return
        self._remove_category_entry(cat)
        key = category_ops.folder_key(folder)
        if key is not None:
            self.cfg.clear_deleted_dir(str(key))
        logger.info("删除图标并已把文件夹移入回收站: label=%s dir=%s", cat.label, folder)

    def _remove_category_entry(self, cat) -> None:
        """把分类从桌面图标层与配置里摘掉（不动磁盘）。"""
        if self.panel is not None and self.active_cat_id == cat.id:
            self.close_panel()
        fm = self.folder_models.pop(cat.id, None)
        if fm is not None:
            fm.stop_watch()
        self.cfg.remove_category(cat.id)
        self._after_categories_changed()

    def add_category_from_path(self, path: str) -> None:
        """右键浮窗「新增图标指向路径」：把任意文件夹登记成一个新图标。"""
        try:
            folder = Path(str(path or "")).expanduser()
        except (OSError, ValueError):
            folder = Path("")
        if not str(path or "").strip() or not folder.is_dir():
            QMessageBox.warning(
                None, brand.PRODUCT_NAME, f"这个文件夹不存在或不可访问：{path}"
            )
            return
        try:
            folder = folder.resolve()
        except OSError:
            pass
        same = category_ops.find_registered(self.cfg.categories, paths.DATA_ROOT, folder)
        if same is not None:
            QMessageBox.information(
                None, brand.PRODUCT_NAME, f"这个文件夹已经有一个图标了：{same.label}"
            )
            return
        label = (folder.name or "分类")[:20]
        cat = self.cfg.add_category(str(folder), label)
        # 用户主动把这个文件夹加回来 → 撤销"已删除"记录，别让启动扫描再跳过它
        key = category_ops.folder_key(folder)
        if key is not None and self.cfg.clear_deleted_dir(str(key)):
            logger.info("撤销删除记录（文件夹被重新加回）: %s", folder)
        logger.info("新增图标指向路径: %s (%s)", folder, cat.id)
        self._after_categories_changed()

    def accept_dropped_files(self, cat_id: str, dropped) -> None:
        """拖放收纳的总入口：任何异常都不许冒到 Qt 事件循环（会整程序退出）。"""
        try:
            self._accept_dropped_files(cat_id, dropped)
        except Exception as exc:  # noqa: BLE001 - 拖放来自外部进程，兜住所有异常
            logger.error("拖放收纳异常（图标 %s）: %s", cat_id, exc, exc_info=True)
            QMessageBox.warning(
                None, brand.PRODUCT_NAME,
                f"这次拖放没能完成：{exc}\n\n"
                "文件应该还在原处，可以重试一次或直接把文件拖进分类文件夹。",
            )

    def _accept_dropped_files(self, cat_id: str, dropped) -> None:
        """文件被拖到桌面分类图标上松手：收进这个分类指向的文件夹。

        **默认是复制**（和拖放时系统显示的"复制"一致，原文件不被动）；按住 Shift
        才是剪切——快捷方式原件搬走、真文件搬原件。详情见 :mod:`app.drop_intake`。

        注意参数名不能叫 ``paths``：那会遮蔽 ``app.paths`` 模块（3.3.0 首次
        上线就栽在这，拖完什么也没发生）。
        """
        cat = self.cfg.find(str(cat_id or ""))
        if cat is None:
            logger.warning("拖放收纳失败：分类已不存在 %s", cat_id)
            return
        items = [str(p) for p in (dropped or []) if str(p or "").strip()]
        if not items:
            return
        folder = category_ops.resolve_category_dir(cat.dir, paths.DATA_ROOT)
        if not folder.is_dir():
            QMessageBox.warning(
                None, brand.PRODUCT_NAME,
                f"这个分类指向的文件夹不存在，没法收纳：\n{folder}\n\n"
                "可以右键图标改指向，或先把这个文件夹建回来。",
            )
            return

        try:
            shift_down = bool(input_watch.shift_key_down())
        except Exception:  # noqa: BLE001 - 拿不到修饰键就按默认语义走
            shift_down = False

        guard = {Path(sys.executable).resolve()} if getattr(sys, "frozen", False) else set()
        result = drop_intake.intake(
            folder,
            items,
            copy_mode=not shift_down,
            move_original=shift_down,
            app_paths=guard,
        )
        logger.info(
            "拖放收纳: 分类=%s 文件夹=%s 模式=%s 结果=%s",
            cat.label, folder, "剪切(Shift)" if shift_down else "复制", result.summary(),
        )

        if result.changed:
            # 这个文件夹以前被"删除图标"记过黑名单的话，同步清掉，
            # 否则用户下次重启会看到它没被登记（放进去的东西看着丢了）
            key = category_ops.folder_key(folder)
            if key is not None and self.cfg.clear_deleted_dir(str(key)):
                logger.info("拖放收纳后撤销删除记录: %s", folder)
            self.refresh_category(cat.id)

        if result.failed:
            detail = "\n".join(f"· {p.name}：{why}" for p, why in result.failed[:8])
            QMessageBox.warning(
                None, brand.PRODUCT_NAME,
                f"有 {len(result.failed)} 个没能收进去：\n\n{detail}",
            )

    def _hide_category(self, cat: CategoryConfig) -> None:
        """隐藏分类 = 删除启动器 .lnk（分类与面板仍可从托盘访问）。"""
        cat.visible = False
        logger.info("隐藏分类（删除启动器快捷方式）: %s", cat.dir)
        self._after_categories_changed()
        if self.panel is not None and self.active_cat_id == cat.id:
            self.close_panel()

    def _show_category(self, cat: CategoryConfig) -> None:
        """显示分类 = 重新创建启动器 .lnk。"""
        cat.visible = True
        logger.info("显示分类（重建启动器快捷方式）: %s", cat.dir)
        self._after_categories_changed()

    # -- 设置对话框 -----------------------------------------------------------

    def open_icon_settings(self, cat_id: str) -> None:
        """打开某个分类图标的右键设置浮窗（托盘「面板设置」的备用通路）。"""
        cat = self.cfg.find(str(cat_id or ""))
        if cat is None:
            return
        overlay = getattr(self, "desktop_icons", None)
        if overlay is not None:
            try:
                if overlay.open_settings_for(cat.id):
                    logger.info("已打开分类图标设置浮窗 %s", cat.id)
                    return
            except Exception as exc:  # noqa: BLE001 - 浮窗打不开就退回对话框
                logger.warning("设置浮窗打开失败 %s: %s", cat.id, exc)
        self.apply_settings(cat.id)

    def apply_settings(self, cat_id: str) -> None:
        """打开单分类皮肤设置；OK 后复制图标图片、重建 ICO 与桌面快捷方式。

        若该分类的抽屉面板正开着：**不关面板**，把对话框摆到面板旁边，
        并把每次改动实时刷到面板上（一边看一边调）；点「取消」还原原样。

        ⚠️ 对话框是**非模态**的（``show()`` 而不是 ``exec_()``）：用户勾上
        「由我决定弹出位置」后要能直接用鼠标去拖那个抽屉面板。``exec_()`` 是
        应用级模态，会把同进程的抽屉面板一起禁掉——点它只会"叮"一声、拖不动，
        连抓取膜都收不到事件（2026-12-25 实测反馈）。
        """
        cat = self.cfg.find(cat_id)
        if cat is None:
            return
        # 已经开着一个设置窗口 → 提到前面，不叠第二个
        existing = getattr(self, "_settings_dlg", None)
        if existing is not None:
            try:
                existing.raise_()
                existing.activateWindow()
                return
            except RuntimeError:      # 已被销毁
                self._settings_dlg = None

        dlg = SettingsDialog(cat)
        dlg.open_folder_requested.connect(lambda cid: self._on_open_folder(cid))
        # 「应用到全部分类」：对话框先把界面值写回 cat，再回调这里复制到其余分类
        dlg.apply_all_handler = self._apply_all_from_dialog

        panel = self.panel if (self.panel is not None
                               and self.active_cat_id == cat.id) else None
        snapshot = _appearance_snapshot(cat)
        if panel is not None:
            # 面板是 WindowStaysOnTopHint 的 Tool 窗口：对话框不跟着置顶会被压住
            dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            dlg.preview_handler = lambda _c: self._preview_panel_appearance(panel)
            panel.pin_open(True)     # 调尺寸期间不许被"点外面/失焦"关掉
            dlg.adjustSize()
            self._place_dialog_beside(dlg, panel)

        self._settings_dlg = dlg
        dlg.setModal(False)
        dlg.setWindowModality(Qt.WindowModality.NonModal)
        dlg.accepted.connect(
            lambda: self._finish_settings(cat, dlg, panel, snapshot, accepted=True)
        )
        dlg.rejected.connect(
            lambda: self._finish_settings(cat, dlg, panel, snapshot, accepted=False)
        )
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _finish_settings(self, cat, dlg, panel, snapshot, accepted: bool) -> None:
        """设置窗口关闭后的收尾（非模态对话框：确定/取消在这里落地）。"""
        if getattr(self, "_settings_dlg", None) is dlg:
            self._settings_dlg = None
        live_panel = panel if (panel is not None and self.panel is panel) else None
        if panel is not None:
            try:
                panel.pin_open(False)
                # 对话框一关就恢复"正常可点"：拖完位置后用户还要用面板，
                # 不能把它一直锁成只能拖的板砖。
                panel.set_position_locked(False)
            except RuntimeError:      # 面板已被销毁（比如「应用到全部分类」关掉了它）
                live_panel = None
        dlg.deleteLater()

        if not accepted:
            if live_panel is not None:
                _restore_appearance(cat, snapshot)
                self._preview_panel_appearance(live_panel)   # 取消 → 面板回原样
            return

        if cat.position_mode == "manual" and live_panel is not None:
            # 点「确定」＝确认这个位置：把面板此刻的左上角写进配置
            cat.pos_x, cat.pos_y = int(live_panel.x()), int(live_panel.y())
            logger.info("固定弹出位置: %s → (%s, %s)", cat.id, cat.pos_x, cat.pos_y)

        if dlg.image_source:
            try:
                src = Path(dlg.image_source)
                dest = paths.ICONS_DIR / f"{cat.id}{src.suffix.lower()}"
                shutil.copyfile(src, dest)
                cat.image = str(dest)
                self.icon_cache.invalidate_dir(dest.parent)
            except OSError as exc:
                logger.warning("复制分类图标图片失败: %s", exc)
        elif dlg.image_cleared:
            cat.image = ""

        cat.sanitize()
        # 皮肤变化 → ICO 重建 + .lnk 重建（Windows 图标缓存需要文件重建才刷新）
        self._after_categories_changed()
        if live_panel is not None:
            # 面板已经在实时预览里改成新样子：留着它，顺手把标题改成新名字
            live_panel.refresh_title()
            live_panel.apply_appearance()

    def _preview_panel_appearance(self, panel) -> None:
        """把 cat 上最新的外观刷到正开着的面板（设置对话框实时预览）。"""
        cat = panel.cat
        manual = cat.position_mode == "manual"
        # 「由我决定弹出位置」：立刻给面板盖上抓取膜（内部点不到，只能拖整块），
        # 并且不加宽高/坐标的 clamp —— 用户正拖着它，程序别去抢位置。
        panel.set_position_locked(manual)
        if manual:
            panel.apply_appearance()
            return
        screen = (QGuiApplication.screenAt(panel.frameGeometry().center())
                  or QGuiApplication.primaryScreen())
        w, h = int(cat.panel_w), int(cat.panel_h)
        if screen is not None:
            area = screen.availableGeometry()
            w = max(1, min(w, area.width()))
            h = max(1, min(h, area.height()))
            x = min(max(area.left(), panel.x()), max(area.left(), area.right() - w))
            y = min(max(area.top(), panel.y()), max(area.top(), area.bottom() - h))
            if (panel.x(), panel.y(), panel.width(), panel.height()) != (x, y, w, h):
                panel.setGeometry(x, y, w, h)
        elif (panel.width(), panel.height()) != (w, h):
            panel.resize(w, h)
        panel.apply_appearance()

    def _place_dialog_beside(self, dlg, panel) -> None:
        """把设置对话框摆在抽屉面板**旁边**（优先右侧，放不下翻左侧），尽量不重叠。"""
        pf = panel.frameGeometry()
        screen = (QGuiApplication.screenAt(pf.center())
                  or QGuiApplication.primaryScreen())
        area = screen.availableGeometry() if screen is not None else pf
        size = dlg.sizeHint()
        w = max(size.width(), dlg.minimumWidth())
        h = max(size.height(), 200)
        gap = DIALOG_GAP_PX

        x = pf.right() + gap
        if x + w > area.right():
            x = pf.left() - gap - w          # 右边放不下 → 摆左边
        if x < area.left():
            # 左右都放不下（面板几乎占满屏宽）→ 摆下方，再不行压到上方
            x = min(max(area.left(), pf.left()), max(area.left(), area.right() - w))
            y = pf.bottom() + gap
            if y + h > area.bottom():
                y = max(area.top(), pf.top() - gap - h)
            dlg.move(int(x), int(y))
            return
        y = min(max(area.top(), pf.top()), max(area.top(), area.bottom() - h))
        dlg.move(int(x), int(y))

    # -- 桌面图标右键浮窗：自定义图标图片 --------------------------------------

    def edit_category_image(self, cat_id: str, source_path: str) -> None:
        """「选择图片并编辑」：在编辑器里裁剪 / 缩放 / 旋转，保存后即成为该分类图标。"""
        cat = self.cfg.find(cat_id)
        if cat is None:
            return
        image = QImage(source_path) if source_path and Path(source_path).is_file() else QImage()
        if image.isNull():
            QMessageBox.warning(None, brand.PRODUCT_NAME, "无法读取这张图片，请换一张再试。")
            return
        if max(image.width(), image.height()) > MAX_SOURCE_PX:
            image = image.scaled(MAX_SOURCE_PX, MAX_SOURCE_PX,
                                 Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        image = image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        dialog = IconEditorDialog(image, f"编辑图标：{cat.label}")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        result = dialog.result_image()
        if result is None:
            QMessageBox.warning(None, brand.PRODUCT_NAME, "图标渲染失败，没有保存。")
            return
        paths.ICONS_DIR.mkdir(parents=True, exist_ok=True)
        dest = paths.ICONS_DIR / f"{cat.id}.png"
        if not result.save(str(dest), "PNG"):
            QMessageBox.warning(None, brand.PRODUCT_NAME, f"图标保存失败：{dest}")
            return
        cat.image = str(dest)
        self.icon_cache.invalidate_dir(dest.parent)
        logger.info("分类图标已更新: %s -> %s", cat.label, dest)
        self._after_categories_changed()

    def apply_preset_category_image(self, cat_id: str, preset_path: str) -> None:
        """「风格选择」里单击一张内置素材：直接把它写成这个分类的图标。

        与 :meth:`edit_category_image` 的区别：**不进裁剪编辑器**（素材已经是
        384×384 圆角方图，裁剪只会添乱），点一下即生效。素材随程序携带，写进
        ``.icons\\<cat_id>.png`` 之后就和普通自定义图标一样了 —— 以后程序换目录
        也不受影响。
        """
        cat = self.cfg.find(cat_id)
        if cat is None:
            return
        source = Path(str(preset_path or ""))
        if not source.is_file():
            logger.warning("风格图标不存在，已忽略: %s", source)
            return
        try:
            paths.ICONS_DIR.mkdir(parents=True, exist_ok=True)
            dest = paths.ICONS_DIR / f"{cat.id}.png"
            shutil.copyfile(source, dest)
        except OSError as exc:
            logger.warning("风格图标写入失败: %s (%s)", dest, exc)
            return
        cat.image = str(dest)
        self.icon_cache.invalidate_dir(dest.parent)
        logger.info("分类图标已换成内置素材: %s -> %s", cat.label, source.name)
        self._after_categories_changed()

    def reset_category_image(self, cat_id: str) -> None:
        """「恢复默认图标」：清掉自定义图片，回到内置图标。"""
        cat = self.cfg.find(cat_id)
        if cat is None or not cat.image:
            return
        cat.image = ""
        self._after_categories_changed()

    # -- 全局设置（v1.5）：把一个分类的皮肤复制到所有分类 --------------------

    def apply_to_all_categories(self, source_cat_id: str) -> int:
        """把 ``source_cat_id`` 的皮肤字段复制到**所有**分类（含源分类本身）。

        复制的字段见 :data:`SKIN_FIELDS`（面板宽高 / 圆角 / 背景色 / 透明度 /
        弹出位置 / 材质）。``label`` / ``image`` / ``icon_px`` / ``visible`` /
        ``dir`` 一律不动 —— 它们是分类身份与数据域，不是皮肤。

        Args:
            source_cat_id: 源分类 id（通常就是设置对话框正在编辑的分类）。

        Returns:
            受影响分类数（= 现在与源分类皮肤一致的数量；源分类本身也计入，
            因此 6 个分类时返回 6，与"已应用到 6 个分类"的文案一致）。
            源分类不存在时返回 0，且不做任何改动。
        """
        source = self.cfg.find(source_cat_id)
        if source is None:
            logger.warning("应用到全部分类失败：源分类不存在 %s", source_cat_id)
            return 0
        # 先把源分类自身 clamp 干净：否则一个越界值（radius=999）会被复制到
        # 所有分类 —— 目标侧虽然也会 sanitize，但源分类自己会留下脏值。
        source.sanitize()
        skin = {name: getattr(source, name) for name in SKIN_FIELDS}
        count = 0
        for cat in self.cfg.categories:
            if cat.id != source_cat_id:
                for name, value in skin.items():
                    setattr(cat, name, value)
                cat.sanitize()      # 逐分类 clamp（半径/透明度/颜色都可能越界）
            count += 1
        logger.info("已把分类 %s 的皮肤应用到 %d 个分类: %s",
                    source_cat_id, count, ", ".join(SKIN_FIELDS))
        self._schedule_save()
        return count

    def _apply_all_from_dialog(self, cat_id: str) -> int:
        """设置对话框点「应用到全部分类」时的落地动作（返回受影响分类数）。

        与 400ms 去抖不同：这里**立即落盘**（用户点了按钮就要看到持久化结果）。
        面板外观在构造期定型（布局边距/材质/圆角），无法热更新，因此若面板
        正开着就关掉它 —— 对话框里也明确提示"重新打开面板后生效"。
        """
        count = self.apply_to_all_categories(cat_id)
        self._save_timer.stop()     # 去抖定时器已无意义：立刻写
        self.cfg.save()
        if self.panel is not None:
            self.close_panel()
        return count

    # -- 面板内动作 -----------------------------------------------------------

    def _launch_entry(self, entry: Entry) -> None:
        """启动条目：交给系统 Shell；失效快捷方式 → Windows 原生错误框。
        不预检、不提示、不灰显、不隐藏。

        **Shell 调用必须离开鼠标事件处理链**（2026-12-24）：``ShellExecute`` 走的
        是 COM，在"输入同步调用"里发起外壳调用会抛 ``RPC_E_CANTCALLOUT_ININPUTSYNCCALL``
        （0x8001010d，crash.log 里累计了一大把），而且它会把消息队列抽一遍 —— 那一下
        就可能把"刚关掉、正等着销毁"的面板当场删掉，回到视图的
        ``mouseReleaseEvent`` 就是访问冲突。所以这里只记日志，真正的打开放到
        下一轮事件循环。
        """
        path = str(getattr(entry, "path", "") or "")
        try:
            logger.info("启动条目: %s → %s", getattr(entry, "name", "?"), path)
        except Exception:  # noqa: BLE001
            pass
        if not path:
            return
        QTimer.singleShot(0, lambda target=path: self._do_launch(target))

    def _do_launch(self, path: str) -> None:
        """真正执行 Shell 打开（在下一轮事件循环里，已脱离鼠标事件处理）。"""
        try:
            window_ops.shell_open(path)
        except Exception as exc:  # noqa: BLE001 - 启动失败只记日志，不拖垮进程
            logger.warning("启动条目失败 %s: %s", path, exc)

    def _on_open_folder(self, cat_id: str) -> None:
        cat = self.cfg.find(cat_id)
        if cat is not None:
            # 同样离开鼠标事件处理链（Shell 调用 + 它会抽消息队列）
            target = str(cat.dir_path(paths.DATA_ROOT))
            QTimer.singleShot(0, lambda p=target: self._do_launch(p))

    def _on_panel_settings_requested(self, cat_id: str) -> None:
        """面板右下角「面板设置」：**不关面板**，直接在旁边弹出面板设置对话框。

        面板留着才是这个按钮的意义：用户要一边看面板一边把宽高/圆角/材质调到
        自己想要的样子。钉住面板 + 实时预览都在 :meth:`apply_settings` 里做。
        """
        cid = str(cat_id or "")
        if not cid:
            return
        logger.info("面板设置被点击: %s", cid)
        # 离开点击事件栈再开模态框（在面板的 mouseRelease 处理里 exec 会嵌套事件循环）
        QTimer.singleShot(60, lambda c=cid: self.apply_settings(c))

    def _on_panel_resized(self, cat_id: str, w: int, h: int) -> None:
        cat = self.cfg.find(cat_id)
        if cat is None:
            return
        cat.panel_w, cat.panel_h = w, h
        self._schedule_save()

    def _on_panel_position_committed(self, x: int, y: int) -> None:
        """手动摆位松手：立刻记下坐标并存盘（用户要求"松手后实时保存"）。

        存的是窗口左上角；下次 ``open_panel`` 走 ``place_manual`` 复原。
        """
        cat = self.cfg.find(self.active_cat_id or "")
        if cat is None:
            logger.debug("摆位坐标无处可记（面板已不属于任何分类）: %s,%s", x, y)
            return
        if cat.position_mode != "manual":
            # 没在"由我决定"模式下就被拖了（比如按住标题拖）→ 只当临时移动，不写盘
            return
        cat.pos_x, cat.pos_y = int(x), int(y)
        cat.sanitize()
        self._schedule_save()
        logger.info("已记录面板位置: %s → (%s, %s)", cat.id, cat.pos_x, cat.pos_y)

    def _on_order_changed(self) -> None:
        """面板内拖拽排序完成 → 200ms 去抖写回 .order.json（v1.3 密集名单）。"""
        if self.panel is None or self.panel.grid.panel_model is None:
            return
        self._pending_order_cat = self.active_cat_id
        self._pending_order_names = self.panel.grid.panel_model.serialize_slots()
        self._order_timer.start()

    def _do_save_order(self) -> None:
        cat_id = self._pending_order_cat
        if not cat_id:
            return
        fm = self.folder_models.get(cat_id)
        if fm is not None:
            fm.save_slots(self._pending_order_names)
            logger.info("顺序已写回: %s", cat_id)
        self._pending_order_cat = None
        self._pending_order_names = []

    # -- 配置落盘 -----------------------------------------------------------

    def _schedule_save(self) -> None:
        self._save_timer.start()

    def _do_save(self) -> None:
        self.cfg.save()
        logger.debug("配置已保存")
