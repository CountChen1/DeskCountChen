"""开机自启动：写当前用户注册表 Run 项，登录 Windows 后自动拉起本程序。

为什么用 ``HKCU\\...\\Run`` 而不是启动文件夹里的 ``.lnk``：
- 只碰当前用户、**不需要管理员权限**，也不动桌面；
- 不依赖 COM 建快捷方式，失败面小（不装 pywin32 也能用）；
- 卸载/关闭时删一个值就干净，用户还能在「任务管理器 → 启动」里直接禁用。

写入的值形如 ``"C:\\Apps\\DeskCountChen\\DeskCountChen.exe"``；源码态则写
``"<venv>\\Scripts\\pythonw.exe" "<仓库>\\main.py"``（无控制台窗口）。

所有函数失败都只记日志、返回真实状态，不抛给调用方——开机自启动配置不该
把整个设置面板搞崩。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from app import paths

logger = logging.getLogger(__name__)

# 当前用户注册表启动项（不用 HKLM，避免要管理员权限）
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "DeskCountChen"


def launch_command() -> str:
    """要写进注册表的命令行（带引号，路径有空格也安全）。"""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable)}"'
    python_dir = Path(sys.executable).parent
    pythonw = python_dir / "pythonw.exe"
    exe = pythonw if pythonw.is_file() else Path(sys.executable)
    entry = paths.APP_ROOT / "main.py"
    return f'"{exe}" "{entry}"'


def registered_command() -> str:
    """注册表里现在的启动命令（没有该项返回 ""）。"""
    try:
        import winreg
    except ImportError:  # 非 Windows：当作没开
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, VALUE_NAME)
    except OSError:
        return ""
    return str(value or "").strip()


def is_enabled() -> bool:
    """是否已经登记为开机自启动。"""
    return bool(registered_command())


def enable() -> None:
    """写入 Run 项（已存在则覆盖为当前 exe 路径，换目录后仍正确）。"""
    import winreg

    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, launch_command())


def disable() -> None:
    """删除 Run 项（没有该项也视为成功）。"""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, VALUE_NAME)
    except FileNotFoundError:
        pass


def set_enabled(enabled: bool) -> bool:
    """开/关开机自启动，返回**真实**的最终状态（失败时与请求值可能不同）。"""
    want = bool(enabled)
    try:
        if want:
            enable()
            logger.info("已开启开机自启动: %s", launch_command())
        else:
            disable()
            logger.info("已关闭开机自启动")
    except Exception as exc:  # noqa: BLE001 - 安全软件/组策略可能拒绝写注册表
        logger.warning("设置开机自启动失败（want=%s）: %s", want, exc)
    real = is_enabled()
    if real != want:
        logger.warning("开机自启动状态与请求不一致：请求=%s 实际=%s", want, real)
    return real
