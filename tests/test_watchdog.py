"""看门狗回归：退出判定、崩溃循环限流、命令行解析、真的会拉起。"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import watchdog

CRASH_ACCESS_VIOLATION = 0xC0000005
KILLED = 0xC000013A


class TempLogs(unittest.TestCase):
    """把看门狗的日志/状态文件都指到临时目录，别污染真实数据目录。"""

    def setUp(self) -> None:
        import tempfile
        import uuid

        self._tmp = tempfile.TemporaryDirectory()
        self.logs = Path(self._tmp.name)
        patches = [
            mock.patch.object(watchdog, "log_file", lambda: self.logs / "watchdog.log"),
            mock.patch.object(watchdog, "state_file", lambda: self.logs / "watchdog_state.json"),
            mock.patch.object(watchdog, "crash_loop_file", lambda: self.logs / "crash_loop.log"),
            # 互斥量是整台机器/整个会话共享的：正在运行的真实看门狗会占着它，
            # 测试必须换成一次性名字，否则会被判成"已有一个在跑"直接退出。
            mock.patch.object(watchdog, "MUTEX_NAME", f"CountChen.Watchdog.Test.{uuid.uuid4().hex}"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self) -> None:
        self._tmp.cleanup()


class ShouldRestartTests(unittest.TestCase):
    def test_normal_exit_never_restarts(self) -> None:
        self.assertFalse(watchdog.should_restart(0))
        self.assertFalse(watchdog.should_restart(0, user_quit=True))

    def test_crash_and_kill_restart(self) -> None:
        self.assertTrue(watchdog.should_restart(CRASH_ACCESS_VIOLATION))
        self.assertTrue(watchdog.should_restart(KILLED))
        self.assertTrue(watchdog.should_restart(1))

    def test_unknown_and_still_active_do_not_restart(self) -> None:
        self.assertFalse(watchdog.should_restart(None))
        self.assertFalse(watchdog.should_restart(259))

    def test_unreadable_exit_code_counts_as_crash(self) -> None:
        # 盯到了进程结束但读不出退出码：宁可按崩溃处理，也别放着不管
        self.assertTrue(watchdog.should_restart(watchdog.UNKNOWN_EXIT))

    def test_user_quit_flag_wins_over_crash_code(self) -> None:
        self.assertFalse(watchdog.should_restart(KILLED, user_quit=True))


class CrashLoopTests(TempLogs):
    def test_three_recent_restarts_block_further_attempts(self) -> None:
        now = 1_000_000.0
        state = {"restarts": [now - 10, now - 5, now - 1]}
        self.assertFalse(watchdog.restart_allowed(state, now))

    def test_two_recent_restarts_still_allowed(self) -> None:
        now = 1_000_000.0
        state = {"restarts": [now - 10, now - 5]}
        self.assertTrue(watchdog.restart_allowed(state, now))

    def test_old_restarts_are_pruned(self) -> None:
        now = 1_000_000.0
        state = {"restarts": [now - 900, now - 800, now - 700]}
        self.assertTrue(watchdog.restart_allowed(state, now))

    def test_record_restart_prunes_and_appends(self) -> None:
        now = 1_000_000.0
        state = watchdog.record_restart({"restarts": [now - 900]}, now)
        self.assertEqual(state["restarts"], [now])


class HealthyUptimeTests(TempLogs):
    def test_mark_healthy_clears_restart_history(self) -> None:
        watchdog.write_state({"restarts": [1.0, 2.0]})
        watchdog.mark_healthy()
        self.assertEqual(watchdog.read_state().get("restarts"), None)

    def test_mark_healthy_keeps_empty_state(self) -> None:
        watchdog.mark_healthy()
        self.assertEqual(watchdog.read_state(), {})


class CommandLineTests(unittest.TestCase):
    def test_detects_watchdog_invocation(self) -> None:
        self.assertTrue(watchdog.is_watchdog_invocation(["x.exe", "--watchdog"]))
        self.assertFalse(watchdog.is_watchdog_invocation(["x.exe"]))

    def test_parent_pid_two_forms(self) -> None:
        self.assertEqual(watchdog.parent_pid_from(["x", "--watchdog-parent", "4321"]), 4321)
        self.assertEqual(watchdog.parent_pid_from(["x", "--watchdog-parent=4321"]), 4321)

    def test_parent_pid_rejects_garbage(self) -> None:
        self.assertIsNone(watchdog.parent_pid_from(["x", "--watchdog-parent", "abc"]))
        self.assertIsNone(watchdog.parent_pid_from(["x", "--watchdog-parent", "0"]))
        self.assertIsNone(watchdog.parent_pid_from(["x"]))

    def test_self_command_carries_flags(self) -> None:
        command = watchdog.self_command(["--watchdog", "--watchdog-parent", "99"])
        self.assertIn("--watchdog", command)
        self.assertIn("99", command)
        self.assertIn(Path(sys.executable).name.lower(), command.lower())


class WaitForExitTests(unittest.TestCase):
    """真刀真枪读一次退出码 —— 这里曾经因为访问权限填错而永远读不出来。"""

    def test_reads_real_exit_code(self) -> None:
        import subprocess

        proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(3)"])
        self.addCleanup(proc.wait)
        self.assertEqual(watchdog.wait_for_exit(proc.pid), 3)

    def test_bogus_pid_returns_none(self) -> None:
        self.assertIsNone(watchdog.wait_for_exit(0x7FFFFFF))


class SpawnTests(unittest.TestCase):
    def test_disabled_by_env(self) -> None:
        with mock.patch.dict(os.environ, {watchdog.DISABLE_ENV: "1"}):
            self.assertFalse(watchdog.spawn_for_current_process())

    def test_no_nesting(self) -> None:
        with mock.patch.dict(os.environ, {watchdog.DISABLE_ENV: "0"}), \
             mock.patch.object(sys, "argv", ["main.py", "--watchdog", "--watchdog-parent", "1"]):
            self.assertFalse(watchdog.spawn_for_current_process())


class RunWatchdogTests(TempLogs):
    def test_missing_parent_pid_exits_quietly(self) -> None:
        self.assertEqual(watchdog.run_watchdog(["--watchdog"]), 0)

    def test_unreachable_parent_exits_quietly(self) -> None:
        with mock.patch.object(watchdog, "wait_for_exit", lambda pid: None):
            self.assertEqual(watchdog.run_watchdog(["--watchdog", "--watchdog-parent", "1"]), 0)
        self.assertTrue((self.logs / "watchdog.log").exists())

    def test_normal_exit_does_not_restart(self) -> None:
        started: list[str] = []
        with mock.patch.object(watchdog, "wait_for_exit", lambda pid: 0), \
             mock.patch.object(watchdog, "start_detached", started.append):
            self.assertEqual(watchdog.run_watchdog(["--watchdog", "--watchdog-parent", "7"]), 0)
        self.assertEqual(started, [])

    def test_crash_restarts_once_and_records_it(self) -> None:
        started: list[str] = []
        with mock.patch.object(watchdog, "wait_for_exit", lambda pid: CRASH_ACCESS_VIOLATION), \
             mock.patch.object(watchdog, "start_detached", lambda cmd: started.append(cmd) or True), \
             mock.patch.object(watchdog.time, "sleep", lambda s: None):
            self.assertEqual(watchdog.run_watchdog(["--watchdog", "--watchdog-parent", "7"]), 0)
        self.assertEqual(len(started), 1)
        state = watchdog.read_state()
        self.assertEqual(len(state.get("restarts", [])), 1)

    def test_crash_loop_writes_note_and_stops(self) -> None:
        import time

        now = time.time()
        watchdog.write_state({"restarts": [now - 5, now - 3, now - 1]})
        started: list[str] = []
        with mock.patch.object(watchdog, "wait_for_exit", lambda pid: CRASH_ACCESS_VIOLATION), \
             mock.patch.object(watchdog, "start_detached", started.append):
            self.assertEqual(watchdog.run_watchdog(["--watchdog", "--watchdog-parent", "7"]), 2)
        self.assertEqual(started, [], "崩溃循环时不许再拉起")
        self.assertIn("崩溃循环", (self.logs / "crash_loop.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
