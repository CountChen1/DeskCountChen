"""随包「使用说明.txt」：第一次用的人照着做就能跑起来。

文件放在**程序所在目录**（和 exe 同级，随压缩包一起分发）。托盘右键菜单里的
「使用说明」就是用系统默认程序打开它；万一被用户删了，这里会按内置文案补写
一份，保证菜单永远点得开。
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from app import brand

logger = logging.getLogger(__name__)

GUIDE_FILENAME = "使用说明.txt"

GUIDE_TEXT = """\
{product} 使用说明
=================

一、先想清楚一件事
------------------
本程序不"替你"建文件夹，也不往系统里到处写东西。它只做一件事：
把你指定的某个文件夹，变成一个能放在桌面上的分类图标；点图标，
就把它里面的快捷方式整整齐齐弹出来。

所以第一步永远是：自己先建好文件夹，再让图标指向它。


二、第一次使用（照着做）
------------------------
1. 选一个你常用的地方（比如 D:\\我的分类），新建一个总文件夹，名字随你，
   例如 D:\\我的分类。

2. 在这个总文件夹里，按你的使用习惯建几个子文件夹，文件夹名就是分类名。
   例如：
       D:\\我的分类\\社交通讯
       D:\\我的分类\\工作学习
       D:\\我的分类\\游戏娱乐

3. 把对应软件的快捷方式拖进对应的子文件夹：
   微信、QQ 的快捷方式放进「社交通讯」；Office、PDF 阅读器放进「工作学习」；
   游戏快捷方式放进「游戏娱乐」。

4. 在这个子文件夹的上一级（也就是 D:\\我的分类 里），新建一个指向本程序
   的桌面快捷方式（安装包里就有，复制过去也行）。

5. 运行本程序 → 右下角托盘图标右键 →「新建图标指向路径…」，
   选中刚才建的子文件夹（例如 D:\\我的分类\\社交通讯）。

6. 桌面上就会出现一个「社交通讯」分类图标。之后点它，抽屉面板弹出，
   里面的图标就是该子文件夹里的快捷方式。再按第 5 步把别的子文件夹
   一个个加成图标即可。


三、日常使用小技巧
------------------
· 想加东西：直接把文件 / 快捷方式拖到桌面上那个**分类图标**上松手，
  就会收进它指向的文件夹。默认是**复制**，原文件留在原处：
  - 拖的是快捷方式（.lnk / .url）：复制一份进分类文件夹。
  - 拖的是 exe、文档、文件夹：原件不动，只在分类文件夹里生成一个指向它的
    快捷方式。
  - 想让原件"搬"进去（剪切）：拖的时候按住 Shift。
· 图标位置、大小、圆角、背景、透明度、图标图片：右键桌面分类图标 → 设置。
· 托盘右键里还有「打开面板」「面板设置」，不依赖桌面图标也能用。


四、删除图标时的规则（重要）
----------------------------
在桌面面板上删掉一个分类图标时，本程序会先看这个图标指向的文件夹里装了什么：

· 里面全是快捷方式（或者是个空文件夹）：
  图标删掉的同时，这个文件夹也会被一起移入回收站（还能还原）。

· 里面只要有一个不是快捷方式的东西（exe、文档、图片、子文件夹都算）：
  只删图标，文件夹一个字节都不动，并弹提示让你自己去看一眼。
  这条规则跟文件夹放在哪个盘、哪个位置没有关系，只看里面装的是什么。

需要保留内容时，最稳的做法就是：往分类文件夹里放过任何真文件之后，
删图标前先自己确认一下里面的东西还要不要。
"""


def guide_path() -> Path:
    """使用说明.txt 的期望位置：程序所在目录（frozen 下是 exe 同级）。"""
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent.parent
    return base / GUIDE_FILENAME


def guide_text() -> str:
    return GUIDE_TEXT.format(product=brand.PRODUCT_NAME)


def ensure_guide_file(path: Path | None = None) -> Path:
    """确保使用说明.txt 存在（缺失就按内置文案补写），返回路径。

    只补写、不覆盖：用户自己改过的说明文件原样保留。
    """
    target = Path(path) if path is not None else guide_path()
    if target.is_file():
        return target
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(guide_text(), encoding="utf-8-sig", newline="\r\n")
        logger.info("已补写使用说明: %s", target)
    except OSError as exc:
        logger.warning("补写使用说明失败: %s (%s)", target, exc)
    return target


def open_guide() -> tuple[bool, str]:
    """用系统默认程序打开使用说明，返回 ``(是否成功, 提示语)``。"""
    target = ensure_guide_file()
    if not target.is_file():
        return False, f"使用说明文件缺失，请重新解压完整安装包。\n（应在：{target}）"
    try:
        os.startfile(str(target))  # noqa: S606 - Windows 专用，交给系统打开
        logger.info("已打开使用说明: %s", target)
        return True, ""
    except OSError as exc:
        logger.warning("打开使用说明失败: %s (%s)", target, exc)
        return False, f"没能打开使用说明：{exc}\n文件在这里：{target}"
