"""退出诊断回归：非正常退出的判定、证据落盘、公开版开关。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import exit_diag


class ExitDiagTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.logs = Path(self._tmp.name)
        self.app_log = self.logs / "app.log"
        self.app_log.write_text("行1\n行2\n", encoding="utf-8")
        (self.logs / "crash.log").write_text("Windows fatal exception: access violation\n",
                                             encoding="utf-8")
        patches = [
            mock.patch.object(exit_diag, "_logs_dir", lambda: self.logs),
            mock.patch.object(exit_diag.paths, "LOG_FILE", self.app_log),
            mock.patch.object(exit_diag, "_collect_wer", lambda ts: "Event[1000] DeskCountChen"),
            mock.patch.object(exit_diag, "_newest_dump", lambda ts: r"C:\dumps\a.dmp"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ---- 打点

    def test_first_start_has_no_previous_run(self) -> None:
        self.assertIsNone(exit_diag.mark_start("3.4.9", "build"))
        state = json.loads(exit_diag.state_path().read_text(encoding="utf-8"))
        self.assertFalse(state["clean"])
        self.assertEqual(state["version"], "3.4.9")

    def test_clean_exit_marks_state(self) -> None:
        exit_diag.mark_start("3.4.9", "build")
        exit_diag.mark_clean_exit("tray-quit")
        state = json.loads(exit_diag.state_path().read_text(encoding="utf-8"))
        self.assertTrue(state["clean"])
        self.assertEqual(state["exit_reason"], "tray-quit")

    def test_restart_after_clean_exit_is_not_reported(self) -> None:
        exit_diag.mark_start("3.4.9", "build")
        exit_diag.mark_clean_exit()
        self.assertIsNone(exit_diag.mark_start("3.4.9", "build"))

    def test_dirty_state_is_reported_as_previous_run(self) -> None:
        exit_diag.mark_start("3.4.9", "build")
        # 模拟崩溃：没有 mark_clean_exit，直接"又启动了一次"
        previous = exit_diag.mark_start("3.5.0", "build2")
        self.assertIsNotNone(previous)
        self.assertEqual(previous["version"], "3.4.9")

    # ---- 证据

    def test_analyze_writes_evidence_report(self) -> None:
        exit_diag.mark_start("3.4.9", "build")
        previous = {"pid": 4321, "started_at": "2026-12-24 10:45:00",
                    "started_ts": 1.0, "version": "3.4.9", "clean": False}
        path = exit_diag.analyze_previous(previous)
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["previous_run"]["pid"], 4321)
        self.assertIn("行2", payload["app_log_tail"])
        self.assertIn("access violation", payload["crash_log_tail"])
        self.assertIn("DeskCountChen", payload["windows_error_event"])
        self.assertTrue(payload["crash_dump"].endswith("a.dmp"))

    def test_summary_mentions_abnormal_exit(self) -> None:
        exit_diag.analyze_previous({"pid": 7, "started_at": "2026-12-24 10:45:00",
                                    "version": "3.4.9"})
        text = exit_diag.summary()
        self.assertIn("未正常退出", text)
        self.assertIn("7", text)

    def test_report_text_without_record(self) -> None:
        self.assertIn("没有非正常退出记录", exit_diag.report_text())

    # ---- 公开版开关

    def test_enabled_defaults_true(self) -> None:
        self.assertTrue(exit_diag.enabled())

    def test_public_release_disables_diag(self) -> None:
        with mock.patch.object(exit_diag.build_info, "PUBLIC_RELEASE", True, create=True):
            self.assertFalse(exit_diag.enabled())

    def test_constant_disables_diag(self) -> None:
        with mock.patch.object(exit_diag, "ENABLED", False):
            self.assertFalse(exit_diag.enabled())


if __name__ == "__main__":
    unittest.main()
