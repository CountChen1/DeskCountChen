"""删除分类前的"目测"：这个文件夹里到底装的是不是清一色快捷方式。

用户口径（2026-12-22 定）：删除分类图标时，

- 指向的文件夹里**全是快捷方式**（``.lnk`` / ``.url``）或者空目录 → 整目录进回收站；
- 只要有一个非快捷方式的东西（exe / 文档 / 图片 / **子文件夹**）→ 只删面板，
  文件夹一个字节都不动，并弹窗让用户自己去看。

与文件夹在哪个盘、哪个位置无关：只看内容。唯一的例外是盘符根 / 系统目录这种
"删错就是灾难"的位置，直接拒绝整目录删除。

纯函数 + 一次目录列举，便于单测（单测用临时目录，不碰真机盘）。
"""

from __future__ import annotations

import os
from pathlib import Path

# 算作"快捷方式"的后缀：.lnk 是文件快捷方式，.url 是网页快捷方式
SHORTCUT_SUFFIXES = frozenset({".lnk", ".url"})

VERDICT_EMPTY = "empty"        # 空目录
VERDICT_SHORTCUTS = "shortcuts"  # 全是快捷方式
VERDICT_MIXED = "mixed"        # 含非快捷方式
VERDICT_UNKNOWN = "unknown"    # 读不了（权限 / 盘掉线）

# 提示语（与使用说明.txt 保持一致，改动要两边一起改）
MIXED_NOTICE = (
    "由于该图标指向的文件夹里有非快捷方式的文件，请你手动去查看，"
    "本操作只删除该面板，不删除你的文件夹。"
)
MIXED_NOTICE_FOOTNOTE = "如果该图标指向的文件夹里存放的全都是快捷方式，那么不会弹出这条提示。"


def _protected_roots() -> list[Path]:
    """明确的"禁区"：盘符根 + 系统目录 + 用户主目录。"""
    roots: list[Path] = []
    for key in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)",
                "ProgramW6432", "ProgramData", "USERPROFILE"):
        value = os.environ.get(key, "").strip()
        if value:
            roots.append(Path(value))
    # 各盘符根（C:\ / D:\ ...）
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        roots.append(Path(f"{letter}:\\"))
    return roots


def protected_reason(folder: str | Path) -> str:
    """该文件夹是否属于"不许整目录删"的位置；不是则返回空串。"""
    try:
        path = Path(str(folder))
        resolved = path.resolve()
    except (OSError, ValueError, RuntimeError):
        return ""
    def same(a: Path, b: Path) -> bool:
        return str(a).rstrip("\\/").casefold() == str(b).rstrip("\\/").casefold()

    for root in _protected_roots():
        try:
            root_resolved = root.resolve()
        except (OSError, ValueError, RuntimeError):
            root_resolved = root
        if same(resolved, root_resolved):
            return f"这是系统 / 盘符根目录：{resolved}"
    return ""


def classify_folder(folder: str | Path) -> tuple[str, list[str]]:
    """看一眼文件夹里的直接内容。

    Returns:
        ``(结论, 非快捷方式条目名列表)``。结论取 ``VERDICT_*`` 之一；
        子文件夹一律算非快捷方式（程序只看一层，不敢替你递归判断）。
    """
    path = Path(str(folder))
    try:
        entries = list(path.iterdir())
    except OSError:
        return VERDICT_UNKNOWN, []
    others: list[str] = []
    for entry in entries:
        try:
            is_dir = entry.is_dir()
        except OSError:
            is_dir = True
        if is_dir:
            others.append(entry.name)
            continue
        if entry.suffix.lower() in SHORTCUT_SUFFIXES:
            continue
        others.append(entry.name)
    if others:
        return VERDICT_MIXED, sorted(others)
    if entries:
        return VERDICT_SHORTCUTS, []
    return VERDICT_EMPTY, []
