"""分类"指向的文件夹"相关的小工具（重命名同步改名 / 任意路径分类）。

第 7 批用户要求：
- 右键菜单里"重命名"改分类显示名时，**同时把指向的文件夹改成同名**；
- "新增图标指向路径"可以浏览任意文件夹，那个图标就指向该文件夹。

分类的 ``dir`` 平时是数据根下的**目录名**（相对），"指向任意路径"时存的是
**绝对路径**；两种都靠 :func:`resolve_category_dir` 归一成 :class:`Path`。
纯函数，不碰配置对象，便于单测。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

# 与"新建分类" / .lnk 命名保持一致的非法字符表
INVALID_FOLDER_CHARS = '\\/:*?"<>|'


def resolve_category_dir(dir_name: str, root: Path) -> Path:
    """分类实际目录：绝对路径原样使用，相对目录名拼在数据根下。"""
    text = str(dir_name or "")
    path = Path(text)
    if path.is_absolute():
        return path
    return Path(root) / text


def is_absolute_dir(dir_name: str) -> bool:
    """该分类的 dir 是不是"指向任意路径"（绝对路径）。"""
    return Path(str(dir_name or "")).is_absolute()


def safe_folder_name(label: str) -> str:
    """把分类名清洗成合法文件夹名（非法字符换成下划线，去掉首尾点 / 空格）。"""
    text = str(label or "")
    for ch in INVALID_FOLDER_CHARS:
        text = text.replace(ch, "_")
    text = "".join(ch for ch in text if ord(ch) >= 32)
    return text.strip().strip(".").strip()


def _unique_sibling(target: Path) -> Path:
    """同名文件夹已存在时追加 -2 / -3，绝不覆盖别人的文件夹。"""
    if not target.exists():
        return target
    index = 2
    while True:
        candidate = target.with_name(f"{target.name}-{index}")
        if not candidate.exists():
            return candidate
        index += 1


def folder_key(path: Any) -> Path | None:
    """文件夹的"身份"（解析后的绝对路径）；解析不了返回 None。"""
    try:
        return Path(str(path)).resolve()
    except (OSError, ValueError):
        return None


def registered_folder_keys(categories: Iterable[Any], root: Path) -> set[Path]:
    """已登记分类覆盖的文件夹集合（相对目录名与绝对路径统一按解析后比较）。

    用于避免"绝对路径登记过一次，启动扫描又按同类目录名再登记一次"的重复图标。
    """
    keys: set[Path] = set()
    for cat in categories:
        key = folder_key(resolve_category_dir(getattr(cat, "dir", ""), root))
        if key is not None:
            keys.add(key)
    return keys


def find_registered(categories: Iterable[Any], root: Path, folder: Any) -> Any | None:
    """这个文件夹已经登记成哪个分类了（没有就 None）。"""
    key = folder_key(folder)
    if key is None:
        return None
    for cat in categories:
        if folder_key(resolve_category_dir(getattr(cat, "dir", ""), root)) == key:
            return cat
    return None


def rename_category_dir(dir_name: str, root: Path, new_label: str) -> tuple[str, str]:
    """把分类指向的文件夹改成与新显示名同名。

    Args:
        dir_name: 当前 ``CategoryConfig.dir``（相对目录名或绝对路径）。
        root: 数据根（相对目录名时用它拼路径）。
        new_label: 新的分类显示名。

    Returns:
        ``(新的 dir 字符串, 提示语)``。文件夹不存在、无需改名时原样返回 ``dir``；
        真改了名会返回新路径，``提示语`` 说明是否因为重名追加了后缀。

    Raises:
        OSError: 改名失败（占用 / 无权限）；调用方只改显示名并提示用户。
    """
    old = resolve_category_dir(dir_name, root)
    if not old.is_dir():
        return dir_name, ""
    stem = safe_folder_name(new_label)
    if not stem or stem == old.name:
        return dir_name, ""
    target = _unique_sibling(old.with_name(stem))
    old.rename(target)
    if is_absolute_dir(dir_name):
        new_dir = str(target)
    else:
        new_dir = target.name
    note = "" if target.name == stem else f"同名文件夹已存在，已改名为「{target.name}」。"
    return new_dir, note
