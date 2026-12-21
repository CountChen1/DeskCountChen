"""拖边框缩放单个图标时，其他图标必须一动不动。

用户原话："鼠标悬浮在图标边框并且点击拖拉改变图标边框尺寸时，会导致其他的
图标移动位置，改正它。"

横条 / 竖条布局里以前会为了"别压到邻居"把邻位顺着排列方向推开，看起来就是
"我拉一个图标，别的图标全在动"。现在改为：只有被拉的那个图标变，其余图标
钉死在屏幕原位（允许暂时压住邻里，用户自己会挑位置）。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.layout import MODE_COLUMN, MODE_ROW  # noqa: E402
from app.desktop_icons.overlay import DesktopIconOverlay  # noqa: E402
from tests.test_desktop_icons_overlay import (  # noqa: E402
    Cat,
    FakeCache,
    StubController,
)

CATS = [Cat(f"cat_{letter}", letter.upper()) for letter in "abcd"]


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _overlay(self, mode: str) -> DesktopIconOverlay:
        ctrl = StubController(CATS)
        cfg = DesktopIconsConfig()
        cfg.mode = mode
        cfg.slots = [IconSlot(index=i, cat_id=c.id) for i, c in enumerate(CATS)]
        overlay = DesktopIconOverlay(ctrl, cfg, FakeCache(), ctrl)
        overlay._categories = CATS  # noqa: SLF001 正常由 start() 从 controller.cfg 注入
        self.addCleanup(overlay.stop)
        overlay._hud_bands_logical = lambda: []  # noqa: SLF001 测试里不躲挂件
        overlay.apply_layout()
        return overlay

    @staticmethod
    def _positions(overlay: DesktopIconOverlay) -> dict[str, tuple[int, int, int, int]]:
        return {
            cat_id: (p.x, p.y, p.w, p.h)
            for cat_id, p in overlay._placements.items()  # noqa: SLF001
        }

    def _resize(self, overlay: DesktopIconOverlay, cat_id: str, dw: int, dh: int) -> None:
        """按 IconWindow 释放鼠标时的调用序列模拟一次"拉边框"缩放。

        ``IconWindow`` 发的是**图片区**尺寸（外框 = 图片区 + 两侧留白），
        所以这里按 ``size_px`` 加增量，落到布局上就是外框宽高各加 ``dw`` / ``dh``。
        """
        placed = overlay._placements[cat_id]  # noqa: SLF001
        overlay._resize_preview[cat_id] = (  # noqa: SLF001
            placed.x, placed.y, placed.w + dw, placed.h + dh,
        )
        overlay._on_size_changed(  # noqa: SLF001
            cat_id, placed.size_px + dw, placed.h_px + dh,
        )


class RowResizeKeepsNeighborsTests(_Base):
    def test_wider_icon_does_not_push_neighbors(self) -> None:
        overlay = self._overlay(MODE_ROW)
        before = self._positions(overlay)
        self._resize(overlay, "cat_a", 60, 0)
        after = self._positions(overlay)
        for cat_id in ("cat_b", "cat_c", "cat_d"):
            self.assertEqual(after[cat_id], before[cat_id],
                             f"{cat_id} 被拉宽的那一个挤走了：{before[cat_id]} → {after[cat_id]}")
        self.assertEqual(after["cat_a"][0], before["cat_a"][0], "被拉的图标左上角不该动")
        self.assertEqual(after["cat_a"][2], before["cat_a"][2] + 60)

    def test_taller_icon_does_not_push_neighbors(self) -> None:
        overlay = self._overlay(MODE_ROW)
        before = self._positions(overlay)
        self._resize(overlay, "cat_b", 0, 40)
        after = self._positions(overlay)
        for cat_id in ("cat_a", "cat_c", "cat_d"):
            self.assertEqual(after[cat_id], before[cat_id], f"{cat_id} 被挤到了")
        self.assertEqual(after["cat_b"][3], before["cat_b"][3] + 40)

    def test_shrink_does_not_pull_neighbors(self) -> None:
        overlay = self._overlay(MODE_ROW)
        self._resize(overlay, "cat_a", 50, 0)  # 先拉宽，再缩回去
        before = self._positions(overlay)
        self._resize(overlay, "cat_a", -50, 0)
        after = self._positions(overlay)
        for cat_id in ("cat_b", "cat_c", "cat_d"):
            self.assertEqual(after[cat_id], before[cat_id], f"缩小把 {cat_id} 拉动了")
        self.assertEqual(after["cat_a"][2], before["cat_a"][2] - 50)

    def test_positions_survive_save_and_reload(self) -> None:
        """钉住的位置必须写进 offset，重排/重启后不跑。"""
        overlay = self._overlay(MODE_ROW)
        before = self._positions(overlay)
        self._resize(overlay, "cat_c", 48, 0)
        pinned = self._positions(overlay)
        overlay.apply_layout()  # 再全量排一次（等同重启后的那次重排）
        self.assertEqual(self._positions(overlay), pinned, "重排后位置又变了")
        self.assertEqual(
            {k: v for k, v in pinned.items() if k != "cat_c"},
            {k: v for k, v in before.items() if k != "cat_c"},
        )


class ResetFrameTests(_Base):
    """「恢复边框尺寸」：宽高回默认，其余图标一动不动。"""

    def test_reset_restores_default_and_keeps_neighbors(self) -> None:
        overlay = self._overlay(MODE_ROW)
        original = self._positions(overlay)
        self._resize(overlay, "cat_b", 46, 30)
        stretched = self._positions(overlay)
        self.assertNotEqual(stretched["cat_b"][2], original["cat_b"][2])

        overlay.reset_icon_frame("cat_b")
        after = self._positions(overlay)
        self.assertEqual(after["cat_b"][2:], original["cat_b"][2:], "宽高要回到默认")
        self.assertEqual(after["cat_b"][:2], original["cat_b"][:2], "左上角也回原位")
        for cat_id in ("cat_a", "cat_c", "cat_d"):
            self.assertEqual(after[cat_id], original[cat_id], f"{cat_id} 不该被动到")

    def test_reset_all_applies_to_every_icon(self) -> None:
        overlay = self._overlay(MODE_ROW)
        original = self._positions(overlay)
        self._resize(overlay, "cat_a", 40, 20)
        self._resize(overlay, "cat_c", 30, 10)
        overlay.reset_icon_frame("cat_a", apply_all=True)
        self.assertEqual(self._positions(overlay), original, "全部恢复后就是默认那排")

    def test_unknown_category_is_ignored(self) -> None:
        overlay = self._overlay(MODE_ROW)
        before = self._positions(overlay)
        overlay.reset_icon_frame("cat_ghost")
        self.assertEqual(self._positions(overlay), before)


class BorderSectionTests(_Base):
    """「边框大小」拉条与「恢复默认边框」：改的只是边框。"""

    def test_frame_slider_payload_scales_only_that_icon(self) -> None:
        overlay = self._overlay(MODE_ROW)
        before = self._positions(overlay)
        overlay.set_icon_frame("cat_a", {"width": 104, "height": 64})
        after = self._positions(overlay)
        self.assertEqual(after["cat_a"][2], 104 + 12, "外框 = 图标区 + 两侧边距")
        for cat_id in ("cat_b", "cat_c", "cat_d"):
            self.assertEqual(after[cat_id], before[cat_id], "别的图标不许动")

    def test_frame_apply_all_resizes_every_icon(self) -> None:
        overlay = self._overlay(MODE_ROW)
        overlay.set_icon_frame("cat_a", {"width": 104, "height": 64, "apply_all": True})
        sizes = {cid: (p.w, p.h) for cid, p in overlay._placements.items()}
        for cid, (width, height) in sizes.items():
            self.assertEqual((width, height), (104 + 12, 64 + 12 + 22), f"{cid} 没跟上比例")

    def test_reset_border_clears_size_color_and_borderless(self) -> None:
        overlay = self._overlay(MODE_ROW)
        original = self._positions(overlay)
        self._resize(overlay, "cat_a", 40, 20)
        overlay.set_icon_border_color("cat_a", {"color": "#FF0000"})
        overlay.set_icon_borderless("cat_a", {"borderless": True})
        self.assertEqual(overlay.config.icon_border_color("cat_a"), "#FF0000")

        overlay.reset_icon_border("cat_a")
        cfg = overlay.config
        self.assertEqual(self._positions(overlay), original, "尺寸与位置都回默认")
        self.assertIsNone(cfg.icon_border_color("cat_a"), "边框颜色回自动")
        self.assertFalse(cfg.icon_borderless("cat_a"), "无边框模式关掉")
        self.assertFalse(overlay.windows["cat_a"]._borderless)

    def test_reset_border_all_clears_every_icon(self) -> None:
        overlay = self._overlay(MODE_ROW)
        original = self._positions(overlay)
        self._resize(overlay, "cat_b", 30, 10)
        overlay.set_icon_borderless("cat_c", {"borderless": True})
        overlay.reset_icon_border("", apply_all=True)
        self.assertEqual(self._positions(overlay), original)
        for cat in CATS:
            self.assertFalse(overlay.config.icon_borderless(cat.id))
            self.assertIsNone(overlay.config.icon_border_color(cat.id))


class IconMetricsKeepsPositionsTests(_Base):
    """「图标大小 / 文字大小」+「应用至全局」：只改内容，绝不移动摆好的图标。"""

    def _arrange(self, overlay: DesktopIconOverlay) -> dict[str, tuple[int, int, int, int]]:
        """模拟用户把图标逐个拖开（落盘 offset），再确认一次重排。"""
        for index, slot in enumerate(overlay.config.slots):
            slot.offset_x = -30 * index
            slot.offset_y = 18
            slot.has_offset = True
        overlay.apply_layout()
        return self._positions(overlay)

    def test_icon_size_apply_all_never_relayouts(self) -> None:
        overlay = self._overlay(MODE_ROW)
        arranged = self._arrange(overlay)
        calls: list[int] = []
        real = overlay.apply_layout
        overlay.apply_layout = lambda: (calls.append(1), real())[1]  # noqa: SLF001
        overlay.set_icon_metrics("cat_a", {"icon_px": 128, "apply_all": True})
        self.assertEqual(calls, [], "改图标大小不该触发整组重排")
        self.assertEqual(self._positions(overlay), arranged, "摆好的位置被挪动了")
        for slot in overlay.config.slots:
            self.assertEqual(slot.content_px, 128, "全局都该跟着变大小")

    def test_font_size_apply_all_never_relayouts(self) -> None:
        overlay = self._overlay(MODE_COLUMN)
        arranged = self._arrange(overlay)
        overlay.set_icon_metrics("cat_a", {"font_px": 20, "apply_all": True})
        self.assertEqual(self._positions(overlay), arranged, "改文字大小不该挪位置")
        self.assertEqual(overlay.windows["cat_a"]._font_px, 20)


class ColumnResizeKeepsNeighborsTests(_Base):
    def test_taller_icon_does_not_push_neighbors(self) -> None:
        overlay = self._overlay(MODE_COLUMN)
        before = self._positions(overlay)
        self._resize(overlay, "cat_b", 0, 56)
        after = self._positions(overlay)
        for cat_id in ("cat_a", "cat_c", "cat_d"):
            self.assertEqual(after[cat_id], before[cat_id], f"{cat_id} 被挤走了")
        self.assertEqual(after["cat_b"][3], before["cat_b"][3] + 56)


if __name__ == "__main__":
    unittest.main()
