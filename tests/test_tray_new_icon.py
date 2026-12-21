"""托盘「新建图标指向路径…」：先浏览文件夹再登记图标，且与圆环容量同一口径。

用户诉求（分享给别人的第一上手步骤）：托盘里原来的"新建分类"只让输名字、
在数据根下建个空文件夹，新人不方便；改成点击就浏览已有文件夹、确定即成为图标。
"""

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from app import paths  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.controller import AppController  # noqa: E402
from app.desktop_icons import MODE_RING, MODE_ROW, capacity  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.layout import RING_SLOT_CAPACITY  # noqa: E402
from app.windows import menus  # noqa: E402

_APP = QApplication.instance() or QApplication(sys.argv[:1])


def _fake_controller(home: Path) -> types.SimpleNamespace:
    """只具备托盘新增图标所需状态的最小替身。"""
    fake = types.SimpleNamespace(
        cfg=AppConfig(),
        desktop_icons=None,
        saved=[],
    )
    fake._after_categories_changed = lambda: fake.saved.append(1)
    fake.add_category_from_path = types.MethodType(
        AppController.add_category_from_path, fake
    )
    fake._desktop_ring_blocked = types.MethodType(
        AppController._desktop_ring_blocked, fake
    )
    fake._new_icon_from_path = types.MethodType(
        AppController._new_icon_from_path, fake
    )
    return fake


class TrayMenuEntryTests(unittest.TestCase):
    def test_tray_has_new_icon_entry_and_drops_old_label(self) -> None:
        hits = []
        menu = menus.build_tray_menu(None, lambda a, c: hits.append(a), ())
        labels = [a.text() for a in menu.actions()]
        self.assertIn("新建图标指向路径…", labels)
        self.assertNotIn("新建分类", labels)
        entry = next(a for a in menu.actions() if a.text() == "新建图标指向路径…")
        entry.trigger()
        self.assertEqual(hits, [menus.TRAY_ACTION_NEW_ICON])
        self.assertIn("TRAY_ACTION_NEW_ICON", menus.__all__)


class NewIconFromPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self._old_root = paths.DATA_ROOT
        paths.DATA_ROOT = self.home
        self.addCleanup(setattr, paths, "DATA_ROOT", self._old_root)
        self.target = self.home / "我的项目"
        self.target.mkdir()
        # 关键：所有模态提示都要打桩，否则 offscreen 下 QMessageBox 会真的阻塞
        self.warnings = self._patch_message_box("warning")
        self.infos = self._patch_message_box("information")
        self.addCleanup(setattr, QMessageBox, "warning", QMessageBox.warning)
        self.addCleanup(setattr, QMessageBox, "information", QMessageBox.information)

    def _patch_message_box(self, name: str) -> list:
        seen: list = []
        original = getattr(QMessageBox, name)
        setattr(
            QMessageBox,
            name,
            staticmethod(lambda *a, **k: (seen.append(a[2] if len(a) > 2 else ""), 0)[1]),
        )
        self.addCleanup(setattr, QMessageBox, name, original)
        return seen

    def _patch_dialog(self, result: str) -> list:
        calls: list = []
        original = QFileDialog.getExistingDirectory
        QFileDialog.getExistingDirectory = staticmethod(
            lambda *a, **k: (calls.append(1), result)[1]
        )
        self.addCleanup(setattr, QFileDialog, "getExistingDirectory", original)
        return calls

    def _patch_information(self) -> list:
        """兼容旧用例：信息框已在 setUp 里打桩，这里只交出收集列表。"""
        return self.infos

    def test_picked_folder_becomes_an_icon_pointing_at_it(self) -> None:
        fake = _fake_controller(self.home)
        self._patch_dialog(str(self.target))
        fake._new_icon_from_path()
        self.assertEqual(len(fake.cfg.categories), 1)
        cat = fake.cfg.categories[0]
        self.assertEqual(Path(cat.dir).resolve(), self.target.resolve())
        self.assertEqual(cat.label, "我的项目")
        self.assertEqual(fake.saved, [1], "新增后要触发一次统一收尾（重建托盘/落盘）")

    def test_cancelled_dialog_changes_nothing(self) -> None:
        fake = _fake_controller(self.home)
        self._patch_dialog("")
        fake._new_icon_from_path()
        self.assertEqual(fake.cfg.categories, [])
        self.assertEqual(fake.saved, [])

    def test_missing_folder_is_refused(self) -> None:
        fake = _fake_controller(self.home)
        self._patch_dialog(str(self.home / "不存在"))
        self._patch_information()
        fake._new_icon_from_path()
        self.assertEqual(fake.cfg.categories, [])

    def test_same_folder_twice_is_refused(self) -> None:
        fake = _fake_controller(self.home)
        self._patch_dialog(str(self.target))
        fake._new_icon_from_path()
        seen = self._patch_information()
        fake._new_icon_from_path()
        self.assertEqual(len(fake.cfg.categories), 1, "同一文件夹不能出现两个图标")
        self.assertTrue(seen and "已经有一个图标" in seen[0])

    def _ring_full_overlay(self) -> types.SimpleNamespace:
        cfg = DesktopIconsConfig()
        cfg.mode = MODE_RING
        cfg.slots = [IconSlot(index=i, cat_id=f"cat_{i}") for i in range(RING_SLOT_CAPACITY)]
        return types.SimpleNamespace(config=cfg)

    def test_full_ring_blocks_before_opening_the_browser(self) -> None:
        fake = _fake_controller(self.home)
        fake.desktop_icons = self._ring_full_overlay()
        fake.cfg.categories = [
            type("Cat", (), {"id": f"cat_{i}", "label": str(i)})()
            for i in range(RING_SLOT_CAPACITY)
        ]
        calls = self._patch_dialog(str(self.target))
        seen = self._patch_information()
        fake._new_icon_from_path()
        self.assertEqual(calls, [], "圆环已满时不该再弹文件夹选择框")
        self.assertEqual(fake.cfg.categories[0].label, "0", "分类集合不该被改动")
        self.assertEqual(len(fake.cfg.categories), RING_SLOT_CAPACITY)
        self.assertTrue(seen and "已满" in seen[0])

    def test_ring_with_free_slot_allows_the_browser(self) -> None:
        fake = _fake_controller(self.home)
        cfg = DesktopIconsConfig()
        cfg.mode = MODE_RING
        cfg.slots = [IconSlot(index=i, cat_id=f"cat_{i}") for i in range(3)]
        fake.desktop_icons = types.SimpleNamespace(config=cfg)
        calls = self._patch_dialog(str(self.target))
        fake._new_icon_from_path()
        self.assertEqual(calls, [1])
        self.assertEqual(len(fake.cfg.categories), 1)

    def test_row_mode_never_blocks(self) -> None:
        cfg = DesktopIconsConfig()
        cfg.mode = MODE_ROW
        cfg.slots = [IconSlot(index=i, cat_id=f"cat_{i}") for i in range(12)]
        self.assertFalse(capacity.ring_add_blocked(cfg))


