"""内置"风格图标"素材表（随包携带，见 ``icon_presets/``）。

素材是 12 类常见应用分类 × 5 套风格的方图（384×384 PNG，圆角底板 + 透明外圈），
放进来给"图标设置 → 风格选择"浮窗一键换图标用。**不写进用户数据目录**：只读，
由 ``icon_presets/<style>/<slug>.png`` 提供，frozen 态从 PyInstaller 的
``_MEIPASS``（即 ``_internal``）里取。

约定：
- ``style`` 用英文 id（neon / clay / flat / pixel / sticker），显示名走 :data:`STYLE_NAMES`；
- ``slug`` 是分类语义（game / media / ...），与用户分类的**中文名**通过
  :func:`slug_for_label` 对应。用户改了分类名就匹配不到，浮窗只少一个"本类"标记，
  不影响挑图。
"""

from __future__ import annotations

import sys
from pathlib import Path

#: 五套风格的 id 与显示名（顺序即浮窗里的排列）
STYLES: tuple[tuple[str, str], ...] = (
    ("neon", "霓虹玻璃"),
    ("clay", "马卡龙黏土"),
    ("flat", "扁平线描"),
    ("pixel", "像素复古"),
    ("sticker", "动漫贴纸"),
)

STYLE_IDS: tuple[str, ...] = tuple(style for style, _ in STYLES)
STYLE_NAMES: dict[str, str] = {style: name for style, name in STYLES}

#: 素材覆盖的分类（slug, 中文名）
PRESET_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("game", "游戏加速"),
    ("media", "影音娱乐"),
    ("study", "工作学习"),
    ("social", "社交通讯"),
    ("system", "系统硬件"),
    ("download", "文档下载"),
    ("ai", "AI 工具"),
    ("dev", "开发与终端"),
    ("design", "图形与创作"),
    ("network", "网络与代理"),
    ("tools", "生活工具"),
    ("finance", "财务办公"),
)

CATEGORY_NAMES: dict[str, str] = {slug: name for slug, name in PRESET_CATEGORIES}

_RESOURCE_DIR_NAME = "icon_presets"


def resource_root() -> Path:
    """素材根目录：打包态取 ``_MEIPASS``，源码态取仓库根。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base)
    return Path(__file__).resolve().parents[2]


def presets_dir() -> Path:
    return resource_root() / _RESOURCE_DIR_NAME


def _norm(text: object) -> str:
    """分类名归一化：去空格 / 全角空格，方便 "AI 工具" 与 "AI工具" 都匹配上。"""
    return str(text or "").replace(" ", "").replace("\u3000", "").strip().lower()


_NORM_TO_SLUG: dict[str, str] = {_norm(name): slug for slug, name in PRESET_CATEGORIES}


def slug_for_label(label: object) -> str | None:
    """分类中文名 → 素材 slug；没有对应素材时返回 ``None``。"""
    return _NORM_TO_SLUG.get(_norm(label))


def icon_path(style: str, slug: str) -> Path:
    """某风格 × 某分类的素材路径（不保证文件存在，用 :func:`available` 判断）。"""
    return presets_dir() / str(style) / f"{slug}.png"


def available() -> bool:
    """素材是否齐全（缺素材时浮窗直接不弹，退回原来的"选择图片"）。"""
    return presets_dir().is_dir() and any(presets_dir().rglob("*.png"))


def icons_in_style(style: str) -> list[tuple[str, str, Path]]:
    """某风格下的全部素材：``[(slug, 中文名, 路径), ...]``（按 :data:`PRESET_CATEGORIES` 顺序）。"""
    out: list[tuple[str, str, Path]] = []
    for slug, name in PRESET_CATEGORIES:
        path = icon_path(style, slug)
        if path.is_file():
            out.append((slug, name, path))
    return out


def describe() -> list[tuple[str, str, int]]:
    """``[(style_id, 显示名, 素材张数), ...]``：给浮窗和自检用。"""
    return [(style, STYLE_NAMES[style], len(icons_in_style(style))) for style in STYLE_IDS]
