"""删除分类图标：按指向文件夹的内容分流（2026-12-22 用户新口径）。

规则：

- 文件夹里清一色快捷方式（.lnk / .url）或空目录 → 图标删掉的同时，整目录进回收站；
- 只要有一个非快捷方式（doc / exe / 图片 / **子文件夹**）→ 只删面板，文件夹不动，
  并弹窗提示；该目录 key 记进 ``deleted_dirs``，启动扫描不许再把它登记回来；
- 与文件夹在哪个盘无关；
- 盘符根 / 系统目录这种位置永远只删面板（禁区兜底）。

删除失败（文件夹被占用等）→ 图标保留并提示，别让用户"点完图标没了、文件夹还在"。
"""

from __future__ import annotations

import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from app import category_cleanup, category_ops, paths
from app.config import AppConfig
from app.controller import AppController


def _fake(cfg: AppConfig) -> types.SimpleNamespace:
    """只带 ``delete_category`` / ``_ensure_categories`` 真正用到的属性。"""
    ns = types.SimpleNamespace(
        cfg=cfg,
        folder_models={},
        panel=None,
        active_cat_id=None,
        _schedule_save=lambda: None,
        _after_categories_changed=lambda: None,
    )
    ns._remove_category_entry = types.MethodType(AppController._remove_category_entry, ns)
    return ns


class DeleteCategoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dbx_delete_cat_")
        self.root = Path(self._tmp.name)
        self._old_root = paths.DATA_ROOT
        paths.DATA_ROOT = self.root
        self.cfg_path = self.root / ".config.json"
        for name in ("常用", "影音娱乐"):
            (self.root / name).mkdir()
        # 回收站操作在测试里换成假实现：只记事、不动真盘
        self.recycled: list[Path] = []
        self._recycle_patch = mock.patch(
            "app.controller.recycle.recycle",
            side_effect=lambda p: (self.recycled.append(Path(p)), (True, ""))[1],
        )
        self._recycle_patch.start()

    def tearDown(self) -> None:
        self._recycle_patch.stop()
        paths.DATA_ROOT = self._old_root
        self._tmp.cleanup()

    def _config(self) -> AppConfig:
        cfg = AppConfig(config_path=self.cfg_path)
        cfg.add_category("常用", "常用")
        cfg.add_category("影音娱乐", "影音娱乐")
        cfg.save()
        return cfg

    def _key(self, name: str) -> str:
        key = category_ops.folder_key(self.root / name)
        self.assertIsNotNone(key)
        return str(key)

    def _touch(self, *names: str) -> None:
        for name in names:
            (self.root / "影音娱乐" / name).write_text("x", encoding="utf-8")

    # -- 全是快捷方式 / 空 → 整目录进回收站 ---------------------------------

    def test_shortcuts_only_folder_goes_to_recycle_bin(self) -> None:
        cfg = self._config()
        self._touch("微信.lnk", "网易云.url")
        target = cfg.find_by_dir("影音娱乐")
        with mock.patch("app.controller.QMessageBox") as box:
            AppController.delete_category(_fake(cfg), target.id)
            box.information.assert_not_called()
        self.assertEqual([c.dir for c in cfg.categories], ["常用"])
        self.assertEqual([p.name for p in self.recycled], ["影音娱乐"])
        self.assertFalse(cfg.is_dir_deleted(self._key("影音娱乐")), "文件夹已删，不必再记黑名单")

    def test_empty_folder_goes_to_recycle_bin(self) -> None:
        cfg = self._config()
        target = cfg.find_by_dir("影音娱乐")
        AppController.delete_category(_fake(cfg), target.id)
        self.assertEqual([p.name for p in self.recycled], ["影音娱乐"])
        self.assertEqual([c.dir for c in cfg.categories], ["常用"])

    def test_recycle_failure_keeps_icon(self) -> None:
        cfg = self._config()
        self._touch("微信.lnk")
        target = cfg.find_by_dir("影音娱乐")
        with mock.patch("app.controller.recycle.recycle", return_value=(False, "被占用")):
            with mock.patch("app.controller.QMessageBox") as box:
                AppController.delete_category(_fake(cfg), target.id)
                box.warning.assert_called_once()
        self.assertIn("影音娱乐", [c.dir for c in cfg.categories], "删不掉就别摘图标")

    # -- 含非快捷方式 → 只删面板 ------------------------------------------

    def test_mixed_folder_keeps_folder_and_marks_deleted(self) -> None:
        cfg = self._config()
        self._touch("报价单.xlsx", "微信.lnk")
        target = cfg.find_by_dir("影音娱乐")
        with mock.patch("app.controller.QMessageBox") as box:
            AppController.delete_category(_fake(cfg), target.id)
            args = box.information.call_args
            self.assertIsNotNone(args)
            text = args[0][2]
            self.assertIn(category_cleanup.MIXED_NOTICE, text)
            self.assertIn(category_cleanup.MIXED_NOTICE_FOOTNOTE, text)
            self.assertIn("报价单.xlsx", text, "提示里要说清哪些不是快捷方式")

        self.assertEqual([c.dir for c in cfg.categories], ["常用"])
        self.assertTrue((self.root / "影音娱乐").is_dir(), "有非快捷方式就一个字节都不动")
        self.assertEqual(self.recycled, [], "不该动回收站")
        self.assertTrue(cfg.is_dir_deleted(self._key("影音娱乐")))

    def test_subfolder_counts_as_not_shortcut(self) -> None:
        cfg = self._config()
        (self.root / "影音娱乐" / "子目录").mkdir()
        target = cfg.find_by_dir("影音娱乐")
        with mock.patch("app.controller.QMessageBox"):
            AppController.delete_category(_fake(cfg), target.id)
        self.assertTrue((self.root / "影音娱乐" / "子目录").is_dir())
        self.assertEqual(self.recycled, [])

    def test_unreadable_folder_keeps_icon_folder(self) -> None:
        cfg = self._config()
        target = cfg.find_by_dir("影音娱乐")
        with mock.patch("app.controller.category_cleanup.classify_folder",
                        return_value=(category_cleanup.VERDICT_UNKNOWN, [])):
            with mock.patch("app.controller.QMessageBox") as box:
                AppController.delete_category(_fake(cfg), target.id)
                box.warning.assert_called_once()
        self.assertEqual(self.recycled, [])
        self.assertTrue((self.root / "影音娱乐").is_dir(), "读不了就不敢删文件夹")
        self.assertNotIn("影音娱乐", [c.dir for c in cfg.categories], "只删面板")

    def test_protected_folder_only_removes_panel(self) -> None:
        cfg = self._config()
        target = cfg.find_by_dir("影音娱乐")
        with mock.patch("app.controller.category_cleanup.protected_reason",
                        return_value="这是系统 / 盘符根目录：D:\\"):
            with mock.patch("app.controller.QMessageBox") as box:
                AppController.delete_category(_fake(cfg), target.id)
                box.warning.assert_called_once()
        self.assertEqual(self.recycled, [])
        self.assertNotIn("影音娱乐", [c.dir for c in cfg.categories])

    # -- 重启扫描 ---------------------------------------------------------

    def test_restart_does_not_rescan_mixed_dir(self) -> None:
        cfg = self._config()
        self._touch("说明.txt")
        target = cfg.find_by_dir("影音娱乐")
        with mock.patch("app.controller.QMessageBox"):
            AppController.delete_category(_fake(cfg), target.id)
        cfg.save()

        reloaded = AppConfig.load(self.cfg_path)
        AppController._ensure_categories(_fake(reloaded))
        self.assertFalse(
            any(c.dir == "影音娱乐" for c in reloaded.categories),
            "被删掉的图标被启动扫描重新登记了（删了又回来的老 bug）",
        )

    def test_readding_folder_clears_deleted_mark(self) -> None:
        cfg = self._config()
        self._touch("说明.txt")
        target = cfg.find_by_dir("影音娱乐")
        with mock.patch("app.controller.QMessageBox"):
            AppController.delete_category(_fake(cfg), target.id)
        cfg.save()

        reloaded = AppConfig.load(self.cfg_path)
        AppController.add_category_from_path(_fake(reloaded), str(self.root / "影音娱乐"))
        self.assertTrue(any(c.dir.endswith("影音娱乐") for c in reloaded.categories))
        self.assertFalse(reloaded.is_dir_deleted(self._key("影音娱乐")))

    def test_deleted_dirs_survive_reload(self) -> None:
        cfg = self._config()
        cfg.mark_deleted_dir(self._key("影音娱乐"))
        cfg.save()

        reloaded = AppConfig.load(self.cfg_path)
        self.assertTrue(reloaded.is_dir_deleted(self._key("影音娱乐")))

    def test_deleted_dirs_garbage_is_ignored(self) -> None:
        cfg = AppConfig.from_dict({"deleted_dirs": "不是列表"})
        self.assertEqual(cfg.deleted_dirs, [])
        cfg = AppConfig.from_dict({"deleted_dirs": ["  ", 1, None, "D:\\A", "d:\\a"]})
        self.assertEqual(cfg.deleted_dirs, ["D:\\A"], "去空白、去重（大小写不敏感）")

    def test_mark_is_idempotent(self) -> None:
        cfg = AppConfig()
        cfg.mark_deleted_dir("D:\\A")
        cfg.mark_deleted_dir("d:\\a")
        self.assertEqual(len(cfg.deleted_dirs), 1)
        self.assertTrue(cfg.is_dir_deleted("D:\\A"))


if __name__ == "__main__":
    unittest.main()
