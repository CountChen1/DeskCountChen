"""分类图标"图案一样大"回归（3.4.5）。

用户反馈：应用至全局调图标大小时，有的图标偏大、有的偏小，但同类之间一样大。
根因是每张 384×384 的分类图自带透明留白不同（实测图案只占 77%~91%），按整张
方图缩放上屏，留白多的就显得小。这里锁死"按 alpha 裁到图案、补成正方形、按
固定比例顶满盒子"的行为。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter

from tests.qt_support import qt_app

from app.icon_provider import (
    ICON_INK_RATIO,
    IconCache,
    content_rect,
    normalize_icon_image,
)

PX = 100


def _image_with_block(size: int, block: QRect) -> QImage:
    """造一张透明底、只在 ``block`` 处画实心块的图。"""
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.fillRect(block, QColor("#3BA7FF"))
    painter.end()
    return img


class ContentRectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = qt_app()

    def test_content_rect_ignores_transparent_margin(self) -> None:
        img = _image_with_block(200, QRect(10, 20, 60, 40))
        self.assertEqual(content_rect(img), QRect(10, 20, 60, 40))

    def test_content_rect_none_when_fully_transparent(self) -> None:
        img = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        self.assertIsNone(content_rect(img))


class NormalizeIconImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = qt_app()

    def _ink(self, img: QImage) -> QRect | None:
        return content_rect(img)

    def test_padded_image_fills_ink_box(self) -> None:
        """图案只占 30% 的图，规范化后图案要顶到 92% 的盒子。"""
        img = _image_with_block(200, QRect(70, 70, 60, 60))
        out = normalize_icon_image(img, PX)
        self.assertIsNotNone(out)
        self.assertEqual((out.width(), out.height()), (PX, PX))
        ink = self._ink(out)
        expected = round(PX * ICON_INK_RATIO)
        for got in (ink.width(), ink.height()):
            self.assertLessEqual(abs(got - expected), 2, f"图案边长 {got} != {expected}")

    def test_two_images_with_different_padding_end_same_size(self) -> None:
        """留白多的和留白少的，规范后图案尺寸必须一致（本次 bug 的正题）。"""
        dense = _image_with_block(384, QRect(18, 18, 348, 348))
        loose = _image_with_block(384, QRect(45, 45, 294, 294))
        a = self._ink(normalize_icon_image(dense, PX))
        b = self._ink(normalize_icon_image(loose, PX))
        self.assertLessEqual(abs(a.width() - b.width()), 2)
        self.assertLessEqual(abs(a.height() - b.height()), 2)

    def test_aspect_ratio_is_kept(self) -> None:
        """宽图不许被拉成正方形：宽度顶满，高度按比例。"""
        img = _image_with_block(200, QRect(20, 80, 160, 40))
        ink = self._ink(normalize_icon_image(img, PX))
        self.assertLessEqual(abs(ink.width() - round(PX * ICON_INK_RATIO)), 2)
        self.assertLess(ink.height(), ink.width())

    def test_transparent_source_returns_none(self) -> None:
        img = QImage(64, 64, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        self.assertIsNone(normalize_icon_image(img, PX))


class _Cat:
    def __init__(self, image: str) -> None:
        self.image = image


class CategoryPixmapUsesNormalizeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = qt_app()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dbx_catimg_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.cache = IconCache()

    def _save(self, name: str, block: QRect) -> str:
        path = self.root / name
        _image_with_block(384, block).save(str(path))
        return str(path)

    def test_category_pixmap_ink_size_matches_across_images(self) -> None:
        dense = self._save("dense.png", QRect(18, 18, 348, 348))
        loose = self._save("loose.png", QRect(45, 45, 294, 294))
        a = content_rect(self.cache.category_pixmap(_Cat(dense), PX).toImage())
        b = content_rect(self.cache.category_pixmap(_Cat(loose), PX).toImage())
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        self.assertLessEqual(abs(a.width() - b.width()), 2)
        self.assertLessEqual(abs(a.height() - b.height()), 2)

    def test_missing_image_falls_back_to_default_icon(self) -> None:
        pm = self.cache.category_pixmap(_Cat(str(self.root / "nope.png")), PX)
        self.assertFalse(pm.isNull())
        self.assertEqual((pm.width(), pm.height()), (PX, PX))


if __name__ == "__main__":
    unittest.main()
