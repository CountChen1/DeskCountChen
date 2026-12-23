"""「边框大小」拉条：0% = 最小边框、100% = 最大边框，中间不许有拉不动的空行程。

用户口径：原来拉条能拉到 300%，但图标区尺寸有 32–128px 的硬限制，实际到 190%
左右就顶住不动了，剩下一大截是死行程。现在把整条拉条重新分配到 0–100%，两端
正好对应图标区能缩到的最小 / 能放到最大的边框。
"""

from __future__ import annotations

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.desktop_icons import MODE_FREE  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.layout import (  # noqa: E402
    DEFAULT_FONT_PX,
    ICON_PADDING_PX,
    MAX_ICON_PX,
    MIN_ICON_PX,
    frame_size,
)
from app.desktop_icons.quick_settings import (  # noqa: E402
    FRAME_SCALE_MAX_PCT,
    FRAME_SCALE_MIN_PCT,
    IconQuickSettings,
)

_APP = QApplication.instance() or QApplication(sys.argv[:1])

_CAT_TYPE = type("FrameCat", (), {})


def _cat(cat_id: str = "cat_a", label: str = "社交通讯"):
    cat = _CAT_TYPE()
    cat.id = cat_id
    cat.label = label
    cat.dir = ""
    cat.image = ""
    return cat


class FrameSliderMappingTests(unittest.TestCase):
    def _panel(self):
        cfg = DesktopIconsConfig(mode=MODE_FREE, slots=[IconSlot(cat_id="cat_a", index=0)])
        panel = IconQuickSettings(
            cat_id="cat_a",
            cat_label="社交通讯",
            config=cfg,
            categories=[_cat()],
            dispatch=lambda *_a, **_k: None,
        )
        self.addCleanup(panel.close)
        return panel, cfg

    def test_slider_covers_zero_to_hundred(self) -> None:
        panel, _cfg = self._panel()
        self.assertEqual(panel._frame_slider.minimum(), FRAME_SCALE_MIN_PCT)
        self.assertEqual(panel._frame_slider.maximum(), FRAME_SCALE_MAX_PCT)
        self.assertEqual((FRAME_SCALE_MIN_PCT, FRAME_SCALE_MAX_PCT), (0, 100))

    def test_zero_is_the_smallest_real_frame(self) -> None:
        panel, _cfg = self._panel()
        width, height = panel._frame_metrics(0)
        self.assertEqual((width, height), (MIN_ICON_PX, MIN_ICON_PX))
        self.assertEqual(
            frame_size(width, height, ICON_PADDING_PX, DEFAULT_FONT_PX),
            frame_size(MIN_ICON_PX, MIN_ICON_PX, ICON_PADDING_PX, DEFAULT_FONT_PX),
        )

    def test_hundred_is_the_largest_real_frame(self) -> None:
        panel, _cfg = self._panel()
        width, height = panel._frame_metrics(100)
        self.assertEqual((width, height), (MAX_ICON_PX, MAX_ICON_PX))

    def test_no_dead_zone_across_the_whole_slider(self) -> None:
        """0→100 每一格都必须真的变，而且首尾正好顶到上下限。"""
        panel, _cfg = self._panel()
        widths = []
        for value in range(0, 101):
            width, _height = panel._frame_metrics(value)
            widths.append(width)
        self.assertEqual(widths[0], MIN_ICON_PX, "0% 要顶到最小")
        self.assertEqual(widths[-1], MAX_ICON_PX, "100% 要顶到最大")
        self.assertEqual(widths, sorted(widths), "中间不许倒退")
        # 连续 5 格至少变 1px，说明没有"拖了不动"的分段
        for start in range(0, 96):
            self.assertLess(widths[start], widths[start + 5],
                            f"{start}%→{start + 5}% 拖了没反应（{widths[start]}px）")

    def test_percentage_round_trip(self) -> None:
        panel, cfg = self._panel()
        for value in (0, 20, 33, 50, 75, 100):
            width, height = panel._frame_metrics(value)
            cfg.set_icon_style("cat_a", size_px=width, h_px=height)
            self.assertLessEqual(abs(panel._frame_scale() - value), 2,
                                 f"{value}% 存进去再读回来对不上：{panel._frame_scale()}%")

    def test_default_frame_sits_inside_the_range(self) -> None:
        panel, _cfg = self._panel()
        pct = panel._default_frame_pct()
        self.assertGreater(pct, 0)
        self.assertLess(pct, 100)
        # 默认图标 64px：外框 76×98，最小 44×66、最大 140×162
        self.assertEqual(pct, round((76 - 44) * 100 / (140 - 44)))
        cfg = panel._config
        cfg.set_icon_style("cat_a", size_px=0, h_px=0)
        self.assertEqual(panel._frame_scale(), pct, "没改过边框时拉条要停在默认位置")

    def test_apply_all_still_carries_the_size(self) -> None:
        calls: list[tuple[str, dict]] = []
        cfg = DesktopIconsConfig(mode=MODE_FREE, slots=[IconSlot(cat_id="cat_a", index=0)])
        panel = IconQuickSettings(
            cat_id="cat_a",
            cat_label="社交通讯",
            config=cfg,
            categories=[_cat()],
            dispatch=lambda action, payload: calls.append((action, payload)),
        )
        self.addCleanup(panel.close)
        panel._apply_all.setChecked(True)
        panel._on_frame_scale_changed(100)
        from app.desktop_icons.context_menu import ContextMenuBuilder

        hits = [c for c in calls if c[0] == ContextMenuBuilder.ACTION_SET_ICON_FRAME]
        self.assertTrue(hits, "拉条没有派发边框尺寸")
        self.assertEqual(hits[-1][1]["width"], MAX_ICON_PX)
        self.assertEqual(hits[-1][1]["height"], MAX_ICON_PX)
        self.assertTrue(hits[-1][1]["apply_all"])


