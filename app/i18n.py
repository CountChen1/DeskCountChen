"""Qt 自带控件的简体中文翻译（取色框、标准按钮等）。

Qt 自己的界面文字——QColorDialog 的 "Select Color / Basic colors / Pick Screen
Color"、标准按钮的 OK / Cancel——默认是英文。加载 Qt 随附的 ``qtbase_zh_CN.qm``
即可全部变中文；打包时由 ``tools/build_dist.py`` 把这个文件带进 ``translations``。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QTranslator

logger = logging.getLogger(__name__)

TRANSLATION_NAME = "qtbase_zh_CN.qm"

# 必须持有引用：QTranslator 被回收后翻译就失效了
_translator: QTranslator | None = None


def translation_file() -> Path | None:
    """找到 Qt 简体中文翻译文件；找不到返回 None（程序照常运行，只是对话框显示英文）。"""
    candidates: list[Path] = []
    bundle = getattr(sys, "_MEIPASS", None)  # PyInstaller 打包态的运行时目录
    if getattr(sys, "frozen", False) and bundle:
        candidates.append(Path(bundle) / "translations" / TRANSLATION_NAME)
    try:
        library_path = getattr(QLibraryInfo, "LibraryPath", None) or QLibraryInfo
        candidates.append(
            Path(QLibraryInfo.path(library_path.TranslationsPath)) / TRANSLATION_NAME
        )
    except Exception:  # noqa: BLE001
        pass
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def install_qt_translator(app) -> bool:
    """给 QApplication 装上 Qt 的简体中文翻译；返回是否成功。"""
    global _translator
    path = translation_file()
    if path is None:
        logger.info("未找到 Qt 中文翻译文件 %s，Qt 自带对话框将显示英文", TRANSLATION_NAME)
        return False
    translator = QTranslator(app)
    if not translator.load(str(path)):
        logger.warning("Qt 中文翻译加载失败: %s", path)
        return False
    app.installTranslator(translator)
    _translator = translator
    logger.info("Qt 自带对话框已切换为中文: %s", path)
    return True
