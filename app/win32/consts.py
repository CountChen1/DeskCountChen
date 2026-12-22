"""全部 ctypes 常量与 Win32 / COM 函数声明（64 位句柄安全）。

v1.2 变更（悬浮窗体系移除后的声明面）：
- **不再**声明置底/贴桌面/可见性/窗口样式相关函数（Progman、SetWindowPos、
  IsWindowVisible、ShowWindowAsync、GWL_EXSTYLE ... 随 CategoryIconWindow 一起删除）；
- 新增：真实桌面路径（SHGetKnownFolderPath + FOLDERID_Desktop）与快捷方式 COM
  写盘（CoCreateInstance / IShellLinkW / IPersistFile）。

硬性约束（历史踩坑，违反必炸）：
- 所有涉及 HWND / HANDLE / 接口指针的函数必须显式设置 argtypes / restype，
  否则 64 位下句柄会被截断成 int32；
- 返回值用 `ctypes.c_long` 承载 HRESULT，**不要**用 `ctypes.HRESULT`——
  后者在失败时直接抛异常，与 window_ops「不抛异常、只记日志」的约定冲突。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
shlwapi = ctypes.WinDLL("shlwapi", use_last_error=True)
ole32 = ctypes.WinDLL("ole32", use_last_error=True)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

SW_SHOWNORMAL = 1

FILE_ATTRIBUTE_HIDDEN = 0x00000002
FILE_ATTRIBUTE_NORMAL = 0x00000080
ERROR_ALREADY_EXISTS = 183

HANDLE = wintypes.HANDLE
BOOL = wintypes.BOOL
DWORD = wintypes.DWORD
LPCWSTR = wintypes.LPCWSTR

# COM 初始化 / 激活上下文
COINIT_APARTMENTTHREADED = 0x2           # STA（Qt 在 GUI 线程已初始化 OLE，重复调用返回 S_FALSE）
CLSCTX_INPROC_SERVER = 0x1
S_OK = 0
S_FALSE = 1
RPC_E_CHANGED_MODE = -2147417850        # 0x80010106：线程已是另一种 apartment
E_NOINTERFACE = -2147467262             # 0x80004002

# SHGetKnownFolderPath 的 KF_FLAG
KF_FLAG_DEFAULT = 0x00000000

# IUnknown 三个方法在所有 COM 接口的 vtable 中固定占 0..2
VTBL_QUERY_INTERFACE = 0
VTBL_ADD_REF = 1
VTBL_RELEASE = 2

# IShellLinkW 的 vtable 索引（0 基，IUnknown 占 0..2）
VTBL_SHELLLINK_GET_PATH = 3
VTBL_SHELLLINK_SET_DESCRIPTION = 7
VTBL_SHELLLINK_SET_WORKING_DIRECTORY = 9
VTBL_SHELLLINK_GET_ARGUMENTS = 10
VTBL_SHELLLINK_SET_ARGUMENTS = 11
VTBL_SHELLLINK_SET_ICON_LOCATION = 17
VTBL_SHELLLINK_GET_ICON_LOCATION = 16
VTBL_SHELLLINK_SET_PATH = 20

# IShellLinkW::GetPath 的 fFlags
SLGP_SHORTPATH = 0x1
SLGP_UNCPRIORITY = 0x2
SLGP_RAWPATH = 0x4      # 解析后不展开环境变量、不改写成短名（读取 .lnk 用这个）

# IPersistFile 的 vtable 索引（0 基，IUnknown 占 0..2）
VTBL_PERSISTFILE_LOAD = 5
VTBL_PERSISTFILE_SAVE = 6

# 从 .lnk 读字符串的缓冲区长度（MAX_PATH=260 不够：长路径 + 参数可能超长）
LNK_STRING_MAX = 1024

# ---------------------------------------------------------------------------
# 结构体 / GUID
# ---------------------------------------------------------------------------


class GUID(ctypes.Structure):
    """Windows GUID（16 字节，按值传给 COM 时必须是结构体而不是字符串）。"""

    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(d1: int, d2: int, d3: int, tail: tuple[int, ...]) -> GUID:
    """由分段整数构造 GUID（避免依赖 uuid.UUID 的字符串解析）。"""
    return GUID(d1, d2, d3, (ctypes.c_ubyte * 8)(*tail))


# {00021401-0000-0000-C000-000000000046}  ShellLink 组件类
CLSID_ShellLink = _guid(0x00021401, 0x0000, 0x0000, (0xC0, 0, 0, 0, 0, 0, 0, 0x46))
# {000214F9-0000-0000-C000-000000000046}  IShellLinkW
IID_IShellLinkW = _guid(0x000214F9, 0x0000, 0x0000, (0xC0, 0, 0, 0, 0, 0, 0, 0x46))
# {0000010B-0000-0000-C000-000000000046}  IPersistFile
IID_IPersistFile = _guid(0x0000010B, 0x0000, 0x0000, (0xC0, 0, 0, 0, 0, 0, 0, 0x46))
# {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}  FOLDERID_Desktop
FOLDERID_Desktop = _guid(0xB4BFCC3A, 0xDB2C, 0x424C, (0xB0, 0x29, 0x7F, 0xE9, 0x9A, 0x87, 0xC6, 0x41))

# ---------------------------------------------------------------------------
# 函数声明（argtypes / restype 必须显式设置）
# ---------------------------------------------------------------------------

# CreateMutexW（SECURITY_ATTRIBUTES 在 3.13 的 wintypes 中已移除，用 void* 代替）
_CreateMutexW = kernel32.CreateMutexW
_CreateMutexW.argtypes = [ctypes.c_void_p, BOOL, LPCWSTR]
_CreateMutexW.restype = HANDLE

_CloseHandle = kernel32.CloseHandle
_CloseHandle.argtypes = [HANDLE]
_CloseHandle.restype = BOOL

# SetFileAttributesW
_SetFileAttributesW = kernel32.SetFileAttributesW
_SetFileAttributesW.argtypes = [LPCWSTR, DWORD]
_SetFileAttributesW.restype = BOOL

# ShellExecuteW
_ShellExecuteW = shell32.ShellExecuteW
_ShellExecuteW.argtypes = [wintypes.HWND, LPCWSTR, LPCWSTR, LPCWSTR, LPCWSTR, ctypes.c_int]
_ShellExecuteW.restype = wintypes.HINSTANCE

# SetCurrentProcessExplicitAppUserModelID
_SetCurrentProcessExplicitAppUserModelID = shell32.SetCurrentProcessExplicitAppUserModelID
_SetCurrentProcessExplicitAppUserModelID.argtypes = [LPCWSTR]
_SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long

# StrCmpLogicalW（资源管理器同款自然排序）
_StrCmpLogicalW = shlwapi.StrCmpLogicalW
_StrCmpLogicalW.argtypes = [LPCWSTR, LPCWSTR]
_StrCmpLogicalW.restype = ctypes.c_int

# ---------------------------------------------------------------------------
# v1.5 新增：前台窗口 / 鼠标按键状态（P0-1 面板关闭兜底用）
#
# 为什么需要这些：面板由 SAO Utils 唤起 pythonw 后台进程，Windows 前台锁定
# 常拒绝 SetForegroundWindow → 面板收不到 WindowDeactivate → 点桌面关不掉。
# 这里提供的原始信号**不依赖 Qt 激活事件**。
# ---------------------------------------------------------------------------

VK_LBUTTON = 0x01                      # 鼠标左键虚拟键码
GA_ROOT = 2                            # GetAncestor 取根窗口
VK_SHIFT = 0x10                        # Shift 虚拟键码（拖放收纳时"搬原件"）
VK_CONTROL = 0x11                      # Ctrl 虚拟键码（GetAsyncKeyState 用）

user32 = ctypes.WinDLL("user32", use_last_error=True)

# GetAsyncKeyState：最高位 = 当前是否按下（0x8000）
_GetAsyncKeyState = user32.GetAsyncKeyState
_GetAsyncKeyState.argtypes = [ctypes.c_int]
_GetAsyncKeyState.restype = ctypes.c_short

# GetCursorPos：物理屏幕像素（注意 DPI，不是 Qt 逻辑坐标）
_GetCursorPos = user32.GetCursorPos
_GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_GetCursorPos.restype = BOOL

_GetForegroundWindow = user32.GetForegroundWindow
_GetForegroundWindow.argtypes = []
_GetForegroundWindow.restype = wintypes.HWND

_SetForegroundWindow = user32.SetForegroundWindow
_SetForegroundWindow.argtypes = [wintypes.HWND]
_SetForegroundWindow.restype = BOOL

_GetWindowThreadProcessId = user32.GetWindowThreadProcessId
_GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(DWORD)]
_GetWindowThreadProcessId.restype = DWORD

_AttachThreadInput = user32.AttachThreadInput
_AttachThreadInput.argtypes = [DWORD, DWORD, BOOL]
_AttachThreadInput.restype = BOOL

_SwitchToThisWindow = user32.SwitchToThisWindow
_SwitchToThisWindow.argtypes = [wintypes.HWND, BOOL]
_SwitchToThisWindow.restype = None

_GetAncestor = user32.GetAncestor
_GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
_GetAncestor.restype = wintypes.HWND

_IsWindow = user32.IsWindow
_IsWindow.argtypes = [wintypes.HWND]
_IsWindow.restype = BOOL

_GetCurrentThreadId = kernel32.GetCurrentThreadId
_GetCurrentThreadId.argtypes = []
_GetCurrentThreadId.restype = DWORD

# SHGetKnownFolderPath（真实桌面路径，含 OneDrive / 企业重定向）
_SHGetKnownFolderPath = shell32.SHGetKnownFolderPath
_SHGetKnownFolderPath.argtypes = [
    ctypes.POINTER(GUID),
    DWORD,
    HANDLE,
    ctypes.POINTER(ctypes.c_wchar_p),
]
_SHGetKnownFolderPath.restype = ctypes.c_long

# COM 基础
_CoInitializeEx = ole32.CoInitializeEx
_CoInitializeEx.argtypes = [ctypes.c_void_p, DWORD]
_CoInitializeEx.restype = ctypes.c_long

_CoUninitialize = ole32.CoUninitialize
_CoUninitialize.argtypes = []
_CoUninitialize.restype = None

_CoCreateInstance = ole32.CoCreateInstance
_CoCreateInstance.argtypes = [
    ctypes.POINTER(GUID),
    ctypes.c_void_p,
    DWORD,
    ctypes.POINTER(GUID),
    ctypes.POINTER(ctypes.c_void_p),
]
_CoCreateInstance.restype = ctypes.c_long

_CoTaskMemFree = ole32.CoTaskMemFree
_CoTaskMemFree.argtypes = [ctypes.c_void_p]
_CoTaskMemFree.restype = None

# ---------------------------------------------------------------------------
# 桌面分类悬浮图标层：桌面子窗口嵌入所需的完整声明面
#
# 64 位安全：HWND/HANDLE 一律用 wintypes.HWND，LRESULT/LPARAM/LONG_PTR 用
# c_ssize_t（指针宽），WPARAM 用 c_size_t；禁止用 int 承载指针。
# 所有函数显式 argtypes/restype，失败只记日志不抛异常（window_ops 约定）。
# ---------------------------------------------------------------------------

HWND = wintypes.HWND
LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LONG_PTR = ctypes.c_ssize_t
UINT = wintypes.UINT
WNDENUMPROC = ctypes.WINFUNCTYPE(BOOL, HWND, LPARAM)

# 窗口扩展样式 / 类样式
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020

# GetWindowLongPtr 索引
GWL_EXSTYLE = -20
GWL_HWNDPARENT = -16

# GetAncestor 标志（GA_ROOT=2 已在上面 v1.5 声明面定义，直接复用）
GA_PARENT = 1

# SetWindowPos 的 hWndInsertAfter 与 flags
HWND_TOP = 0
HWND_BOTTOM = 1
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_HIDEWINDOW = 0x0080

# SendMessageTimeout 标志与 Shell 私有消息（触发 WorkerW 创建，幂等）
SMTO_NORMAL = 0x0000
WM_SHELL_PRIVATE = 0x052C

# ShowWindow 命令
SW_HIDE = 0
SW_SHOW = 5
SW_SHOWNOACTIVATE = 4

# 虚拟键（真机探针）
VK_LBUTTON = 0x01
VK_LWIN = 0x5B
VK_D = 0x44
KEYEVENTF_KEYUP = 0x0002

# GetSystemMetrics 索引
SM_CXSCREEN = 0
SM_CYSCREEN = 1

_FindWindowW = user32.FindWindowW
_FindWindowW.argtypes = [LPCWSTR, LPCWSTR]
_FindWindowW.restype = HWND

_EnumWindows = user32.EnumWindows
_EnumWindows.argtypes = [WNDENUMPROC, LPARAM]
_EnumWindows.restype = BOOL

_FindWindowExW = user32.FindWindowExW
_FindWindowExW.argtypes = [HWND, HWND, LPCWSTR, LPCWSTR]
_FindWindowExW.restype = HWND

_SendMessageTimeoutW = user32.SendMessageTimeoutW
_SendMessageTimeoutW.argtypes = [HWND, UINT, WPARAM, LPARAM, UINT, UINT,
                                 ctypes.POINTER(LRESULT)]
_SendMessageTimeoutW.restype = LRESULT

_SetParent = user32.SetParent
_SetParent.argtypes = [HWND, HWND]
_SetParent.restype = HWND

_SetWindowPos = user32.SetWindowPos
_SetWindowPos.argtypes = [HWND, HWND, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, ctypes.c_int, UINT]
_SetWindowPos.restype = BOOL

# RedrawWindow 标志：强制"立即失效 + 立刻重绘 + 含子窗口"，
# 用于桌面子窗口改了背景却仍显示旧像素的场景。
RDW_INVALIDATE = 0x0001
RDW_UPDATENOW = 0x0100
RDW_ALLCHILDREN = 0x0080
RDW_FRAME = 0x0400

_RedrawWindow = user32.RedrawWindow
_RedrawWindow.argtypes = [HWND, ctypes.c_void_p, ctypes.c_void_p, UINT]
_RedrawWindow.restype = BOOL

# 窗口区域（点击穿透）：嵌入 WorkerW 之后 Qt 的 setMask 不再落到原生窗口上，
# 必须自己按矩形并集 SetWindowRgn，否则整屏窗口会把桌面点击全吃掉。
gdi32 = ctypes.windll.gdi32
RGN_OR = 2

_CreateRectRgn = gdi32.CreateRectRgn
_CreateRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
_CreateRectRgn.restype = HANDLE

_CombineRgn = gdi32.CombineRgn
_CombineRgn.argtypes = [HANDLE, HANDLE, HANDLE, ctypes.c_int]
_CombineRgn.restype = ctypes.c_int

_DeleteObject = gdi32.DeleteObject
_DeleteObject.argtypes = [HANDLE]
_DeleteObject.restype = BOOL

_SetWindowRgn = user32.SetWindowRgn
_SetWindowRgn.argtypes = [HWND, HANDLE, BOOL]
_SetWindowRgn.restype = ctypes.c_int

_GetWindowRgn = user32.GetWindowRgn
_GetWindowRgn.argtypes = [HWND, HANDLE]
_GetWindowRgn.restype = ctypes.c_int

_GetWindowLongPtrW = user32.GetWindowLongPtrW
_GetWindowLongPtrW.argtypes = [HWND, ctypes.c_int]
_GetWindowLongPtrW.restype = LONG_PTR

_SetWindowLongPtrW = user32.SetWindowLongPtrW
_SetWindowLongPtrW.argtypes = [HWND, ctypes.c_int, LONG_PTR]
_SetWindowLongPtrW.restype = LONG_PTR

_GetParent = user32.GetParent
_GetParent.argtypes = [HWND]
_GetParent.restype = HWND

_IsWindowVisible = user32.IsWindowVisible
_IsWindowVisible.argtypes = [HWND]
_IsWindowVisible.restype = BOOL

_IsIconic = user32.IsIconic
_IsIconic.argtypes = [HWND]
_IsIconic.restype = BOOL

_GetWindowRect = user32.GetWindowRect
_GetWindowRect.argtypes = [HWND, ctypes.POINTER(wintypes.RECT)]
_GetWindowRect.restype = BOOL

_GetClassNameW = user32.GetClassNameW
_GetClassNameW.argtypes = [HWND, ctypes.POINTER(wintypes.WCHAR), ctypes.c_int]
_GetClassNameW.restype = ctypes.c_int

_ScreenToClient = user32.ScreenToClient
_ScreenToClient.argtypes = [HWND, ctypes.POINTER(wintypes.POINT)]
_ScreenToClient.restype = BOOL

_ClientToScreen = user32.ClientToScreen
_ClientToScreen.argtypes = [HWND, ctypes.POINTER(wintypes.POINT)]
_ClientToScreen.restype = BOOL

_GetSystemMetrics = user32.GetSystemMetrics
_GetSystemMetrics.argtypes = [ctypes.c_int]
_GetSystemMetrics.restype = ctypes.c_int

_ShowWindow = user32.ShowWindow
_ShowWindow.argtypes = [HWND, ctypes.c_int]
_ShowWindow.restype = BOOL

_WindowFromPoint = user32.WindowFromPoint
_WindowFromPoint.argtypes = [wintypes.POINT]
_WindowFromPoint.restype = HWND

_GetWindowThreadProcessId = user32.GetWindowThreadProcessId
_GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
_GetWindowThreadProcessId.restype = wintypes.DWORD

_keybd_event = user32.keybd_event
_keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, DWORD, ctypes.c_void_p]
_keybd_event.restype = None