class CapacitySharedRuleTests(unittest.TestCase):
    """面板内提示与托盘入口必须同一口径，不能再各写一套。"""

    def _cfg(self, mode: str, used: int, hidden: int = 0) -> DesktopIconsConfig:
        cfg = DesktopIconsConfig()
        cfg.mode = mode
        cfg.slots = [IconSlot(index=i, cat_id=f"cat_{i}") for i in range(used)]
        for slot in cfg.slots[:hidden]:
            slot.hidden = True
        return cfg

    def _cats(self, used: int) -> list:
        return [type("Cat", (), {"id": f"cat_{i}", "label": str(i)})() for i in range(used)]

    def test_ring_add_blocked_at_capacity(self) -> None:
        cfg = self._cfg(MODE_RING, RING_SLOT_CAPACITY)
        self.assertTrue(capacity.ring_add_blocked(cfg, self._cats(RING_SLOT_CAPACITY)))

    def test_ring_add_allowed_below_capacity(self) -> None:
        cfg = self._cfg(MODE_RING, RING_SLOT_CAPACITY - 1)
        self.assertFalse(capacity.ring_add_blocked(cfg, self._cats(RING_SLOT_CAPACITY - 1)))

    def test_restore_blocked_only_when_all_eight_visible(self) -> None:
        full = self._cfg(MODE_RING, RING_SLOT_CAPACITY)
        self.assertTrue(capacity.ring_restore_blocked(full, self._cats(RING_SLOT_CAPACITY)))
        one_hidden = self._cfg(MODE_RING, RING_SLOT_CAPACITY, hidden=1)
        self.assertFalse(
            capacity.ring_restore_blocked(one_hidden, self._cats(RING_SLOT_CAPACITY))
        )

    def test_row_mode_is_never_blocked(self) -> None:
        cfg = self._cfg(MODE_ROW, RING_SLOT_CAPACITY + 4)
        self.assertFalse(capacity.ring_add_blocked(cfg, self._cats(RING_SLOT_CAPACITY + 4)))
        self.assertFalse(
            capacity.ring_restore_blocked(cfg, self._cats(RING_SLOT_CAPACITY + 4))
        )


if __name__ == "__main__":
    unittest.main()
