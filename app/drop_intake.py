"""拖到桌面分类图标上松手 = 把文件收进该分类指向的文件夹。

用户口径（2026-12-22，含当日实测修正）：

* 抽屉面板点一下就失焦消失，当不了拖放目标；所以落点是**桌面上那个分类图标**。
* 默认一律是**复制**——和拖放时系统显示的"复制"字样保持一致，**原文件不会被拿走**：
  拖来的是快捷方式（``.lnk`` / ``.url``）→ 复制一份进分类文件夹；
  拖来的是 exe、文档、文件夹这类真东西 → 原件不动，在分类文件夹里生成一个
  指向它的快捷方式。
* 只有按住 **Shift** 才是"剪切"：原件搬进分类文件夹（快捷方式也是搬走）。
* 名字撞了就加 `` (2)``、`` (3)``，不覆盖已有文件。
* 源文件本来就在这个文件夹里 → 跳过（不能自己搬自己）。
* 拖进来的是本程序自己 → 跳过。

本模块只做纯文件操作（不碰 Qt、不碰 COM 创建快捷方式的那层，``make_link``
由外部注入），方便在 offscreen 单测里跑。
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = [
    "SHORTCUT_SUFFIXES",
    "IntakeResult",
    "intake",
    "unique_path",
]

# 视为"已经是快捷方式"的后缀：这类文件直接搬/复制，不再为它生成指向它的快捷方式
SHORTCUT_SUFFIXES = {".lnk", ".url"}


@dataclass
class IntakeResult:
    """一次拖放收纳的结果（全部按路径记录，便于测试与日志）。"""

    moved: list[Path] = field(default_factory=list)
    copied: list[Path] = field(default_factory=list)
    linked: list[Path] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    failed: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        """分类文件夹里是否真的多了东西（决定要不要刷新面板）。"""
        return bool(self.moved or self.copied or self.linked)

    @property
    def total(self) -> int:
        return len(self.moved) + len(self.copied) + len(self.linked)

    def summary(self) -> str:
        """一句话结果，用于图标旁边的操作提示。"""
        parts: list[str] = []
        if self.moved:
            parts.append(f"移入 {len(self.moved)} 个")
        if self.copied:
            parts.append(f"复制 {len(self.copied)} 个")
        if self.linked:
            parts.append(f"新建快捷方式 {len(self.linked)} 个")
        if self.failed:
            parts.append(f"失败 {len(self.failed)} 个")
        if self.skipped:
            parts.append(f"跳过 {len(self.skipped)} 个")
        return "　".join(parts) if parts else "没有可收纳的内容"


def unique_path(folder: Path, name: str) -> Path:
    """``folder/name`` 已被占用时，依次试 ``name (2)``、``name (3)``…"""
    target = folder / name
    if not target.exists():
        return target
    stem = Path(name).stem
    suffix = Path(name).suffix
    index = 2
    while True:
        candidate = folder / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
        index += 1
        if index > 9999:  # 病态情况：别死循环
            raise RuntimeError(f"同名文件太多，无法命名: {name}")


def _is_inside(path: Path, folder: Path) -> bool:
    try:
        return path.resolve().parent == folder.resolve()
    except OSError:
        return False


def _move(src: Path, dest: Path) -> None:
    shutil.move(str(src), str(dest))


def _copy(src: Path, dest: Path) -> None:
    if src.is_dir():
        shutil.copytree(str(src), str(dest))
    else:
        shutil.copy2(str(src), str(dest))


def intake(
    folder: Path,
    paths,
    *,
    copy_mode: bool = True,
    move_original: bool = False,
    make_link=None,
    app_paths=(),
) -> IntakeResult:
    """把 ``paths`` 收进 ``folder``（分类文件夹）。

    参数
    ----
    copy_mode
        默认 True：快捷方式复制进来，**原文件留在原处**（与拖动时显示的"复制"一致）。
    move_original
        True = 按住 Shift 的"剪切"：快捷方式与真文件都把原件搬进分类文件夹。
    make_link
        ``make_link(dest, target) -> None``，默认使用 Win32 的
        :func:`app.win32.shell_link.create_shortcut`（延迟导入，纯测试可注入假实现）。
    app_paths
        需要跳过的"本程序文件"路径集合（exe / 程序目录）。
    """
    result = IntakeResult()
    dest_folder = Path(folder)
    if not dest_folder.is_dir():
        for raw in paths:
            result.failed.append((Path(str(raw)), "分类文件夹不存在"))
        return result

    skip_set = set()
    for item in app_paths:
        try:
            skip_set.add(Path(str(item)).resolve())
        except OSError:
            pass

    link = make_link
    if link is None:
        from app.win32.shell_link import create_shortcut

        def link(dest, target):  # noqa: ANN001 - 与 create_shortcut 对齐
            create_shortcut(Path(dest), str(target))

    for raw in paths:
        src = Path(str(raw))
        try:
            if not src.exists():
                result.failed.append((src, "源文件已不存在"))
                continue
            if skip_set and src.resolve() in skip_set:
                result.skipped.append((src, "这是本程序自己"))
                continue
            if _is_inside(src, dest_folder):
                result.skipped.append((src, "已经在分类文件夹里"))
                continue
            if src.resolve() == dest_folder.resolve():
                result.skipped.append((src, "就是分类文件夹本身"))
                continue

            is_shortcut = src.suffix.lower() in SHORTCUT_SUFFIXES
            if is_shortcut or move_original:
                dest = unique_path(dest_folder, src.name)
                # 只有明确按住 Shift（move_original）才搬原件；其余一律复制
                if copy_mode and not move_original:
                    _copy(src, dest)
                    result.copied.append(dest)
                else:
                    _move(src, dest)
                    result.moved.append(dest)
            else:
                name = f"{src.stem if src.is_file() else src.name}.lnk"
                dest = unique_path(dest_folder, name)
                link(dest, src)
                result.linked.append(dest)
        except Exception as exc:  # noqa: BLE001 - 单个条目失败不影响其它条目
            logger.warning("拖放收纳失败: %s (%s)", src, exc)
            result.failed.append((src, str(exc)))

    logger.info(
        "拖放收纳到 %s：移动 %d / 复制 %d / 新建快捷方式 %d / 跳过 %d / 失败 %d",
        dest_folder, len(result.moved), len(result.copied), len(result.linked),
        len(result.skipped), len(result.failed),
    )
    return result
