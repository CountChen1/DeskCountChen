"""删除分类前的"目测"与拖放收纳：纯函数级回归。

两件事都是用户 2026-12-22 定的口径，最怕被后面的改动悄悄改坏：

- ``category_cleanup``：只看一层直接内容；子文件夹一律算非快捷方式；
  盘符根 / 系统目录算禁区，拒绝整目录删除。
- ``drop_intake``：快捷方式搬进去，其它文件只建快捷方式（Shift 才搬原件），
  同名自动加 `` (2)``，源已在目标里要跳过。
"""

from __future__ import annotations

import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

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

    def test_shortcut_is_copied_by_default(self) -> None:
        """默认复制：原文件必须留着（用户实测"拖完桌面快捷方式没了"）。"""
        src = self._file("微信.lnk")
        result = drop_intake.intake(self.folder, [src], make_link=self._make_link)
        self.assertTrue((self.folder / "微信.lnk").is_file())
        self.assertTrue(src.exists(), "默认是复制，源文件不许被拿走")
        self.assertEqual(len(result.copied), 1)
        self.assertEqual(result.moved, [])
        self.assertTrue(result.changed)

    def test_shift_moves_the_shortcut(self) -> None:
        """按住 Shift 才是剪切：快捷方式从原处搬走。"""
        src = self._file("微信.lnk")
        result = drop_intake.intake(self.folder, [src], copy_mode=False,
                                    move_original=True, make_link=self._make_link)
        self.assertTrue((self.folder / "微信.lnk").is_file())
        self.assertFalse(src.exists(), "Shift 是剪切")
        self.assertEqual(len(result.moved), 1)

    def test_copy_mode_flag_is_respected(self) -> None:
        src = self._file("网易云.lnk")
        result = drop_intake.intake(self.folder, [src], copy_mode=False,
                                    make_link=self._make_link)
        self.assertTrue((self.folder / "网易云.lnk").is_file())
        self.assertFalse(src.exists())
        self.assertEqual(len(result.moved), 1)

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


class ControllerDropIntakeTests(unittest.TestCase):
    """回归：拖放真的把文件放进去（3.3.0 首次上线把参数命名成 paths，
    遮蔽了 app.paths 模块，抛 AttributeError 整程序退出，用户拖完什么都没有）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dbx_ctrl_drop_")
        self.root = Path(self._tmp.name)
        self.folder = self.root / "社交通讯"
        self.folder.mkdir()
        src = self.root / "微信.lnk"
        src.write_text("x", encoding="utf-8")
        self.src = src

        from app import controller as controller_mod

        self.controller_mod = controller_mod
        self._patches = [
            mock.patch.object(controller_mod, "input_watch",
                              types.SimpleNamespace(control_key_down=lambda: False,
                                                    shift_key_down=lambda: False)),
            mock.patch.object(controller_mod, "QMessageBox"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def _controller(self):
        from app.controller import AppController

        cat = types.SimpleNamespace(id="cat_a", label="社交通讯", dir=str(self.folder))
        cfg = types.SimpleNamespace(find=lambda cid: cat if cid == "cat_a" else None,
                                    clear_deleted_dir=lambda key: False)
        ns = types.SimpleNamespace(
            cfg=cfg,
            folder_models={},
            refresh_category=lambda cid: self.refreshed.append(cid),
            refreshed_ok=True,
        )
        self.refreshed = ns.refreshed = []
        ns.accept_dropped_files = types.MethodType(
            AppController.accept_dropped_files, ns
        )
        ns._accept_dropped_files = types.MethodType(
            AppController._accept_dropped_files, ns
        )
        return ns

    def test_shortcut_lands_in_category_folder(self) -> None:
        ns = self._controller()
        ns.accept_dropped_files("cat_a", [str(self.src)])
        self.assertTrue((self.folder / "微信.lnk").is_file(),
                        "拖进来的快捷方式必须真的出现在分类文件夹里")
        self.assertTrue(self.src.exists(), "默认复制，桌面上的原件不许消失")
        self.assertEqual(self.refreshed, ["cat_a"], "放完要刷新面板数据")

    def test_unknown_category_is_ignored(self) -> None:
        ns = self._controller()
        ns.accept_dropped_files("nope", [str(self.src)])
        self.assertTrue(self.src.exists())
        self.assertEqual(self.refreshed, [])

    def test_empty_payload_does_nothing(self) -> None:
        ns = self._controller()
        ns.accept_dropped_files("cat_a", [])
        self.assertEqual(self.refreshed, [])

    def test_missing_folder_warns(self) -> None:
        ns = self._controller()
        self.folder.rmdir()
        ns.accept_dropped_files("cat_a", [str(self.src)])
        self.controller_mod.QMessageBox.warning.assert_called_once()
        self.assertTrue(self.src.exists())

    def test_exception_is_contained(self) -> None:
        """任何内部异常都不能冒到 Qt 事件循环（冒了整程序退出）。"""
        ns = self._controller()
        ns.cfg.find = lambda cid: (_ for _ in ()).throw(RuntimeError("炸了"))
        ns.accept_dropped_files("cat_a", [str(self.src)])
        self.controller_mod.QMessageBox.warning.assert_called_once()


if __name__ == "__main__":
    unittest.main()
