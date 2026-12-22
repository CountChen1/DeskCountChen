"""托盘右键菜单两级结构（3.2.9）。

用户口径：任务栏图标右键菜单里"一个分类一个子菜单"太杂，收成两条入口——
``打开面板 ▸ <分类...>`` 与 ``面板设置 ▸ <分类...>``（点分类弹出该分类的
面板设置对话框）；原来混在分类子菜单里的「隐藏」「重命名」删掉。
"""

from __future__ import annotations

import unittest

from tests.qt_support import qt_app


class _Cat:
    def __init__(self, cid: str, label: str, visible: bool = True) -> None:
        self.id = cid
        self.label = label
        self.visible = visible
        self.dir = label


CATS = [_Cat("a", "游戏加速"), _Cat("b", "影音娱乐"), _Cat("c", "工作学习")]


def _build(cats=CATS, autostart_on: bool = False):
    from app.windows import menus

    qt_app()
    hits: list[tuple[str, str | None]] = []
    menu = menus.build_tray_menu(
        None, lambda action, cat_id=None: hits.append((action, cat_id)),
        list(cats), autostart_on=autostart_on,
    )
    return menu, hits, menus


def _sub(menu, title: str):
    for action in menu.actions():
        if action.text() == title:
            return action.menu()
    return None


def _texts(menu) -> list[str]:
    return [a.text() for a in menu.actions()]


class TrayMenuStructureTests(unittest.TestCase):
    def test_category_entries_are_not_top_level_any_more(self) -> None:
        menu, _hits, _menus = _build()
        self.addCleanup(menu.deleteLater)
        labels = _texts(menu)
        for cat in CATS:
            self.assertNotIn(cat.label, labels, f"顶层不该再有分类子菜单: {labels}")

    def test_top_level_has_open_panel_and_panel_settings(self) -> None:
        menu, _hits, menus = _build()
        self.addCleanup(menu.deleteLater)
        labels = _texts(menu)
        self.assertEqual(menus.SETTINGS_MENU_TITLE, "面板设置")
        self.assertIn(menus.OPEN_PANEL_MENU_TITLE, labels)
        self.assertIn(menus.SETTINGS_MENU_TITLE, labels)
        self.assertNotIn("设置", labels, "旧的「设置」条目要改成「面板设置」")
        # 两条入口都在分隔线之前、排在最上面
        self.assertEqual(labels[0], menus.OPEN_PANEL_MENU_TITLE)
        self.assertEqual(labels[1], menus.SETTINGS_MENU_TITLE)

    def test_open_panel_lists_every_category_and_dispatches(self) -> None:
        menu, hits, menus = _build()
        self.addCleanup(menu.deleteLater)
        sub = _sub(menu, menus.OPEN_PANEL_MENU_TITLE)
        self.assertIsNotNone(sub, "「打开面板」必须是带箭头的子菜单")
        self.assertEqual(_texts(sub), [c.label for c in CATS])
        sub.actions()[1].trigger()
        self.assertEqual(hits, [(menus.CAT_ACTION_OPEN_PANEL, "b")])

    def test_panel_settings_lists_categories_directly(self) -> None:
        menu, _hits, menus = _build()
        self.addCleanup(menu.deleteLater)
        settings = _sub(menu, menus.SETTINGS_MENU_TITLE)
        self.assertIsNotNone(settings, "「面板设置」必须是带箭头的子菜单")
        self.assertEqual(_texts(settings), [c.label for c in CATS],
                         "面板设置下一级要直接是分类名，中间不能再夹一层")
        for action in settings.actions():
            self.assertIsNone(action.menu(), "分类名应该是可点的条目，不是子菜单")

    def test_choosing_category_in_panel_settings_dispatches_settings_action(self) -> None:
        menu, hits, menus = _build()
        self.addCleanup(menu.deleteLater)
        settings = _sub(menu, menus.SETTINGS_MENU_TITLE)
        settings.actions()[2].trigger()
        self.assertEqual(hits, [(menus.CAT_ACTION_SETTINGS, "c")])

    def test_hide_rename_and_open_folder_entries_are_gone(self) -> None:
        menu, _hits, _menus = _build()
        self.addCleanup(menu.deleteLater)

        def all_texts(m) -> list[str]:
            out: list[str] = []
            for action in m.actions():
                out.append(action.text())
                sub = action.menu()
                if sub is not None:
                    out.extend(all_texts(sub))
            return out

        texts = all_texts(menu)
        for banned in ("隐藏", "重命名", "打开此文件夹"):
            for text in texts:
                self.assertNotIn(banned, text, f"托盘菜单里不该再有「{banned}」: {texts}")

    def test_hidden_category_is_marked_but_still_listed(self) -> None:
        menu, _hits, menus = _build([_Cat("h", "系统硬件", visible=False)])
        self.addCleanup(menu.deleteLater)
        self.assertEqual(_texts(_sub(menu, menus.OPEN_PANEL_MENU_TITLE)),
                         ["系统硬件（已隐藏）"])
        self.assertEqual(_texts(_sub(menu, menus.SETTINGS_MENU_TITLE)),
                         ["系统硬件（已隐藏）"])

    def test_no_categories_still_shows_both_entries(self) -> None:
        menu, _hits, menus = _build([])
        self.addCleanup(menu.deleteLater)
        self.assertIn(menus.OPEN_PANEL_MENU_TITLE, _texts(menu))
        self.assertIn(menus.SETTINGS_MENU_TITLE, _texts(menu))
        for title in (menus.OPEN_PANEL_MENU_TITLE, menus.SETTINGS_MENU_TITLE):
            sub = _sub(menu, title)
            self.assertEqual(_texts(sub), [menus.EMPTY_CATEGORIES_HINT])
            self.assertFalse(sub.actions()[0].isEnabled(), "占位项不可点")

    def test_global_entries_survive(self) -> None:
        menu, hits, menus = _build()
        self.addCleanup(menu.deleteLater)
        labels = _texts(menu)
        for keep in ("新建图标指向路径…", "打开数据目录", "开机自启动", "使用说明", "退出"):
            self.assertIn(keep, labels, f"托盘全局项被误删: {keep} / {labels}")
        next(a for a in menu.actions() if a.text() == "退出").trigger()
        self.assertEqual(hits, [(menus.TRAY_ACTION_EXIT, None)])

    def test_help_entry_sits_right_above_exit(self) -> None:
        """「使用说明」放最下面、退出之上（用户口径）。"""
        menu, hits, menus = _build()
        self.addCleanup(menu.deleteLater)
        labels = _texts(menu)
        self.assertEqual(labels[-1], "退出")
        self.assertEqual(labels[-2], "使用说明")
        next(a for a in menu.actions() if a.text() == "使用说明").trigger()
        self.assertIn((menus.TRAY_ACTION_HELP, None), hits)


