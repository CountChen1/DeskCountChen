"""桌面分类悬浮图标层（独立桌面子窗口，不改面板与分类数据）。

本包只依赖现有 PySide6 / ctypes / 标准库，不新增第三方依赖；
所有 Win32 边界集中在 :mod:`app.win32.desktop_host`，且遵循"失败不抛异常"约定。
"""

from __future__ import annotations

# 布局模式。MODE_FREE 仅用于读取旧版“自由拖动布局”配置，不再作为新产品布局展示。
MODE_FREE = "free"
MODE_ROW = "row"
MODE_COLUMN = "column"
MODE_RING = "ring"
MODES = (MODE_FREE, MODE_ROW, MODE_COLUMN, MODE_RING)
LAYOUT_MODES = (MODE_ROW, MODE_COLUMN, MODE_RING)

MODE_LABELS = {
    MODE_FREE: "旧版自由位置",
    MODE_ROW: "横向长条",
    MODE_COLUMN: "竖向长条",
    MODE_RING: "圆环",
}

__all__ = [
    "MODE_FREE",
    "MODE_ROW",
    "MODE_COLUMN",
    "MODE_RING",
    "MODES",
    "LAYOUT_MODES",
    "MODE_LABELS",
]
