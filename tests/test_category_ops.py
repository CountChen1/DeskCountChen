"""分类"指向的文件夹"工具函数单测（第 7 批）。

覆盖：
- ``safe_folder_name`` 清洗非法字符；
- ``rename_category_dir`` 把分类指向的文件夹改成与新名称同名（含相对目录名、
  绝对路径、重名追加后缀、目录不存在时原样返回）；
- ``resolve_category_dir`` 对绝对路径不拼数据根。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import category_ops  # noqa: E402


class SafeFolderNameTests(unittest.TestCase):
    def test_invalid_chars_become_underscore(self) -> None:
        self.assertEqual(category_ops.safe_folder_name('a/b\\c:d*e?f"g<h>i|j'), "a_b_c_d_e_f_g_h_i_j")

    def test_strips_spaces_and_dots(self) -> None:
        self.assertEqual(category_ops.safe_folder_name("  .工作资料. "), "工作资料")

    def test_empty_label(self) -> None:
        self.assertEqual(category_ops.safe_folder_name("   "), "")


class ResolveCategoryDirTests(unittest.TestCase):
    def test_relative_uses_root(self) -> None:
        root = Path("E:/desktopbox/data")
        self.assertEqual(category_ops.resolve_category_dir("常用", root), root / "常用")

    def test_absolute_ignores_root(self) -> None:
        root = Path("E:/desktopbox/data")
        path = category_ops.resolve_category_dir(r"C:\Users\user\Documents\清单", root)
        self.assertEqual(path, Path(r"C:\Users\user\Documents\清单"))
        self.assertTrue(category_ops.is_absolute_dir(r"C:\Users\user\Documents\清单"))


class RenameCategoryDirTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "旧名字").mkdir()
        (self.root / "旧名字" / "a.txt").write_text("x", encoding="utf-8")

    def test_relative_dir_is_renamed(self) -> None:
        new_dir, note = category_ops.rename_category_dir("旧名字", self.root, "新名字")
        self.assertEqual(new_dir, "新名字")
        self.assertEqual(note, "")
        self.assertTrue((self.root / "新名字" / "a.txt").is_file())
        self.assertFalse((self.root / "旧名字").exists())

    def test_absolute_dir_is_renamed_and_path_kept_absolute(self) -> None:
        folder = self.root / "旧名字"
        new_dir, _note = category_ops.rename_category_dir(str(folder), self.root, "新名字")
        self.assertEqual(Path(new_dir), self.root / "新名字")
        self.assertTrue(Path(new_dir).is_dir())

    def test_conflicting_name_gets_suffix(self) -> None:
        (self.root / "占用").mkdir()
        new_dir, note = category_ops.rename_category_dir("旧名字", self.root, "占用")
        self.assertEqual(new_dir, "占用-2")
        self.assertIn("占用-2", note)

    def test_missing_folder_is_left_alone(self) -> None:
        new_dir, note = category_ops.rename_category_dir("不存在", self.root, "随便")
        self.assertEqual((new_dir, note), ("不存在", ""))

    def test_same_name_does_nothing(self) -> None:
        new_dir, note = category_ops.rename_category_dir("旧名字", self.root, "旧名字")
        self.assertEqual((new_dir, note), ("旧名字", ""))
        self.assertTrue((self.root / "旧名字").is_dir())

    def test_label_becomes_invalid_safe_name(self) -> None:
        new_dir, _note = category_ops.rename_category_dir("旧名字", self.root, "A/B")
        self.assertEqual(new_dir, "A_B")


if __name__ == "__main__":
    unittest.main()
