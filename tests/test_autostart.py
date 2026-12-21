"""开机自启动（注册表 Run 项）测试。

写真实 ``HKCU\\...\\Run`` 会污染用户系统，所以测试里把 ``autostart.RUN_KEY``
换成一个专用临时子键；跑完删干净。
"""

from __future__ import annotations

import sys
import unittest

from app import autostart

TEST_KEY = r"Software\DeskCountChenTest\Run"


class AutostartCommandTest(unittest.TestCase):
    def test_launch_command_points_at_entry(self) -> None:
        cmd = autostart.launch_command()
        self.assertIn("main.py", cmd)
        self.assertTrue(cmd.startswith('"'), "路径要带引号，防止空格路径被拆开")

    def test_value_name_is_program_name(self) -> None:
        self.assertEqual(autostart.VALUE_NAME, "DeskCountChen")


@unittest.skipUnless(sys.platform == "win32", "注册表只有 Windows 有")
class AutostartRegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._old_key = autostart.RUN_KEY
        autostart.RUN_KEY = TEST_KEY
        autostart.disable()

    def tearDown(self) -> None:
        autostart.disable()
        autostart.RUN_KEY = self._old_key
        try:
            import winreg

            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, TEST_KEY)
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\DeskCountChenTest")
        except OSError:
            pass

    def test_enable_disable_round_trip(self) -> None:
        self.assertFalse(autostart.is_enabled())
        self.assertTrue(autostart.set_enabled(True))
        self.assertEqual(autostart.registered_command(), autostart.launch_command())
        self.assertFalse(autostart.set_enabled(False))
        self.assertFalse(autostart.is_enabled())

    def test_enable_is_idempotent_and_refreshes_path(self) -> None:
        autostart.set_enabled(True)
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, TEST_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, autostart.VALUE_NAME, 0, winreg.REG_SZ, '"旧路径.exe"')
        self.assertEqual(autostart.registered_command(), '"旧路径.exe"')

        self.assertTrue(autostart.set_enabled(True), "再开一次要把路径刷成当前 exe")
        self.assertEqual(autostart.registered_command(), autostart.launch_command())

    def test_disable_when_absent_is_noop(self) -> None:
        self.assertFalse(autostart.set_enabled(False))


class TrayMenuToggleTest(unittest.TestCase):
    """开机自启动改到托盘右键菜单里（浮窗里那一段已删除）。"""

    def _menu(self, autostart_on: bool):
        from PySide6.QtWidgets import QApplication, QMenu

        from app import brand
        from app.windows import menus

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        seen: list[tuple[str, object]] = []
        menu: QMenu = menus.build_tray_menu(
            None, lambda action, cat_id=None: seen.append((action, cat_id)), [],
            autostart_on=autostart_on,
        )
        return menu, seen, menus, brand

    def _autostart_action(self, menu):
        for action in menu.actions():
            if action.text() == "开机自启动":
                return action
        return None

    def test_autostart_entry_is_checkable_and_reflects_state(self) -> None:
        menu, _seen, _menus, _brand = self._menu(True)
        self.addCleanup(menu.deleteLater)
        action = self._autostart_action(menu)
        self.assertIsNotNone(action, "托盘菜单必须有「开机自启动」")
        self.assertTrue(action.isCheckable())
        self.assertTrue(action.isChecked())

        menu_off, _seen2, _m2, _b2 = self._menu(False)
        self.addCleanup(menu_off.deleteLater)
        self.assertFalse(self._autostart_action(menu_off).isChecked())

    def test_autostart_entry_dispatches_tray_action(self) -> None:
        menu, seen, menus, _brand = self._menu(False)
        self.addCleanup(menu.deleteLater)
        self._autostart_action(menu).trigger()
        self.assertEqual(seen, [(menus.TRAY_ACTION_AUTOSTART, None)])

    def test_quick_settings_has_no_autostart_checkbox(self) -> None:
        """浮窗里的「程序（全局）」与勾选框都要消失，避免两处开关打架。"""
        import inspect

        from app.desktop_icons import quick_settings

        source = inspect.getsource(quick_settings)
        self.assertNotIn("程序（全局）", source)
        self.assertNotIn("_autostart", source)


if __name__ == "__main__":
    unittest.main()
