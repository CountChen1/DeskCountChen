"""桌面挂件带稳定器单测：瞬时出现的窗口（SAO 点击特效等）不得触发布局跳动。

真机现象（2026-12-20 实测）：点 SAO 坞上的分类图标时，SAO 的点击特效是一个
LAYERED+TOOLWINDOW 顶层窗口，存在约 1.5s；看门狗每 1.5s 枚举一次，一来就避让，
图标行左跳 110px 再跳回来。稳定器要求新出现的带连续存在满稳定期才参与避让。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons.bands import BAND_SETTLE_S, BAND_MATCH_PX, BandSettler  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.overlay import DesktopIconOverlay  # noqa: E402
from tests.test_desktop_icons_overlay import Cat, FakeCache, StubController  # noqa: E402

# 真机数据（逻辑坐标）：SAO 的 HUD 横带压在屏幕底部；右缘中部一个小挂件；
# EFFECT 是点"文档下载"时抓到的点击特效窗口
BOTTOM = (224, 695, 1130, 138)
SIDE = (1394, 527, 145, 57)
EFFECT = (1076, 588, 172, 298)
TICK = 1.5  # 看门狗周期


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class BandSettlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = Clock()
        self.settler = BandSettler(clock=self.clock)

    def test_bands_present_at_startup_take_effect_immediately(self) -> None:
        self.assertEqual(self.settler.update([SIDE, BOTTOM]), (BOTTOM, SIDE))

    def test_new_band_waits_for_settle_time(self) -> None:
        self.settler.update([BOTTOM])
        self.assertEqual(self.settler.update([BOTTOM, SIDE]), (BOTTOM,), "新出现的带不能立刻生效")
        self.clock.advance(BAND_SETTLE_S - 0.1)
        self.assertEqual(self.settler.update([BOTTOM, SIDE]), (BOTTOM,))
        self.clock.advance(0.2)
        self.assertEqual(self.settler.update([BOTTOM, SIDE]), (BOTTOM, SIDE))

    def test_transient_effect_never_takes_effect(self) -> None:
        self.settler.update([BOTTOM])
        for _ in range(2):
            self.clock.advance(TICK)
            self.assertEqual(self.settler.update([BOTTOM, EFFECT]), (BOTTOM,))
        self.clock.advance(TICK)
        self.assertEqual(self.settler.update([BOTTOM]), (BOTTOM,))
        # 特效反复出现：没熬过稳定期的带一消失就丢弃，存在时长不会累加
        for _ in range(10):
            self.clock.advance(TICK)
            self.assertEqual(self.settler.update([BOTTOM, EFFECT]), (BOTTOM,))
            self.clock.advance(TICK)
            self.assertEqual(self.settler.update([BOTTOM]), (BOTTOM,))

    def test_active_band_lingers_then_is_forgotten(self) -> None:
        """保留期从"首次检测到它缺席"起算（缺席这件事只能在检测时才知道）。"""
        self.settler.update([BOTTOM, SIDE])
        self.clock.advance(3.0)
        self.assertEqual(self.settler.update([BOTTOM]), (BOTTOM, SIDE))
        self.clock.advance(BAND_SETTLE_S - 0.1)
        self.assertEqual(self.settler.update([BOTTOM]), (BOTTOM, SIDE), "消失后稳定期内仍参与避让")
        self.clock.advance(0.2)
        self.assertEqual(self.settler.update([BOTTOM]), (BOTTOM,))
        self.clock.advance(60.0)
        self.assertEqual(self.settler.update([BOTTOM]), (BOTTOM,))

    def test_active_band_flicker_does_not_interrupt(self) -> None:
        """检测抖一下（挂件重建窗口）：稳定期内重新出现，全程不中断。"""
        self.settler.update([BOTTOM, SIDE])
        self.clock.advance(TICK)
        self.assertEqual(self.settler.update([BOTTOM]), (BOTTOM, SIDE))
        self.clock.advance(TICK)
        self.assertEqual(self.settler.update([BOTTOM, SIDE]), (BOTTOM, SIDE))
        self.clock.advance(30.0)
        self.assertEqual(self.settler.update([BOTTOM, SIDE]), (BOTTOM, SIDE))

    def test_band_that_keeps_resizing_never_takes_effect(self) -> None:
        """悬停弹出的卡片：出现后被撑大、还在抽尺寸。几何一动就重新计时，永远不生效。"""
        self.settler.update([BOTTOM])
        self.clock.advance(TICK)
        self.assertEqual(self.settler.update([BOTTOM, EFFECT]), (BOTTOM,))
        # 真机日志里的两次矩形：(1344,719,216,374) -> (1340,728,215,373)
        grown = (1344, 719, 216, 374)
        shrunk = (1340, 728, 215, 373)
        self.clock.advance(TICK)
        self.assertEqual(self.settler.update([BOTTOM, grown]), (BOTTOM,))
        for _ in range(20):  # 反复"变大 5 秒、再抽一下尺寸"，一次也熬不过稳定期
            self.clock.advance(5.0)
            self.assertEqual(self.settler.update([BOTTOM, grown]), (BOTTOM,))
            self.clock.advance(0.5)
            self.assertEqual(self.settler.update([BOTTOM, shrunk]), (BOTTOM,))
            self.clock.advance(5.0)
            self.assertEqual(self.settler.update([BOTTOM, shrunk]), (BOTTOM,))
            self.clock.advance(0.5)
            self.assertEqual(self.settler.update([BOTTOM, grown]), (BOTTOM,))

    def test_jitter_within_tolerance_keeps_identity(self) -> None:
        jittered = (BOTTOM[0] + 3, BOTTOM[1] - 2, BOTTOM[2] - 4, BOTTOM[3] + 1)
        self.settler.update([BOTTOM])
        self.clock.advance(TICK)
        self.assertEqual(self.settler.update([jittered]), (jittered,), "微小抖动仍是同一条带")

        # 新带在稳定期内抖动：不重置稳定计时
        self.settler.update([BOTTOM, SIDE])
        self.clock.advance(4.5)
        side_jitter = (SIDE[0] + 5, SIDE[1] + 5, SIDE[2] - 5, SIDE[3] + 5)
        self.assertEqual(self.settler.update([BOTTOM, side_jitter]), (BOTTOM,))
        self.clock.advance(BAND_SETTLE_S - 4.5 + 0.1)
        self.assertEqual(self.settler.update([BOTTOM, side_jitter]), (BOTTOM, side_jitter))

    def test_beyond_tolerance_is_a_different_band(self) -> None:
        far = (SIDE[0] + BAND_MATCH_PX + 1, SIDE[1], SIDE[2], SIDE[3])
        self.settler.update([SIDE])
        self.clock.advance(3.0)
        self.assertEqual(self.settler.update([far]), (SIDE,), "相差超过容差的矩形不算同一条带")

    def test_moved_band_switches_without_a_gap(self) -> None:
        """挂件被拖到远处 = 旧位置消失 + 新位置出现；两者在同一轮切换，中间不会都不避让。"""
        moved = (300, 200, 400, 120)
        self.settler.update([BOTTOM])
        self.clock.advance(10.0)
        self.assertEqual(self.settler.update([moved]), (BOTTOM,))
        self.clock.advance(BAND_SETTLE_S - 0.1)
        self.assertEqual(self.settler.update([moved]), (BOTTOM,))
        self.clock.advance(0.2)
        self.assertEqual(self.settler.update([moved]), (moved,))

    def test_zero_settle_takes_effect_immediately(self) -> None:
        settler = BandSettler(settle_s=0, clock=self.clock)
        self.assertEqual(settler.update([BOTTOM]), (BOTTOM,))
        self.assertEqual(settler.update([BOTTOM, SIDE]), (BOTTOM, SIDE))
        self.assertEqual(settler.update([BOTTOM]), (BOTTOM,))

    def test_current_and_reset(self) -> None:
        self.settler.update([BOTTOM])
        self.clock.advance(30.0)
        self.assertEqual(self.settler.current(), (BOTTOM,))
        self.settler.reset()
        self.assertEqual(self.settler.current(), ())
        self.assertEqual(self.settler.update([SIDE]), (SIDE,), "reset 后首次检测再次立即生效")

    def test_first_empty_detection_does_not_spend_trust(self) -> None:
        """启动时枚举恰好为空：之后第一次看到常驻挂件仍算"启动时已在场"，立即生效。"""
        self.assertEqual(self.settler.update([]), ())
        self.assertEqual(self.settler.update([BOTTOM, SIDE]), (BOTTOM, SIDE))

    def test_reset_then_empty_keeps_trust(self) -> None:
        self.settler.update([BOTTOM])
        self.settler.reset()
        self.assertEqual(self.settler.update([]), ())
        self.clock.advance(30.0)
        self.assertEqual(self.settler.update([SIDE]), (SIDE,))

    def test_garbage_input_does_not_raise(self) -> None:
        self.assertEqual(self.settler.update([("10", "20", "30", "40")]), ((10, 20, 30, 40),))
        self.assertEqual(self.settler.update([]), ((10, 20, 30, 40),), "首次缺席：进入保留期")
        self.clock.advance(BAND_SETTLE_S + 1.0)
        self.assertEqual(self.settler.update([]), ())


class OverlayBandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _overlay(self) -> DesktopIconOverlay:
        cats = [Cat("cat_a", "A"), Cat("cat_b", "B")]
        ctrl = StubController(cats)
        cfg = DesktopIconsConfig()
        cfg.slots = [IconSlot(index=0, cat_id="cat_a"), IconSlot(index=1, cat_id="cat_b")]
        overlay = DesktopIconOverlay(ctrl, cfg, FakeCache(), ctrl)
        self.addCleanup(overlay.stop)
        return overlay

    def test_overlay_ignores_transient_band(self) -> None:
        overlay = self._overlay()
        clock = Clock()
        overlay._band_settler = BandSettler(clock=clock)
        detected = [(0, 700, 800, 100)]
        overlay._hud_bands_logical = lambda: list(detected)
        overlay.apply_layout()
        self.assertEqual(overlay._bands_used, ((0, 700, 800, 100),))
        before = {cat: (p.x, p.y) for cat, p in overlay._placements.items()}

        detected.append((300, 500, 200, 150))  # 瞬时特效压在图标上
        clock.advance(TICK)
        overlay.apply_layout()
        self.assertEqual(overlay._bands_used, ((0, 700, 800, 100),))
        self.assertEqual({cat: (p.x, p.y) for cat, p in overlay._placements.items()}, before,
                         "瞬时窗口不得让图标挪位")

        detected.pop()
        clock.advance(TICK)
        overlay.apply_layout()
        self.assertEqual(overlay._bands_used, ((0, 700, 800, 100),))

    def test_overlay_adopts_persistent_band_after_settle(self) -> None:
        overlay = self._overlay()
        clock = Clock()
        overlay._band_settler = BandSettler(clock=clock)
        detected = [(0, 700, 800, 100)]
        overlay._hud_bands_logical = lambda: list(detected)
        overlay.apply_layout()
        detected.append((300, 500, 200, 150))  # 用户新放了一个常驻挂件
        first_seen = clock.now + TICK  # 下一次看门狗周期才首次检测到它
        clock.advance(TICK)
        overlay.apply_layout()
        self.assertEqual(overlay._bands_used, ((0, 700, 800, 100),))
        # 从首次看到它起，不到稳定期都不生效
        while clock.now + TICK < first_seen + BAND_SETTLE_S:
            clock.advance(TICK)
            overlay.apply_layout()
            self.assertEqual(overlay._bands_used, ((0, 700, 800, 100),),
                             "稳定期没到，常驻带也不能立刻生效")
        clock.advance(TICK)  # 连续存在满稳定期
        overlay.apply_layout()
        self.assertEqual(overlay._bands_used, ((0, 700, 800, 100), (300, 500, 200, 150)))

    def test_overlay_keeps_last_bands_when_detection_fails(self) -> None:
        overlay = self._overlay()
        overlay._band_settler = BandSettler(clock=Clock())
        overlay._hud_bands_logical = lambda: [(0, 700, 800, 100)]
        overlay.apply_layout()
        self.assertEqual(overlay._bands_used, ((0, 700, 800, 100),))

        def boom():
            raise OSError("枚举失败")

        overlay._hud_bands_logical = boom
        overlay.apply_layout()
        self.assertEqual(overlay._bands_used, ((0, 700, 800, 100),), "检测失败不能让图标跳进挂件底下")


if __name__ == "__main__":
    unittest.main()
