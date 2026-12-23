"""启动环境守卫回归（3.4.6）。

用户反馈：关掉豆包客户端时本程序跟着消失，日志无退出记录、系统事件无崩溃 =
被外部强杀。这里锁死两件事：启动环境能被如实描述；自救用的命令行"先等本进程
放开互斥量、再拉起新实例"。
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import job_guard


class DescribeTests(unittest.TestCase):
    def test_describe_has_all_fields(self) -> None:
        ctx = job_guard.describe()
        for key in (
            "parent_pid", "parent_name", "in_job", "limit_flags",
            "kill_on_job_close", "breakaway_allowed",
        ):
            self.assertIn(key, ctx)
        self.assertIsInstance(ctx["kill_on_job_close"], bool)
        self.assertGreaterEqual(ctx["limit_flags"], 0)

    def test_process_name_of_bogus_pid_is_empty(self) -> None:
        self.assertEqual(job_guard.process_name(0), "")
        self.assertEqual(job_guard.process_name(999999), "")

    def test_current_process_name_is_exe_like(self) -> None:
        """父进程名能取到（测试进程的父进程是 python/终端，非空即可）。"""
        self.assertTrue(job_guard.process_name(job_guard.parent_pid()))

    def test_snapshot_fallback_reads_own_name(self) -> None:
        """快照退路要能拿到进程名（高权限进程 OpenProcess 会被拒，走的就是它）。"""
        own = job_guard._name_via_snapshot(os.getpid())
        self.assertTrue(own.lower().endswith(".exe"), own)


class JobFlagTests(unittest.TestCase):
    def test_kill_on_job_close_reads_flag(self) -> None:
        with mock.patch.object(job_guard, "job_limit_flags",
                               return_value=job_guard.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE):
            self.assertTrue(job_guard.kill_on_job_close())
        with mock.patch.object(job_guard, "job_limit_flags", return_value=0):
            self.assertFalse(job_guard.kill_on_job_close())
        with mock.patch.object(job_guard, "job_limit_flags",
                               return_value=job_guard.JOB_OBJECT_LIMIT_BREAKAWAY_OK):
            self.assertFalse(job_guard.kill_on_job_close())


class EscapeTests(unittest.TestCase):
    def test_delayed_start_waits_then_starts_exe(self) -> None:
        line = job_guard.delayed_start_script(r"E:\x\app.exe", wait_sec=4)
        self.assertIn("timeout /t 4", line)
        self.assertIn('"E:\\x\\app.exe"', line)
        self.assertLess(line.index("timeout"), line.index("app.exe"), "必须先等再启动")

    def test_escape_disabled_by_env(self) -> None:
        with mock.patch.dict(os.environ, {job_guard.ENV_DISABLE: "1"}):
            self.assertTrue(job_guard.escape_disabled())
        with mock.patch.dict(os.environ, {job_guard.ENV_DISABLE: "0"}):
            self.assertFalse(job_guard.escape_disabled())

    def test_relaunch_without_exe_is_noop(self) -> None:
        self.assertFalse(job_guard.relaunch_detached(""))


if __name__ == "__main__":
    unittest.main()
