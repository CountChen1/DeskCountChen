"""退出诊断：把"上一次是怎么退出的"自动记下来。

为什么要这个
------------
这个程序反复出现"突然没了"，而每次判断是崩了、被强杀、还是正常退出，都要人去
翻事件查看器、翻转储、比对日志时间戳。这里把它自动化：

1. 启动时写一份 ``exit_state.json``（pid / 启动时间 / 版本 / clean=False）；
2. 正常退出时改写成 ``clean=True`` + 退出原因；
3. 下次启动若发现上一份还是 ``clean=False``，说明上次**没走正常退出**，于是自动
   收集证据写入 ``last_exit.json``：app.log 尾部、crash.log 尾部、窗口期内的
   WER Id=1000 记录、最新的崩溃转储路径。

注意（重要）
------------
这一条是**本地排查工具**，收集的是本机路径与本机事件日志。发公开版本时不应带着
它——公开发布前把本模块顶部 ``ENABLED`` 置 False，或用 ``tools/build_dist.py
--public`` 打包（该开关会把 ``build_info.PUBLIC_RELEASE`` 写成 True，本模块自动
失效）。默认本地构建是开着的。
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from app import build_info, paths

# 发布公开版前改成 False（或直接用 build_dist.py --public）
ENABLED = True

# 证据采集的时间上限：启动流程不能被它拖住
WER_TIMEOUT_SEC = 8.0
LOG_TAIL_LINES = 40
CRASH_TAIL_LINES = 60


def enabled() -> bool:
    if not ENABLED:
        return False
    return not bool(getattr(build_info, "PUBLIC_RELEASE", False))


def _logs_dir() -> Path:
    return paths.LOGS_DIR


def state_path() -> Path:
    return _logs_dir() / "exit_state.json"


def report_path() -> Path:
    return _logs_dir() / "last_exit.json"


def _now_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _read_json(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write_json(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _tail(path: Path, lines: int) -> str:
    """读文件尾部若干行（文件不存在/读不动返回空串，绝不抛）。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = fh.readlines()
    except OSError:
        return ""
    return "".join(data[-lines:])


# ---------------------------------------------------------------- 启动/退出打点

def mark_start(version: str = "", build: str = "") -> dict | None:
    """写本次启动的状态；若上一份没收尾（clean=False），把它返回给调用方去分析。"""
    previous = _read_json(state_path())
    abnormal = previous if previous and previous.get("clean") is False else None
    _write_json(state_path(), {
        "pid": os.getpid(),
        "started_at": _now_text(),
        "started_ts": time.time(),
        "version": version,
        "build": build,
        "clean": False,
    })
    return abnormal


def mark_clean_exit(reason: str = "app.quit") -> None:
    """正常退出：覆盖状态文件。崩溃/被强杀时这一句不会执行。"""
    state = _read_json(state_path())
    state.update({"clean": True, "exit_reason": reason, "ended_at": _now_text()})
    _write_json(state_path(), state)


# ---------------------------------------------------------------- 证据采集

def _collect_wer(started_ts: float) -> str:
    """最近一条针对本程序的 Application Error(1000) 事件原文。"""
    command = [
        "wevtutil", "qe", "Application",
        '/q:*[System[(EventID=1000)]]', "/c:20", "/rd:true", "/f:text",
    ]
    try:
        proc = subprocess.run(
            command, capture_output=True, text=True, timeout=WER_TIMEOUT_SEC,
            encoding="utf-8", errors="replace", creationflags=0x08000000,
        )
    except Exception:  # noqa: BLE001 - 采集失败只是少一条证据
        return ""
    text = proc.stdout or ""
    for block in text.split("Event[")[1:]:
        if "DeskCountChen" in block:
            return "Event[" + block
    return ""


def _newest_dump(started_ts: float) -> str:
    """窗口期内最新的崩溃转储（%LOCALAPPDATA%\\CrashDumps）。"""
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "CrashDumps"
    try:
        candidates = sorted(
            (p for p in base.glob("DeskCountChen*.dmp") if p.stat().st_mtime >= started_ts - 5),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return ""
    return str(candidates[0]) if candidates else ""


def analyze_previous(previous: dict) -> Path:
    """把上一份"没收尾"的启动状态连同证据落成 last_exit.json。"""
    started_ts = float(previous.get("started_ts") or 0)
    payload = {
        "detected_at": _now_text(),
        "previous_run": previous,
        "log_dir": str(_logs_dir()),
        "app_log_tail": _tail(paths.LOG_FILE, LOG_TAIL_LINES),
        "crash_log_tail": _tail(_logs_dir() / "crash.log", CRASH_TAIL_LINES),
        "windows_error_event": _collect_wer(started_ts),
        "crash_dump": _newest_dump(started_ts),
        "watchdog_log_tail": _tail(_logs_dir() / "watchdog.log", 20),
    }
    _write_json(report_path(), payload)
    return report_path()


def summary() -> str:
    """给日志/命令行用的一行摘要。"""
    report = _read_json(report_path())
    if not report:
        return "没有非正常退出记录"
    prev = report.get("previous_run") or {}
    dump = report.get("crash_dump") or "无转储"
    event = "有" if report.get("windows_error_event") else "无"
    return (
        f"上一次运行（pid={prev.get('pid')}，{prev.get('started_at')}，"
        f"版本 {prev.get('version')}）未正常退出；事件日志记录={event}；转储={dump}"
    )


def report_text() -> str:
    """``--exit-report`` 的输出。"""
    path = report_path()
    if not path.exists():
        return "没有非正常退出记录（%s）" % path
    return path.read_text(encoding="utf-8", errors="replace")
