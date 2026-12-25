"""DesktopIconOverlay：桌面分类图标层管理器。

职责：窗口集合、布局应用、桌面层嵌入、分类同步、右键分发、生命周期与多屏适配。
不碰 PanelWindow / PanelGrid / panel_watch：面板联动只通过信号交给 controller。
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import replace

from PySide6.QtCore import QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication, QLabel, QMenu

from app import paths
from app.desktop_icons import MODE_FREE, MODE_RING, MODES, MODE_COLUMN, MODE_ROW
from app.desktop_icons.bands import BandSettler
from app.desktop_icons.config import DesktopIconsConfig
from app.desktop_icons.context_menu import ContextMenuBuilder
from app.desktop_icons.icon_window import IconWindow
from app.desktop_icons.menu_dismiss import MenuDismissWatcher
from app.desktop_icons.painting import paint_dead
from app.desktop_icons.quick_settings import IconQuickSettings
from app.desktop_icons.ring_window import RingWindow
from app.desktop_icons.layout import (
    PlacedIcon,
    RING_DEFAULT_SCALE,
    as_rect,
    clamp_point,
    frame_size,
    LayoutEngine,
    icon_size,
    ring_vacancies,
    slot_content,
    slot_font,
    slot_h,
    slot_pad,
    slot_px,
    virtual_desktop_rect,
)
from app.win32.desktop_host import DesktopHost

logger = logging.getLogger(__name__)

SAVE_DEBOUNCE_MS = 300
GEOMETRY_DEBOUNCE_MS = 200
GUARD_INTERVAL_MS = 1500
GUARD_LOG_INTERVAL_S = 30.0
POPUP_PIN_MS = 120
# 桌面外壳的窗口类名：采样点命中这些，说明图标层被 DefView 盖住 = 点不到
SHELL_CLASS_NAMES = frozenset({
    "SysListView32", "SHELLDLL_DefView", "Progman", "WorkerW",
    "SysHeader32", "CtrlNotifySink",
})


class DesktopIconOverlay(QObject):
    """管理所有分类图标窗与桌面层嵌入（生命周期与布局唯一入口）。"""

    icon_pressed = Signal(str)
    icon_clicked = Signal(str)
    mode_changed = Signal(str)
    # 右键浮窗里「选择图片并编辑」/「恢复默认图标」→ 交给 controller（改分类配置并落盘）
    icon_image_edit_requested = Signal(str, str)
    icon_image_reset_requested = Signal(str)
    # 风格浮窗里单击一张内置素材：直接换图标（不经过裁剪编辑器）
    icon_preset_requested = Signal(str, str)
    # 第 7 批：重命名（连文件夹一起改名）/ 删除这个图标 / 新增指向任意文件夹的图标
    category_rename_requested = Signal(str, str)
    category_delete_requested = Signal(str)
    category_add_requested = Signal(str)
    # 拖放收纳：文件被拖到某个分类图标上松手 → 交给 controller 收进该分类文件夹
    category_files_dropped = Signal(str, object)

    def __init__(self, controller, config: DesktopIconsConfig | None, icon_cache,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.config = config if config is not None else DesktopIconsConfig()
        self.icon_cache = icon_cache
        self.windows: dict[str, IconWindow] = {}
        self._ring_window: RingWindow | None = None
        self._placements: dict[str, PlacedIcon] = {}
        self._base_placements: dict[str, PlacedIcon] = {}
        self._categories: list = []
        self._host: int | None = None
        self._defview: int | None = None
        self._embedded = False
        self._stopped = False
        self._menu: QMenu | None = None
        self._settings: IconQuickSettings | None = None
        self._hint_window: QLabel | None = None
        self._dismiss_watcher: MenuDismissWatcher | None = None
        self._pin_timer: QTimer | None = None
        self._connected_screens: set[int] = set()
        # 应用级 screenAdded/screenRemoved 只连一次（屏幕对象另有 _connected_screens 去重）
        self._app_signals_connected = False
        # 缩放过程中的最新预览矩形（全局逻辑坐标），落盘时用于保持对侧边不动
        self._resize_preview: dict[str, tuple[int, int, int, int]] = {}
        # 最近一次布局所依据的挂件带；变化后（挂件新出现 / 关闭）自动重排
        self._bands_used: tuple = ()
        # 挂件带稳定器：SAO 点击特效这类一两秒就消失的窗口不触发重排（见 bands.py）
        self._band_settler = BandSettler()

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self._do_save)

        self._geometry_timer = QTimer(self)
        self._geometry_timer.setSingleShot(True)
        self._geometry_timer.setInterval(GEOMETRY_DEBOUNCE_MS)
        self._geometry_timer.timeout.connect(self._apply_after_geometry)

        # 看门狗：桌面 DefView 会偶发盖住图标层（画面还在、但点击全落到 SysListView32），
        # 定时采样图标中心命中窗口，被外壳挡住就把自家窗口重新提到子窗口最上层。
        self._guard_timer = QTimer(self)
        self._guard_timer.setInterval(GUARD_INTERVAL_MS)
        self._guard_timer.timeout.connect(self._guard_tick)
        self._guard_rounds = 0
        self._guard_last_log = 0.0

    def _screens(self) -> list:
        try:
            return list(QGuiApplication.screens())
        except Exception as exc:  # noqa: BLE001
            logger.warning("获取屏幕列表失败: %s", exc)
            return []

    def _available_rect(self):
        screens = self._screens()
        if not screens:
            return as_rect(None)
        return as_rect(screens[0].availableGeometry())

    def _virtual_rect(self):
        return virtual_desktop_rect(self._screens())

    @staticmethod
    def _screen_distance(r: tuple[int, int, int, int], x: float, y: float) -> float:
        """点到屏幕矩形的距离（点在矩形内为 0）。"""
        rx, ry, rw, rh = r
        dx = max(rx - x, 0.0, x - (rx + rw))
        dy = max(ry - y, 0.0, y - (ry + rh))
        return math.hypot(dx, dy)

    def _dpr_for(self, x: int, y: int) -> float:
        """取包含该点的屏幕 DPR；点在所有屏幕之外时取**最近**屏幕的 DPR。

        坐标必须是 Qt 逻辑坐标。不能回退 1.0：圆环窗口留白很大，原点会落到
        屏幕上缘之外（负 y），回退 1.0 会让 place_child 按未缩放坐标定位，
        整个圆环被放到错误的位置（真机实测偏移 78px）。
        """
        screens = self._screens()
        best_dpr, best_dist = 1.0, float("inf")
        for screen in screens:
            try:
                dpr = float(screen.devicePixelRatio())
                dist = self._screen_distance(as_rect(screen.geometry()), float(x), float(y))
            except Exception:  # noqa: BLE001
                continue
            if dist == 0.0:
                return dpr
            if dist < best_dist:
                best_dpr, best_dist = dpr, dist
        return best_dpr if screens else 1.0

    def _dpr_for_physical(self, px: float, py: float) -> float:
        """取包含该 **物理像素** 点的屏幕 DPR；在所有屏幕之外时取最近屏幕的。

        Win32 API（GetWindowRect 等）返回物理坐标，而 ``_dpr_for`` 只认 Qt
        逻辑坐标：拿物理点去查逻辑矩形会落到屏幕外，换算出来的挂件带位置
        整体错位。Qt 6 的逻辑屏幕几何 = 物理几何 / 该屏 DPR。
        """
        screens = self._screens()
        best_dpr, best_dist = 1.0, float("inf")
        for screen in screens:
            try:
                dpr = float(screen.devicePixelRatio())
                if dpr <= 0:
                    continue
                r = as_rect(screen.geometry())
                lx, ly = px / dpr, py / dpr
                dist = self._screen_distance(r, lx, ly)
            except Exception:  # noqa: BLE001
                continue
            if dist == 0.0:
                return dpr
            if dist < best_dist:
                best_dpr, best_dist = dpr, dist
        return best_dpr if screens else 1.0

    # -- 生命周期 -----------------------------------------------------------

    def start(self) -> bool:
        """装配图标层：加载配置 → 同步分类 → 解析宿主 → 布局 → 嵌入。失败降级不抛。"""
        try:
            if self.config is None:
                self.config = DesktopIconsConfig()
            if self.config.config_path is None:
                self.config = DesktopIconsConfig.load(paths.DESKTOP_ICONS_CONFIG_PATH)
            self._categories = list(getattr(self.controller, "cfg").categories)
            self.config.sync_categories(self._categories, self._available_rect())

            resolved = DesktopHost.find_host()
            if resolved is not None:
                self._host, self._defview = resolved
                self._embedded = True
                logger.info("桌面图标层嵌入成功: host=%s defview=%s", self._host, self._defview)
            else:
                self._embedded = False
                logger.warning("桌面宿主不可用，图标层降级为普通 Tool 窗（L2）")

            self._connect_screen_signals()
            self.apply_layout()
            self._do_save()
            if self._embedded:
                self._guard_timer.start()
            logger.info("桌面图标层已启动：%d 个图标，模式=%s",
                        len(self._placements), self.config.mode)
            return True
        except Exception as exc:  # noqa: BLE001 - L3：吞异常、不创建任何窗口
            logger.error("桌面图标层启动失败（L3 关闭）: %s", exc)
            self.stop()
            return False

    def stop(self) -> None:
        """退出清理：脱离桌面层、销毁窗口、保存配置、断开屏幕信号。"""
        if self._stopped:
            return
        self._stopped = True
        self._save_timer.stop()
        self._geometry_timer.stop()
        self._guard_timer.stop()
        self._close_settings()
        self._resize_preview.clear()
        if self._dismiss_watcher is not None:
            self._dismiss_watcher.stop()
            self._dismiss_watcher = None
        if self._pin_timer is not None:
            self._pin_timer.stop()
            self._pin_timer = None
        self._hide_hint()
        self._disconnect_screen_signals()
        for cat_id, window in list(self.windows.items()):
            try:
                if self._embedded and int(window.winId() or 0):
                    DesktopHost.leave_layer(int(window.winId()))
            except Exception as exc:  # noqa: BLE001
                logger.debug("leave_layer 失败 cat=%s: %s", cat_id, exc)
            try:
                window.close()
                window.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        self.windows.clear()
        if self._ring_window is not None:
            try:
                if self._embedded and int(self._ring_window.winId() or 0):
                    DesktopHost.leave_layer(int(self._ring_window.winId()))
                self._ring_window.close()
                self._ring_window.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        self._ring_window = None
        self._placements.clear()
        self._base_placements.clear()
        self._menu = None
        self._do_save()
        logger.info("桌面图标层已停止")

    # -- 屏幕信号 -----------------------------------------------------------

    def _connect_screen_signals(self) -> None:
        app = QGuiApplication.instance()
        if app is not None and not self._app_signals_connected:
            for signal_name in ("screenAdded", "screenRemoved"):
                signal = getattr(app, signal_name, None)
                if signal is not None:
                    try:
                        signal.connect(self.on_geometry_change)
                    except (TypeError, RuntimeError):
                        logger.debug("无法连接 %s", signal_name)
            self._app_signals_connected = True
        for screen in self._screens():
            self._connect_one_screen(screen)

    @staticmethod
    def _screen_key(screen) -> str:
        """屏幕稳定标识：PySide6 每次 screens() 返回新包装对象，不能用 id()。"""
        name = ""
        getter = getattr(screen, "name", None)
        if callable(getter):
            try:
                name = str(getter())
            except Exception:  # noqa: BLE001
                name = ""
        return name or str(as_rect(screen.geometry()))

    def _connect_one_screen(self, screen) -> None:
        key = self._screen_key(screen)
        if key in self._connected_screens:
            return
        self._connected_screens.add(key)
        for signal_name in ("geometryChanged", "availableGeometryChanged",
                            "physicalDotsPerInchChanged", "logicalDotsPerInchChanged"):
            signal = getattr(screen, signal_name, None)
            if signal is None:
                continue
            try:
                signal.connect(self.on_geometry_change)
            except (TypeError, RuntimeError):
                logger.debug("无法连接屏幕信号 %s", signal_name)

    def _disconnect_screen_signals(self) -> None:
        app = QGuiApplication.instance()
        if app is not None and self._app_signals_connected:
            for signal_name in ("screenAdded", "screenRemoved"):
                signal = getattr(app, signal_name, None)
                if signal is not None:
                    try:
                        signal.disconnect(self.on_geometry_change)
                    except (TypeError, RuntimeError):
                        pass
            self._app_signals_connected = False
        # 只断开实际连接过的屏幕：从未 connect 就 stop 时，对全部屏幕无条件
        # disconnect 会产生 libpyside "Failed to disconnect" RuntimeWarning。
        for screen in self._screens():
            if self._screen_key(screen) not in self._connected_screens:
                continue
            for signal_name in ("geometryChanged", "availableGeometryChanged",
                                "physicalDotsPerInchChanged", "logicalDotsPerInchChanged"):
                signal = getattr(screen, signal_name, None)
                if signal is None:
                    continue
                try:
                    signal.disconnect(self.on_geometry_change)
                except (TypeError, RuntimeError):
                    pass
        self._connected_screens.clear()

    def on_geometry_change(self, *args) -> None:
        """屏幕增删 / 几何 / 任务栏 / DPI 变化：去抖后重排（不在此直接改窗口）。"""
        self._geometry_timer.start()

    def _apply_after_geometry(self) -> None:
        if self._stopped:
            return
        self._connect_screen_signals()
        if self.config.mode == MODE_FREE:
            # 自由布局：只 clamp 越界者，空位保留，其他图标不自动移动
            rx, ry, rw, rh = self._virtual_rect()
            changed = False
            w, h = icon_size(self.config.icon_px)
            for slot in self.config.slots:
                if slot.cat_id is None or not slot.has_free_coord():
                    continue
                nx, ny = clamp_point(slot.x, slot.y, w, h, (rx, ry, rw, rh))
                if (nx, ny) != (slot.x, slot.y):
                    slot.x, slot.y = nx, ny
                    changed = True
            if changed:
                self._schedule_save()
        self.apply_layout()

    # -- 看门狗（防桌面外壳抢走点击） ---------------------------------------

    def _sample_points(self, limit: int = 4) -> list[tuple[int, int]]:
        """取若干图标内部点作为命中采样点（虚拟桌面逻辑坐标）。

        扇形取"中半径 × 中角"点（必定在扇形体内）；包围盒中心可能落在
        透明角上，``WindowFromPoint`` 会穿透到桌面外壳，看门狗就会一直误报。
        """
        points: list[tuple[int, int]] = []
        for placement in self._placements.values():
            try:
                if (placement.shape == "ring_sector"
                        and placement.outer_radius > placement.inner_radius):
                    mid_r = placement.inner_radius + (
                        placement.outer_radius - placement.inner_radius) / 2.0
                    shape_gx = placement.x + float(getattr(placement, "shape_cx", 0.0) or 0.0)
                    shape_gy = placement.y + float(getattr(placement, "shape_cy", 0.0) or 0.0)
                    points.append((
                        int(shape_gx + mid_r * math.cos(placement.angle)),
                        int(shape_gy + mid_r * math.sin(placement.angle)),
                    ))
                else:
                    points.append((int(placement.x + placement.w / 2.0),
                                   int(placement.y + placement.h / 2.0)))
            except Exception:  # noqa: BLE001
                continue
            if len(points) >= limit:
                break
        return points

    def _guard_windows(self) -> list:
        windows = [w for w in self.windows.values() if w is not None]
        if self._ring_window is not None:
            windows.append(self._ring_window)
        return windows

    @staticmethod
    def _window_interacting(window) -> bool:
        """该窗口是否有进行中的鼠标交互（此时不得 hide/show，会丢失鼠标捕获）。"""
        getter = getattr(window, "interacting", None)
        if callable(getter):
            try:
                return bool(getter())
            except Exception:  # noqa: BLE001
                return False
        return False

    def _reexpose(self, window) -> None:
        """让 Qt 重新认为嵌入的半透明窗口 exposed，并按当前几何重新落位。

        真机矩阵探针（tests/probe_embed_matrix.py）：半透明窗口 show() 后被
        SetParent 进桌面层，Qt 的 isExposed()==False，repaint()/update() 全部
        空转；hide() → show() 一次即恢复，且此后持续有效。
        """
        if self._stopped or window is None:
            return
        try:
            rect = self._current_window_rect(window)
            window.hide()
            window.show()
            if rect is not None and self._embedded and getattr(window, "_layer_entered", False):
                hwnd = int(window.winId() or 0)
                if hwnd:
                    gx, gy, gw, gh = rect
                    DesktopHost.place_child(
                        hwnd, self._host or 0, gx, gy, gw, gh, self._dpr_for(gx, gy),
                    )
                    # 重新落位会丢掉原生窗口区域（整屏窗口等于把桌面点击全吃掉）
                    sync = getattr(window, "sync_native_region", None)
                    if callable(sync):
                        sync()
        except Exception as exc:  # noqa: BLE001
            logger.debug("恢复 exposed 失败: %s", exc)

    def _current_window_rect(self, window) -> tuple[int, int, int, int] | None:
        """窗口当前应处的全局矩形（逻辑坐标）：缩放预览优先，其次布局落位。"""
        cat_id = getattr(window, "cat_id", None)
        preview = self._resize_preview.get(cat_id) if cat_id else None
        if preview is not None:
            return preview
        placement = self._placements.get(cat_id) if cat_id else None
        if placement is not None:
            return placement.x, placement.y, placement.w, placement.h
        if window is self._ring_window:
            return (window._origin.x(), window._origin.y(), window.width(), window.height())
        return None

    def _install_expose_recovery(self, window) -> None:
        setter = getattr(window, "set_expose_recovery", None)
        if callable(setter):
            setter(lambda w=window: self._reexpose(w))

    def _ensure_exposed(self, window) -> None:
        """首次嵌入后立即恢复一次 exposed（不必等到用户第一次操作才发现画不动）。"""
        if getattr(window, "_reexposed", False):
            return
        if getattr(window, "_layer_entered", False):
            window._reexposed = True
            self._reexpose(window)

    def _dead_windows(self, windows) -> list:
        """原生窗口已被系统销毁、但 Qt 对象还留着的"僵尸"窗口。

        图标窗口是挂在桌面外壳（WorkerW）下面的子窗口：外壳重启（explorer 崩溃 /
        被手动重启）时，这些子窗口会随宿主一起被系统销毁。真机实测（2026-12-20
        21:19）：此时看门狗只对新宿主重复 SetParent，全部失败，图标从此消失，
        只有重启程序才回来——必须整个重建。
        """
        dead = []
        for window in windows:
            try:
                # effectiveWinId 不会像 winId() 那样顺手新建原生窗口；0 = 从未创建过
                hwnd = int(window.effectiveWinId() or 0)
            except Exception:  # noqa: BLE001
                hwnd = 0
            if hwnd and not DesktopHost.is_alive(hwnd):
                dead.append(window)
        return dead

    def _rebuild_windows(self, dead) -> None:
        """丢掉已失效的窗口对象，按当前配置重新创建并嵌入全部图标窗口。"""
        for window in dead:
            try:
                if window is self._ring_window:
                    self._destroy_ring_window()
                    continue
                cat_id = getattr(window, "cat_id", None)
                if self.windows.get(cat_id) is window:
                    self._destroy_window(cat_id, window)
            except Exception as exc:  # noqa: BLE001
                logger.debug("清理失效窗口失败: %s", exc)
        self._resize_preview.clear()
        try:
            resolved = DesktopHost.find_host()
        except Exception:  # noqa: BLE001
            resolved = None
        if resolved is not None:
            self._host, self._defview = resolved
        self.apply_layout()

    def _guard_tick(self) -> None:
        """后台自愈（每 1.5s）：
        ⓪ 桌面外壳重启导致图标窗口被系统销毁 → 整个重建；
        ① 图标层被桌面外壳（DefView / SysListView32）盖住 → 重新提到子窗口最上层；
        ② Qt 拒绝绘制（嵌入的半透明窗口未 exposed）→ 恢复后重绘；
        ③ 桌面挂件带变化（SAO HUD 挂件新出现 / 关闭）→ 重排避让。瞬时的特效 /
           弹窗窗口要先经过稳定器（bands.py）才会算数，不会让图标跟着点击跳动。

        背景：Windows 桌面偶发把 DefView/SysListView32 提到图标层之上，画面还在，
        但所有点击都落到桌面列表控件上（表现为"点不开 / 点不到"）。此时单纯重绘
        无效，必须对自家子窗口重新 ``SetWindowPos(HWND_TOP)``；宿主句柄失效则重新嵌入。

        菜单 / 设置浮窗可见期间必须整体跳过：把图标层提到 HWND_TOP 会把正在弹出的
        右键菜单压到图标层与桌面外壳之下，菜单看得见却点不动。鼠标交互进行中同样
        跳过（hide/show 会丢失鼠标捕获）。
        """
        if self._stopped or not self._embedded or not self._host:
            return
        if self._menu is not None or self._settings is not None:
            return
        windows = self._guard_windows()
        if any(self._window_interacting(w) for w in windows):
            return

        # ⓪ 桌面外壳重启过：图标窗口随宿主一起被系统销毁 → 整个重建（见 _dead_windows）
        dead = self._dead_windows(windows)
        if dead:
            logger.warning("桌面外壳已重启，%d 个图标窗口已被系统销毁，正在重建", len(dead))
            self._rebuild_windows(dead)
            return

        # ③ 挂件带变化 → 重排（只比对，不在这里直接动窗口；apply_layout 会重建几何）
        try:
            bands = self._stable_bands()
        except Exception as exc:  # noqa: BLE001
            logger.debug("挂件带检测失败: %s", exc)
            bands = self._bands_used
        if bands != self._bands_used:
            logger.info("桌面挂件带变化，重新避让排版: %s -> %s", self._bands_used, bands)
            self.apply_layout()
            return

        # ② Qt 拒绝绘制 → 恢复
        for window in windows:
            if paint_dead(window):
                logger.warning("图标窗口未被 Qt 视为可见（repaint 空转），正在恢复: %s",
                               getattr(window, "cat_id", "ring"))
                self._reexpose(window)
                window.repaint()

        points = self._sample_points()
        if not points:
            return
        covered = 0
        sampled = 0
        for gx, gy in points:
            if sampled >= 4:
                break
            sampled += 1
            try:
                _hwnd, cls = DesktopHost.hwnd_at(gx, gy, self._dpr_for(gx, gy))
            except Exception:  # noqa: BLE001
                continue
            if cls and cls in SHELL_CLASS_NAMES:
                covered += 1
        if not covered:
            return

        self._guard_rounds += 1
        fixed = 0
        host_alive = DesktopHost.is_alive(self._host)
        for window in windows:
            try:
                hwnd = int(window.winId() or 0)
            except Exception:  # noqa: BLE001
                hwnd = 0
            if not hwnd:
                continue
            if not host_alive or DesktopHost.parent_of(hwnd) != self._host:
                resolved = DesktopHost.find_host()
                if resolved is not None:
                    self._host, self._defview = resolved
                    host_alive = True
                    if DesktopHost.enter_layer(hwnd, self._host):
                        fixed += 1
                        window._layer_entered = True
                        self._reexpose(window)
                        logger.warning("看门狗：图标层已重新嵌入桌面 host=%s", self._host)
                continue
            if DesktopHost.raise_child(hwnd):
                fixed += 1
            try:
                window.update()
            except Exception:  # noqa: BLE001
                pass

        now = time.monotonic()
        if fixed and now - self._guard_last_log >= GUARD_LOG_INTERVAL_S:
            self._guard_last_log = now
            logger.warning(
                "看门狗：图标层被桌面外壳遮挡（%d/%d 采样点命中外壳），已恢复 %d 个窗口（累计 %d 次）",
                covered, sampled, fixed, self._guard_rounds,
            )

    # -- 布局与窗口 ---------------------------------------------------------

    def _hud_bands_logical(self) -> list[tuple[int, int, int, int]]:
        """桌面挂件带（SAO HUD / Rainmeter 等）→ 逻辑坐标矩形列表（未经过稳定器）。

        挂件是普通顶层 LAYERED+TOOLWINDOW 窗口，永远压在 WorkerW 子窗口之上：
        圆环下半部被 SAO 的"HUD 自定义挂件"横带盖住时，扇形被切断、点击被抢，
        用户看到"图标消失 / 缩放边框点不到"。整组布局必须躲开这些带。
        """
        bands = DesktopHost.desktop_hud_bands()
        logical: list[tuple[int, int, int, int]] = []
        for (l, t, r, b) in bands:
            # Win32 给的是物理像素；DPR 必须按物理点查（见 _dpr_for_physical）
            dpr = self._dpr_for_physical((l + r) / 2.0, (t + b) / 2.0)
            logical.append((
                int(round(l / dpr)), int(round(t / dpr)),
                int(round((r - l) / dpr)), int(round((b - t) / dpr)),
            ))
        return logical

    def _stable_bands(self) -> tuple[tuple[int, int, int, int], ...]:
        """参与布局避让的挂件带 = 本次检测结果经稳定器过滤后的集合。

        看门狗与 apply_layout 都走这里，两边看到的是同一份带。检测异常时沿用上一次
        的稳定带：宁可多避让一会儿，也不能因为一次枚举失败让图标跳进挂件底下。
        """
        try:
            return self._band_settler.update(self._hud_bands_logical())
        except Exception as exc:  # noqa: BLE001
            logger.debug("挂件带检测失败，沿用上一次的稳定带: %s", exc)
            return self._band_settler.current()

    def apply_layout(self) -> None:
        """按当前配置全量重排；空位参与站位但不绘制。"""
        if self._stopped:
            return
        try:
            bands = self._stable_bands()
            self._bands_used = bands
            base = LayoutEngine.compute_base(
                self.config, self._categories, self._screens(), bands
            )
            placements = LayoutEngine.compute(
                self.config, self._categories, self._screens(), bands
            )
            self._base_placements = {p.cat_id: p for p in base}
            self._placements = {p.cat_id: p for p in placements}
            if self.config.mode == MODE_RING:
                # 圆环必须单一窗口：扇形包围盒互相重叠，多个桌面子窗口会互相遮挡。
                for cat_id, window in list(self.windows.items()):
                    self._destroy_window(cat_id, window)
                self._place_ring(placements)
                self._ensure_guard()
                return
            self._destroy_ring_window()
            needed = set(self._placements)
            for cat_id, window in list(self.windows.items()):
                if cat_id not in needed:
                    self._destroy_window(cat_id, window)
            for placement in placements:
                self._place_one(placement)
            self._ensure_guard()
        except Exception as exc:  # noqa: BLE001
            logger.error("桌面图标层布局失败: %s", exc)

    def _ensure_guard(self) -> None:
        """嵌入态下保证看门狗在跑（重排/重新嵌入后恢复）。"""
        if self._embedded and not self._stopped and not self._guard_timer.isActive():
            self._guard_timer.start()

    def _destroy_ring_window(self) -> None:
        window = self._ring_window
        if window is None:
            return
        try:
            if self._embedded and int(window.winId() or 0):
                DesktopHost.leave_layer(int(window.winId()))
            window.close()
            window.deleteLater()
        except Exception as exc:  # noqa: BLE001
            logger.debug("圆环窗口销毁失败: %s", exc)
        self._ring_window = None

    def _personal_styles(self) -> dict[str, tuple[int, float]]:
        """把每个槽位的尺寸 / 角度打包给圆环窗口。"""
        return {
            str(slot.cat_id): (int(getattr(slot, "size_px", 0) or 0),
                               float(getattr(slot, "rotation", 0.0) or 0.0))
            for slot in self.config.slots
            if slot.cat_id
        }

    def _icon_backgrounds(self) -> dict[str, tuple[str, str, int]]:
        """每个分类各自生效的背景 ``(样式, 颜色, 不透明度)``：单图标覆盖优先，否则全局。"""
        return {
            str(slot.cat_id): self.config.icon_background(str(slot.cat_id))
            for slot in self.config.slots
            if slot.cat_id
        }

    def _icon_label_colors(self) -> dict[str, str]:
        """每个分类的图标文字颜色；没设过的不在字典里（= 自动）。"""
        return {
            str(slot.cat_id): self.config.icon_label_color(str(slot.cat_id)) or ""
            for slot in self.config.slots
            if slot.cat_id and self.config.icon_label_color(str(slot.cat_id))
        }

    def _icon_borderless(self) -> dict[str, bool]:
        """每个分类是否无边框模式。"""
        return {
            str(slot.cat_id): self.config.icon_borderless(str(slot.cat_id))
            for slot in self.config.slots
            if slot.cat_id and self.config.icon_borderless(str(slot.cat_id))
        }

    def _icon_opacities(self) -> dict[str, int]:
        """每个分类图标本身的不透明度（0–100）；缺省 100 的不用下发。"""
        result: dict[str, int] = {}
        for slot in self.config.slots:
            cat_id = str(slot.cat_id or "")
            if not cat_id:
                continue
            value = self.config.icon_opacity(cat_id)
            if value < 100:
                result[cat_id] = value
        return result

    def _place_ring(self, placements: list[PlacedIcon]) -> None:
        if not placements:
            self._destroy_ring_window()
            return
        window = self._ring_window
        if window is None:
            window = RingWindow(self._categories, self.icon_cache, self.config.icon_px)
            if not self._embedded:
                window.setWindowFlags(
                    window.windowFlags() | Qt.WindowType.WindowStaysOnBottomHint
                )
            window.pressed.connect(self._on_icon_pressed)
            window.clicked.connect(self._on_icon_clicked)
            window.drag_finished.connect(self._on_drag_finished)
            window.ring_drop.connect(self._on_ring_drop)
            window.resize_finished.connect(self._on_resize_finished)
            window.rotate_finished.connect(self._on_rotate_finished)
            window.ring_scale_finished.connect(self._on_ring_scale_finished)
            window.operation_hint.connect(self._on_operation_hint)
            window.context_menu_requested.connect(self._on_context_menu)
            self._install_expose_recovery(window)
            self._ring_window = window
        # 新建 / 复用都要下发一遍：新建的窗口若跳过这一步，嵌入桌面后会停在
        # Qt 默认 800×600、不显示任何扇形（冷启动圆环空白）。
        window.refresh_categories(self._categories, self.config.icon_px)
        window.set_styles(self._personal_styles())
        window.set_draggable(not bool(self.config.layout_locked))
        window.set_background(
            self.config.background_style,
            self.config.background_color,
            self.config.background_opacity,
        )
        window.set_backgrounds(self._icon_backgrounds())
        window.set_label_colors(self._icon_label_colors())
        window.set_borderless(self._icon_borderless())
        window.set_border_colors(self._icon_border_colors())
        window.set_icon_opacities(self._icon_opacities())
        window.set_ring_scale(float(getattr(self.config, "ring_scale", 1.0) or 1.0))
        window.set_center_empty(
            not any(getattr(p, "is_center", False) for p in placements)
        )
        # 整环窗口铺满桌面：拖动 / Ctrl 实时预览时不会在窗口边缘被裁掉
        window.set_full_canvas(True)
        window.set_placements(placements)
        # 空位虚线引导：拖动任意图标时提示可拖入的位置（换位语义同样适用于空位）
        window.set_vacancies(
            ring_vacancies(
                self.config.slots, self._categories, placements,
                hole_index=int(getattr(self.config.ring_center, "slot_index", -1) or -1),
            )
        )
        if not window.isVisible():
            window.show()
        if self._embedded:
            window.set_use_qt_geometry(False)
            hwnd = int(window.winId() or 0)
            if hwnd:
                if not getattr(window, "_layer_entered", False):
                    if DesktopHost.enter_layer(hwnd, self._host or 0):
                        window._layer_entered = True
                    else:
                        window.set_use_qt_geometry(True)
                if getattr(window, "_layer_entered", False):
                    DesktopHost.place_child(
                        hwnd, self._host or 0,
                        window._origin.x(), window._origin.y(),
                        window.width(), window.height(), self._dpr_for(window._origin.x(), window._origin.y()),
                    )
                    # 整屏圆环窗口必须自己带区域：否则桌面点击全被它吃掉
                    window.sync_native_region()
                    # 首次嵌入：立即恢复 exposed，否则此后所有重绘都不会上屏
                    self._ensure_exposed(window)
        else:
            window.set_use_qt_geometry(True)
            window.set_placements(placements)
        window._refresh()

    def _destroy_window(self, cat_id: str, window: IconWindow) -> None:
        try:
            if self._embedded and int(window.winId() or 0):
                DesktopHost.leave_layer(int(window.winId()))
        except Exception as exc:  # noqa: BLE001
            logger.debug("leave_layer 失败 cat=%s: %s", cat_id, exc)
        try:
            window.close()
            window.deleteLater()
        except Exception:  # noqa: BLE001
            pass
        self.windows.pop(cat_id, None)
        self._resize_preview.pop(cat_id, None)

    def _place_one(self, placement: PlacedIcon) -> None:
        cat_id = placement.cat_id
        window = self.windows.get(cat_id)
        cat = next((c for c in self._categories if str(getattr(c, "id", "")) == cat_id), None)
        if cat is None:
            return
        if window is None:
            # QWidget 的 parent 必须是 QWidget；overlay 是 QObject，故传 None，
            # 生命周期由 self.windows + stop() 显式管理。
            window = IconWindow(cat, self.icon_cache, self.config.icon_px, None)
            if not self._embedded:
                window.setWindowFlags(
                    window.windowFlags() | Qt.WindowType.WindowStaysOnBottomHint
                )
            window.pressed.connect(self._on_icon_pressed)
            window.clicked.connect(self._on_icon_clicked)
            window.drag_finished.connect(self._on_drag_finished)
            window.size_changed.connect(self._on_size_changed)
            window.rotate_finished.connect(self._on_rotate_finished)
            window.operation_hint.connect(self._on_operation_hint)
            window.context_menu_requested.connect(self._on_context_menu)
            # 拖放收纳：图标接住文件后转发给 controller
            window.files_dropped.connect(self.category_files_dropped.emit)
            window.set_move_callback(self._on_drag_preview)
            window.set_geometry_callback(self._on_resize_preview)
            window.set_lift_geometry_callback(self._on_lift_geometry)
            self._install_expose_recovery(window)
            self.windows[cat_id] = window
        else:
            # 分类重命名 / 换图标后复用同一窗口，只刷新内容，不移动槽位
            window.refresh_category(cat, self.icon_cache, self.config.icon_px)

        window.set_draggable(not bool(self.config.layout_locked))
        window.set_personal(placement.size_px, placement.rotation,
                            placement.h_px, placement.pad_px, placement.font_px,
                            placement.content_px)
        # 背景可以逐图标单独设置（未设置的跟随全局）
        window.set_background(*self.config.icon_background(placement.cat_id))
        window.set_label_color(self.config.icon_label_color(placement.cat_id))
        window.set_label_opacity(self.config.icon_label_opacity(placement.cat_id))
        window.set_label_side(self.config.icon_label_side(placement.cat_id))
        window.set_border_color(self.config.icon_border_color(placement.cat_id))
        window.set_borderless(self.config.icon_borderless(placement.cat_id))
        window.set_icon_opacity(self.config.icon_opacity(placement.cat_id))
        window.configure_shape(
            placement.shape,
            angle=placement.angle,
            span=placement.span,
            inner_radius=placement.inner_radius,
            outer_radius=placement.outer_radius,
            shape_cx=placement.shape_cx,
            shape_cy=placement.shape_cy,
        )
        window.set_placement(placement.x, placement.y, placement.w, placement.h)
        if not window.isVisible():
            window.show()

        if self._embedded:
            window.set_use_qt_geometry(False)
            hwnd = int(window.winId() or 0)
            if hwnd:
                if not getattr(window, "_layer_entered", False):
                    if DesktopHost.enter_layer(hwnd, self._host or 0):
                        window._layer_entered = True
                    else:
                        window.set_use_qt_geometry(True)
                if getattr(window, "_layer_entered", False):
                    dpr = self._dpr_for(placement.x, placement.y)
                    DesktopHost.place_child(
                        hwnd, self._host or 0,
                        placement.x, placement.y, placement.w, placement.h, dpr,
                    )
                    # 首次嵌入：立即恢复 exposed，否则此后所有重绘都不会上屏
                    self._ensure_exposed(window)
        else:
            window.set_use_qt_geometry(True)
            window.set_placement(placement.x, placement.y, placement.w, placement.h)
        # Win32 几何变更后立刻同步重绘（带 exposed 自愈）
        window._refresh()

    def _on_drag_preview(self, cat_id: str, x: int, y: int) -> None:
        """拖动中的实时落位（自由布局且已嵌入时走 Win32）。"""
        window = self.windows.get(cat_id)
        if window is None:
            return
        rx, ry, rw, rh = self._virtual_rect()
        w, h = window.width(), window.height()
        gx, gy = clamp_point(x, y, w, h, (rx, ry, rw, rh))
        if self._embedded and getattr(window, "_layer_entered", False):
            DesktopHost.place_child(
                int(window.winId()), self._host or 0,
                gx, gy, w, h, self._dpr_for(gx, gy),
            )
        elif window._use_qt_geometry:
            window.move(gx, gy)
        window._refresh()

    def _on_lift_geometry(self, cat_id: str, x: int, y: int, w: int, h: int) -> None:
        """悬停抬起时窗口临时往上长高：嵌入桌面就把这块几何交给 Win32 落位。

        这只是视觉用的临时几何，不写配置、不进缩放预览记录；松手/移开后
        IconWindow 自己会按 ``_base_gx/_base_gy/_w/_h`` 精确摆回去。
        """
        window = self.windows.get(cat_id)
        if window is None:
            return
        if self._embedded and getattr(window, "_layer_entered", False):
            try:
                DesktopHost.place_child(
                    int(window.winId()), self._host or 0,
                    int(x), int(y), int(w), int(h), self._dpr_for(x, y),
                )
            except Exception:  # noqa: BLE001 - 落位失败就靠 Qt 侧几何，不影响功能
                pass

    def _on_resize_preview(self, cat_id: str, x: int, y: int, w: int, h: int) -> None:
        """缩放过程中的实时几何预览（嵌入桌面时走 Win32）。"""
        window = self.windows.get(cat_id)
        if window is None:
            return
        rx, ry, rw, rh = self._virtual_rect()
        gx, gy = clamp_point(int(x), int(y), int(w), int(h), (rx, ry, rw, rh))
        self._resize_preview[cat_id] = (gx, gy, int(w), int(h))
        if self._embedded and getattr(window, "_layer_entered", False):
            DesktopHost.place_child(
                int(window.winId()), self._host or 0,
                gx, gy, int(w), int(h), self._dpr_for(gx, gy),
            )
            if (window.width(), window.height()) != (int(w), int(h)):
                # Win32 已经改了原生尺寸，Qt 侧必须同步，否则缩放预览仍按旧尺寸绘制
                window.resize(int(w), int(h))
        else:
            window.setGeometry(QRect(gx, gy, int(w), int(h)))

    def _on_resize_finished(self, cat_id: str, px: int) -> None:
        """圆环缩放落盘：扇形是楔形，只支持等比缩放（宽 = 高）。"""
        self._on_size_changed(cat_id, px, px)

    def _on_size_changed(self, cat_id: str, width: int, height: int) -> None:
        """单图标缩放落盘：宽、高各自独立（像普通窗口拖边框）。"""
        if self._stopped or bool(self.config.layout_locked):
            self._resize_preview.pop(cat_id, None)
            return
        self._change_icon_geometry(
            cat_id,
            lambda: self.config.set_icon_style(cat_id, size_px=int(width), h_px=int(height)),
        )

    def set_icon_frame(self, cat_id: str, payload) -> None:
        """「边框大小」拉条：把按比例换算好的边框宽高落盘。

        不勾「应用至全局」时只改这一个图标，其余图标钉在原地；勾上时全部图标
        统一成这个比例，清掉钉位偏移，整组按默认间距重排。
        """
        if not isinstance(payload, dict):
            return
        width, height = payload.get("width"), payload.get("height")
        if width is None or height is None:
            return
        apply_all = bool(payload.get("apply_all"))
        if not cat_id and not apply_all:
            return
        if apply_all:
            def mutate_all() -> None:
                for slot in self.config.slots:
                    target = str(getattr(slot, "cat_id", "") or "")
                    if not target:
                        continue
                    self.config.set_icon_style(target, size_px=int(width), h_px=int(height))

            # 千万别顺手清 offset：条状布局里用户是靠 offset 把图标摆到想要的位置的，
            # 一清就按槽位顺序重新排，摆过位的两个图标会当场"对调"（用户实测反馈）。
            # 这里逐个按当前中心回补，尺寸变了但每个图标还是站在自己原来的地方。
            self._resize_keeping_icon_centers(mutate_all)
            return
        if self.config.slot_for(cat_id) is None:
            return
        self._resize_preview.pop(cat_id, None)
        self._change_icon_geometry(
            cat_id,
            lambda: self.config.set_icon_style(cat_id, size_px=int(width), h_px=int(height)),
        )

    def reset_icon_border(self, cat_id: str, apply_all: bool = False) -> None:
        """「恢复默认边框」：边框尺寸 + 描边颜色 + 无边框模式，一起回默认。"""
        if self._stopped:
            return
        if not apply_all and (not cat_id or self.config.slot_for(cat_id) is None):
            return
        self.set_icon_border_color(cat_id, {"color": None, "apply_all": apply_all})
        self.set_icon_borderless(cat_id, {"borderless": False, "apply_all": apply_all})
        self.reset_icon_frame(cat_id, apply_all)

    def reset_icon_frame(self, cat_id: str, apply_all: bool = False) -> None:
        """把图标边框尺寸恢复默认：宽高都回退，回到和整组一致的正方形。

        - 只恢复这一个：清掉它自己的钉位偏移（回到默认槽位），其余图标保持原地，
          这样"缩回去"之后它不会吊在半空、别的图标也不跟着跑；
        - ``apply_all``：全部图标一起恢复尺寸与默认位置，整组按默认重排。
        锁定布局不拦这个：它是设置项，不是拖动。
        """
        if self._stopped:
            return
        if apply_all:
            for slot in self.config.slots:
                target = str(getattr(slot, "cat_id", "") or "")
                if target:
                    self.config.set_icon_style(target, size_px=0, h_px=0)
                slot.offset_x, slot.offset_y = 0, 0
                slot.has_offset = False
            self._schedule_save()
            self.apply_layout()
            return
        if not cat_id or self.config.slot_for(cat_id) is None:
            return
        before = dict(self._placements)
        before.pop(cat_id, None)
        self._resize_preview.pop(cat_id, None)
        self.config.set_icon_style(cat_id, size_px=0, h_px=0)
        slot = self.config.slot_for(cat_id)
        if slot is not None:
            slot.offset_x, slot.offset_y = 0, 0
            slot.has_offset = False
        if self.config.mode in (MODE_ROW, MODE_COLUMN):
            self._pin_layout(cat_id, before, None)
        self._schedule_save()
        self.apply_layout()

    def _change_icon_geometry(self, cat_id: str, mutate) -> None:
        """改了一个图标的外框尺寸（缩放 / 字号）后落盘并重排。

        自由布局：保留预览时的左上角（拖左 / 上边框时对侧边不动）。
        横条 / 竖条：其余图标按"屏幕上现在的位置"固定成偏移——否则整条会围绕
        新的总宽度重新居中，所有图标都跟着挪一下（用户明确不想要）。
        """
        before = dict(self._placements)
        preview = self._resize_preview.pop(cat_id, None)
        mutate()
        slot = self.config.slot_for(cat_id)
        if self.config.mode == MODE_FREE:
            if slot is not None and preview is not None:
                slot.x, slot.y = int(preview[0]), int(preview[1])
                slot.has_pos = True
        elif self.config.mode in (MODE_ROW, MODE_COLUMN):
            self._pin_layout(cat_id, before, preview)
        self._schedule_save()
        self.apply_layout()

    def _pin_layout(self, changed_cat: str, before: dict[str, PlacedIcon], preview) -> None:
        """整组布局里改了一个图标后，图标都留在屏幕上原来的位置。

        被改的图标按缩放预览的新位置落位（没有预览——例如只改了字号——左上角
        原地不动），其余图标固定在当前屏幕位置。**不动邻居**：拉大一个图标
        不去挤旁边那些（用户实测反馈"拖动边框，别的图标跟着跑"），变大后
        压到哪算哪，用户自己会挪；这样每次拖边框都只影响手上这一个图标。
        """
        try:
            base = LayoutEngine.compute_base(
                self.config, self._categories, self._screens(), self._stable_bands()
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("固定图标位置失败: %s", exc)
            return
        targets: dict[str, tuple[int, int]] = {}
        for placed in base:
            if placed.cat_id == changed_cat and preview is not None:
                targets[placed.cat_id] = (int(preview[0]), int(preview[1]))
            elif placed.cat_id in before:
                old = before[placed.cat_id]
                targets[placed.cat_id] = (old.x, old.y)
        for placed in base:
            target = targets.get(placed.cat_id)
            slot = self.config.slot_for(placed.cat_id) if target is not None else None
            if target is None or slot is None:
                continue
            dx, dy = target[0] - placed.x, target[1] - placed.y
            slot.offset_x, slot.offset_y = dx, dy
            slot.has_offset = bool(dx or dy)

    def _on_rotate_finished(self, cat_id: str, angle: float) -> None:
        """单图标旋转落盘。"""
        if self._stopped or bool(self.config.layout_locked):
            return
        self.config.set_icon_style(cat_id, rotation=float(angle))
        self._schedule_save()
        self.apply_layout()

    def _nearest_ring_sector(self, pos: QPoint) -> str | None:
        """按落点相对圆心的角度，找最近的扇形分类（中心图标移出时用）。"""
        center = next((p for p in self._placements.values() if p.is_center), None)
        sectors = [p for p in self._placements.values() if p.shape == "ring_sector"]
        if center is None or not sectors:
            return None
        cx = center.x + center.w / 2.0
        cy = center.y + center.h / 2.0
        angle = math.atan2(pos.y() - cy, pos.x() - cx)
        winner = min(
            sectors,
            key=lambda p: abs((angle - p.angle + math.pi) % (2 * math.pi) - math.pi),
        )
        return winner.cat_id

    def _on_ring_drop(self, cat_id: str, target, pos: QPoint) -> None:
        """圆环拖放：落在图标上换位、落在空位 / 圆心空位上互换，中心与扇形可互转。"""
        if self._stopped or bool(self.config.layout_locked) or self.config.mode != MODE_RING:
            return
        center = self.config.ring_center.cat_id if self.config.ring_center.enabled else None
        if isinstance(target, str) and target == "center":
            # 扇形 / 中心图标拖到圆心：与圆心互换（圆心为空时该图标直接成为中心）
            if not self.config.move_to_center(cat_id):
                return
            self._schedule_save()
            self.apply_layout()
            return
        if isinstance(target, int):
            # 空位：把图标搬进这个空槽位，原槽位让出（同样是互换语义）
            emptied = None
            if center == cat_id:
                source = self.config.slot_for(cat_id)
                emptied = int(source.index) if source is not None else None
            if not self.config.move_to_slot_index(cat_id, int(target)):
                return
            if center == cat_id:
                # 中心图标被拖进空位 → 圆心变空位（空出来的是原来那个中心位槽号）
                self.config.set_ring_center(None, slot_index=emptied)
            self._schedule_save()
            self.apply_layout()
            return
        if target == cat_id:
            target = None
        if target is None:
            # 中心图标拖到空白处也要离开圆心（落到最近扇形），普通扇形拖空则取消。
            if center == cat_id:
                target = self._nearest_ring_sector(pos)
                if not target:
                    # 没有别的扇形可换：直接取消（不能把中心图标凭空变成空位）
                    return
            else:
                return
        if not self.config.swap_categories(cat_id, target):
            return
        # 被拖的是中心 → 目标接管中心，被拖者落到目标的扇形位置（自动变扇形）。
        if center == cat_id:
            self.config.set_ring_center(target)
        self._schedule_save()
        self.apply_layout()

    def _on_ring_scale_finished(self, scale: float) -> None:
        """圆环整体缩放落定：写配置后重排整环。"""
        if self._stopped or bool(self.config.layout_locked):
            return
        if self.config.mode != MODE_RING:
            return
        self.config.set_ring_scale(float(scale))
        self._schedule_save()
        self.apply_layout()

    def _ensure_hint_window(self) -> QLabel:
        if self._hint_window is None:
            label = QLabel(None)
            label.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.Tool
                | Qt.WindowType.WindowStaysOnTopHint
            )
            label.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            label.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            label.setStyleSheet(
                "QLabel { background: rgba(18, 20, 28, 238); color: #FFFFFF; "
                "border: 2px solid #7C9CFF; border-radius: 10px; "
                "padding: 10px 16px; font-size: 14px; font-weight: bold; }"
            )
            label.setWordWrap(False)
            self._hint_window = label
        return self._hint_window

    def _on_operation_hint(self, text: str, pos: QPoint) -> None:
        if not text:
            self._hide_hint()
            return
        label = self._ensure_hint_window()
        label.setText(text)
        label.adjustSize()
        rx, ry, rw, rh = self._virtual_rect()
        hx = min(max(rx + 4, pos.x() + 18), max(rx + 4, rx + rw - label.width() - 4))
        hy = min(max(ry + 4, pos.y() + 18), max(ry + 4, ry + rh - label.height() - 4))
        label.move(hx, hy)
        label.show()
        label.raise_()

    def _hide_hint(self) -> None:
        if self._hint_window is not None:
            self._hint_window.hide()

    # -- 对外操作（右键菜单 / 控制器） --------------------------------------

    def sync_categories(self, categories: list) -> None:
        """分类增删改 / 重命名 / 显隐变化后的同步（不动分类数据本身）。"""
        if self._stopped:
            return
        self._categories = list(categories)
        self.config.sync_categories(self._categories, self._available_rect())
        self._schedule_save()
        self.apply_layout()

    def _visible_icon_count(self) -> int:
        """当前可见图标数（分类仍存在且未隐藏的槽位）。"""
        category_ids = {
            str(getattr(c, "id", "")) for c in self._categories if getattr(c, "id", None)
        }
        return sum(
            1 for slot in self.config.slots
            if getattr(slot, "cat_id", None) in category_ids
            and not bool(getattr(slot, "hidden", False))
        )

    def hide_icon(self, cat_id: str) -> None:
        """隐藏图标：只置 hidden，槽位 / 坐标保留，其他图标不移动。

        防御：仅剩 1 个可见图标时拒绝隐藏——否则桌面无任何图标可右键，
        用户会失去"恢复被隐藏图标"的唯一入口。
        """
        if self._visible_icon_count() <= 1:
            logger.warning("拒绝隐藏最后一个可见图标 %s（需保留恢复入口）", cat_id)
            return
        self.config.set_hidden(cat_id, True)
        self._schedule_save()
        self.apply_layout()

    def restore_icon(self, cat_id: str) -> None:
        """恢复图标：回到原槽位 / 原坐标，不补位、不动其他图标。"""
        self.config.set_hidden(cat_id, False)
        self._schedule_save()
        self.apply_layout()

    def set_mode(self, mode: str) -> None:
        """切换整组布局；切换后清除单图标偏移与个性化尺寸，重新按布局陈列。

        ``reset_icon_appearance()``：三种内置布局（横向长条 / 竖向长条 / 圆环）
        之间切换时，单图标尺寸与边框尺寸一律恢复默认，保证整组一致。
        """
        mode = str(mode or MODE_FREE).strip().casefold()
        if mode not in MODES:
            return
        before = str(self.config.mode or "")
        if mode == MODE_FREE:
            self.config.ensure_free_coords(self._available_rect())
        self.config.mode = mode
        if mode == MODE_RING:
            if before != MODE_RING:
                # 从别的布局切回圆环：中心恢复默认（用户手动拖空的空位只留在当次圆环里）
                self.config.ring_center.manual_empty = False
            self.config.ensure_ring_center(self._categories)
        # 切布局后整环大小也回到默认（2/3）：不同布局之间尺寸口径保持一致
        self.config.ring_scale = RING_DEFAULT_SCALE
        self.config.reset_icon_appearance()
        self.config.clear_offsets()
        self._schedule_save()
        self.apply_layout()
        self.mode_changed.emit(mode)

    def set_layout_locked(self, locked: bool) -> None:
        self.config.set_layout_locked(bool(locked))
        self._schedule_save()
        self.apply_layout()

    def set_background(self, style: str | None = None, color: str | None = None,
                       opacity: int | None = None) -> None:
        """背景样式 / 颜色 / 透明度：写配置后原地重绘全部图标窗口。

        旧实现在这里销毁并重建全部窗口来"强制刷新"——那是在绕开"嵌入的半透明
        窗口 Qt 不 exposed、repaint 空转"这个根因；现在窗口自带 exposed 自愈
        （painting.py），原地刷新即可，不再有重建闪烁。
        """
        self.config.set_background(style, color, opacity)
        self._schedule_save()
        self.apply_layout()

    def set_icon_background(self, cat_id: str, payload) -> None:
        """右键浮窗里的背景设置：默认只改这一个图标；勾选「应用至全局」则全部分类一起变。"""
        if not cat_id or not isinstance(payload, dict):
            return
        style, color, opacity = payload.get("style"), payload.get("color"), payload.get("opacity")
        if payload.get("apply_all"):
            self.config.apply_background_to_all(style, color, opacity)
            only = None
        else:
            self.config.set_icon_background(cat_id, style, color, opacity)
            only = cat_id
        self._schedule_save()
        # 背景不影响几何：原地重绘即可，不必重排
        if self._ring_window is not None:
            self._ring_window.set_backgrounds(self._icon_backgrounds())
            return
        for cid, window in self.windows.items():
            if only is None or cid == only:
                window.set_background(*self.config.icon_background(cid))

    def set_icon_label_color(self, cat_id: str, payload) -> None:
        """图标下方文字颜色：``color=None`` 恢复自动；``apply_all`` 全部一起改。"""
        if not isinstance(payload, dict):
            return
        color = payload.get("color")
        apply_all = bool(payload.get("apply_all"))
        if not cat_id and not apply_all:
            return
        self.config.set_icon_label_color(cat_id, color, apply_all=apply_all)
        self._schedule_save()
        if self._ring_window is not None:
            self._ring_window.set_label_colors(self._icon_label_colors())
            return
        targets = self.windows.items() if apply_all else [(cat_id, self.windows.get(cat_id))]
        for cid, window in targets:
            if window is not None:
                window.set_label_color(self.config.icon_label_color(str(cid)))

    def _icon_border_colors(self) -> dict[str, str]:
        """每个分类的自定义边框颜色；没设过的不在字典里（= 自动）。"""
        result: dict[str, str] = {}
        for slot in self.config.slots:
            cat_id = str(slot.cat_id or "")
            if not cat_id:
                continue
            value = self.config.icon_border_color(cat_id)
            if value:
                result[cat_id] = value
        return result

    def set_icon_border_color(self, cat_id: str, payload) -> None:
        """边框描边颜色：``color=None`` 恢复自动；``apply_all`` 全部一起改。"""
        if not isinstance(payload, dict):
            return
        color = payload.get("color")
        apply_all = bool(payload.get("apply_all"))
        if not cat_id and not apply_all:
            return
        self.config.set_icon_border_color(cat_id, color, apply_all=apply_all)
        self._schedule_save()
        if self._ring_window is not None:
            self._ring_window.set_border_colors(self._icon_border_colors())
            return
        targets = self.windows.items() if apply_all else [(cat_id, self.windows.get(cat_id))]
        for cid, window in targets:
            if window is not None:
                window.set_border_color(self.config.icon_border_color(str(cid)))

    def set_icon_label_opacity(self, cat_id: str, payload) -> None:
        """图标下方文字不透明度（0–100，只作用文字）。"""
        if not isinstance(payload, dict):
            return
        value = payload.get("opacity")
        apply_all = bool(payload.get("apply_all"))
        if not cat_id and not apply_all:
            return
        self.config.set_icon_label_opacity(cat_id, value, apply_all=apply_all)
        self._schedule_save()
        # 圆环不常显文字（悬停才出名字），只落配置，不必重绘
        if self._ring_window is not None:
            return
        targets = self.windows.items() if apply_all else [(cat_id, self.windows.get(cat_id))]
        for cid, window in targets:
            if window is not None:
                window.set_label_opacity(self.config.icon_label_opacity(str(cid)))

    def set_icon_label_side(self, cat_id: str, payload) -> None:
        """文字显示位置（上 / 下横排，左 / 右竖排）。

        位置决定外框哪条边多出一条文字行 / 文字列，所以这里要按"改了一个图标
        的外框尺寸"来处理：只改这一个时其余图标钉在原地，``apply_all`` 才整组重排。
        **换方向时图片本身必须原地不动**：外框变大 / 变小后按图标中心回补，否则
        上下切成左右，图片会跟着外框往一侧挪半个文字带。
        """
        if not isinstance(payload, dict):
            return
        side = str(payload.get("side") or "bottom")
        apply_all = bool(payload.get("apply_all"))
        if not cat_id and not apply_all:
            return
        if apply_all:
            def mutate_all() -> None:
                for slot in self.config.slots:
                    target = str(getattr(slot, "cat_id", "") or "")
                    if not target:
                        continue
                    self.config.set_icon_label_side(target, side)

            # 同样不清 offset：条状布局里偏移就是用户摆的位置，清了会按槽位重新排队
            self._resize_keeping_icon_centers(mutate_all)
            return
        if self.config.slot_for(cat_id) is None:
            return
        self._resize_preview.pop(cat_id, None)
        self._resize_keeping_icon_centers(
            lambda: self.config.set_icon_label_side(cat_id, side)
        )

    def _placement_centers(self) -> dict[str, tuple[float, float]]:
        """当前每个图标的外框中心（图片就居中在外框里，等于图片中心）。"""
        return {
            str(cid): (placed.x + placed.w / 2.0, placed.y + placed.h / 2.0)
            for cid, placed in self._placements.items()
        }

    def _resize_keeping_icon_centers(self, mutate) -> None:
        """改外框尺寸（换文字方向等），但让图片本身停在原地，且**只重排一次**。

        先把新尺寸算出来（``LayoutEngine.compute`` 是纯函数，不动窗口），按"旧中心
        减新半宽 / 半高"写好目标坐标，最后才 ``apply_layout``。绝不能先重排一次再
        回补——那一下会把中间状态画到屏幕上，用户看到的就是"图标抖一下又弹回去"。

        自由布局写绝对坐标 x/y；横条 / 竖条先算基准位、再写每个图标相对基准位的
        偏移（其余图标钉在原地，邻居不跟着跑）。
        """
        centers = self._placement_centers()
        before = {cid: (p.x, p.y) for cid, p in self._placements.items()}
        mutate()
        free = self.config.mode == MODE_FREE
        try:
            if free:
                # 只要宽高，位置随后按中心覆盖；compute 不改窗口，量尺寸没有副作用
                measured = LayoutEngine.compute(
                    self.config, self._categories, self._screens(), self._stable_bands()
                )
            else:
                measured = LayoutEngine.compute_base(
                    self.config, self._categories, self._screens(), self._stable_bands()
                )
        except Exception as exc:  # noqa: BLE001
            logger.debug("按图片中心回补位置失败: %s", exc)
            measured = []
        for placed in measured:
            slot = self.config.slot_for(placed.cat_id)
            if slot is None:
                continue
            if placed.cat_id in centers:
                cx, cy = centers[placed.cat_id]
                target = (int(round(cx - placed.w / 2.0)),
                          int(round(cy - placed.h / 2.0)))
            elif placed.cat_id in before:
                target = before[placed.cat_id]
            else:
                continue
            if free:
                slot.x, slot.y = target
                slot.has_pos = True
            else:
                dx, dy = target[0] - placed.x, target[1] - placed.y
                slot.offset_x, slot.offset_y = dx, dy
                slot.has_offset = bool(dx or dy)
        self._schedule_save()
        self.apply_layout()

    def set_icon_borderless(self, cat_id: str, payload) -> None:
        """无边框模式开关（只隐藏边框描边，背景照常）。"""
        if not isinstance(payload, dict):
            return
        borderless = bool(payload.get("borderless"))
        apply_all = bool(payload.get("apply_all"))
        if not cat_id and not apply_all:
            return
        self.config.set_icon_borderless(cat_id, borderless, apply_all=apply_all)
        self._schedule_save()
        if self._ring_window is not None:
            self._ring_window.set_borderless(self._icon_borderless())
            return
        targets = self.windows.items() if apply_all else [(cat_id, self.windows.get(cat_id))]
        for cid, window in targets:
            if window is not None:
                window.set_borderless(self.config.icon_borderless(str(cid)))

    def set_icon_opacity(self, cat_id: str, payload) -> None:
        """图标本身的不透明度（0–100，只作用图标图片，与背景透明度无关）。"""
        if not isinstance(payload, dict):
            return
        value = payload.get("opacity")
        apply_all = bool(payload.get("apply_all"))
        if not cat_id and not apply_all:
            return
        self.config.set_icon_opacity(cat_id, value, apply_all=apply_all)
        self._schedule_save()
        if self._ring_window is not None:
            self._ring_window.set_icon_opacities(self._icon_opacities())
            return
        targets = self.windows.items() if apply_all else [(cat_id, self.windows.get(cat_id))]
        for cid, window in targets:
            if window is not None:
                window.set_icon_opacity(self.config.icon_opacity(str(cid)))

    def set_icon_metrics(self, cat_id: str, payload) -> None:
        """图标大小 / 文字大小（右键浮窗）。

        两者都只改内容、不改外框：边框尺寸只由"鼠标拖边框缩放"决定，所以这里
        不重算任何几何，原地把内容参数下发给窗口即可（超出边框的部分绘制时裁掉）。
        ``apply_all`` 时全部分类的图标一起改（"应用至全局"要覆盖这两项）。
        """
        # 锁定布局只禁止拖动 / 缩放；大小、字号是明确的设置操作，照常生效
        if not isinstance(payload, dict):
            return
        apply_all = bool(payload.get("apply_all"))
        if not cat_id and not apply_all:
            return
        if payload.get("reset"):
            self.config.set_icon_metrics(cat_id, content_px="", font_px="", apply_all=apply_all)
        else:
            content, font = payload.get("icon_px"), payload.get("font_px")
            if content is None and font is None:
                return
            # 只改传进来的那一项：改字号不能顺手把"图标大小"重置掉
            changes: dict[str, Any] = {}
            if content is not None:
                changes["content_px"] = int(content)
            if font is not None:
                changes["font_px"] = int(font)
            self.config.set_icon_metrics(cat_id, apply_all=apply_all, **changes)
        self._schedule_save()
        if self.config.mode == MODE_RING:
            # 圆环的内容参数随 PlacedIcon 交给宿主窗口，必须重排一遍
            self.apply_layout()
            return
        if apply_all:
            # 「应用至全局」只把内容参数推给每个窗口，绝不重排：一旦重排，摆好的
            # 图标位置会按基准位置重算，图标一变大就被"挪位"（用户实测反馈）。
            for slot in list(self.config.slots):
                cat = str(getattr(slot, "cat_id", "") or "")
                if cat:
                    self._sync_icon_metrics(cat)
            return
        self._sync_icon_metrics(cat_id)

    def _sync_icon_metrics(self, cat_id: str) -> None:
        """把配置里的"图标大小 / 文字大小"同步到已落位的窗口（窄范围刷新）。"""
        placed = self._placements.get(cat_id)
        slot = self.config.slot_for(cat_id)
        window = self.windows.get(cat_id)
        if placed is None or slot is None:
            return
        content = slot_content(slot, self.config.icon_px)
        placed = replace(placed, content_px=content, font_px=slot_font(slot))
        self._placements[cat_id] = placed
        if window is not None:
            window.set_personal(placed.size_px, placed.rotation, placed.h_px,
                                placed.pad_px, placed.font_px, placed.content_px)

    def force_repaint(self) -> None:
        """把图标层所有窗口强制重绘并通知桌面立即更新像素。"""
        for window in self._guard_windows():
            try:
                window.repaint()
                hwnd = int(window.winId() or 0)
            except Exception:  # noqa: BLE001
                continue
            if hwnd and self._embedded:
                DesktopHost.refresh_window(hwnd)

    def set_ring_center(self, cat_id: str | None) -> None:
        """设置圆环中心分类（None = 不放）。"""
        self.config.set_ring_center(cat_id)
        self._schedule_save()
        self.apply_layout()

    def icon_center(self, cat_id: str) -> QPoint:
        """图标全局逻辑中心（controller 用作面板锚点）。"""
        placement = self._placements.get(cat_id)
        if placement is None:
            return QPoint(0, 0)
        return QPoint(placement.x + placement.w // 2, placement.y + placement.h // 2)

    def icon_count(self) -> int:
        """当前落位的图标数（圆环模式只有一个宿主窗口，不能用窗口数代替）。"""
        return len(self._placements)

    # -- 信号槽 -------------------------------------------------------------

    def _on_icon_pressed(self, cat_id: str) -> None:
        self.icon_pressed.emit(cat_id)

    def _on_icon_clicked(self, cat_id: str) -> None:
        self.icon_clicked.emit(cat_id)

    def _on_drag_finished(self, cat_id: str, x: int, y: int) -> None:
        """拖动落点写回：旧版 free 存绝对坐标，整组布局存相对基准位置的偏移。"""
        if self._stopped or bool(self.config.layout_locked):
            return
        # 圆环走 _on_ring_drop 的换位语义，绝不写偏移（偏移会让扇形飞出窗口）。
        if self.config.mode == MODE_RING:
            return
        slot = self.config.slot_for(cat_id)
        if slot is None:
            return
        window = self.windows.get(cat_id)
        w, h = (window.width(), window.height()) if window is not None else icon_size(self.config.icon_px)
        gx, gy = clamp_point(int(x), int(y), w, h, self._virtual_rect())
        if self.config.mode == MODE_FREE:
            slot.x, slot.y = gx, gy
            slot.has_pos = True
        else:
            base = self._base_placements.get(cat_id)
            if base is None:
                return
            slot.offset_x, slot.offset_y = gx - base.x, gy - base.y
            slot.has_offset = True
        self._schedule_save()
        self.apply_layout()

    def _visible_popups(self) -> list[QMenu]:
        """当前可见的全部菜单（含子菜单；子菜单是独立顶层 QMenu）。"""
        found: list[QMenu] = []
        try:
            for widget in QApplication.topLevelWidgets():
                if isinstance(widget, QMenu) and widget.isVisible():
                    found.append(widget)
        except Exception:  # noqa: BLE001
            pass
        return found

    def _pin_popups_top(self) -> None:
        """菜单可见期间反复把菜单窗钉到 HWND_TOPMOST，防止被桌面外壳压下去。

        桌面外壳（DefView / SysListView32）会被系统反复提到最上面，只提一次
        很快又会被盖住，所以必须持续重复提升——这是"菜单看得见、鼠标划过不
        高亮、子菜单不弹出"的直接解药。
        """
        for menu in self._visible_popups():
            try:
                hwnd = int(menu.winId() or 0)
            except Exception:  # noqa: BLE001
                hwnd = 0
            if hwnd:
                DesktopHost.raise_topmost(hwnd)

    def _on_context_menu(self, cat_id: str, pos: QPoint) -> None:
        """右键设置浮窗：平铺按钮，一击生效。

        历史包袱：以前用 QMenu，但菜单落在桌面分层表面里只会第一次正常绘制，
        之后是残影（看到的位置和真实窗口错开），点下去落在桌面上直接把菜单
        关掉 —— 用户感知就是"锁定/背景/布局点了没反应"。这里改成有焦点的
        普通置顶窗口（和分类面板同一套做法），彻底绕开分层合成。
        """
        try:
            logger.info("右键设置已打开: %s @ (%d,%d)", cat_id, pos.x(), pos.y())
            self._close_settings()
            cat_label = next(
                (
                    ContextMenuBuilder._label(c)
                    for c in self._categories
                    if ContextMenuBuilder._cat_id(c) == cat_id
                ),
                "",
            )
            widget = IconQuickSettings(
                cat_id, cat_label, self.config, self._categories, self._dispatch_menu
            )
            widget.closed.connect(self._on_settings_closed)
            widget.pause_dismiss = self._set_settings_dismiss_paused
            self._settings = widget
            self._guard_timer.stop()
            # 右键往往就点在边框缩放带上，浮窗一开窗口收不到 leaveEvent，
            # 那圈"可缩放高亮"会一直挂着（无边框模式下看着像边框没隐藏干净）。
            self._clear_icon_hover()
            anchor = self._icon_anchor_rect(cat_id)
            logger.info(
                "右键设置已打开: %s @ (%d,%d) 锚点=(%d,%d,%dx%d)",
                cat_id, pos.x(), pos.y(),
                anchor.x(), anchor.y(), anchor.width(), anchor.height(),
            )
            widget.popup_near(anchor, pos, self._icon_rects())
            self._start_settings_dismiss(widget)
        except Exception as exc:  # noqa: BLE001
            logger.warning("右键设置失败 cat=%s: %s", cat_id, exc)
            self._ensure_guard()

    def _clear_icon_hover(self) -> None:
        """清掉图标上的"可缩放高亮"状态（弹设置浮窗前调用）。"""
        for window in self.windows.values():
            try:
                window.clear_hover()
            except Exception:  # noqa: BLE001 - 窗口正在销毁
                continue
        ring = self._ring_window
        if ring is not None and hasattr(ring, "clear_hover"):
            try:
                ring.clear_hover()
            except Exception:  # noqa: BLE001 - 几何未就绪
                pass

    def open_settings_for(self, cat_id: str, pos: QPoint | None = None) -> bool:
        """不走右键，直接打开某个分类图标的设置浮窗（托盘「设置 ▸ 显示分类图标」用）。

        复用右键那条通路（``_on_context_menu``）：同一个浮窗、同一套锚点避让、
        同一套"点外面就关"的失焦关闭，托盘入口和桌面右键看到的是同一个东西。
        找不到这个图标（分类刚被删 / 层还没起）时返回 False，交回调用方兜底。
        """
        cat_id = str(cat_id or "")
        if not cat_id:
            return False
        known = {ContextMenuBuilder._cat_id(c) for c in self._categories}
        if cat_id not in known and cat_id not in self.windows:
            logger.info("托盘设置：未找到分类图标 %s", cat_id)
            return False
        if pos is None or pos.isNull():
            anchor = self._icon_anchor_rect(cat_id)
            pos = anchor.center() if not anchor.isNull() else QCursor.pos()
        self._on_context_menu(cat_id, pos)
        return True

    def _icon_anchor_rect(self, cat_id: str) -> QRect:
        """被右键那个图标在屏幕上的矩形，让设置浮窗避开它。"""
        window = self.windows.get(cat_id)
        if window is not None:
            rect = window.anchor_global_rect()
            if not rect.isNull():
                return rect
        ring = self._ring_window
        if ring is not None and hasattr(ring, "anchor_global_rect"):
            rect = ring.anchor_global_rect(cat_id)
            if not rect.isNull():
                return rect
        return QRect()

    def _icon_rects(self) -> list[QRect]:
        """全部图标在屏幕上的矩形：浮窗挑位置时据此少挡图标。"""
        rects: list[QRect] = []
        for window in self.windows.values():
            try:
                rect = window.anchor_global_rect()
            except Exception:  # noqa: BLE001 - 窗口正在销毁
                continue
            if not rect.isNull():
                rects.append(rect)
        ring = self._ring_window
        if ring is not None and hasattr(ring, "anchor_global_rects"):
            try:
                rects.extend(ring.anchor_global_rects())
            except Exception:  # noqa: BLE001 - 几何未就绪
                pass
        return rects

    def _start_settings_dismiss(self, widget) -> None:
        """和桌面右键菜单一样：点到浮窗以外的任何地方就关闭（见 MenuDismissWatcher）。"""
        if self._dismiss_watcher is not None:
            self._dismiss_watcher.stop()
        watcher = MenuDismissWatcher(lambda target=widget: [target], parent=self)
        watcher.dismissed.connect(self._close_settings)
        self._dismiss_watcher = watcher
        watcher.start()

    def _set_settings_dismiss_paused(self, paused: bool) -> None:
        """浮窗打开了系统文件选择框等"非 Qt 窗口"时暂停判定，关掉后继续。"""
        watcher = self._dismiss_watcher
        if watcher is None:
            return
        if paused:
            watcher.stop()
        elif self._settings is not None:
            watcher.start()

    def _on_settings_closed(self) -> None:
        self._settings = None
        if self._dismiss_watcher is not None:
            self._dismiss_watcher.stop()
            self._dismiss_watcher = None
        self._ensure_guard()

    def _close_settings(self) -> None:
        widget = getattr(self, "_settings", None)
        if widget is None:
            return
        self._settings = None
        try:
            widget.close()
            widget.deleteLater()
        except Exception:  # noqa: BLE001
            pass

    def _dispatch_menu(self, action: str, value) -> None:
        logger.info("菜单动作: %s %r", action, value)
        if action == ContextMenuBuilder.ACTION_SET_MODE:
            self.set_mode(str(value))
        elif action == ContextMenuBuilder.ACTION_SET_LOCKED:
            self.set_layout_locked(bool(value))
        elif action == ContextMenuBuilder.ACTION_SET_BACKGROUND:
            if isinstance(value, dict):
                self.set_background(
                    value.get("style"), value.get("color"), value.get("opacity")
                )
        elif action == ContextMenuBuilder.ACTION_SET_ICON_BACKGROUND:
            if isinstance(value, dict):
                self.set_icon_background(str(value.get("cat_id") or ""), value)
        elif action == ContextMenuBuilder.ACTION_SET_ICON_METRICS:
            if isinstance(value, dict):
                self.set_icon_metrics(str(value.get("cat_id") or ""), value)
        elif action == ContextMenuBuilder.ACTION_SET_ICON_LABEL_COLOR:
            if isinstance(value, dict):
                self.set_icon_label_color(str(value.get("cat_id") or ""), value)
        elif action == ContextMenuBuilder.ACTION_SET_ICON_LABEL_OPACITY:
            if isinstance(value, dict):
                self.set_icon_label_opacity(str(value.get("cat_id") or ""), value)
        elif action == ContextMenuBuilder.ACTION_SET_ICON_LABEL_SIDE:
            if isinstance(value, dict):
                self.set_icon_label_side(str(value.get("cat_id") or ""), value)
        elif action == ContextMenuBuilder.ACTION_SET_ICON_BORDER_COLOR:
            if isinstance(value, dict):
                self.set_icon_border_color(str(value.get("cat_id") or ""), value)
        elif action == ContextMenuBuilder.ACTION_SET_ICON_BORDERLESS:
            if isinstance(value, dict):
                self.set_icon_borderless(str(value.get("cat_id") or ""), value)
        elif action == ContextMenuBuilder.ACTION_SET_ICON_FRAME:
            if isinstance(value, dict):
                self.set_icon_frame(str(value.get("cat_id") or ""), value)
        elif action == ContextMenuBuilder.ACTION_RESET_ICON_BORDER:
            if isinstance(value, dict):
                self.reset_icon_border(
                    str(value.get("cat_id") or ""), bool(value.get("apply_all"))
                )
        elif action == ContextMenuBuilder.ACTION_RESET_ICON_FRAME:
            if isinstance(value, dict):
                self.reset_icon_frame(
                    str(value.get("cat_id") or ""), bool(value.get("apply_all"))
                )
        elif action == ContextMenuBuilder.ACTION_SET_ICON_OPACITY:
            if isinstance(value, dict):
                self.set_icon_opacity(str(value.get("cat_id") or ""), value)
        elif action == ContextMenuBuilder.ACTION_SET_ICON_IMAGE:
            if isinstance(value, dict) and value.get("path"):
                self.icon_image_edit_requested.emit(str(value.get("cat_id") or ""), str(value["path"]))
        elif action == ContextMenuBuilder.ACTION_SET_ICON_PRESET:
            if isinstance(value, dict) and value.get("path"):
                self.icon_preset_requested.emit(str(value.get("cat_id") or ""), str(value["path"]))
        elif action == ContextMenuBuilder.ACTION_RESET_ICON_IMAGE:
            if isinstance(value, dict):
                self.icon_image_reset_requested.emit(str(value.get("cat_id") or ""))
        elif action == ContextMenuBuilder.ACTION_RENAME:
            if isinstance(value, dict) and value.get("label"):
                self.category_rename_requested.emit(
                    str(value.get("cat_id") or ""), str(value.get("label") or "")
                )
        elif action == ContextMenuBuilder.ACTION_DELETE:
            # 删除 = 摘掉这个图标与边框（分类登记），不删文件夹、也不是隐藏
            self.category_delete_requested.emit(str(value or ""))
        elif action == ContextMenuBuilder.ACTION_ADD_CATEGORY:
            if isinstance(value, dict) and value.get("path"):
                if self.config.ring_capacity_full():
                    logger.warning("圆环图标栏已满，忽略新增图标请求: %s", value.get("path"))
                    return
                self.category_add_requested.emit(str(value.get("path") or ""))
        elif action == ContextMenuBuilder.ACTION_HIDE:
            self.hide_icon(str(value))
        elif action == ContextMenuBuilder.ACTION_RESTORE:
            self.restore_icon(str(value))

    # -- 持久化 -------------------------------------------------------------

    def _schedule_save(self) -> None:
        self._save_timer.start()

    def _do_save(self) -> None:
        # 配置损坏回退默认时绝不覆盖原文件（PRD §5.5 / R10）
        if not getattr(self.config, "load_ok", True):
            logger.warning("桌面图标层配置损坏，本次会话不写回原文件: %s",
                           self.config.config_path)
            return
        try:
            self.config.save()
        except Exception as exc:  # noqa: BLE001
            logger.warning("桌面图标层配置保存失败: %s", exc)
