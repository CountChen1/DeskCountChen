"""桌面子窗口嵌入边界（桌面分类悬浮图标层）。

把每个图标 QWidget 的 HWND ``SetParent`` 到桌面宿主（含 SHELLDLL_DefView 的
WorkerW，找不到则 Progman），使图标层成为桌面层子窗口而非顶层窗口：
Win+D 只最小化顶层窗口 → 图标层结构性免疫，不需要看门狗 / 轮询。

硬性约定（沿用 window_ops）：
- 除 ``place_child`` / ``enter_layer`` 返回 bool 外，所有 API 失败只记日志，
  返回安全默认值（None / False / 空 dict），**绝不抛异常**；
- 所有 HWND 走 ``wintypes.HWND``，父链用 ``GetAncestor(GA_PARENT)`` 判定
  （Qt 顶层 Tool 窗无 WS_CHILD，``GetParent`` 返回 owner=NULL，不能用于判父）；
- 几何更新一律走 Win32 ``SetWindowPos`` + ``ScreenToClient``，不走 Qt ``move()``。

真机证据（Win10 build 19045，tests/probe_desktop_host_gate2.py）：
host=WorkerW；Win+D 后 11 次采样 visible/iconic 全正常、位置零漂移；普通最大化
窗口的 WindowFromPoint 命中自身而非图标窗（遮挡成立）。
"""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

from app.win32 import consts

logger = logging.getLogger(__name__)

# 当前进程已嵌入的宿主（供 probe_window / logical_to_client 使用）
_current_host: int | None = None


def _as_int(handle: Any) -> int:
    """句柄 → int（NULL → 0），避免 64 位截断。"""
    if handle is None:
        return 0
    try:
        return int(handle)
    except (TypeError, ValueError):
        return 0


def _class_name(hwnd: int) -> str:
    """读取窗口类名（失败返回空串）。"""
    if not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        consts._GetClassNameW(wintypes.HWND(hwnd), buf, 256)
        return buf.value
    except Exception as exc:  # noqa: BLE001
        logger.debug("GetClassNameW 失败 hwnd=%s: %s", hwnd, exc)
        return ""


def find_host() -> tuple[int, int] | None:
    """解析桌面宿主，返回 ``(host_hwnd, defview_hwnd)``；失败返回 None。

    路径：
    1. ``FindWindowW("Progman")`` 并发送幂等私有消息 ``0x052C`` 触发 WorkerW 创建；
    2. ``EnumWindows`` 找含 ``SHELLDLL_DefView`` 的 WorkerW / Progman；
    3. host = 含 DefView 的窗口，否则退回 Progman（L1 降级）。
    """
    try:
        progman = _as_int(consts._FindWindowW("Progman", None))
        if progman:
            result = consts.LRESULT(0)
            consts._SendMessageTimeoutW(
                wintypes.HWND(progman), consts.WM_SHELL_PRIVATE,
                0, 0, consts.SMTO_NORMAL, 1000, ctypes.byref(result),
            )
        found = {"defview": 0, "parent": 0}

        callback_type = consts.WNDENUMPROC

        def _enum_cb(hwnd: Any, _lparam: Any) -> bool:
            parent = _as_int(consts._FindWindowExW(
                wintypes.HWND(hwnd), None, "SHELLDLL_DefView", None
            ))
            if parent:
                found["defview"] = parent
                found["parent"] = _as_int(hwnd)
                return False  # 停止枚举
            return True

        consts._EnumWindows(callback_type(_enum_cb), 0)
        host = found["parent"] or progman
        if not host:
            logger.warning("桌面宿主解析失败：Progman 与 DefView 均未找到（L2 降级）")
            return None
        logger.info(
            "桌面宿主解析：progman=%s workerw=%s defview=%s host=%s(%s)",
            progman, found["parent"], found["defview"], host, _class_name(host),
        )
        return host, found["defview"]
    except Exception as exc:  # noqa: BLE001
        logger.warning("桌面宿主解析异常: %s", exc)
        return None


def enter_layer(hwnd: int, host: int) -> bool:
    """把图标窗口挂到桌面宿主：清 APPWINDOW + 加 NOACTIVATE/TOOLWINDOW + SetParent。

    Args:
        hwnd: 图标窗口 HWND（必须先 show() 再取 winId）。
        host: :func:`find_host` 返回的宿主 HWND。

    Returns:
        是否成功嵌入（以 ``GetAncestor(GA_PARENT) == host`` 为准）。
    """
    global _current_host
    if not hwnd or not host:
        return False
    try:
        exstyle = int(consts._GetWindowLongPtrW(wintypes.HWND(hwnd), consts.GWL_EXSTYLE))
        new_style = (
            (exstyle | consts.WS_EX_NOACTIVATE | consts.WS_EX_TOOLWINDOW)
            & ~consts.WS_EX_APPWINDOW
        )
        consts._SetWindowLongPtrW(wintypes.HWND(hwnd), consts.GWL_EXSTYLE, new_style)
        consts._SetParent(wintypes.HWND(hwnd), wintypes.HWND(host))
        actual = _as_int(consts._GetAncestor(wintypes.HWND(hwnd), consts.GA_PARENT))
        if actual == host:
            _current_host = host
            return True
        logger.warning("SetParent 未生效: hwnd=%s 期望=%s 实际=%s", hwnd, host, actual)
        return False
    except Exception as exc:  # noqa: BLE001
        logger.warning("enter_layer 失败 hwnd=%s host=%s: %s", hwnd, host, exc)
        return False


