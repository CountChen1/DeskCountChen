"""进程级看门狗：主进程一旦非正常消失，就把它拉回来。

为什么要有它
------------
这个程序历史上出现过三类"自己不见了"：①在本进程的鼠标事件链里销毁窗口导致
Qt6Widgets 访问冲突；②被别的程序的作业对象（kill-on-close）连带强杀；
③别的原因导致的静默崩溃。前两类各有修法，但只要还有第三类没被想到的可能，
用户看到的就是"图标突然没了"。

看门狗是一个**独立进程**（同一个 exe，用 ``--watchdog`` 启动），它不在主进程
的进程树、也不在同一个作业对象里，所以主进程怎么死的它都能看见，并且能决定
要不要重新拉起来。

判定规则（关键：不能"一结束就重启"，否则用户主动退出也会被复活）
----------------------------------------------------------------
=====================  ==========================  ==================
主进程退出情形          判据                        看门狗动作
=====================  ==========================  ==================
托盘「退出」/ 正常退出   退出码 0                    不重启，自己退出
访问冲突 0xc0000005    退出码非 0                   重启 + 记一条崩溃日志
被外部强杀              退出码 0xC000013A / 1 等    重启
3 分钟内连崩 3 次        重启历史超出阈值             不重启，写 crash_loop.log
=====================  ==========================  ==================

崩溃循环限流是必须的：没有它，一个启动即崩的 bug 会让机器每 2 秒闪一个进程，
比不重启还糟。
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

from app import job_guard, paths

# 命令行开关
WATCHDOG_FLAG = "--watchdog"
PARENT_ARG = "--watchdog-parent"
# 关掉看门狗的逃逸口（QA / 单测 / 我自己排查时用）
DISABLE_ENV = "DESKCOUNTCHEN_NO_WATCHDOG"

# 只看门狗自己持有的互斥量：保证同一时刻只有一个看门狗在跑
MUTEX_NAME = "CountChen.Watchdog.Single"

# 崩溃循环限流：窗口期内最多重启几次
CRASH_WINDOW_SEC = 180.0
CRASH_LIMIT = 3
# 重启前的等待：让旧进程彻底释放单实例互斥量与本地套接字
RESTART_DELAY_SEC = 1.5

_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000   # 不是 0x100000，那是 SYNCHRONIZE
_INFINITE = 0xFFFFFFFF
_STILL_ACTIVE = 259
_ERROR_ALREADY_EXISTS = 183
# 盯到了进程结束，但退出码读不出来：按"死得不明不白"处理（要重启）
UNKNOWN_EXIT = -1

_CREATE_NO_WINDOW = 0x08000000
_DETACHED_PROCESS = 0x00000008
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000

_kernel32_handle = []


def _kernel32():
    if _kernel32_handle:
        return _kernel32_handle[0]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32_handle.append(kernel32)
    return kernel32


def log_file() -> Path:
    return paths.LOGS_DIR / "watchdog.log"


def state_file() -> Path:
    return paths.LOGS_DIR / "watchdog_state.json"


def crash_loop_file() -> Path:
    return paths.LOGS_DIR / "crash_loop.log"


def _log(message: str) -> None:
    """看门狗不走 logging 配置（主进程的日志可能已经被带走了），自己写一行。"""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [watchdog pid={os.getpid()}] {message}\n"
    try:
        log_file().parent.mkdir(parents=True, exist_ok=True)
        with open(log_file(), "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


# ---------------------------------------------------------------- 命令行解析

def is_watchdog_invocation(argv: list[str]) -> bool:
    return WATCHDOG_FLAG in argv


def parent_pid_from(argv: list[str]) -> int | None:
    for index, item in enumerate(argv):
        if item == PARENT_ARG:
            if index + 1 < len(argv):
                return _as_int(argv[index + 1])
            return None
        if item.startswith(PARENT_ARG + "="):
            return _as_int(item.split("=", 1)[1])
    return None


def _as_int(value: str) -> int | None:
    try:
        pid = int(value)
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def self_command(extra: list[str] | None = None) -> str:
    """拉起自己所需的命令行（打包后是 exe；源码运行时是 python + main.py）。"""
    extra = list(extra or [])
    if getattr(sys, "frozen", False):
        parts = [sys.executable]
    else:
        entry = Path(sys.argv[0]).resolve()
        parts = [sys.executable, str(entry)]
    parts += extra
    return " ".join(f'"{p}"' if (" " in p or not p) else p for p in parts)


# ---------------------------------------------------------------- 判定逻辑

def should_restart(exit_code: int | None, user_quit: bool = False) -> bool:
    """退出码 0 = 用户正常退出；其余（含 0xC0000005）= 崩了或被强杀。"""
    if user_quit:
        return False
    if exit_code is None:
        return False
    if exit_code == 0 or exit_code == _STILL_ACTIVE:
        return False
    return True


def read_state(path: Path | None = None) -> dict:
    target = path or state_file()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def write_state(state: dict, path: Path | None = None) -> None:
    target = path or state_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:  # 状态写不下也不能把看门狗搞崩
        _log(f"写状态失败: {exc}")


def restart_history(state: dict, now: float | None = None,
                    window: float = CRASH_WINDOW_SEC) -> list[float]:
    """取出窗口期内的重启时间戳（更早的自动丢弃）。"""
    now = time.time() if now is None else now
    stamps = [float(t) for t in state.get("restarts", []) if isinstance(t, (int, float))]
    return [t for t in stamps if 0 <= now - t <= window]


def restart_allowed(state: dict, now: float | None = None,
                    window: float = CRASH_WINDOW_SEC, limit: int = CRASH_LIMIT) -> bool:
    return len(restart_history(state, now, window)) < limit


def record_restart(state: dict, now: float | None = None,
                    window: float = CRASH_WINDOW_SEC) -> dict:
    now = time.time() if now is None else now
    fresh = restart_history(state, now, window)
    fresh.append(now)
    state = dict(state)
    state["restarts"] = fresh
    return state


# ---------------------------------------------------------------- 进程等待

def wait_for_exit(pid: int) -> int | None:
    """阻塞等待指定进程结束。

    返回退出码；盯到了结束但读不出退出码时返回 ``UNKNOWN_EXIT``；
    一开始就拿不到句柄（进程已不存在/无权限）返回 ``None``。
    """
    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(
        _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
    )
    if not handle:
        return None
    try:
        kernel32.WaitForSingleObject(handle, _INFINITE)
        code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return UNKNOWN_EXIT
        return int(code.value)
    finally:
        kernel32.CloseHandle(handle)


def _acquire_single_mutex():
    """同一时刻只允许一个看门狗；拿不到就说明已经有一个在盯着了。"""
    kernel32 = _kernel32()
    handle = kernel32.CreateMutexW(None, True, MUTEX_NAME)
    if not handle:
        return None
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


# ---------------------------------------------------------------- 拉起进程

def _popen_detached(command: str) -> bool:
    """退路：直接 CreateProcess 带 BREAKAWAY（作业不允许脱离时会失败）。"""
    try:
        subprocess.Popen(
            command, shell=False, close_fds=True,
            creationflags=_CREATE_NO_WINDOW | _DETACHED_PROCESS | _CREATE_BREAKAWAY_FROM_JOB,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        _log(f"直接拉起失败: {exc}")
        return False


def start_detached(command: str) -> bool:
    """优先用 WMI 创建进程（新进程挂在 WmiPrvSE 名下，彻底脱离我们的树/作业）。"""
    if job_guard._wmi_start(command):
        return True
    return _popen_detached(command)


def spawn_for_current_process() -> bool:
    """主实例启动完成后调用：给自己派一个看门狗。"""
    if os.environ.get(DISABLE_ENV) == "1":
        return False
    if is_watchdog_invocation(sys.argv):
        return False
    command = self_command([WATCHDOG_FLAG, PARENT_ARG, str(os.getpid())])
    ok = start_detached(command)
    _log(f"看门狗{'已派出' if ok else '派出失败'}: 主进程 pid={os.getpid()}")
    return ok


def mark_healthy() -> None:
    """稳定跑了足够久 → 清空重启计数。

    否则一天里几次互不相干的偶发崩溃会攒够 3 次，被误判成"崩溃循环"而拒绝再拉起。
    """
    if read_state().get("restarts"):
        write_state({})
        _log("主进程已稳定运行，清空重启计数")


# ---------------------------------------------------------------- 主循环

def run_watchdog(argv: list[str]) -> int:
    """``--watchdog`` 模式的全部逻辑；返回进程退出码。"""
    pid = parent_pid_from(argv)
    if pid is None:
        _log("没有 --watchdog-parent，直接退出")
        return 0

    mutex = _acquire_single_mutex()
    if mutex is None:
        _log("已有一个看门狗在运行，本进程退出")
        return 0
    try:
        return _watch(pid)
    finally:
        # 放开互斥量：本进程退出后，下一轮看门狗（重启出来的主实例派出的）才能接手
        try:
            _kernel32().CloseHandle(mutex)
        except OSError:
            pass


def _watch(pid: int) -> int:
    _log(f"开始盯 pid={pid}")
    exit_code = wait_for_exit(pid)
    if exit_code is None:
        _log(f"打不开 pid={pid} 的句柄（进程可能已不存在），退出")
        return 0

    code_text = "未知（读不出退出码）" if exit_code == UNKNOWN_EXIT else f"0x{exit_code & 0xFFFFFFFF:08X}"
    _log(f"主进程 pid={pid} 结束，退出码={code_text}")
    if not should_restart(exit_code):
        _log("判定为正常退出，不重启")
        return 0

    state = read_state()
    if not restart_allowed(state):
        message = (
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} 最近 {int(CRASH_WINDOW_SEC)} 秒内已连续重启 "
            f"{len(restart_history(state))} 次，判定为崩溃循环，停止自动重启。\n"
            f"最后一次退出码=0x{exit_code & 0xFFFFFFFF:08X}（pid={pid}）。"
            f"请查看 app.log / crash.log。\n"
        )
        try:
            crash_loop_file().parent.mkdir(parents=True, exist_ok=True)
            with open(crash_loop_file(), "a", encoding="utf-8") as fh:
                fh.write(message)
        except OSError:
            pass
        _log("触发崩溃循环限流，不重启")
        return 2

    time.sleep(RESTART_DELAY_SEC)
    command = self_command()
    ok = start_detached(command)
    if ok:
        write_state(record_restart(state))
        _log(f"已重新拉起: {command}")
    else:
        _log(f"重新拉起失败: {command}")
    return 0 if ok else 3


def main(argv: list[str]) -> int:
    return run_watchdog(argv)
