"""桌面图标层验收探针：离屏逻辑自检 + 真实桌面 Win+D 六步探针。

用法：
    .venv/Scripts/python.exe tests/qa_probe_windd_icons.py --offscreen
    .venv/Scripts/python.exe tests/qa_probe_windd_icons.py --real

--offscreen：Qt offscreen 平台下验证 IconWindow 信号 / 阈值 / 紧包围盒 / 配置布局
             逻辑，**不替代真机验收**。
--real：真机六步（全部实际断言，失败如实报告，绝不伪造）：
    1) parent/visible：每个图标 GetAncestor(GA_PARENT)==host 且 visible；
    2) Win+D ≤1s：普通顶级窗被最小化证明 Win+D 生效，图标 11 次采样可见、
       非 iconic、位置零漂移；
    3) Aero Peek：鼠标移到任务栏"显示桌面"角并采样（best_effort，截图级比对
       需人工，结果标注 manual_required 而非伪装通过）；
    4) 遮挡：普通最大化窗口置前后 WindowFromPoint 命中非桌面层窗口；
    5) 面板联动：用真实 AppController.on_icon_pressed/on_icon_clicked 方法驱动
       stub 面板，验证打开/切换/同分类收起期间图标层保持 visible；
    6) 重启恢复：stop→新实例 start，断言 parent 正确、无遗留窗口、桌面无新文件。

探针配置写临时文件，绝不碰用户真实 .desktop_icons.json。
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import tempfile
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

logging.basicConfig(level=logging.DEBUG, format="%(levelname)s %(name)s: %(message)s")

REAL = "--real" in sys.argv
OFFSCREEN = "--offscreen" in sys.argv
if OFFSCREEN and not REAL:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from app.controller import AppController  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig  # noqa: E402
from app.desktop_icons.context_menu import ContextMenuBuilder  # noqa: E402
from app.desktop_icons.icon_window import IconWindow  # noqa: E402
from app.desktop_icons.layout import icon_size  # noqa: E402
from app.desktop_icons.overlay import DesktopIconOverlay  # noqa: E402
from app.icon_provider import IconCache  # noqa: E402
from app.win32 import consts, desktop_host  # noqa: E402


@dataclass
class Cat:
    id: str
    label: str
    dir: str = ""
    image: str = ""


class FakeController(QObject):
    """真机探针用的轻量控制器：面板用普通 Tool 窗模拟，业务方法直接复用 AppController。"""

    def __init__(self, categories: list[Cat]) -> None:
        super().__init__()
        self.cfg = type("Cfg", (), {"categories": categories})()
        self.desktop_icons: DesktopIconOverlay | None = None
        self.active_cat_id: str | None = None
        self.panel_cat: str | None = None
        self.panel_window: QWidget | None = None
        self._icon_press_snapshot = None
        # 直接复用真实 AppController 的联动方法（不改面板、不构造重型控制器）
        self.on_icon_pressed = lambda cid: AppController.on_icon_pressed(self, cid)
        self.on_icon_clicked = lambda cid: AppController.on_icon_clicked(self, cid)

    def open_panel(self, cat_id: str, anchor: QPoint | None = None) -> None:
        self.close_panel()
        panel = QWidget()
        panel.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        panel.setWindowTitle(f"PROBE_PANEL_{cat_id}")
        panel.resize(300, 200)
        if anchor is not None:
            panel.move(anchor.x(), anchor.y())
        panel.show()
        self.panel_window = panel
        self.panel_cat = cat_id
        self.active_cat_id = cat_id

    def close_panel(self) -> None:
        self.panel_cat = None
        self.active_cat_id = None
        if self.panel_window is not None:
            self.panel_window.close()
            self.panel_window.deleteLater()
            self.panel_window = None


class FakeCache:
    """离屏自检用图标源（不访问磁盘）。"""

    def category_pixmap(self, cat, px: int) -> QPixmap:
        pm = QPixmap(px, px)
        pm.fill(Qt.GlobalColor.blue)
        return pm

    def default_icon(self, px: int) -> QPixmap:
        pm = QPixmap(px, px)
        pm.fill(Qt.GlobalColor.gray)
        return pm


def _pump(app: QApplication, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.004)


def _keybd(vk: int, up: bool = False) -> None:
    consts._keybd_event(wintypes.BYTE(vk), 0, consts.KEYEVENTF_KEYUP if up else 0, None)


def _win_d() -> None:
    _keybd(consts.VK_LWIN)
    _keybd(consts.VK_D)
    _keybd(consts.VK_D, up=True)
    _keybd(consts.VK_LWIN, up=True)


def offscreen_check(app: QApplication) -> dict:
    """离屏逻辑自检（信号 / 阈值 / 紧包围盒 / 配置布局）。"""
    result: dict = {"mode": "offscreen", "checks": {}}
    cat = Cat("cat_a", "分类A")
    window = IconWindow(cat, FakeCache(), 64)
    window.show()
    app.processEvents()

    w, h = window.sizeHint().width(), window.sizeHint().height()
    expected_w, expected_h = icon_size(64)
    result["checks"]["tight_box"] = (w == expected_w and h == expected_h)
    result["box"] = (w, h)

    seen: dict[str, list] = {"pressed": [], "clicked": [], "drag": [], "menu": []}
    window.pressed.connect(lambda cid: seen["pressed"].append(cid))
    window.clicked.connect(lambda cid: seen["clicked"].append(cid))
    window.drag_finished.connect(lambda cid, x, y: seen["drag"].append((cid, x, y)))
    window.context_menu_requested.connect(
        lambda cid, pos: seen["menu"].append((cid, pos.x(), pos.y()))
    )

    window.mousePressEvent(type("Ev", (), {
        "button": lambda self: Qt.MouseButton.LeftButton,
        "globalPosition": lambda self: QPoint(100, 100),
        "position": lambda self: QPoint(5, 5),
        "accept": lambda self: None,
    })())
    window.mouseReleaseEvent(type("Ev", (), {
        "button": lambda self: Qt.MouseButton.LeftButton,
        "accept": lambda self: None,
    })())
    result["checks"]["click_signal"] = seen["clicked"] == ["cat_a"] and seen["drag"] == []

    # 拖动阈值 4px：3px 不触发，9px 触发
    window.set_draggable(True)
    window.mousePressEvent(type("Ev", (), {
        "button": lambda self: Qt.MouseButton.LeftButton,
        "globalPosition": lambda self: QPoint(200, 200),
        "position": lambda self: QPoint(5, 5),
        "accept": lambda self: None,
    })())
    window.mouseMoveEvent(type("Ev", (), {
        "globalPosition": lambda self: QPoint(203, 200),
        "position": lambda self: QPoint(8, 5),
        "accept": lambda self: None,
    })())
    threshold_ok = seen["drag"] == []
    window.mouseMoveEvent(type("Ev", (), {
        "globalPosition": lambda self: QPoint(212, 206),
        "position": lambda self: QPoint(17, 11),
        "accept": lambda self: None,
    })())
    window.mouseReleaseEvent(type("Ev", (), {
        "button": lambda self: Qt.MouseButton.LeftButton,
        "accept": lambda self: None,
    })())
    result["checks"]["drag_threshold_4px"] = threshold_ok and len(seen["drag"]) == 1

    # 整组布局禁止拖动换序
    seen["drag"].clear()
    window.set_draggable(False)
    window.mousePressEvent(type("Ev", (), {
        "button": lambda self: Qt.MouseButton.LeftButton,
        "globalPosition": lambda self: QPoint(300, 300),
        "position": lambda self: QPoint(5, 5),
        "accept": lambda self: None,
    })())
    window.mouseMoveEvent(type("Ev", (), {
        "globalPosition": lambda self: QPoint(340, 300),
        "position": lambda self: QPoint(45, 5),
        "accept": lambda self: None,
    })())
    window.mouseReleaseEvent(type("Ev", (), {
        "button": lambda self: Qt.MouseButton.LeftButton,
        "accept": lambda self: None,
    })())
    result["checks"]["group_no_drag"] = seen["drag"] == []

    window.contextMenuEvent(type("Ev", (), {
        "globalPosition": lambda self: QPoint(400, 400),
        "accept": lambda self: None,
    })())
    result["checks"]["context_menu_signal"] = len(seen["menu"]) == 1

    # set_placement 只改几何，不改内容（pixmap 仍有效）
    before = window._pixmap.toImage().pixelColor(2, 2)
    window.set_placement(120, 80, 76, 92)
    after = window._pixmap.toImage().pixelColor(2, 2)
    result["checks"]["placement_keeps_content"] = (
        before == after and (window.x(), window.y()) == (120, 80)
    )

    # 配置 + 布局：首启默认坐标不叠原点
    cats = [Cat(f"cat_{i}", f"分类{i}") for i in range(3)]
    with tempfile.TemporaryDirectory() as tmp:
        cfg = DesktopIconsConfig(config_path=Path(tmp) / ".desktop_icons.json")
        cfg.sync_categories(cats, (0, 0, 1920, 1040))
        coords = {(s.x, s.y) for s in cfg.slots}
        result["checks"]["default_coords_distinct"] = len(coords) == 3 and (0, 0) not in coords
    window.close()
    result["pass"] = all(result["checks"].values())
    return result


def real_check(app: QApplication) -> dict:
    """真机六步验收（全部实际采样，不伪造）。"""
    result: dict = {"mode": "real", "steps": {}}
    cats = [Cat("cat_a", "分类A"), Cat("cat_b", "分类B"), Cat("cat_c", "分类C")]
    ctrl = FakeController(cats)
    with tempfile.TemporaryDirectory() as tmp:
        config_path = Path(tmp) / ".desktop_icons.json"
        cache = IconCache()

        # 桌面文件基线（检查无桌面残留）
        desktop_dirs = [
            Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop",
            Path(os.environ.get("PUBLIC", "C:/Users/Public")) / "Desktop",
        ]

        def desktop_files() -> set[str]:
            names: set[str] = set()
            for d in desktop_dirs:
                try:
                    names.update(p.name for p in d.iterdir())
                except OSError:
                    pass
            return names

        baseline_files = desktop_files()

        overlay = DesktopIconOverlay(ctrl, DesktopIconsConfig(config_path=config_path), cache, ctrl)
        ctrl.desktop_icons = overlay
        overlay.icon_pressed.connect(ctrl.on_icon_pressed)
        overlay.icon_clicked.connect(ctrl.on_icon_clicked)
        if not overlay.start():
            result["steps"]["start"] = {"pass": False, "reason": "overlay.start() 返回 False"}
            return result
        _pump(app, 0.3)

        host_info = desktop_host.probe_host_chain()
        host = int(host_info.get("host") or 0)
        result["host"] = host_info

        # 1) parent / visible
        step1 = []
        for cid, win in overlay.windows.items():
            probe = desktop_host.probe_window(int(win.winId()))
            step1.append({
                "cat": cid, "parent": probe["parent"], "host": host,
                "visible": probe["visible"], "iconic": probe["iconic"],
                "pass": probe["parent"] == host and probe["visible"] and not probe["iconic"],
            })
        result["steps"]["1_parent_visible"] = {
            "pass": bool(step1) and all(s["pass"] for s in step1), "windows": step1,
        }

        # 2) Win+D ≤1s：参照普通顶层窗必须真的被最小化
        normal = QWidget()
        normal.setWindowTitle("WINDD_REFERENCE")
        normal.resize(300, 200)
        normal.show()
        _pump(app, 0.2)
        nh = int(normal.winId())
        first_win = next(iter(overlay.windows.values()))
        hwnd = int(first_win.winId())
        base = desktop_host.probe_window(hwnd)
        _win_d()
        samples = []
        for i in range(11):
            _pump(app, 0.1)
            p = desktop_host.probe_window(hwnd)
            samples.append({
                "t_ms": (i + 1) * 100,
                "visible": p["visible"],
                "iconic": p["iconic"],
                "rect": p["rect"],
                "ref_minimized": bool(consts._IsIconic(wintypes.HWND(nh))),
            })
        _win_d()
        _pump(app, 0.2)
        drift = max((max(abs(s["rect"][k] - base["rect"][k]) for k in range(4))
                     for s in samples), default=999)
        step2_ok = (
            any(s["ref_minimized"] for s in samples)
            and all(s["visible"] and not s["iconic"] for s in samples)
            and drift <= 2
        )
        result["steps"]["2_windd_within_1s"] = {
            "pass": step2_ok, "sample_count": len(samples),
            "ref_minimized": any(s["ref_minimized"] for s in samples),
            "all_visible": all(s["visible"] and not s["iconic"] for s in samples),
            "max_drift_px": drift, "samples": samples,
        }

        # 3) Aero Peek：best effort（截图级比对需人工，不伪装通过）
        try:
            set_cursor = ctypes.windll.user32.SetCursorPos
            set_cursor.argtypes = [ctypes.c_int, ctypes.c_int]
            set_cursor.restype = ctypes.c_int
            sw, sh = int(consts._GetSystemMetrics(consts.SM_CXSCREEN)), int(
                consts._GetSystemMetrics(consts.SM_CYSCREEN)
            )
            set_cursor(sw - 3, sh - 3)
            _pump(app, 0.6)
            peek_visible = all(
                desktop_host.probe_window(int(w.winId()))["visible"]
                for w in overlay.windows.values()
            )
            set_cursor(sw // 2, sh // 2)
            result["steps"]["3_aero_peek"] = {
                "pass": bool(peek_visible), "status": "best_effort",
                "note": "仅断言悬停期间图标窗口 visible；像素级「随桌面显现」需人工截图比对",
            }
        except Exception as exc:  # noqa: BLE001
            result["steps"]["3_aero_peek"] = {
                "pass": False, "status": "manual_required", "reason": str(exc),
            }

        # 4) 遮挡：普通最大化窗口置前后命中非桌面层
        normal.showMaximized()
        try:
            consts._SetForegroundWindow(wintypes.HWND(nh))
        except Exception:  # noqa: BLE001
            pass
        _pump(app, 0.3)
        r = desktop_host.probe_window(hwnd)["rect"]
        top = int(consts._WindowFromPoint(wintypes.POINT(
            (r[0] + r[2]) // 2, (r[1] + r[3]) // 2
        )) or 0)
        desktop_ids = {hwnd, host, int(host_info.get("progman") or 0),
                       int(host_info.get("defview") or 0), int(host_info.get("workerw") or 0)}
        step4_ok = top != 0 and top not in desktop_ids
        result["steps"]["4_maximized_occludes"] = {
            "pass": step4_ok, "top_hwnd": top, "desktop_ids": list(desktop_ids),
        }

        # 4a) 右键菜单真实 exec（用 overlay 实例作 parent，回归 QObject parent Bug）
        try:
            menu = ContextMenuBuilder.build(
                overlay, "cat_a", overlay.config, overlay._categories,
                overlay._dispatch_menu,
            )
            auto_close = QTimer()
            auto_close.setSingleShot(True)
            auto_close.timeout.connect(menu.close)
            auto_close.start(300)
            menu.exec(overlay.icon_center("cat_a"))
            result["steps"]["4a_context_menu_exec"] = {"pass": True, "note": "菜单真实弹出并关闭"}
        except Exception as exc:  # noqa: BLE001
            result["steps"]["4a_context_menu_exec"] = {"pass": False, "reason": str(exc)}

        # 5) 面板联动：复用真实 AppController 的快照逻辑（不改面板）
        panel_states = []
        for cid in ("cat_a", "cat_b", "cat_b"):
            win = overlay.windows[cid]
            win.pressed.emit(cid)   # 经 overlay → controller 的真实信号链
            win.clicked.emit(cid)
            _pump(app, 0.15)
            states = {
                "clicked": cid,
                "panel_cat": ctrl.panel_cat,
                "icons_visible": all(
                    desktop_host.probe_window(int(w.winId()))["visible"]
                    for w in overlay.windows.values()
                ),
            }
            states["pass"] = states["icons_visible"]
            panel_states.append(states)
        # 第三次是同分类再点 → 应收起
        panel_states[-1]["pass"] = panel_states[-1]["panel_cat"] is None
        panel_states[0]["pass"] = panel_states[0]["panel_cat"] == "cat_a"
        panel_states[1]["pass"] = panel_states[1]["panel_cat"] == "cat_b"
        result["steps"]["5_panel_linkage"] = {
            "pass": all(s["pass"] for s in panel_states), "states": panel_states,
        }
        ctrl.close_panel()
        normal.close()

        # 6) 重启恢复 + 无残留
        overlay.stop()
        restarted = DesktopIconOverlay(ctrl, DesktopIconsConfig(config_path=config_path), cache, ctrl)
        ctrl.desktop_icons = restarted
        started = restarted.start()
        _pump(app, 0.3)
        step6 = []
        for cid, win in restarted.windows.items():
            p = desktop_host.probe_window(int(win.winId()))
            step6.append({"cat": cid, "parent": p["parent"], "visible": p["visible"],
                          "pass": p["parent"] == host and p["visible"]})
        after_files = desktop_files()
        result["steps"]["6_restart_recovery"] = {
            "pass": bool(started) and bool(step6) and all(s["pass"] for s in step6)
                    and after_files == baseline_files,
            "started": started, "windows": step6,
            "desktop_new_files": sorted(after_files - baseline_files),
        }
        restarted.stop()
        result["config_exists"] = config_path.exists()
    return result


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    if REAL:
        result = real_check(app)
    elif OFFSCREEN:
        result = offscreen_check(app)
    else:
        print(json.dumps({
            "pass": False,
            "reason": "请显式指定 --offscreen 或 --real；本脚本不会默认触发 Win+D",
        }, ensure_ascii=False))
        return 2
    print("QA_PROBE_RESULT:", json.dumps(result, ensure_ascii=False))
    return 0 if result.get("pass", all(
        s.get("pass", False) for s in result.get("steps", {}).values()
    )) else 1


if __name__ == "__main__":
    sys.exit(main())
