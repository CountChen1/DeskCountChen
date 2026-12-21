"""「要不要在桌面上建个本程序的快捷方式」提示（一共弹三次，之后永不再弹）。

为什么要有这个提示：程序靠桌面图标层工作，如果用户把桌面上的图标都删了，
又没记住程序目录，一旦重启后自启动失败，桌面上就"什么都没有"，很容易以为
软件坏了 / 被删了。所以第一次运行时提醒一次，用过一周、用过一个月再各提醒
一次，给用户留一条"从桌面就能重新打开"的退路。

口径（用户指定）：
- 第一次：程序目录创建之后首次运行（也就是刚解压完第一次打开）；
- 第二次：安装使用满 7 天；
- 第三次：安装使用满 30 天。
次数存在配置的 ``Settings.shortcut_tip_count``（0–3），满 3 永不再弹。

所有失败只记日志，不抛给主流程——提示框和建快捷方式都不该拖垮启动。
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from app.win32 import shell_link

logger = logging.getLogger(__name__)

__all__ = [
    "TIP_TITLE",
    "TIP_TEXT",
    "TIP_COUNT_MAX",
    "THRESHOLD_DAYS",
    "PROGRAM_DIR",
    "program_dir",
    "dir_created_at",
    "count_due",
    "next_due_at",
    "is_due",
    "shortcut_path",
    "ensure_desktop_shortcut",
    "launch_parts",
]

TIP_TITLE = "要不要在桌面上放一个快捷方式？"

TIP_TEXT = (
    "是否在桌面上创建一个快捷方式，防止电脑因意外关闭后，重启本程序自启动失败"
    "而导致桌面上没有任何图标。\n\n"
    "当然，你也可以现在记住本程序目录所在的位置，打开此电脑，你就可以按程序目录"
    "手动打开 DeskCountChen 程序。\n\n"
    "本提示大概会出现三次，之后永不弹出。"
)

# 已弹次数上限，以及每次弹出所需的"已使用天数"
TIP_COUNT_MAX = 3
THRESHOLD_DAYS: tuple[int, int, int] = (0, 7, 30)

SHORTCUT_NAME = "DeskCountChen"


def program_dir() -> Path:
    """程序目录：打包态 = exe 所在目录；源码态 = 仓库根。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


PROGRAM_DIR = program_dir()


def dir_created_at(path: Path | str | None = None) -> datetime | None:
    """目录的创建时间（Windows 上 st_ctime 就是创建时间）；拿不到返回 None。"""
    target = Path(path) if path is not None else program_dir()
    try:
        stamp = os.stat(target).st_ctime
    except OSError as exc:
        logger.debug("读程序目录创建时间失败 %s: %s", target, exc)
        return None
    try:
        return datetime.fromtimestamp(stamp)
    except (OverflowError, OSError, ValueError):
        return None


def count_due(count: int, created_at: datetime | None, now: datetime | None = None) -> bool:
    """第 ``count`` 次提示（0 起算）现在是否到期。

    ``created_at`` 为 None（读不到目录创建时间）时按"刚到第一次"处理：只弹第一次，
    不因为系统拿不到时间就一次都不弹。
    """
    if count < 0 or count >= TIP_COUNT_MAX:
        return False
    if created_at is None:
        return count == 0
    moment = now or datetime.now()
    elapsed = moment - created_at
    return elapsed >= timedelta(days=THRESHOLD_DAYS[count])


def next_due_at(count: int, created_at: datetime | None) -> datetime | None:
    """下一次该弹提示的时间点（用于日志/排查；count 已满返回 None）。"""
    if created_at is None or count < 0 or count >= TIP_COUNT_MAX:
        return None
    return created_at + timedelta(days=THRESHOLD_DAYS[count])


def is_due(count: int, created_at: datetime | None, now: datetime | None = None) -> bool:
    """``count`` 次已弹过之后，是否还有该弹的下一次。"""
    return count_due(count, created_at, now)


def shortcut_path(desktop: Path | None = None) -> Path | None:
    """桌面上的快捷方式目标路径（桌面目录拿不到时返回 None）。"""
    base = desktop if desktop is not None else shell_link.desktop_dir()
    if base is None:
        return None
    return Path(base) / f"{SHORTCUT_NAME}.lnk"


def launch_parts() -> tuple[str, str, str]:
    """(target, arguments, working_dir)：打包态直接指 exe；源码态指 pythonw + main.py。"""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return str(exe), "", str(exe.parent)
    python_exe = Path(sys.executable).resolve()
    pythonw = python_exe.parent / "pythonw.exe"
    runner = pythonw if pythonw.is_file() else python_exe
    entry = program_dir() / "main.py"
    return str(runner), f'"{entry}"', str(entry.parent)


def ensure_desktop_shortcut() -> Path | None:
    """在**真实**桌面上建/重建指向本程序的快捷方式；成功返回 .lnk 路径。"""
    dest = shortcut_path()
    if dest is None:
        logger.warning("找不到桌面目录，桌面快捷方式未创建")
        return None
    target, arguments, working_dir = launch_parts()
    ok = shell_link.create_shortcut(
        dest,
        target,
        arguments=arguments,
        working_dir=working_dir,
        description="DeskCountChen 桌面图标收纳",
    )
    if not ok:
        logger.warning("桌面快捷方式创建失败: %s", dest)
        return None
    logger.info("已在桌面创建快捷方式: %s → %s %s", dest, target, arguments)
    return dest
