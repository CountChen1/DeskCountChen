"""删除分类前的"目测"与拖放收纳：纯函数级回归。

两件事都是用户 2026-12-22 定的口径，最怕被后面的改动悄悄改坏：

- ``category_cleanup``：只看一层直接内容；子文件夹一律算非快捷方式；
  盘符根 / 系统目录算禁区，拒绝整目录删除。
- ``drop_intake``：快捷方式搬进去，其它文件只建快捷方式（Shift 才搬原件），
  同名自动加 `` (2)``，源已在目标里要跳过。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app import category_cleanup, drop_intake


class ClassifyFolderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dbx_classify_")
        self.dir = Path(self._tmp.name)
        self.folder = self.dir / "分类"
        self.folder.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _touch(self, *names: str) -> None:
        for name in names:
            (self.folder / name).write_text("x", encoding="utf-8")

    def test_empty(self) -> None:
        self.assertEqual(category_cleanup.classify_folder(self.folder)[0],
                         category_cleanup.VERDICT_EMPTY)

    def test_shortcuts_only(self) -> None:
        self._touch("微信.lnk", "贴吧.url", "大写.LNK")
        self.assertEqual(category_cleanup.classify_folder(self.folder)[0],
                         category_cleanup.VERDICT_SHORTCUTS)

    def test_mixed_lists_others(self) -> None:
        self._touch("微信.lnk", "报价单.xlsx", "a.PNG")
        verdict, others = category_cleanup.classify_folder(self.folder)
        self.assertEqual(verdict, category_cleanup.VERDICT_MIXED)
        self.assertEqual(sorted(others), ["a.PNG", "报价单.xlsx"])

    def test_subfolder_counts_as_not_shortcut(self) -> None:
        self._touch("微信.lnk")
        (self.folder / "子目录").mkdir()
        verdict, others = category_cleanup.classify_folder(self.folder)
        self.assertEqual(verdict, category_cleanup.VERDICT_MIXED)
        self.assertEqual(others, ["子目录"])

    def test_missing_folder_is_unknown(self) -> None:
        self.assertEqual(
            category_cleanup.classify_folder(self.dir / "不存在")[0],
            category_cleanup.VERDICT_UNKNOWN,
        )

    def test_drive_root_is_protected(self) -> None:
        self.assertTrue(category_cleanup.protected_reason("C:\\"))
        self.assertTrue(category_cleanup.protected_reason(Path("D:\\")))

    def test_normal_folder_is_not_protected(self) -> None:
        self.assertEqual(category_cleanup.protected_reason(self.folder), "")


class DropIntakeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dbx_drop_")
        self.root = Path(self._tmp.name)
        self.folder = self.root / "分类"
        self.folder.mkdir()
        self.links: list[tuple[Path, Path]] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_link(self, dest, target) -> None:
        self.links.append((Path(dest), Path(target)))
        Path(dest).write_text("lnk", encoding="utf-8")

    def _file(self, name: str):
        path = self.root / name
        path.write_text("x", encoding="utf-8")
        return path

    def test_shortcut_is_moved_in(self) -> None:
        src = self._file("微信.lnk")
        result = drop_intake.intake(self.folder, [src], make_link=self._make_link)
        self.assertTrue((self.folder / "微信.lnk").is_file())
        self.assertFalse(src.exists(), "快捷方式默认是移动")
        self.assertEqual(len(result.moved), 1)
        self.assertTrue(result.changed)

    def test_shortcut_can_be_copied_with_ctrl(self) -> None:
        src = self._file("微信.lnk")
        result = drop_intake.intake(self.folder, [src], copy_mode=True,
                                    make_link=self._make_link)
        self.assertTrue((self.folder / "微信.lnk").is_file())
        self.assertTrue(src.exists(), "Ctrl 是复制，源文件要留着")
        self.assertEqual(len(result.copied), 1)

    def test_other_file_makes_shortcut_and_keeps_original(self) -> None:
        src = self._file("报价单.xlsx")
        result = drop_intake.intake(self.folder, [src], make_link=self._make_link)
        self.assertTrue(src.exists(), "默认不动原件")
        self.assertEqual([d.name for d, _t in self.links], ["报价单.lnk"])
        self.assertEqual(self.links[0][1], src)
        self.assertEqual(len(result.linked), 1)

    def test_shift_moves_original(self) -> None:
        src = self._file("报表.xlsx")
        result = drop_intake.intake(self.folder, [src], move_original=True,
                                    make_link=self._make_link)
        self.assertTrue((self.folder / "报表.xlsx").is_file())
        self.assertFalse(src.exists())
        self.assertEqual(len(result.moved), 1)
        self.assertEqual(self.links, [])

    def test_name_conflict_gets_numbered(self) -> None:
        (self.folder / "微信.lnk").write_text("old", encoding="utf-8")
        src = self._file("微信.lnk")
        drop_intake.intake(self.folder, [src], make_link=self._make_link)
        self.assertTrue((self.folder / "微信 (2).lnk").is_file())
        self.assertEqual((self.folder / "微信.lnk").read_text(encoding="utf-8"), "old",
                         "不许覆盖已有的")

    def test_unique_path_skips_existing(self) -> None:
        (self.folder / "a.txt").write_text("1", encoding="utf-8")
        (self.folder / "a (2).txt").write_text("2", encoding="utf-8")
        self.assertEqual(drop_intake.unique_path(self.folder, "a.txt").name, "a (3).txt")

    def test_source_already_inside_is_skipped(self) -> None:
        inside = self.folder / "微信.lnk"
        inside.write_text("x", encoding="utf-8")
        result = drop_intake.intake(self.folder, [inside], make_link=self._make_link)
        self.assertEqual(len(result.skipped), 1)
        self.assertFalse(result.changed)

    def test_app_itself_is_skipped(self) -> None:
        exe = self._file("CountChen.exe")
        result = drop_intake.intake(self.folder, [exe], make_link=self._make_link,
                                    app_paths=[exe])
        self.assertEqual(len(result.skipped), 1)
        self.assertEqual(self.links, [])

    def test_missing_source_is_reported(self) -> None:
        result = drop_intake.intake(self.folder, [self.root / "没有这个文件.exe"],
                                    make_link=self._make_link)
        self.assertEqual(len(result.failed), 1)
        self.assertFalse(result.changed)

    def test_missing_folder_fails_all(self) -> None:
        src = self._file("a.lnk")
        result = drop_intake.intake(self.root / "不存在", [src],
                                    make_link=self._make_link)
        self.assertEqual(len(result.failed), 1)

    def test_summary_mentions_counts(self) -> None:
        result = drop_intake.IntakeResult(moved=[Path("a")], linked=[Path("b")])
        self.assertIn("移入 1", result.summary())
        self.assertIn("新建快捷方式 1", result.summary())


if __name__ == "__main__":
    unittest.main()