def logical_to_client(gx: int, gy: int, dpr: float, host: int | None = None) -> tuple[int, int]:
    """全局逻辑坐标 → 宿主客户区物理坐标（不抛异常）。

    ``gx/gy`` 是 Qt 逻辑坐标，乘 DPR 得物理屏幕坐标，再 ``ScreenToClient``。
    ``host`` 省略时用最近一次 :func:`enter_layer` 记录的宿主；仍无宿主时
    返回乘 DPR 后的物理坐标，便于无桌面环境做离屏自检。
    """
    target = host if host is not None else _current_host
    try:
        scale = float(dpr) if dpr and dpr > 0 else 1.0
        pt = wintypes.POINT(int(round(gx * scale)), int(round(gy * scale)))
        if target:
            consts._ScreenToClient(wintypes.HWND(target), ctypes.byref(pt))
        return int(pt.x), int(pt.y)
    except Exception as exc:  # noqa: BLE001
        logger.warning("logical_to_client 失败(%s,%s,%s): %s", gx, gy, dpr, exc)
        return int(gx), int(gy)


def place_child(
    hwnd: int,
    host: int,
    gx: int,
    gy: int,
    w: int,
    h: int,
    dpr: float = 1.0,
) -> bool:
    """把已嵌入的图标窗放到全局逻辑坐标处（Win32 SetWindowPos，非 Qt move）。"""
    if not hwnd or not host:
        return False
    try:
        scale = float(dpr) if dpr and dpr > 0 else 1.0
        cx, cy = logical_to_client(gx, gy, scale, host)
        pw = max(1, int(round(w * scale)))
        ph = max(1, int(round(h * scale)))
        ok = consts._SetWindowPos(
            wintypes.HWND(hwnd), wintypes.HWND(consts.HWND_TOP),
            cx, cy, pw, ph,
            consts.SWP_NOACTIVATE | consts.SWP_SHOWWINDOW,
        )
        return bool(ok)
    except Exception as exc:  # noqa: BLE001
        logger.warning("place_child 失败 hwnd=%s (%s,%s): %s", hwnd, gx, gy, exc)
        return False


def leave_layer(hwnd: int) -> None:
    """把图标窗从桌面宿主脱离（调用方随后销毁窗口；失败不抛）。"""
    if not hwnd:
        return
    try:
        consts._ShowWindow(wintypes.HWND(hwnd), consts.SW_HIDE)
        consts._SetParent(wintypes.HWND(hwnd), None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("leave_layer 失败 hwnd=%s: %s", hwnd, exc)


def probe_host_chain() -> dict:
    """探针：返回宿主解析链（不参与业务，供 QA 断言）。"""
    result = {
        "progman": 0, "workerw": 0, "defview": 0, "host": 0,
        "progman_class": "", "workerw_class": "", "host_class": "",
    }
    resolved = find_host()
    if resolved is None:
        return result
    host, defview = resolved
    result["host"] = host
    result["host_class"] = _class_name(host)
    result["defview"] = defview
    try:
        progman = _as_int(consts._FindWindowW("Progman", None))
        result["progman"] = progman
        result["progman_class"] = _class_name(progman)
        if defview:
            # DefView 的直接父即承载它的 WorkerW / Progman
            workerw = _as_int(consts._GetAncestor(wintypes.HWND(defview), consts.GA_PARENT))
            result["workerw"] = workerw
            result["workerw_class"] = _class_name(workerw)
    except Exception as exc:  # noqa: BLE001
        logger.debug("probe_host_chain 附加信息失败: %s", exc)
    return result


def probe_window(hwnd: int) -> dict:
    """探针：返回窗口父链 / 可见性 / 矩形 / 扩展样式。

    注意：必须读 ``GetAncestor(GA_PARENT)``；``GetParent`` 对无 WS_CHILD
    的 Qt 顶层 Tool 窗返回 owner(NULL)，不能作为嵌入判据。
    """
    result = {
        "hwnd": 0, "parent": 0, "getparent": 0, "visible": False,
        "iconic": False, "rect": (-1, -1, -1, -1), "exstyle": 0, "host": _current_host,
    }
    if not hwnd:
        return result
    try:
        h = wintypes.HWND(hwnd)
        r = wintypes.RECT()
        rect = (-1, -1, -1, -1)
        if consts._GetWindowRect(h, ctypes.byref(r)):
            rect = (r.left, r.top, r.right, r.bottom)
        result.update({
            "hwnd": int(hwnd),
            "parent": _as_int(consts._GetAncestor(h, consts.GA_PARENT)),
            "getparent": _as_int(consts._GetParent(h)),
            "visible": bool(consts._IsWindowVisible(h)),
            "iconic": bool(consts._IsIconic(h)),
            "rect": rect,
            "exstyle": int(consts._GetWindowLongPtrW(h, consts.GWL_EXSTYLE)),
        })
    except Exception as exc:  # noqa: BLE001
        logger.warning("probe_window 失败 hwnd=%s: %s", hwnd, exc)
    return result


class DesktopHost:
    """类图约定的 Win32 桌面层入口（静态转发，无状态、不抛异常）。"""

    @staticmethod
    def find_host() -> tuple[int, int] | None:
        return find_host()

    @staticmethod
    def enter_layer(hwnd: int, host: int) -> bool:
        return enter_layer(hwnd, host)

    @staticmethod
    def place_child(hwnd: int, host: int, gx: int, gy: int,
                    w: int, h: int, dpr: float = 1.0) -> bool:
        return place_child(hwnd, host, gx, gy, w, h, dpr)

    @staticmethod
    def leave_layer(hwnd: int) -> None:
        leave_layer(hwnd)

    @staticmethod
    def probe_host_chain() -> dict:
        return probe_host_chain()

    @staticmethod
    def probe_window(hwnd: int) -> dict:
        return probe_window(hwnd)

    @staticmethod
    def logical_to_client(gx: int, gy: int, dpr: float, host: int | None = None) -> tuple[int, int]:
        return logical_to_client(gx, gy, dpr, host)
