"""「要不要在桌面上建快捷方式」提示：到期判定与次数封顶。

只测纯逻辑（不弹任何真实对话框、不往真桌面写 .lnk）：
- 阈值是 0 / 7 / 30 天，弹出三次之后永不再弹；
- 读不到目录创建时间时只弹第一次，不因为拿不到时间就一次都不弹；
- 提示文案里必须写明"大概会出现三次，之后永不弹出"。
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from app import shortcut_tips


class ThresholdTest(unittest.TestCase):
    def setUp(self) -> None:
        self.created = datetime(2026, 1, 1, 12, 0, 0)

    def test_thresholds_are_zero_seven_thirty_days(self) -> None:
        self.assertEqual(shortcut_tips.THRESHOLD_DAYS, (0, 7, 30))
        self.assertEqual(shortcut_tips.TIP_COUNT_MAX, 3)

    def test_first_tip_due_immediately(self) -> None:
        self.assertTrue(shortcut_tips.count_due(0, self.created, self.created))

    def test_second_tip_waits_one_week(self) -> None:
        self.assertFalse(
            shortcut_tips.count_due(1, self.created, self.created + timedelta(days=6))
        )
        self.assertTrue(
            shortcut_tips.count_due(1, self.created, self.created + timedelta(days=7))
        )

    def test_third_tip_waits_one_month(self) -> None:
        self.assertFalse(
            shortcut_tips.count_due(2, self.created, self.created + timedelta(days=29))
        )
        self.assertTrue(
            shortcut_tips.count_due(2, self.created, self.created + timedelta(days=30))
        )

    def test_no_fourth_tip_ever(self) -> None:
        far_future = self.created + timedelta(days=3650)
        self.assertFalse(shortcut_tips.count_due(3, self.created, far_future))
        self.assertFalse(shortcut_tips.count_due(4, self.created, far_future))

    def test_missing_creation_time_still_shows_first_tip(self) -> None:
        self.assertTrue(shortcut_tips.count_due(0, None))
        self.assertFalse(shortcut_tips.count_due(1, None), "拿不到时间就不该猜第二/三次")

    def test_next_due_at_matches_threshold(self) -> None:
        self.assertEqual(
            shortcut_tips.next_due_at(1, self.created),
            self.created + timedelta(days=7),
        )
        self.assertIsNone(shortcut_tips.next_due_at(3, self.created))


class TextAndPartsTest(unittest.TestCase):
    def test_tip_text_mentions_three_times_and_manual_open(self) -> None:
        text = shortcut_tips.TIP_TEXT
        self.assertIn("大概会出现三次，之后永不弹出", text)
        self.assertIn("本程序目录所在的位置", text)
        self.assertIn("快捷方式", text)

    def test_program_dir_contains_entry(self) -> None:
        program_dir = shortcut_tips.program_dir()
        self.assertTrue(program_dir.is_dir())
        self.assertTrue((program_dir / "main.py").is_file())

    def test_launch_parts_source_mode_points_at_main_py(self) -> None:
        target, arguments, working_dir = shortcut_tips.launch_parts()
        self.assertTrue(target.lower().endswith((".exe",)))
        self.assertIn("main.py", arguments)
        self.assertTrue(working_dir)

    def test_shortcut_path_defaults_to_desktop_root(self) -> None:
        from pathlib import Path

        path = shortcut_tips.shortcut_path(Path("C:/fake/desktop"))
        self.assertEqual(path, Path("C:/fake/desktop") / "DeskCountChen.lnk")

    def test_dir_created_at_reads_real_directory(self) -> None:
        stamp = shortcut_tips.dir_created_at(shortcut_tips.program_dir())
        self.assertIsInstance(stamp, datetime)


if __name__ == "__main__":
    unittest.main()
