"""删除图标后重启不能再回来（回归测试）。

用户实测：右键「删除当前图标」→ 退出程序 → 重新打开 → 被删掉的图标又出现了。

根因：删除的语义是"摘登记、保留文件夹"，磁盘上那个文件夹还在；而启动时
``AppController._ensure_categories()`` 会把数据根下所有未登记的子目录自动
登记成分类（v1.4 的"放个文件夹就自动变图标"），于是被删掉的图标又被自动
登记回来。修法：删除时把目录 key 记进 ``AppConfig.deleted_dirs``，启动扫描
跳过这些目录；用户主动用「新增图标指向路径」把它加回来时撤销记录。
"""

from __future__ import annotations

import tempfile
import types
import unittest
from pathlib import Path

from app import category_ops, paths
from app.config import AppConfig
from app.controller import AppController


def _fake(cfg: AppConfig) -> types.SimpleNamespace:
    """只带 ``_ensure_categories`` / ``delete_category`` 真正用到的那几个属性。"""
    return types.SimpleNamespace(
        cfg=cfg,
        folder_models={},
        panel=None,
        active_cat_id=None,
        _schedule_save=lambda: None,
        _after_categories_changed=lambda: None,
    )


class DeletedIconStaysDeletedTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dbx_deleted_icon_")
        self.root = Path(self._tmp.name)
        self._old_root = paths.DATA_ROOT
        paths.DATA_ROOT = self.root
        self.cfg_path = self.root / ".config.json"
        # 两个分类目录（删除图标的语义就是"文件夹保留"，所以它们必须先在磁盘上）
        for name in ("常用", "影音娱乐"):
            (self.root / name).mkdir()

    def tearDown(self) -> None:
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

    def test_delete_records_dir_and_keeps_folder(self) -> None:
        cfg = self._config()
        target = cfg.find_by_dir("影音娱乐")
        self.assertIsNotNone(target)
        AppController.delete_category(_fake(cfg), target.id)

        self.assertEqual([c.dir for c in cfg.categories], ["常用"])
        self.assertTrue(cfg.is_dir_deleted(self._key("影音娱乐")))
        self.assertTrue(
            (self.root / "影音娱乐").is_dir(), "删除图标不该删掉用户的文件夹"
        )

    def test_restart_does_not_rescan_deleted_dir(self) -> None:
        cfg = self._config()
        target = cfg.find_by_dir("影音娱乐")
        AppController.delete_category(_fake(cfg), target.id)
        cfg.save()

        # 模拟"退出后重新打开"：从磁盘重新加载配置，再跑启动扫描
        reloaded = AppConfig.load(self.cfg_path)
        AppController._ensure_categories(_fake(reloaded))

        self.assertEqual([c.dir for c in reloaded.categories], ["常用"])
        self.assertFalse(
            any(c.dir == "影音娱乐" for c in reloaded.categories),
            "被删掉的图标被启动扫描重新登记了（删了又回来的老 bug）",
        )

    def test_readding_folder_clears_deleted_mark(self) -> None:
        cfg = self._config()
        target = cfg.find_by_dir("影音娱乐")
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