class _FakeCfg:
    def __init__(self, cats) -> None:
        self._cats = {c.id: c for c in cats}
        self.categories = cats

    def find(self, cid):
        return self._cats.get(cid)


class _FakeOverlay:
    def __init__(self, ok: bool = True, boom: bool = False) -> None:
        self.ok = ok
        self.boom = boom
        self.asked: list[str] = []

    def open_settings_for(self, cat_id):
        self.asked.append(cat_id)
        if self.boom:
            raise RuntimeError("浮窗炸了")
        return self.ok


class TraySettingsRoutingTests(unittest.TestCase):
    """托盘「面板设置 ▸ 分类」必须弹出该分类的面板设置对话框。"""

    def _controller(self, overlay=None):
        from app.controller import AppController

        class Dummy:
            cfg = _FakeCfg(CATS)
            desktop_icons = overlay
            calls: list[str] = []

            def apply_settings(self, cat_id):
                self.calls.append(cat_id)

        return AppController, Dummy()

    def test_dispatch_opens_panel_settings_dialog(self) -> None:
        qt_app()
        AppController, dummy = self._controller()
        AppController._category_action(dummy, "a", "settings")
        self.assertEqual(dummy.calls, ["a"], "面板设置入口要直接弹面板设置对话框")

    def test_unknown_category_opens_nothing(self) -> None:
        qt_app()
        AppController, dummy = self._controller()
        AppController._category_action(dummy, "nope", "settings")
        self.assertEqual(dummy.calls, [])

    def test_icon_quick_settings_remains_available_as_helper(self) -> None:
        qt_app()
        overlay = _FakeOverlay(ok=True)
        AppController, dummy = self._controller(overlay)
        AppController.open_icon_settings(dummy, "b")
        self.assertEqual(overlay.asked, ["b"])
        self.assertEqual(dummy.calls, [])

    def test_icon_quick_settings_falls_back_to_dialog(self) -> None:
        qt_app()
        AppController, dummy = self._controller(_FakeOverlay(ok=False))
        AppController.open_icon_settings(dummy, "c")
        self.assertEqual(dummy.calls, ["c"])


class OverlayOpenSettingsTests(unittest.TestCase):
    """overlay.open_settings_for：认得出分类才开，不认识的返回 False 交给兜底。"""

    def _overlay(self):
        from app.desktop_icons.overlay import DesktopIconOverlay

        overlay = DesktopIconOverlay.__new__(DesktopIconOverlay)
        overlay._categories = CATS
        overlay.windows = {}
        overlay._ring_window = None
        opened: list[tuple[str, object]] = []
        overlay._on_context_menu = lambda cid, pos: opened.append((cid, pos))
        return overlay, opened

    def test_opens_for_known_category(self) -> None:
        qt_app()
        from PySide6.QtCore import QPoint

        overlay, opened = self._overlay()
        self.assertTrue(overlay.open_settings_for("a", QPoint(10, 10)))
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0][0], "a")

    def test_unknown_and_empty_return_false(self) -> None:
        qt_app()
        overlay, opened = self._overlay()
        self.assertFalse(overlay.open_settings_for("nope"))
        self.assertFalse(overlay.open_settings_for(""))
        self.assertEqual(opened, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
