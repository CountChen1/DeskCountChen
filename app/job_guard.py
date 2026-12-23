"""启动环境守卫：记录"谁把我拉起来的"，并在被别的程序的作业对象绑死时自救。

2026-12-23 用户反馈：在任务栏右键关掉豆包客户端，本程序跟着一起消失；过一会儿
再单独启动又正常，而且以前"关别的东西"时也偶发过。日志里那一份实例在
08:25:04 还有心跳、08:25:09 用户手动重开时互斥量已经空了，中间**没有任何
退出记录、系统事件日志里也没有崩溃** —— 典型的"被外部强杀"，不是崩溃、也不是
用户点了退出。

Windows 上这种情况几乎只有两种来源：

1. **作业对象（Job）**：拉起我们的程序（安装器 / 启动器 / Electron 类客户端）
   把自己和所有子进程绑进一个 ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` 的作业，
   它一退出，作业关闭，连带把我们一起杀掉——进程连收尾的机会都没有，所以日志
   断在半截；
2. **父进程主动清理**：某些客户端退出时枚举自己拉起的进程树逐个 Terminate。

不管哪一种，解法都一样：**本程序不能活在别人的进程树 / 作业里**。这里提供
两件事：

- ``describe()``：启动时把父进程、是否在作业里、作业是否 kill-on-close 写进
  日志（下次再出现"莫名消失"，日志能直接回答问题）；
- ``relaunch_detached()``：一旦发现自己在 kill-on-close 的作业里，就通过 WMI
  重新拉起一份（WMI 创建出来的进程挂在 ``WmiPrvSE.exe`` 名下，既不在我们的
  作业里，也不在别人的进程树里），再把当前这份退出。
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
from ctypes import wintypes

logger = logging.getLogger(__name__)

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_CREATE_NO_WINDOW = 0x08000000
_DETACHED_PROCESS = 0x00000008
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
# 关掉自救的闸（排查用；也能防止极端情况下反复重启）
ENV_DISABLE = "DESKCOUNTCHEN_NO_JOB_ESCAPE"

MAX_PARENT_NAME = 260


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BASIC_LIMIT),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _k32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


def in_job() -> bool:
    """当前进程是否被塞进了某个作业对象。"""
    try:
        flag = wintypes.BOOL()
        if not _k32().IsProcessInJob(_k32().GetCurrentProcess(), None, ctypes.byref(flag)):
            return False
        return bool(flag.value)
    except Exception:  # noqa: BLE001 - 探测失败按"没有作业"处理，不阻断启动
        return False


def job_limit_flags() -> int:
    """当前作业对象的限制标志；不在作业里 / 查询失败返回 0。"""
    if not in_job():
        return 0
    try:
        info = _EXTENDED_LIMIT()
        ok = _k32().QueryInformationJobObject(
            None, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info), None,
        )
        if not ok:
            return 0
        return int(info.BasicLimitInformation.LimitFlags)
    except Exception:  # noqa: BLE001
        return 0


def kill_on_job_close() -> bool:
    """作业关闭时会不会连带杀掉我们（这就是"关个别的软件我也没了"的元凶）。"""
    return bool(job_limit_flags() & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)


def parent_pid() -> int:
    try:
        return int(os.getppid())
    except Exception:  # noqa: BLE001
        return 0


class _PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * MAX_PARENT_NAME),
    ]


def _name_via_snapshot(pid: int) -> str:
    """用 Toolhelp 快照取进程名：不需要 OpenProcess 权限。

    为什么留着这条退路：WmiPrvSE、服务宿主这类进程用普通权限 OpenProcess 会被
    拒绝（ACCESS_DENIED），而快照枚举任何进程都能拿到 exe 名。
    """
    k32 = _k32()
    snapshot = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, ctypes.c_void_p(-1).value):
        return ""
    try:
        entry = _PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(entry)
        ok = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            if int(entry.th32ProcessID) == int(pid):
                return str(entry.szExeFile)
            ok = k32.Process32NextW(snapshot, ctypes.byref(entry))
        return ""
    except Exception:  # noqa: BLE001
        return ""
    finally:
        try:
            k32.CloseHandle(snapshot)
        except Exception:  # noqa: BLE001
            pass


def process_name(pid: int) -> str:
    """拿进程名（拿不到返回空串，绝不抛）。"""
    if not pid:
        return ""
    handle = None
    try:
        handle = _k32().OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if handle:
            buf = ctypes.create_unicode_buffer(MAX_PARENT_NAME)
            size = wintypes.DWORD(len(buf))
            if _k32().QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
    except Exception:  # noqa: BLE001
        pass
    finally:
        if handle:
            try:
                _k32().CloseHandle(handle)
            except Exception:  # noqa: BLE001
                pass
    return _name_via_snapshot(pid)


def describe() -> dict:
    """启动环境快照（只读，不产生副作用），用于写日志。"""
    flags = job_limit_flags()
    pid = parent_pid()
    return {
        "parent_pid": pid,
        "parent_name": process_name(pid),
        "in_job": bool(flags) or in_job(),
        "limit_flags": flags,
        "kill_on_job_close": bool(flags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE),
        "breakaway_allowed": bool(
            flags & (JOB_OBJECT_LIMIT_BREAKAWAY_OK | JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK)
        ),
    }


def escape_disabled() -> bool:
    return os.environ.get(ENV_DISABLE) == "1"


def delayed_start_script(exe: str, wait_sec: int = 3) -> str:
    """造一条"等几秒再把本程序拉起来"的 cmd 命令行。

    为什么要等：新实例要抢单实例互斥量，必须等当前这份先退出、把互斥量放开，
    否则新实例会当成"已有实例在运行"直接静默退出——那就等于没重启。
    """
    return f'cmd.exe /c timeout /t {int(wait_sec)} >nul & start "" "{exe}"'


def _wmi_start(command_line: str) -> bool:
    """用 WMI 创建进程：新进程挂在 WmiPrvSE 名下，脱离任何作业与进程树。"""
    ps = (
        "$ErrorActionPreference='SilentlyContinue';"
        "Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        f"-Arguments @{{CommandLine='{command_line}'}} | Out-Null"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
             "-Command", ps],
            timeout=25, check=False, creationflags=_CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return True
    except Exception as exc:  # noqa: BLE001 - 自救失败也不能把程序搞崩
        logger.warning("WMI 拉起独立进程失败: %s", exc)
        return False


class _STARTUPINFO(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


def _breakaway_start(command_line: str) -> bool:
    """退路：带 CREATE_BREAKAWAY_FROM_JOB 直接 CreateProcess（作业允许脱离时才行）。"""
    try:
        k32 = _k32()
        startup = _STARTUPINFO()
        startup.cb = ctypes.sizeof(startup)
        flags = _CREATE_NO_WINDOW | _DETACHED_PROCESS | _CREATE_BREAKAWAY_FROM_JOB
        ok = k32.CreateProcessW(
            None, ctypes.create_unicode_buffer(command_line), None, None, False,
            flags, None, None, ctypes.byref(startup), None,
        )
        return bool(ok)
    except Exception as exc:  # noqa: BLE001
        logger.warning("脱离作业重启失败: %s", exc)
        return False


def relaunch_detached(exe: str, wait_sec: int = 3) -> bool:
    """把本程序以"独立进程"重新拉一份，返回是否成功派发。"""
    if not exe:
        return False
    command = delayed_start_script(exe, wait_sec)
    if _wmi_start(command):
        logger.info("已通过 WMI 派发独立进程重启: %s", command)
        return True
    if _breakaway_start(command):
        logger.info("已通过脱离作业方式派发重启: %s", command)
        return True
    return False
