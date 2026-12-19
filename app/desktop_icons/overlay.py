"""DesktopIconOverlay：桌面分类图标层管理器。

职责：窗口集合、布局应用、桌面层嵌入、分类同步、右键分发、生命周期与多屏适配。
不碰 PanelWindow / PanelGrid / panel_watch：面板联动只通过信号交给 controller。
"""

from __future__ import annotations

import logging
import math

from PySide6.QtCore import QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QLabel, QMenu

from app import paths
from app.desktop_icons import MODE_FREE, MODE_RING, MODES
from app.desktop_icons.config import DesktopIconsConfig
from app.desktop_icons.context_menu import ContextMenuBuilder
from app.desktop_icons.icon_window import IconWindow
from app.desktop_icons.menu_dismiss import MenuDismissWatcher
from app.desktop_icons.ring_window import RingWindow
from app.desktop_icons.layout import (
    PlacedIcon,
    as_rect,
    clamp_point,
    LayoutEngine,
    icon_size,
    virtual_desktop_rect,
)
from app.win32.desktop_host import DesktopHost

logger = logging.getLogger(__name__)

SAVE_DEBOUNCE_MS = 300
GEOMETRY_DEBOUNCE_MS = 200


class DesktopIconOverlay(QObject):
    """管理所有分类图标窗与桌面层嵌入（生命周期与布局唯一入口）。"""

    icon_pressed = Signal(str)
    icon_clicked = Signal(str)
    mode_changed = Signal(str)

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
        self._hint_window: QLabel | None = None
        self._dismiss_watcher: MenuDismissWatcher | None = None
        self._connected_screens: set[int] = set()
        # 应用级 screenAdded/screenRemoved 只连一次（屏幕对象另有 _connected_screens 去重）
        self._app_signals_connected = False

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DEBOUNCE_MS)
        self._save_timer.timeout.connect(self._do_save)

        self._geometry_timer = QTimer(self)
        self._geometry_timer.setSingleShot(True)
        self._geometry_timer.setInterval(GEOMETRY_DEBOUNCE_MS)
        self._geometry_timer.timeout.connect(self._apply_after_geometry)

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

    def _dpr_for(self, x: int, y: int) -> float:
        """取包含该点的屏幕 DPR（取不到用 1.0）。"""
        for screen in self._screens():
            try:
                r = as_rect(screen.geometry())
                if r[0] <= x < r[0] + r[2] and r[1] <= y < r[1] + r[3]:
                    return float(screen.devicePixelRatio())
            except Exception:  # noqa: BLE001
                continue
        return 1.0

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
        if self._dismiss_watcher is not None:
            self._dismiss_watcher.stop()
            self._dismiss_watcher = None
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

    # -- 布局与窗口 ---------------------------------------------------------

    def apply_layout(self) -> None:
        """按当前配置全量重排；空位参与站位但不绘制。"""
        if self._stopped:
            return
        try:
            base = LayoutEngine.compute_base(self.config, self._categories, self._screens())
            placements = LayoutEngine.compute(self.config, self._categories, self._screens())
            self._base_placements = {p.cat_id: p for p in base}
            self._placements = {p.cat_id: p for p in placements}
            if self.config.mode == MODE_RING:
                # 圆环必须单一窗口：扇形包围盒互相重叠，多个桌面子窗口会互相遮挡。
                for cat_id, window in list(self.windows.items()):
                    self._destroy_window(cat_id, window)
                self._place_ring(placements)
                return
            self._destroy_ring_window()
            needed = set(self._placements)
            for cat_id, window in list(self.windows.items()):
                if cat_id not in needed:
                    self._destroy_window(cat_id, window)
            for placement in placements:
                self._place_one(placement)
        except Exception as exc:  # noqa: BLE001
            logger.error("桌面图标层布局失败: %s", exc)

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
            window.operation_hint.connect(self._on_operation_hint)
            window.context_menu_requested.connect(self._on_context_menu)
            self._ring_window = window
        else:
            window.refresh_categories(self._categories, self.config.icon_px)
        window.set_styles(self._personal_styles())
        window.set_draggable(not bool(self.config.layout_locked))
        window.set_background(
            self.config.background_style,
            self.config.background_color,
            self.config.background_opacity,
        )
        window.set_placements(placements)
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
        else:
            window.set_use_qt_geometry(True)
            window.set_placements(placements)
        window.repaint()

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
            window.resize_finished.connect(self._on_resize_finished)
            window.rotate_finished.connect(self._on_rotate_finished)
            window.operation_hint.connect(self._on_operation_hint)
            window.context_menu_requested.connect(self._on_context_menu)
            window.set_move_callback(self._on_drag_preview)
            window.set_geometry_callback(self._on_resize_preview)
            self.windows[cat_id] = window
        else:
            # 分类重命名 / 换图标后复用同一窗口，只刷新内容，不移动槽位
            window.refresh_category(cat, self.icon_cache, self.config.icon_px)

        window.set_draggable(not bool(self.config.layout_locked))
        window.set_personal(placement.size_px, placement.rotation)
        window.set_background(
            self.config.background_style,
            self.config.background_color,
            self.config.background_opacity,
        )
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
        else:
            window.set_use_qt_geometry(True)
            window.set_placement(placement.x, placement.y, placement.w, placement.h)
        # Win32 几何变更后立刻同步重绘：嵌入子窗口的 update() 会被吞掉，
        # 缩放落盘后必须 repaint 才能让用户看到新尺寸。
        window.repaint()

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
        window.repaint()

    def _on_resize_preview(self, cat_id: str, x: int, y: int, w: int, h: int) -> None:
        """缩放过程中的实时几何预览（嵌入桌面时走 Win32）。"""
        window = self.windows.get(cat_id)
        if window is None:
            return
        rx, ry, rw, rh = self._virtual_rect()
        gx, gy = clamp_point(int(x), int(y), int(w), int(h), (rx, ry, rw, rh))
        if self._embedded and getattr(window, "_layer_entered", False):
            DesktopHost.place_child(
                int(window.winId()), self._host or 0,
                gx, gy, int(w), int(h), self._dpr_for(gx, gy),
            )
        else:
            window.setGeometry(QRect(gx, gy, int(w), int(h)))

    def _on_resize_finished(self, cat_id: str, px: int) -> None:
        """单图标缩放落盘；自由布局同步调整持久坐标，整组布局走尺寸覆盖。"""
        if self._stopped or bool(self.config.layout_locked):
            return
        self.config.set_icon_style(cat_id, size_px=int(px))
        self._schedule_save()
        self.apply_layout()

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

    def _on_ring_drop(self, cat_id: str, target: str | None, pos: QPoint) -> None:
        """圆环拖放：落在图标上就换位；中心图标落到别处自动变成扇形。"""
        if self._stopped or bool(self.config.layout_locked) or self.config.mode != MODE_RING:
            return
        if target == cat_id:
            target = None
        center = self.config.ring_center.cat_id
        if target is None:
            # 中心图标拖到空白处也要离开圆心（落到最近扇形），普通扇形拖空则取消。
            if center == cat_id:
                target = self._nearest_ring_sector(pos)
            if not target:
                return
        if not self.config.swap_categories(cat_id, target):
            return
        # 被拖的是中心 → 目标接管中心，被拖者落到目标的扇形位置（自动变扇形）。
        if center == cat_id:
            self.config.set_ring_center(target)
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
        """切换整组布局；切换后清除单图标偏移，重新按布局陈列。"""
        mode = str(mode or MODE_FREE).strip().casefold()
        if mode not in MODES:
            return
        if mode == MODE_FREE:
            self.config.ensure_free_coords(self._available_rect())
        self.config.mode = mode
        if mode == MODE_RING:
            self.config.ensure_ring_center(self._categories)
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
        self.config.set_background(style, color, opacity)
        self._schedule_save()
        self.apply_layout()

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

    def _on_context_menu(self, cat_id: str, pos: QPoint) -> None:
        """右键菜单：构建 → exec（强引用）→ 回调分发。

        图标窗嵌入 WorkerW 后不抢焦点，点桌面不会产生 Qt 失焦事件；用高频
        轮询兜底，菜单外按下即关闭（含子菜单矩形保护）。
        """
        watcher: MenuDismissWatcher | None = None
        try:
            menu = ContextMenuBuilder.build(
                self, cat_id, self.config, self._categories, self._dispatch_menu
            )
            self._menu = menu
            watcher = MenuDismissWatcher(lambda: [self._menu] if self._menu else [])
            watcher.dismissed.connect(menu.close)
            self._dismiss_watcher = watcher
            watcher.start()
            menu.exec(pos)
        except Exception as exc:  # noqa: BLE001
            logger.warning("右键菜单失败 cat=%s: %s", cat_id, exc)
        finally:
            if watcher is not None:
                watcher.stop()
                watcher.dismissed.disconnect()
            self._dismiss_watcher = None
            self._menu = None

    def _dispatch_menu(self, action: str, value) -> None:
        if action == ContextMenuBuilder.ACTION_SET_MODE:
            self.set_mode(str(value))
        elif action == ContextMenuBuilder.ACTION_SET_LOCKED:
            self.set_layout_locked(bool(value))
        elif action == ContextMenuBuilder.ACTION_SET_BACKGROUND:
            if isinstance(value, dict):
                self.set_background(
                    value.get("style"), value.get("color"), value.get("opacity")
                )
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
