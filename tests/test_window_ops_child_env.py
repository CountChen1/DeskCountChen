"""shell_open 启动子进程时的环境清洁：本进程（打包态）环境里只对本程序有意义的东西不得外泄。

真机现象（2026-12-20）：从面板启动的 ZCode.exe 继承了本进程的 PATH（含 _internal 与
_internal\\PySide6），加载了 ``_internal\\VCRUNTIME140.dll``——它不退出，本程序就无法更新；
同理 QT_PLUGIN_PATH / _PYI_* 也会被一起带出去。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.win32 import consts, window_ops  # noqa: E402

SEP = os.pathsep


def _fake_bundle(case: unittest.TestCase) -> Path:
    """建一个假的 _internal 目录，用例结束时自动删除。"""
    holder = tempfile.TemporaryDirectory(prefix="dc_env_")
    case.addCleanup(holder.cleanup)
    root = Path(holder.name) / "_internal"
    root.mkdir()
    return root


class ChildEnvOverridesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = _fake_bundle(self)

    def test_pyinstaller_vars_are_always_removed(self) -> None:
        env = {"PATH": r"C:\Windows", "_PYI_ARCHIVE_FILE": r"E:\app\app.exe",
               "_PYI_PARENT_PROCESS_LEVEL": "1", "_pyi_onedir_mode": "1", "WINDIR": r"C:\Windows"}
        out = window_ops.child_env_overrides(env, None)
        self.assertEqual(out, {"_PYI_ARCHIVE_FILE": None, "_PYI_PARENT_PROCESS_LEVEL": None,
                               "_pyi_onedir_mode": None})

    def test_source_run_keeps_paths(self) -> None:
        env = {"PATH": f"{self.root}{SEP}C:\\Windows"}
        self.assertEqual(window_ops.child_env_overrides(env, None), {})

    def test_path_entries_under_bundle_are_dropped_in_order(self) -> None:
        env = {"PATH": f"C:\\Tools{SEP}{self.root / 'PySide6'}{SEP}C:\\Windows{SEP}{self.root}"}
        out = window_ops.child_env_overrides(env, self.root)
        self.assertEqual(out, {"PATH": f"C:\\Tools{SEP}C:\\Windows"})

    def test_sibling_with_same_prefix_is_kept(self) -> None:
        """_internal_bak 这种只是前缀相同的目录不能被误删。"""
        sibling = str(self.root) + "_bak"
        env = {"PATH": f"{sibling}{SEP}{self.root}"}
        out = window_ops.child_env_overrides(env, self.root)
        self.assertEqual(out, {"PATH": sibling})

    def test_case_and_trailing_slash_are_tolerated(self) -> None:
        env = {"PATH": f"{str(self.root).upper()}\\{SEP}C:\\Windows"}
        out = window_ops.child_env_overrides(env, self.root)
        self.assertEqual(out, {"PATH": "C:\\Windows"})

    def test_qt_plugin_paths_only_lose_bundle_entries(self) -> None:
        env = {"QT_PLUGIN_PATH": f"{self.root / 'PySide6' / 'plugins'}{SEP}C:\\QtPlugins",
               "QML2_IMPORT_PATH": str(self.root / "PySide6" / "qml"),
               "QT_MULTIMEDIA_PREFERRED_PLUGINS": "windowsmediafoundation"}
        out = window_ops.child_env_overrides(env, self.root)
        self.assertEqual(out["QT_PLUGIN_PATH"], "C:\\QtPlugins")
        self.assertIsNone(out["QML2_IMPORT_PATH"], "摘干净了就整个移除，不留空字符串")
        self.assertNotIn("QT_MULTIMEDIA_PREFERRED_PLUGINS", out)

    def test_lower_case_keys_match_windows_semantics(self) -> None:
        env = {"path": f"{self.root}{SEP}C:\\Windows"}
        out = window_ops.child_env_overrides(env, self.root)
        self.assertEqual(out, {"path": "C:\\Windows"})

    def test_clean_environment_yields_nothing(self) -> None:
        env = {"PATH": "C:\\Windows", "QT_PLUGIN_PATH": "C:\\QtPlugins"}
        self.assertEqual(window_ops.child_env_overrides(env, self.root), {})


class BundleRootTests(unittest.TestCase):
    def test_frozen_uses_meipass(self) -> None:
        root = _fake_bundle(self)
        with mock.patch.object(window_ops, "_BUNDLE_ROOT", None), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "_MEIPASS", str(root) + "\\", create=True):
            self.assertEqual(window_ops.bundle_root(), root.resolve())

    def test_source_run_is_none(self) -> None:
        with mock.patch.object(sys, "frozen", False, create=True):
            self.assertIsNone(window_ops.bundle_root())


class ShellOpenEnvironmentTests(unittest.TestCase):
    """shell_open 调用 ShellExecute 的那一刻，进程环境必须是干净的；调用完原样恢复。"""

    def test_shell_open_scrubs_then_restores(self) -> None:
        root = _fake_bundle(self)
        leaked = {
            "PATH": f"{root / 'PySide6'}{SEP}{root}{SEP}C:\\Windows{SEP}C:\\Other",
            "QT_PLUGIN_PATH": str(root / "PySide6" / "plugins"),
            "_PYI_ARCHIVE_FILE": r"E:\app\DeskCountChen.exe",
            "_PYI_PARENT_PROCESS_LEVEL": "1",
        }
        seen: list[dict[str, str | None]] = []

        def fake_execute(_hwnd, _verb, target, _params, _dir, _show):
            env = dict(os.environ)
            seen.append({key: env.get(key) for key in leaked})
            return 42

        with mock.patch.dict(os.environ, leaked):  # 退出时自动还原成测试前的环境
            with mock.patch.object(window_ops, "bundle_root", return_value=root), \
                    mock.patch.object(consts, "_ShellExecuteW", fake_execute), \
                    mock.patch.object(window_ops.time, "sleep"):
                self.assertTrue(window_ops.shell_open(r"C:\links\ZCode.lnk"))
            self.assertEqual({key: os.environ.get(key) for key in leaked}, leaked, "调用完必须原样恢复")

        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["PATH"], f"C:\\Windows{SEP}C:\\Other")
        self.assertIsNone(seen[0]["QT_PLUGIN_PATH"])
        self.assertIsNone(seen[0]["_PYI_ARCHIVE_FILE"])
        self.assertIsNone(seen[0]["_PYI_PARENT_PROCESS_LEVEL"])

    def test_shell_open_failure_still_restores(self) -> None:
        def fake_execute(*_args):
            return 0  # 失败

        injected = {"_PYI_PARENT_PROCESS_LEVEL": "1", "_PYI_ARCHIVE_FILE": "x"}
        with mock.patch.dict(os.environ, injected):
            with mock.patch.object(consts, "_ShellExecuteW", fake_execute), \
                    mock.patch.object(window_ops.time, "sleep"):
                self.assertFalse(window_ops.shell_open("nowhere.lnk"))
            self.assertEqual({key: os.environ.get(key) for key in injected}, injected)


if __name__ == "__main__":
    unittest.main()