class ApplyAllFrameKeepsPositionsTests(unittest.TestCase):
    """「应用至全局」改边框大小时，不许把用户摆好的图标重新排队（曾把两个图标对调）。"""

    def _overlay(self):
        from tests.test_desktop_icon_personalization import _make_overlay
        from app.desktop_icons import MODE_ROW

        overlay, cfg, _cats = _make_overlay(MODE_ROW, "cat_a", "cat_b", "cat_c")
        self.addCleanup(overlay.stop)
        return overlay, cfg

    def test_apply_all_frame_does_not_resort_icons(self) -> None:
        overlay, cfg = self._overlay()
        # 用户手动把前两个图标拖成"对调"的样子：靠的就是单图标偏移
        cfg.slot_for("cat_a").offset_x = 150
        cfg.slot_for("cat_b").offset_x = -150
        cfg.slot_for("cat_a").has_offset = True
        cfg.slot_for("cat_b").has_offset = True
        overlay.apply_layout()
        before = {cid: (p.x + p.w / 2.0, p.y + p.h / 2.0)
                  for cid, p in overlay._placements.items()}
        old_h = next(iter(overlay._placements.values())).h
        overlay.set_icon_frame("cat_a", {"width": 100, "height": 100, "apply_all": True})
        new_h = next(iter(overlay._placements.values())).h
        # 横条贴着屏幕底部，外框长高后整条会被顶上去半个增高量，这是几何必然
        slack_y = (new_h - old_h) / 2.0 + 1
        for cid, (cx, cy) in before.items():
            placed = overlay._placements[cid]
            self.assertLessEqual(abs(placed.x + placed.w / 2.0 - cx), 1,
                                 f"{cid}: 应用至全局后图标横向跳位了（对调）")
            self.assertLessEqual(abs(placed.y + placed.h / 2.0 - cy), slack_y,
                                 f"{cid}: 应用至全局后图标纵向跳位了")
        self.assertNotEqual(cfg.slot_for("cat_a").offset_x, 0,
                            "用户摆位用的偏移不能被清掉")

    def test_apply_all_frame_really_changes_every_frame(self) -> None:
        overlay, _cfg = self._overlay()
        overlay.set_icon_frame("cat_a", {"width": 100, "height": 100, "apply_all": True})
        for placed in overlay._placements.values():
            # 外框 = 图标区 + 两侧边距（+ 文字行），图标区应当是 100
            self.assertEqual(placed.w - 2 * ICON_PADDING_PX, 100)
            self.assertEqual(placed.h - 2 * ICON_PADDING_PX - DEFAULT_FONT_PX - 10, 100)


if __name__ == "__main__":
    unittest.main()
