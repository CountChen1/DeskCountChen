"""风险探针 v2：定位 SetParent 后 GetParent=0 的根因，并严格验证 Win+D。

相对 v1 的改进：
- 在 SetParent 之后、任何 Qt 事件处理之前立刻记录 GetParent/GetAncestor；
- 采样 IsIconic（IsWindowVisible 对最小化窗口仍返回 TRUE，不能单独作为判据）；
- 记录 Win+D 前后前台窗口与一个普通顶层窗的 IsIconic，证明 Win+D 真的生效；
- 遮挡判据改为「WindowFromPoint 命中不是图标/桌面宿主」，而不是必须等于自建窗口。
"""

from __future__ import annotations

import ctypes
import json
import sys
import time
from ctypes import wintypes

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
HWND = wintypes.HWND
BOOL = wintypes.BOOL
UINT = wintypes.UINT
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t
LONG_PTR = ctypes.c_ssize_t
DWORD = wintypes.DWORD
BYTE = wintypes.BYTE

for name, argtypes, restype in (
    ("FindWindowW", [wintypes.LPCWSTR, wintypes.LPCWSTR], HWND),
    ("FindWindowExW", [HWND, HWND, wintypes.LPCWSTR, wintypes.LPCWSTR], HWND),
    ("SendMessageTimeoutW", [HWND, UINT, WPARAM, LPARAM, UINT, UINT, ctypes.POINTER(LRESULT)], LRESULT),
    ("GetClassNameW", [HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
    ("SetParent", [HWND, HWND], HWND),
    ("SetWindowPos", [HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, UINT], BOOL),
    ("GetWindowLongPtrW", [HWND, ctypes.c_int], LONG_PTR),
    ("SetWindowLongPtrW", [HWND, ctypes.c_int, LONG_PTR], LONG_PTR),
    ("GetParent", [HWND], HWND),
    ("GetAncestor", [HWND, UINT], HWND),
    ("IsWindowVisible", [HWND], BOOL),
    ("IsIconic", [HWND], BOOL),
    ("GetWindowRect", [HWND, ctypes.POINTER(wintypes.RECT)], BOOL),
    ("ScreenToClient", [HWND, ctypes.POINTER(wintypes.POINT)], BOOL),
    ("WindowFromPoint", [wintypes.POINT], HWND),
    ("keybd_event", [BYTE, BYTE, DWORD, ctypes.c_void_p], None),
    ("GetForegroundWindow", [], HWND),
    ("ShowWindow", [HWND, ctypes.c_int], BOOL),
):
    fn = getattr(user32, name)
    fn.argtypes = argtypes
    fn.restype = restype

user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(BOOL, HWND, LPARAM), LPARAM]
user32.EnumWindows.restype = BOOL

GWL_EXSTYLE = -20
GWL_HWNDPARENT = -16
GA_PARENT = 1
WS_EX_TOOLWINDOW = 0x80
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTivate = 0x08000000
HWND_TOP = 0
SWP_NOACTIVATE = 0x10
SWP_SHOWWINDOW = 0x40
SWP_NOMOVE = 0x2
SWP_NOSIZE = 0x1
VK_WIN, VK_D, KEYUP = 0x5B, 0x44, 0x2
SMTO_NORMAL = 0


def cls(h: int) -> str:
    b = ctypes.create_unicode_buffer(256)
    try:
        user32.GetClassNameW(HWND(h), b, 256)
    except Exception:
        return ""
    return b.value


def rect(h: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    if not user32.GetWindowRect(HWND(h), ctypes.byref(r)):
        return (-1, -1, -1, -1)
    return (r.left, r.top, r.right, r.bottom)


def info(tag: str, h: int) -> dict:
    d = {
        "tag": tag,
        "parent": int(user32.GetParent(HWND(h)) or 0),
        "ga_parent": int(user32.GetAncestor(HWND(h), GA_PARENT) or 0),
        "hwndparent": int(user32.GetWindowLongPtrW(HWND(h), GWL_HWNDPARENT)),
        "vis": bool(user32.IsWindowVisible(HWND(h))),
        "iconic": bool(user32.IsIconic(HWND(h))),
        "rect": rect(h),
    }
    print("WIN:", json.dumps(d, ensure_ascii=False))
    return d


def windd() -> None:
    user32.keybd_event(BYTE(VK_WIN), 0, 0, None)
    user32.keybd_event(BYTE(VK_D), 0, 0, None)
    user32.keybd_event(BYTE(VK_D), 0, KEYUP, None)
    user32.keybd_event(BYTE(VK_WIN), 0, KEYUP, None)


def pump(seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.004)


def resolve() -> dict:
    progman = int(user32.FindWindowW("Progman", None) or 0)
    if progman:
        res = LRESULT(0)
        user32.SendMessageTimeoutW(HWND(progman), 0x052C, 0, 0, SMTO_NORMAL, 1000, ctypes.byref(res))
    out = {"progman": progman, "defview": 0, "worker": 0}
    CB = ctypes.WINFUNCTYPE(BOOL, HWND, LPARAM)

    def cb(h: int, _: int) -> bool:
        d = int(user32.FindWindowExW(HWND(h), None, "SHELLDLL_DefView", None) or 0)
        if d:
            out["defview"] = d
            out["worker"] = int(h)
            return False
        return True

    user32.EnumWindows(CB(cb), 0)
    out["host"] = out["worker"] or progman
    return out


def main() -> int:
    global app
    app = QApplication(sys.argv)
    icon = QWidget()
    icon.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
    icon.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    icon.setStyleSheet("background-color: rgba(255,0,0,140);")
    icon.resize(72, 92)
    icon.move(140, 140)
    icon.show()
    app.processEvents()
    h = int(icon.winId())

    hosts = resolve()
    print("HOSTS:", json.dumps(hosts, ensure_ascii=False))
    host = hosts["host"]
    if not host:
        print("GATE_RESULT:", json.dumps({"pass": False, "reason": "no_host"}, ensure_ascii=False))
        return 2

    ex = int(user32.GetWindowLongPtrW(HWND(h), GWL_EXSTYLE))
    user32.SetWindowLongPtrW(
        HWND(h), GWL_EXSTYLE,
        LONG_PTR((ex | WS_EX_TOOLWINDOW | WS_EX_NOACTivate) & ~WS_EX_APPWINDOW),
    )
    before = info("before_setparent", h)
    prev = int(user32.SetParent(HWND(h), HWND(host)) or 0)
    immediate = info("immediate_after_setparent", h)
    pt = wintypes.POINT(140, 140)
    user32.ScreenToClient(HWND(host), ctypes.byref(pt))
    sp = user32.SetWindowPos(HWND(h), HWND(HWND_TOP), pt.x, pt.y, 72, 92, SWP_NOACTIVATE | SWP_SHOWWINDOW)
    after_sp = info("after_setwindowpos", h)
    pump(0.2)
    after_pump = info("after_pump", h)

    # 建立普通顶层窗口（Win+D 的参照物）
    normal = QWidget()
    normal.setWindowTitle("NORMAL_TOPLEVEL")
    normal.resize(300, 200)
    normal.show()
    pump(0.2)
    nh = int(normal.winId())
    fg_before = int(user32.GetForegroundWindow() or 0)
    print("PRE:", json.dumps({
        "setparent_prev": prev, "setpos": bool(sp),
        "fg_before": fg_before, "fg_class": cls(fg_before),
        "normal": nh, "normal_iconic": bool(user32.IsIconic(HWND(nh))),
    }, ensure_ascii=False))

    windd()
    samples = []
    for i in range(11):
        s = info(f"windd_{i}", h)
        s["normal_iconic"] = bool(user32.IsIconic(HWND(nh)))
        s["fg"] = int(user32.GetForegroundWindow() or 0)
        samples.append(s)
        if i < 10:
            pump(0.1)
    windd()
    pump(0.2)

    normal.showMaximized()
    # 主动把普通窗口置前（前台锁可能拒绝；失败时用 WindowFromPoint 命中任意非桌面层窗口也算遮挡）
    try:
        user32.SetForegroundWindow(HWND(nh))
    except Exception:
        pass
    pump(0.3)
    r = rect(h)
    top = int(user32.WindowFromPoint(wintypes.POINT((r[0] + r[2]) // 2, (r[1] + r[3]) // 2)) or 0)
    top_root = int(user32.GetAncestor(HWND(top), 2) or 0)  # GA_ROOT
    desktop_ids = {h, host, hosts["progman"], hosts["defview"], hosts["worker"]}
    occluded = top not in desktop_ids and top != 0 and top_root not in desktop_ids
    print("OCC:", json.dumps({
        "top": top, "top_class": cls(top), "top_root": top_root,
        "occluded_by_normal": occluded,
        "normal_iconic_after_restore": bool(user32.IsIconic(HWND(nh))),
    }, ensure_ascii=False))

    # 关键：Qt 顶层 Tool 窗口没有 WS_CHILD 风格，GetParent 返回 owner(NULL)，
    # 真正的父链要用 GetAncestor(GA_PARENT) 读取。
    parent_stuck = after_pump["ga_parent"] == host
    win_d_effective = any(s["normal_iconic"] for s in samples)
    icon_survived = all((not s["iconic"]) and s["vis"] for s in samples)
    base_rect = after_pump["rect"]
    drift = max((max(abs(s["rect"][k] - base_rect[k]) for k in range(4)) for s in samples), default=999)
    print("GATE_RESULT:", json.dumps({
        "pass": bool(parent_stuck and win_d_effective and icon_survived and drift <= 2 and occluded),
        "parent_stuck_ga": parent_stuck,
        "immediate_ga_parent": immediate["ga_parent"],
        "after_pump_ga_parent": after_pump["ga_parent"],
        "getparent_note": "GetParent 返回 owner(NULL) 属正常（无 WS_CHILD）；用 GetAncestor(GA_PARENT) 判父",
        "host": host,
        "win_d_effective": win_d_effective,
        "icon_survived": icon_survived,
        "max_drift_px": drift,
        "occluded_by_normal": occluded,
    }, ensure_ascii=False))
    icon.close()
    normal.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
