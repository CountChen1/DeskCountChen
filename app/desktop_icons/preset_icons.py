"""内置"风格图标"素材库（随包携带，见 ``icon_presets/``）。

这里只是一堆**可挑的图**，不跟任何分类名绑定：

- 分类是用户自己分的、名字自己取的，图标想用哪张就用哪张；
- 素材按 ``icon_presets/<style>/<文件名>.png`` 存放，同一套里按文件名排序展示；
- 想跟分类语义呼应，用户可以自己在同名那套里挑"看起来合适"的那张，
  程序不做任何"这个分类只能配这张图"的暗示（没有 slug 对应、没有"本类"标记）。

只读：不写进用户数据目录；frozen 态从 PyInstaller 的 ``_MEIPASS``（即
``_internal``）里取。

两批素材：
- 老的一套（neon / clay / flat / pixel / sticker）：各 12 张，384×384 PNG；
- 新换的 DesktopIconPack（soft / night / outline）：各 12 张，256×256 PNG，
  文件名统一成 01.png … 12.png（不带分类语义，谁都能随便用）。

每套张数不要求一样，:func:`icons_in_style` 按实际存在的文件返回。
"""

from __future__ import annotations

import sys
from pathlib import Path

#: 八套风格的 id 与显示名（顺序即浮窗里的排列）
STYLES: tuple[tuple[str, str], ...] = (
    ("neon", "霓虹玻璃"),
    ("clay", "马卡龙黏土"),
    ("flat", "扁平线描"),
    ("pixel", "像素复古"),
    ("sticker", "动漫贴纸"),
    ("soft", "柔彩渐变"),
    ("night", "霓虹暗夜"),
    ("outline", "描边贴纸"),
)

STYLE_IDS: tuple[str, ...] = tuple(style for style, _ in STYLES)
STYLE_NAMES: dict[str, str] = {style: name for style, name in STYLES}

_RESOURCE_DIR_NAME = "icon_presets"


def resource_root() -> Path:
    """素材根目录：打包态取 ``_MEIPASS``，源码态取仓库根。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base)
    return Path(__file__).resolve().parents[2]


def presets_dir() -> Path:
    return resource_root() / _RESOURCE_DIR_NAME


def available() -> bool:
    """有没有任何内置素材（一张都没有时浮窗不弹，退回"选择图片"）。"""
    return presets_dir().is_dir() and any(presets_dir().rglob("*.png"))


def icons_in_style(style: str) -> list[tuple[str, Path]]:
    """某风格下的全部图片：``[(文件名, 路径), ...]``，按文件名排序。

    只列真实存在的文件，张数各套不必相同；不看分类名，也不做任何归类。
    """
    folder = presets_dir() / str(style)
    if not folder.is_dir():
        return []
    return [(path.stem, path) for path in sorted(folder.glob("*.png")) if path.is_file()]


def describe() -> list[tuple[str, str, int]]:
    """``[(style_id, 显示名, 图片张数), ...]``：给浮窗和自检用。"""
    return [(style, STYLE_NAMES[style], len(icons_in_style(style))) for style in STYLE_IDS]
