"""单图标个性化这一批功能的单测。

- 配置：宽高独立 / 边距 / 字号 / 单图标背景覆盖的读写，旧配置兼容，「应用至全局」；
- 布局：外框尺寸 = 图标区 + 边距 + 文字行，宽高各自独立；
- overlay：缩放 / 改字号后其余图标不移动；背景只改一个图标或应用至全局；
- 右键浮窗：滑条 / 勾选框 / 图片按钮分发正确的动作，调整过程中浮窗不关闭；
- 图标编辑器：缩放 / 旋转 / 平移后的渲染结果；
- Qt 自带对话框中文化；「点外面关闭」不会误伤从浮窗打开的对话框。
"""

from __future__ import annotations

import os
import shutil
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, QRect, QTimer, QTranslator, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton,
    QApplication,
    QColorDialog,
    QDialog,
    QPushButton,
    QToolButton,
    QWidget,
)

from app.desktop_icons import overlay as overlay_module  # noqa: E402
from app.desktop_icons import MODE_LABELS, MODE_RING, MODE_ROW  # noqa: E402
from app.desktop_icons.config import (  # noqa: E402
    FONT_MAX_PX,
    PAD_MAX_PX,
    DesktopIconsConfig,
    IconSlot,
    _has_structural_problems,
)
from app.desktop_icons.layout import DEFAULT_FONT_PX  # noqa: E402
from app.desktop_icons.context_menu import ContextMenuBuilder  # noqa: E402
from app.desktop_icons.icon_editor import (  # noqa: E402
    CANVAS_PX,
    MAX_SOURCE_PX,
    OUTPUT_PX,
    SHAPE_CIRCLE,
    SHAPE_SQUARE,
    IconCanvas,
    IconEditorDialog,
    looks_circular,
)
from app.desktop_icons.layout import compute_row, frame_size, icon_size, slot_content, slot_frame  # noqa: E402
from app.desktop_icons.menu_dismiss import MenuDismissWatcher  # noqa: E402
from app.desktop_icons.overlay import DesktopIconOverlay  # noqa: E402
from app.desktop_icons.quick_settings import IconQuickSettings  # noqa: E402
from app.i18n import install_qt_translator, translation_file  # noqa: E402
from tests.test_desktop_icons_interactions import FakeSource  # noqa: E402
from tests.test_desktop_icons_overlay import Cat, FakeCache, StubController  # noqa: E402

_RED = QColor(255, 0, 0)
AVAIL = (0, 0, 1536, 824)


def _cats(*ids: str) -> list:
    return [type("Cat", (), {"id": cid, "label": cid.upper(), "dir": "", "image": ""})() for cid in ids]


def _make_overlay(mode: str, *ids: str):
    """真实 overlay（未嵌入桌面）+ 按槽位顺序排好的分类；调用方负责 overlay.stop()。"""
    cats = _cats(*ids)
    ctrl = StubController(cats)
    cfg = DesktopIconsConfig()
    cfg.mode = mode
    cfg.slots = [IconSlot(index=i, cat_id=c.id) for i, c in enumerate(cats)]
    overlay = DesktopIconOverlay(ctrl, cfg, FakeCache(), ctrl)
    overlay._categories = cats  # 正常由 start() 从 controller.cfg 注入
    overlay.apply_layout()
    return overlay, cfg, cats


class PerIconConfigTests(unittest.TestCase):
    def test_slot_round_trip(self) -> None:
        slot = IconSlot(0, "cat_a", size_px=90, h_px=40, rotation=12.5, pad_px=14, font_px=18,
                        bg_style="glass", bg_color="#112233", bg_opacity=30)
        self.assertEqual(IconSlot.from_dict(slot.to_dict()), slot)
        cfg = DesktopIconsConfig()
        cfg.slots = [slot]
        self.assertEqual(DesktopIconsConfig.from_dict(cfg.to_dict()).slots, [slot])

    def test_legacy_slot_is_square_with_defaults(self) -> None:
        slot = IconSlot.from_dict({"index": 0, "cat_id": "cat_a", "size_px": 100})
        self.assertEqual(slot.size_px, 100)
        self.assertIsNone(slot.h_px)
        self.assertIsNone(slot.pad_px)
        self.assertIsNone(slot.font_px)
        self.assertIsNone(slot.bg_style)
        self.assertIsNone(slot.bg_color)
        self.assertIsNone(slot.bg_opacity)

    def test_invalid_values_fall_back(self) -> None:
        slot = IconSlot.from_dict({
            "index": 0, "cat_id": "c", "h_px": 5, "pad_px": 999, "font_px": "abc",
            "bg_style": "neon", "bg_color": "red", "bg_opacity": 140,
        })
        self.assertIsNone(slot.h_px, "高度不在 32–128 内 = 没设置（正方形）")
        self.assertEqual(slot.pad_px, PAD_MAX_PX)
        self.assertIsNone(slot.font_px)
        self.assertIsNone(slot.bg_style)
        self.assertIsNone(slot.bg_color)
        self.assertEqual(slot.bg_opacity, 100)

    def test_structural_check_accepts_optional_none(self) -> None:
        base = {"version": 1, "mode": "row", "ring_center": {}, "anchor_screen": "", "icon_px": 64}
        optional = {"index": 0, "cat_id": "a", "h_px": None, "pad_px": None, "font_px": None,
                    "bg_style": None, "bg_color": None, "bg_opacity": None}
        self.assertFalse(_has_structural_problems({**base, "slots": [optional]}))
        self.assertTrue(_has_structural_problems({**base, "slots": [{**optional, "pad_px": []}]}))
        self.assertTrue(_has_structural_problems({**base, "slots": [{**optional, "bg_color": 7}]}))

    def test_icon_background_override_and_apply_to_all(self) -> None:
        cfg = DesktopIconsConfig()
        cfg.slots = [IconSlot(0, "cat_a"), IconSlot(1, "cat_b")]
        cfg.set_background("glass", "#202630", 55)
        self.assertEqual(cfg.icon_background("cat_a"), ("glass", "#202630", 55))

        cfg.set_icon_background("cat_a", "glass", "#FF0000", 80)
        self.assertEqual(cfg.icon_background("cat_a"), ("glass", "#FF0000", 80))
        self.assertEqual(cfg.icon_background("cat_b"), ("glass", "#202630", 55), "别的图标不受影响")
        self.assertEqual(cfg.background_color, "#202630", "全局设置不被单图标改动")

        cfg.apply_background_to_all("glass", "#00FF00", 40)
        self.assertEqual(cfg.icon_background("cat_a"), ("glass", "#00FF00", 40), "应用至全局后所有图标一致")
        self.assertEqual(cfg.icon_background("cat_b"), ("glass", "#00FF00", 40))
        self.assertTrue(all(slot.bg_style is None for slot in cfg.slots), "单图标覆盖被清除")

    def test_transparent_override_zeroes_opacity(self) -> None:
        cfg = DesktopIconsConfig()
        cfg.slots = [IconSlot(0, "cat_a")]
        cfg.set_icon_background("cat_a", "transparent", None, 50)
        self.assertEqual(cfg.icon_background("cat_a"), ("transparent", cfg.background_color, 0))

    def test_swap_and_reset_cover_new_fields(self) -> None:
        cfg = DesktopIconsConfig()
        cfg.slots = [IconSlot(0, "cat_a", size_px=90, h_px=40, pad_px=10, font_px=20,
                              bg_style="glass", bg_color="#123456", bg_opacity=20),
                     IconSlot(1, "cat_b")]
        cfg.swap_categories("cat_a", "cat_b")
        # 换位 = 位置互换：尺寸（图标 / 边距 / 字号）留在位置上，背景这类"图标自己的样式"跟着走
        moved = cfg.slot_for("cat_a")
        self.assertEqual((moved.size_px, moved.h_px, moved.pad_px, moved.font_px),
                         (0, None, None, None), "尺寸必须留在原位置")
        self.assertEqual((moved.bg_color, moved.bg_opacity), ("#123456", 20))
        self.assertEqual(moved.index, 1, "cat_a 换到了 1 号槽位")
        other = cfg.slot_for("cat_b")
        self.assertEqual((other.size_px, other.h_px, other.pad_px, other.font_px), (90, 40, 10, 20))
        self.assertEqual(other.index, 0)
        cfg.reset_icon_appearance()
        reset = cfg.slot_for("cat_a")
        self.assertEqual((reset.size_px, reset.h_px, reset.pad_px, reset.font_px), (0, None, None, None))
        self.assertEqual(reset.bg_color, "#123456", "切布局只重置尺寸类外观，不动背景")


class FrameSizeTests(unittest.TestCase):
    def test_default_matches_legacy(self) -> None:
        self.assertEqual(frame_size(64, 64), icon_size(64))
        self.assertEqual(slot_frame(IconSlot(0, "cat_a"), 64), icon_size(64))

    def test_width_and_height_are_independent(self) -> None:
        self.assertEqual(slot_frame(IconSlot(0, "cat_a", size_px=100, h_px=40), 64), (112, 74))
        self.assertEqual(slot_frame(IconSlot(0, "cat_a", h_px=40), 64), (76, 74), "没设宽度 = 默认宽度")

    def test_padding_and_font_never_change_frame(self) -> None:
        """边距与字号只影响内容：外框尺寸必须与默认口径完全一致。"""
        default = slot_frame(IconSlot(0, "cat_a"), 64)
        self.assertEqual(slot_frame(IconSlot(0, "cat_a", pad_px=20, font_px=20), 64), default)
        self.assertEqual(default, icon_size(64))

    def test_row_layout_uses_per_slot_frame(self) -> None:
        cats = _cats("cat_a", "cat_b")
        slots = [IconSlot(0, "cat_a", size_px=100, h_px=40, pad_px=10, font_px=20),
                 IconSlot(1, "cat_b")]
        placed = {p.cat_id: p for p in compute_row(slots, cats, *icon_size(64), AVAIL)}
        # 宽 = 100 + 2×6；高 = 40 + 2×6 + 22（边距 / 文字行固定默认口径）
        self.assertEqual((placed["cat_a"].w, placed["cat_a"].h), (112, 74))
        self.assertEqual((placed["cat_b"].w, placed["cat_b"].h), (76, 98))
        self.assertEqual((placed["cat_a"].h_px, placed["cat_a"].pad_px, placed["cat_a"].font_px),
                         (40, 10, 20), "个性化尺寸要透传给绘制层")
        self.assertEqual(placed["cat_a"].x + placed["cat_a"].w < placed["cat_b"].x, True)


class OverlayPerIconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def _overlay(self, mode: str = MODE_ROW):
        overlay, cfg, _cats_ = _make_overlay(mode, "cat_a", "cat_b", "cat_c")
        self.addCleanup(overlay.stop)
        return overlay, cfg

    @staticmethod
    def _positions(overlay) -> dict:
        return {cid: (p.x, p.y) for cid, p in overlay._placements.items()}

    @staticmethod
    def _resize(overlay, cat_id: str, frame: tuple) -> None:
        """模拟一次缩放手势：预览外框 ``(x, y, w, h)``，松手后按图标区宽高落盘。"""
        overlay._on_resize_preview(cat_id, *frame)
        overlay._on_size_changed(cat_id, frame[2] - 12, frame[3] - 12 - 22)

    def test_border_resize_never_scales_the_icon(self) -> None:
        """拖边框放大 / 缩小只动边框：图标本体与字号保持原样，装不下就裁剪。"""
        overlay, cfg = self._overlay()
        a = overlay._placements["cat_a"]
        before = overlay.windows["cat_a"]._content_px
        self.assertEqual(before, 64, "默认图标大小 = 整组 icon_px，与边框无关")
        self._resize(overlay, "cat_a", (a.x, a.y, a.w + 30, a.h + 20))
        placed = overlay._placements["cat_a"]
        self.assertEqual((placed.w, placed.h), (a.w + 30, a.h + 20), "边框确实变大了")
        self.assertEqual(placed.content_px, before, "边框变大不许放大图标")
        self.assertEqual(overlay.windows["cat_a"]._content_px, before)
        # 缩到比图标还小：图标尺寸照旧，超出边框部分由绘制层裁剪
        self._resize(overlay, "cat_a", (a.x, a.y, 44, 66))
        placed = overlay._placements["cat_a"]
        self.assertEqual((placed.w, placed.h), (44, 66))
        self.assertEqual(placed.content_px, before, "边框缩小同样不缩图标")
        self.assertEqual(overlay.windows["cat_a"]._content_px, before)
        self.assertEqual(cfg.slot_for("cat_a").content_px, None, "边框缩放不写图标大小")

    def test_content_size_defaults_to_group_icon_px(self) -> None:
        self.assertEqual(slot_content(IconSlot(0, "cat_a"), 64), 64)
        self.assertEqual(slot_content(IconSlot(0, "cat_a", content_px=90), 64), 90)
        self.assertEqual(slot_content(IconSlot(0, "cat_a", content_px=5), 64), 64, "非法值回落")

    def test_resize_keeps_other_icons_in_place(self) -> None:
        overlay, cfg = self._overlay()
        before = self._positions(overlay)
        a = overlay._placements["cat_a"]
        self.assertEqual(before["cat_b"][0] - (a.x + a.w), 12, "横条默认间距 12")
        # 右下角拖大：宽高各多 8（没吃掉间距、也没顶到屏幕边）→ 谁都不用动
        self._resize(overlay, "cat_a", (a.x, a.y, a.w + 8, a.h + 8))
        after = self._positions(overlay)
        self.assertEqual(after, before, "缩放 cat_a 时任何图标的左上角都不能动")
        placed = overlay._placements["cat_a"]
        self.assertEqual((placed.w, placed.h), (a.w + 8, a.h + 8))
        slot = cfg.slot_for("cat_a")
        self.assertEqual((slot.size_px, slot.h_px), (72, 72), "宽高分别落盘")

    def test_growth_past_the_gap_only_pushes_neighbors_in_its_way(self) -> None:
        overlay, _cfg = self._overlay()
        before = self._positions(overlay)
        a, b = overlay._placements["cat_a"], overlay._placements["cat_b"]
        # 宽度多 30 > 间距 12：右侧的 b 只让开压到的 18，c 再让开被 b 压到的 6；
        # 被改的图标左上角不动
        self._resize(overlay, "cat_a", (a.x, a.y, a.w + 30, a.h))
        after = self._positions(overlay)
        self.assertEqual(after["cat_a"], before["cat_a"])
        self.assertEqual(after["cat_b"][0], a.x + a.w + 30, "刚好不再重叠")
        self.assertEqual(after["cat_b"][0] - before["cat_b"][0], 18)
        self.assertEqual(after["cat_c"][0], after["cat_b"][0] + b.w)
        self.assertEqual(after["cat_c"][0] - before["cat_c"][0], 6)
        for cid in ("cat_b", "cat_c"):
            self.assertEqual(after[cid][1], before[cid][1], "只沿排列方向让开")

        # 中间的图标再往右长 20：左边的 a 不动；c 已经贴着 b（间距上一步用完了），让开 20
        b, c = overlay._placements["cat_b"], overlay._placements["cat_c"]
        pinned_a = self._positions(overlay)["cat_a"]
        self._resize(overlay, "cat_b", (b.x, b.y, b.w + 20, b.h))
        after = self._positions(overlay)
        self.assertEqual(after["cat_a"], pinned_a)
        self.assertEqual(after["cat_c"][0], b.x + b.w + 20)
        self.assertEqual(after["cat_c"][0] - c.x, 20)

    def test_resize_left_edge_keeps_right_edge_and_others(self) -> None:
        overlay, _cfg = self._overlay()
        before = self._positions(overlay)
        b = overlay._placements["cat_b"]
        # 中间图标拖左边框向左：右边不动，左边的 a 被压到 → 向左让开压到的 18，c 不动
        self._resize(overlay, "cat_b", (b.x - 30, b.y, b.w + 30, b.h))
        after = self._positions(overlay)
        self.assertEqual(after["cat_b"], (b.x - 30, b.y), "拖左边框：左边跟着走、右边不动")
        self.assertEqual(after["cat_b"][0] + b.w + 30, b.x + b.w, "右边框原地不动")
        self.assertEqual(after["cat_a"][0] + overlay._placements["cat_a"].w, after["cat_b"][0])
        self.assertEqual(after["cat_a"][0] - before["cat_a"][0], -18)
        self.assertEqual(after["cat_c"], before["cat_c"])

    def test_shrinking_moves_nothing(self) -> None:
        overlay, _cfg = self._overlay()
        before = self._positions(overlay)
        a = overlay._placements["cat_a"]
        self._resize(overlay, "cat_a", (a.x, a.y, a.w - 20, a.h - 10))
        after = self._positions(overlay)
        self.assertEqual(after, before)

    def test_positions_survive_a_plain_relayout(self) -> None:
        overlay, cfg = self._overlay()
        a = overlay._placements["cat_a"]
        self._resize(overlay, "cat_a", (a.x, a.y, a.w + 30, a.h))
        pinned = self._positions(overlay)
        overlay.apply_layout()
        self.assertEqual(self._positions(overlay), pinned, "之后任何重排都不能让图标跳回去")
        self.assertTrue(cfg.slot_for("cat_a").has_offset)

    def test_font_change_keeps_frame_and_other_icons_in_place(self) -> None:
        overlay, cfg = self._overlay()
        before = self._positions(overlay)
        a = overlay._placements["cat_a"]
        overlay.set_icon_metrics("cat_a", {"font_px": 24})
        after = self._positions(overlay)
        self.assertEqual(overlay._placements["cat_a"].h, a.h, "字号变大不许撑高边框")
        self.assertEqual((overlay.windows["cat_a"].width(), overlay.windows["cat_a"].height()),
                         (a.w, a.h), "边框尺寸必须不动")
        self.assertEqual(after, before, "改字号后所有图标的左上角都不动")
        self.assertEqual(cfg.slot_for("cat_a").font_px, 24)
        self.assertEqual(overlay.windows["cat_a"]._font_px, 24, "字号要下发给绘制层")
        overlay.set_icon_metrics("cat_a", {"reset": True})
        self.assertEqual(self._positions(overlay), before, "恢复默认字号也不动")
        self.assertEqual(overlay._placements["cat_a"].h, a.h)
        self.assertEqual(overlay.windows["cat_a"]._font_px, DEFAULT_FONT_PX, "恢复默认 = 用默认字号")

    def test_padding_grows_frame_and_keeps_image_size(self) -> None:
        """改"图标大小"：只缩放图标本体，边框尺寸一丝不动。"""
        overlay, cfg = self._overlay()
        a = overlay._placements["cat_a"]
        window = overlay.windows["cat_a"]
        overlay.set_icon_metrics("cat_a", {"icon_px": 100})
        self.assertEqual(window._content_px, 100, "图标大小要下发给绘制层")
        self.assertEqual((window.width(), window.height()), (a.w, a.h), "边框尺寸不许变")
        placed = overlay._placements["cat_a"]
        self.assertEqual((placed.x, placed.y, placed.w, placed.h), (a.x, a.y, a.w, a.h))
        self.assertEqual(cfg.slot_for("cat_a").content_px, 100)
        self.assertEqual(window._image_area(),
                         (a.w - 12, a.h - 12 - 22), "边框内的图标区口径不变")
        overlay.set_icon_metrics("cat_a", {"reset": True})
        self.assertIsNone(cfg.slot_for("cat_a").content_px)
        self.assertEqual(window._content_px, 64, "恢复默认 = 跟随整组 icon_px（64），不是铺满边框")
        self.assertEqual((window.width(), window.height()), (a.w, a.h))

    def test_background_changes_only_this_icon_unless_apply_all(self) -> None:
        overlay, cfg = self._overlay()
        a, b = overlay.windows["cat_a"], overlay.windows["cat_b"]
        overlay.set_icon_background("cat_a", {"style": "glass", "color": "#FF0000", "opacity": 70})
        self.assertEqual((a._background_color.name().upper(), a._background_opacity), ("#FF0000", 70))
        self.assertNotEqual(b._background_color.name().upper(), "#FF0000")
        self.assertEqual(cfg.background_color, DesktopIconsConfig().background_color)

        overlay.set_icon_background(
            "cat_a", {"style": "glass", "color": "#00FF00", "opacity": 30, "apply_all": True}
        )
        for window in (a, b, overlay.windows["cat_c"]):
            self.assertEqual((window._background_color.name().upper(), window._background_opacity), ("#00FF00", 30))
        self.assertEqual(cfg.background_color, "#00FF00")
        self.assertTrue(all(slot.bg_color is None for slot in cfg.slots))

    def test_ring_backgrounds_per_sector(self) -> None:
        overlay, _cfg = self._overlay(MODE_RING)
        overlay.set_icon_background("cat_a", {"style": "glass", "color": "#0000FF", "opacity": 66})
        style, color, opacity = overlay._ring_window._background_of("cat_a")
        self.assertEqual((style, color.name().upper(), opacity), ("glass", "#0000FF", 66))
        self.assertEqual(overlay._ring_window._background_of("cat_b")[1].name().upper(),
                         DesktopIconsConfig().background_color)

    def test_background_changes_only_this_icon_unless_apply_all(self) -> None:
        overlay, cfg = self._overlay()
        a, b = overlay.windows["cat_a"], overlay.windows["cat_b"]
        overlay.set_icon_background("cat_a", {"style": "glass", "color": "#FF0000", "opacity": 70})
        self.assertEqual((a._background_color.name().upper(), a._background_opacity), ("#FF0000", 70))
        self.assertNotEqual(b._background_color.name().upper(), "#FF0000")
        self.assertEqual(cfg.background_color, DesktopIconsConfig().background_color)

        overlay.set_icon_background(
            "cat_a", {"style": "glass", "color": "#00FF00", "opacity": 30, "apply_all": True}
        )
        for window in (a, b, overlay.windows["cat_c"]):
            self.assertEqual((window._background_color.name().upper(), window._background_opacity), ("#00FF00", 30))
        self.assertEqual(cfg.background_color, "#00FF00")
        self.assertTrue(all(slot.bg_color is None for slot in cfg.slots))

    def test_ring_backgrounds_per_sector(self) -> None:
        overlay, _cfg = self._overlay(MODE_RING)
        overlay.set_icon_background("cat_a", {"style": "glass", "color": "#0000FF", "opacity": 66})
        style, color, opacity = overlay._ring_window._background_of("cat_a")
        self.assertEqual((style, color.name().upper(), opacity), ("glass", "#0000FF", 66))
        self.assertEqual(overlay._ring_window._background_of("cat_b")[1].name().upper(),
                         DesktopIconsConfig().background_color)

    # -- 本轮新增：文字颜色 / 无边框 / 整环缩放 / 空位落点 ----------------------

    def test_label_color_reaches_row_icon_window(self) -> None:
        overlay, cfg = self._overlay()
        overlay.set_icon_label_color("cat_a", {"color": "#12AB34"})
        self.assertEqual(cfg.icon_label_color("cat_a"), "#12AB34")
        self.assertEqual(overlay.windows["cat_a"]._label_color, "#12AB34")
        self.assertFalse(overlay.windows["cat_b"]._label_color, "只改当前图标")

    def test_label_color_reaches_ring_window(self) -> None:
        overlay, cfg = self._overlay(MODE_RING)
        overlay.set_icon_label_color("cat_b", {"color": "#FEDCBA"})
        self.assertEqual(cfg.icon_label_color("cat_b"), "#FEDCBA")
        self.assertEqual(overlay._ring_window._label_colors.get("cat_b"), "#FEDCBA")
        self.assertNotIn("cat_a", overlay._ring_window._label_colors)

    def test_borderless_reaches_both_layouts(self) -> None:
        overlay, cfg = self._overlay()
        overlay.set_icon_borderless("cat_a", {"borderless": True})
        self.assertTrue(overlay.windows["cat_a"]._borderless)
        self.assertFalse(overlay.windows["cat_b"]._borderless)
        overlay.set_icon_borderless("", {"borderless": True, "apply_all": True})
        self.assertTrue(all(slot.borderless for slot in cfg.slots))
        self.assertTrue(all(w._borderless for w in overlay.windows.values()))

        ring, ring_cfg = self._overlay(MODE_RING)
        ring.set_icon_borderless("cat_a", {"borderless": True})
        self.assertTrue(ring_cfg.icon_borderless("cat_a"))
        self.assertTrue(ring._ring_window._borderless.get("cat_a"))

    def test_new_ring_window_receives_placements_on_cold_start(self) -> None:
        """冷启动时新建的圆环窗口必须拿到落位，否则会停在 Qt 默认 800×600。"""
        overlay, _cfg = self._overlay(MODE_RING)
        window = overlay._ring_window
        self.assertTrue(window._placements, "新建窗口不能空着")
        self.assertEqual(len(window._paths), len(window._placements))
        self.assertGreater(window.width(), 100)
        self.assertGreater(window.height(), 100)

    def test_ring_scale_finished_persists_and_relayouts(self) -> None:
        overlay, cfg = self._overlay(MODE_RING)
        # 窗口现在是铺满桌面的画布，尺寸不再随环大小变化：用扇形外径判断重排
        before = next(
            p.outer_radius for p in overlay._placements.values()
            if p.shape == "ring_sector"
        )
        overlay._on_ring_scale_finished(0.4)
        self.assertAlmostEqual(cfg.ring_scale, 0.4, places=3)
        after = next(
            p.outer_radius for p in overlay._placements.values()
            if p.shape == "ring_sector"
        )
        self.assertLess(after, before, "落定后整环按新系数重排")

    def test_switching_layout_restores_default_ring_scale(self) -> None:
        overlay, cfg = self._overlay(MODE_RING)
        overlay._on_ring_scale_finished(0.4)
        overlay.set_mode(MODE_ROW)
        overlay.set_mode(MODE_RING)
        self.assertAlmostEqual(cfg.ring_scale, DesktopIconsConfig().ring_scale, places=3)

    def test_ring_drop_on_vacancy_swaps_icon_and_vacancy(self) -> None:
        overlay, cfg = self._overlay(MODE_RING)
        cfg.slots[2].hidden = True
        cfg.slots[2].cat_id = "cat_c"
        overlay.apply_layout()
        overlay._on_ring_drop("cat_a", 2, QPoint(0, 0))
        self.assertEqual(cfg.slots[2].cat_id, "cat_a")
        self.assertFalse(cfg.slots[2].hidden, "进驻空位后要显示")
        self.assertTrue(cfg.slots[0].hidden, "原槽位变成空位")


class QuickSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def _popup(self, mode: str = MODE_ROW):
        """浮窗接到真实 overlay 的分发入口上——这样"生效"落到配置里，可以断言结果。"""
        overlay, cfg, cats = _make_overlay(mode, "cat_a", "cat_b")
        self.addCleanup(overlay.stop)
        calls: list[tuple[str, object]] = []
        closed: list[int] = []

        def dispatch(action: str, value) -> None:
            calls.append((action, value))
            overlay._dispatch_menu(action, value)

        widget = IconQuickSettings("cat_a", "A", cfg, cats, dispatch)
        widget.closed.connect(lambda: closed.append(1))
        widget.show()
        self.addCleanup(widget.close)
        self.addCleanup(widget.deleteLater)
        return widget, cfg, calls, closed

    @staticmethod
    def _button(widget, text: str) -> QPushButton:
        return next(btn for btn in widget.findChildren(QPushButton) if btn.text() == text)

    def test_opacity_slider_is_live_and_full_range(self) -> None:
        widget, cfg, calls, closed = self._popup()
        self.assertEqual((widget._opacity_slider.minimum(), widget._opacity_slider.maximum()), (0, 100))
        widget._opacity_slider.setValue(0)
        widget._opacity_slider.setValue(37)
        widget._opacity_slider.setValue(100)
        self.assertEqual([value.get("opacity") for _a, value in calls], [0, 37, 100])
        self.assertEqual(calls[0][1]["style"], "transparent", "拉到 0 = 透明")
        self.assertEqual(calls[1][1]["style"], "glass")
        self.assertEqual(closed, [], "调整透明度时浮窗不能关闭")
        self.assertEqual(cfg.icon_background("cat_a"), ("glass", cfg.background_color, 100))
        self.assertTrue(widget._style_buttons["glass"].isChecked())

    def test_apply_all_checkbox_scopes_background_changes(self) -> None:
        widget, cfg, calls, _closed = self._popup()
        widget._opacity_slider.setValue(20)
        self.assertFalse(calls[-1][1]["apply_all"], "不勾 = 只改当前图标")
        widget._apply_all.setChecked(True)
        self.assertTrue(calls[-1][1]["apply_all"])
        backgrounds = [
            value for action, value in calls
            if action == ContextMenuBuilder.ACTION_SET_ICON_BACKGROUND
        ]
        self.assertEqual(backgrounds[-1].get("opacity"), 20,
                         "勾上的那一刻就把当前效果推给全部分类")
        self.assertTrue(all(slot.bg_opacity is None for slot in cfg.slots))
        self.assertEqual(cfg.background_opacity, 20)

    def test_icon_size_and_font_sliders(self) -> None:
        widget, cfg, calls, _closed = self._popup()
        widget._pad_slider.setValue(48)
        widget._font_slider.setValue(22)
        metrics = [value for action, value in calls if action == ContextMenuBuilder.ACTION_SET_ICON_METRICS]
        self.assertEqual(metrics[0]["icon_px"], 48, "第一根滑条是「图标大小」，不是边距")
        self.assertNotIn("pad_px", metrics[0])
        self.assertEqual(metrics[1]["font_px"], 22)
        self.assertEqual((cfg.slot_for("cat_a").content_px, cfg.slot_for("cat_a").font_px), (48, 22))
        # 「图标大小与文字恢复默认」按钮已按用户要求删除，改为「恢复图标默认参数」
        self._button(widget, "恢复图标默认参数").click()
        self.assertEqual(calls[-1][0], ContextMenuBuilder.ACTION_SET_ICON_OPACITY,
                         "恢复图标默认参数：先落图标大小，再把图标透明度恢复成 100")
        self.assertEqual(calls[-1][1].get("opacity"), 100)
        self.assertEqual(cfg.slot_for("cat_a").content_px, 64)

    def test_icon_size_slider_applies_to_all_when_checked(self) -> None:
        """「应用至全局」必须把图标大小 / 文字大小也一起推到所有图标。"""
        widget, cfg, calls, _closed = self._popup()
        widget._apply_all.setChecked(True)
        pushed = [value for action, value in calls
                  if action == ContextMenuBuilder.ACTION_SET_ICON_METRICS]
        self.assertTrue(pushed and pushed[-1].get("apply_all"))
        self.assertIn("icon_px", pushed[-1])
        self.assertIn("font_px", pushed[-1])
        widget._pad_slider.setValue(80)
        self.assertTrue(calls[-1][1]["apply_all"], "勾上之后每次调整都是全局")
        self.assertEqual(all(slot.content_px == 80 for slot in cfg.slots), True)

    def test_image_buttons_dispatch(self) -> None:
        widget, _cfg, calls, closed = self._popup()
        self._button(widget, "恢复默认图标").click()
        self.assertEqual(calls[-1], (ContextMenuBuilder.ACTION_RESET_ICON_IMAGE, {"cat_id": "cat_a"}))
        self.assertEqual(closed, [], "换图标后浮窗保持打开")
        widget._live(ContextMenuBuilder.ACTION_SET_ICON_IMAGE, {"cat_id": "cat_a", "path": "x.png"})
        self.assertEqual(calls[-1][0], ContextMenuBuilder.ACTION_SET_ICON_IMAGE)

    def test_mode_button_applies_and_closes(self) -> None:
        widget, _cfg, calls, closed = self._popup()
        self._button(widget, MODE_LABELS[MODE_RING]).click()
        self.assertEqual(calls[-1], (ContextMenuBuilder.ACTION_SET_MODE, MODE_RING))
        self.assertEqual(len(closed), 1, "切换布局后浮窗关闭")
        self.assertFalse(widget.isVisible())

    def test_ring_mode_icon_size_slider_stays_enabled(self) -> None:
        """圆环下这根滑条现在管"图标大小"（只缩放扇形里的图标，不动扇形）。"""
        widget, cfg, calls, _closed = self._popup(MODE_RING)
        self.assertTrue(widget._pad_slider.isEnabled())
        widget._pad_slider.setValue(56)
        metrics = [value for action, value in calls if action == ContextMenuBuilder.ACTION_SET_ICON_METRICS]
        self.assertEqual(metrics[-1]["icon_px"], 56)
        self.assertEqual(cfg.slot_for("cat_a").content_px, 56)
        self.assertEqual(cfg.slot_for("cat_a").size_px, 0, "扇形尺寸不能被图标大小改动")

    def test_color_dialog_is_modal_and_chinese(self) -> None:
        """取色框打开期间是「活动模态窗口」：真正拦住对本浮窗的输入（不会重入），界面是中文。"""
        if not install_qt_translator(self.app):
            self.skipTest(f"本机没有 Qt 中文翻译文件：{translation_file()}")
        translator = self.app.findChild(QTranslator)
        self.addCleanup(self.app.removeTranslator, translator)
        widget, _cfg, _calls, closed = self._popup()
        seen: dict = {}

        def _inspect() -> None:
            dialog = QApplication.activeModalWidget()
            seen["dialog"] = dialog
            if dialog is not None:
                seen["texts"] = {button.text() for button in dialog.findChildren(QAbstractButton)}
                dialog.reject()

        QTimer.singleShot(250, _inspect)
        widget._choose_color()  # 阻塞到 _inspect 把取色框关掉为止
        self.assertIsInstance(seen.get("dialog"), QColorDialog, "取色框必须登记为活动模态窗口")
        self.assertIn("确定", seen.get("texts", set()))
        self.assertIn("取消", seen.get("texts", set()))
        self.assertNotIn("OK", seen.get("texts", set()))
        self.assertEqual(closed, [], "关掉取色框后浮窗仍然开着")
        self.assertTrue(widget.isVisible())

    # -- 本轮新增：颜色按钮 / 文字颜色 / 无边框 ---------------------------------

    def test_preset_color_chips_are_gone_and_picker_button_takes_over(self) -> None:
        widget, _cfg, _calls, _closed = self._popup()
        buttons = {btn.text() for btn in widget.findChildren(QPushButton)}
        self.assertIn("设置颜色…", buttons)
        self.assertIn("文字颜色…", buttons)
        self.assertNotIn("透明", buttons - {"透明"}, "透明/玻璃仍是样式按钮，不算色块")
        # 预设色块是 QToolButton；改为取色按钮后不该再有任何色块按钮
        self.assertEqual(widget.findChildren(QToolButton), [])

    def test_label_color_button_dispatches_and_persists(self) -> None:
        widget, cfg, calls, closed = self._popup()
        widget._set_label_color("#FF8800")
        actions = [action for action, _v in calls]
        self.assertIn(ContextMenuBuilder.ACTION_SET_ICON_LABEL_COLOR, actions)
        self.assertEqual(cfg.icon_label_color("cat_a"), "#FF8800")
        self.assertEqual(closed, [], "改文字颜色不关浮窗")
        widget._set_label_color(None)
        self.assertIsNone(cfg.icon_label_color("cat_a"), "自动颜色 = 清掉自定义色")

    def test_borderless_checkbox_dispatches(self) -> None:
        widget, cfg, calls, _closed = self._popup()
        widget._borderless.setChecked(True)
        self.assertTrue(cfg.icon_borderless("cat_a"))
        self.assertIn(ContextMenuBuilder.ACTION_SET_ICON_BORDERLESS, [a for a, _v in calls])
        widget._borderless.setChecked(False)
        self.assertFalse(cfg.icon_borderless("cat_a"))

    def test_apply_all_covers_label_color_and_borderless(self) -> None:
        widget, cfg, _calls, _closed = self._popup()
        widget._apply_all.setChecked(True)
        widget._set_label_color("#00FF00")
        widget._borderless.setChecked(True)
        self.assertTrue(all(slot.label_color == "#00FF00" for slot in cfg.slots))
        self.assertTrue(all(slot.borderless for slot in cfg.slots))


class IconEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    @staticmethod
    def _image(width: int, height: int) -> QImage:
        image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(_RED)
        return image

    def test_cover_image_fills_output(self) -> None:
        canvas = IconCanvas(self._image(400, 200))
        out = canvas.render()
        self.assertEqual((out.width(), out.height()), (OUTPUT_PX, OUTPUT_PX))
        self.assertEqual(out.pixelColor(256, 256).name(), "#ff0000")
        self.assertEqual(out.pixelColor(4, 4).name(), "#ff0000", "默认铺满：短边等于编辑区")

    def test_zoom_out_leaves_transparent_margins(self) -> None:
        canvas = IconCanvas(self._image(400, 200))
        canvas.set_zoom(0.5)
        out = canvas.render()
        self.assertEqual(out.pixelColor(256, 256).name(), "#ff0000")
        self.assertEqual(out.pixelColor(256, 16).alpha(), 0, "缩小后上下留出透明边")
        self.assertEqual(out.pixelColor(16, 256).name(), "#ff0000", "左右仍超出编辑区（被裁掉）")

    def test_drag_moves_image(self) -> None:
        canvas = IconCanvas(self._image(400, 200))
        canvas.set_zoom(0.5)
        canvas._offset = QPointF(80, 0)
        out = canvas.render()
        self.assertEqual(out.pixelColor(100, 256).alpha(), 0, "图片右移后左边露出透明")
        self.assertEqual(out.pixelColor(420, 256).name(), "#ff0000")

    def test_rotation_90(self) -> None:
        canvas = IconCanvas(self._image(400, 200))
        canvas.set_zoom(0.5)
        canvas.set_rotation(90)
        out = canvas.render()
        self.assertEqual(out.pixelColor(256, 20).name(), "#ff0000", "转 90° 后图片变成竖条")
        self.assertEqual(out.pixelColor(20, 256).alpha(), 0)

    def test_limits_are_clamped(self) -> None:
        canvas = IconCanvas(self._image(100, 100))
        canvas.set_zoom(1000)
        canvas.set_rotation(500)
        self.assertEqual(canvas.zoom, 4.0)
        self.assertEqual(canvas.rotation, 180)
        canvas._offset = QPointF(9999, -9999)
        canvas.set_zoom(100)            # 仍被夹在 400%，100px 图显示 1280px → 上限 640
        self.assertLessEqual(abs(canvas._offset.x()), 640 + 1e-6)
        self.assertGreater(abs(canvas._offset.x()), 160, "放大后上限不能还卡在半个画布")

    def test_zoomed_in_image_can_be_dragged_far(self) -> None:
        """放大后能一直拖到图片边缘（圆形：最多拖到边缘对齐裁剪圈，不许拖出空白）。"""
        canvas = IconCanvas(self._image(4000, 4000), SHAPE_CIRCLE)
        canvas.set_zoom(4.0)            # 显示尺寸 320 * 4 = 1280 → 可拖 (1280-320)/2 = 480
        canvas._offset = QPointF(-400, 400)
        canvas.set_zoom(4.0)
        self.assertEqual(canvas._offset, QPointF(-400, 400), "400 在 480 之内，不能被夹成 160")
        canvas._offset = QPointF(-5000, 5000)
        canvas.set_zoom(4.0)
        self.assertEqual(canvas._offset, QPointF(-480, 480), "夹到图片边缘与裁剪圈边缘对齐为止")

    def test_clamp_follows_rotation_extent(self) -> None:
        canvas = IconCanvas(self._image(400, 100), SHAPE_CIRCLE)
        canvas.set_zoom(4.0)            # 横条：显示 1280×320
        canvas.set_rotation(90)         # 转成竖条：显示 320×1280
        canvas._offset = QPointF(0, -400)
        canvas.set_zoom(4.0)
        self.assertEqual(canvas._offset, QPointF(0, -400), "竖起来后纵向也要能拖到 400")

    def test_circle_mode_never_leaves_a_half_empty_circle(self) -> None:
        """圆形裁剪：图怎么拖都必须盖满整个圆，绝不能出现"上半圈透明"的半圆图。"""
        canvas = IconCanvas(self._image(512, 512), SHAPE_CIRCLE)
        canvas.resize(CANVAS_PX, CANVAS_PX)
        for offset in (QPointF(0, 9999), QPointF(-9999, 0), QPointF(9999, 9999)):
            canvas._offset = offset
            canvas.set_zoom(100)          # 触发夹取
            out = canvas.render()
            radius = OUTPUT_PX // 2 - 3
            centre = OUTPUT_PX // 2
            empty = []
            for dy in range(-radius, radius + 1, 8):
                for dx in range(-radius, radius + 1, 8):
                    if dx * dx + dy * dy > radius * radius:
                        continue
                    if out.pixelColor(centre + dx, centre + dy).alpha() < 200:
                        empty.append((dx, dy))
            self.assertEqual(empty, [], f"offset={offset} 时圆内有透空像素：{empty[:4]}")

    def test_circle_zoom_cannot_shrink_below_cover(self) -> None:
        """圆形时缩到 100% 以下会让图片盖不满圈，一律挡回 100%。"""
        canvas = IconCanvas(self._image(400, 400), SHAPE_CIRCLE)
        canvas.set_zoom(0.2)
        self.assertEqual(canvas.zoom, 1.0)
        square = IconCanvas(self._image(400, 400))
        square.set_zoom(0.2)
        self.assertAlmostEqual(square.zoom, 0.2, places=6, msg="正方形模式仍可缩小")

    def test_circle_mode_dims_the_area_outside_the_ring(self) -> None:
        """圆形模式下圆外压暗，能直观看清哪块会被裁掉（保存结果不受压暗影响）。"""
        canvas = IconCanvas(self._image(400, 400), SHAPE_CIRCLE)
        canvas.resize(320, 320)
        shot = canvas.grab().toImage()
        inside = shot.pixelColor(160, 160)
        outside = shot.pixelColor(6, 6)
        self.assertEqual(inside.name(), "#ff0000", "圆内是图片本色")
        self.assertLess(outside.red(), inside.red() - 40, f"圆外应被压暗，实际 {outside.name()}")
        saved = canvas.render()
        self.assertEqual(saved.pixelColor(256, 256).name(), "#ff0000", "保存的图标不带压暗")
        self.assertEqual(saved.pixelColor(3, 3).alpha(), 0)

    def test_circle_shape_saves_transparent_corners(self) -> None:
        """选圆形：保存出来的图标四角透明、圆心和四边中点是实心的。"""
        canvas = IconCanvas(self._image(400, 400), SHAPE_CIRCLE)
        out = canvas.render()
        self.assertEqual((out.width(), out.height()), (OUTPUT_PX, OUTPUT_PX))
        half = OUTPUT_PX // 2
        self.assertEqual(out.pixelColor(half, half).name(), "#ff0000", "圆心是图片内容")
        self.assertEqual(out.pixelColor(half, 2).name(), "#ff0000", "上边中点在圆内")
        self.assertEqual(out.pixelColor(2, 2).alpha(), 0, "左上角要透明")
        self.assertEqual(out.pixelColor(OUTPUT_PX - 3, 2).alpha(), 0, "右上角要透明")
        self.assertEqual(out.pixelColor(2, OUTPUT_PX - 3).alpha(), 0, "左下角要透明")
        self.assertEqual(out.pixelColor(OUTPUT_PX - 3, OUTPUT_PX - 3).alpha(), 0, "右下角要透明")

    def test_square_is_the_default_shape(self) -> None:
        canvas = IconCanvas(self._image(400, 200))
        self.assertEqual(canvas.shape, SHAPE_SQUARE)
        self.assertEqual(canvas.render().pixelColor(4, 4).alpha(), 255, "默认方形四角不透明")

    def test_set_shape_keeps_zoom_rotation_offset(self) -> None:
        canvas = IconCanvas(self._image(400, 200))
        canvas.set_zoom(1.5)
        canvas.set_rotation(30)
        canvas._offset = QPointF(12, -8)
        canvas.set_shape(SHAPE_CIRCLE)
        self.assertEqual((canvas.shape, canvas.zoom, canvas.rotation, canvas._offset),
                         (SHAPE_CIRCLE, 1.5, 30, QPointF(12, -8)))

    def test_dialog_shape_switch_affects_saved_icon(self) -> None:
        dialog = IconEditorDialog(self._image(300, 300), "t")
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.shape, SHAPE_SQUARE, "默认正方形")
        self.assertTrue(dialog._square_button.isChecked())
        dialog._on_shape_clicked(1)          # 点「圆形」
        self.assertEqual(dialog.shape, SHAPE_CIRCLE)
        self.assertTrue(dialog._circle_button.isChecked())
        self.assertFalse(dialog._square_button.isChecked())
        self.assertIn("圆形", dialog._tip.text())
        dialog.accept()
        saved = dialog.result_image()
        self.assertEqual(saved.pixelColor(256, 256).name(), "#ff0000")
        self.assertEqual(saved.pixelColor(3, 3).alpha(), 0, "圆形保存后四角透明")
        dialog.set_shape(SHAPE_SQUARE)
        self.assertIn("正方形", dialog._tip.text())
        dialog.accept()
        self.assertEqual(dialog.result_image().pixelColor(3, 3).alpha(), 255, "切回方形四角恢复不透明")

    def test_cicular_image_reopens_as_circle(self) -> None:
        circle = IconCanvas(self._image(300, 300), SHAPE_CIRCLE).render()
        self.assertTrue(looks_circular(circle), "四角透明 → 认成圆形")
        self.assertFalse(looks_circular(self._image(300, 300)), "实心图 → 认成方形")
        dialog = IconEditorDialog(circle, "t")
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.shape, SHAPE_CIRCLE, "再次编辑圆形图标要沿用圆形")

    def test_dialog_is_active_modal_while_open(self) -> None:
        dialog = IconEditorDialog(self._image(300, 300), "t")
        self.addCleanup(dialog.deleteLater)
        seen: dict = {}

        def _inspect() -> None:
            seen["dialog"] = QApplication.activeModalWidget()
            if seen["dialog"] is not None:
                seen["dialog"].reject()

        QTimer.singleShot(250, _inspect)
        dialog.exec()  # 阻塞到 _inspect 把它关掉为止
        self.assertIs(seen.get("dialog"), dialog, "编辑器打开期间必须是活动模态窗口")

    def test_dialog_buttons_and_save(self) -> None:
        dialog = IconEditorDialog(self._image(300, 300), "t")
        self.addCleanup(dialog.deleteLater)
        dialog._turn(90)
        self.assertEqual((dialog._rotate.value(), dialog._canvas.rotation), (90, 90))
        dialog._turn(90)
        dialog._turn(90)
        self.assertEqual(dialog._rotate.value(), -90, "累计 270° 折回 -90°")
        dialog._fit()
        self.assertEqual((dialog._zoom.value(), dialog._rotate.value(), dialog._canvas.zoom,
                          dialog._canvas.rotation, dialog._canvas._offset), (100, 0, 1.0, 0.0, QPointF(0, 0)))
        dialog.accept()
        result = dialog.result_image()
        self.assertEqual((result.width(), result.height()), (OUTPUT_PX, OUTPUT_PX))


class ControllerImageFlowTests(unittest.TestCase):
    """「选择图片并编辑」→ 保存：编辑器结果落盘，分类指向新图片并触发刷新。"""

    @classmethod
    def setUpClass(cls) -> None:
        from tests import sandbox  # 必须先把 paths.* 重定向到临时沙箱

        cls.app = QApplication.instance() or QApplication(sys.argv[:1])
        cls.real = sandbox.snapshot_real()
        cls.root = sandbox.sandbox_paths(prefix="dbx_icon_edit_")
        import app.controller as controller_module
        from app.icon_provider import IconCache

        cls.controller_module = controller_module
        cls.real_dialog = controller_module.IconEditorDialog
        cls.cache = IconCache()

    @classmethod
    def tearDownClass(cls) -> None:
        from tests import sandbox

        shutil.rmtree(cls.root, ignore_errors=True)
        ok, detail = sandbox.guard_real_untouched(cls.real)
        if not ok:
            raise AssertionError(f"测试污染了真实用户配置: {detail}")

    def setUp(self) -> None:
        from app.config import AppConfig, CategoryConfig

        self.cat = CategoryConfig(id="cat_a", dir="a", label="工作")
        self.refreshed: list[int] = []
        # 只带 edit_category_image 用得到的成员：不构造整个 AppController（托盘 / 快捷方式都不碰）
        self.stub = SimpleNamespace(
            cfg=AppConfig(categories=[self.cat]),
            icon_cache=self.cache,
            _after_categories_changed=lambda: self.refreshed.append(1),
        )
        self.dialogs: list[SimpleNamespace] = []
        self.warnings: list[str] = []
        self.verdict = QDialog.DialogCode.Accepted
        self.rendered = QImage(OUTPUT_PX, OUTPUT_PX, QImage.Format.Format_ARGB32_Premultiplied)
        self.rendered.fill(_RED)

        def fake_dialog(image, title="", parent=None):
            self.dialogs.append(SimpleNamespace(image=image, title=title))
            return SimpleNamespace(exec=lambda: self.verdict, result_image=lambda: self.rendered)

        module = self.controller_module
        self.addCleanup(setattr, module, "IconEditorDialog", module.IconEditorDialog)
        self.addCleanup(setattr, module.QMessageBox, "warning", module.QMessageBox.warning)
        module.IconEditorDialog = fake_dialog
        module.QMessageBox.warning = lambda *_args: self.warnings.append(str(_args[-1]))

    def _edit(self, source: Path) -> None:
        self.controller_module.AppController.edit_category_image(self.stub, "cat_a", str(source))

    @staticmethod
    def _image(width: int, height: int) -> QImage:
        image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(_RED)
        return image

    def test_saved_image_becomes_the_category_icon(self) -> None:
        from app import paths

        source = self.root / "source.png"
        self.assertTrue(self._image(300, 200).save(str(source), "PNG"))
        self._edit(source)
        edited = self.dialogs[0]
        self.assertEqual((edited.image.width(), edited.image.height()), (300, 200), "原图不必缩小")
        self.assertIn("工作", edited.title)
        dest = paths.ICONS_DIR / "cat_a.png"
        self.assertEqual(self.cat.image, str(dest))
        saved = QImage(str(dest))
        self.assertEqual((saved.width(), saved.height()), (OUTPUT_PX, OUTPUT_PX))
        self.assertEqual(self.refreshed, [1], "保存后图标层要刷新")
        pixmap = self.cache.category_pixmap(self.cat, 96)
        self.assertFalse(pixmap.isNull(), "图标缓存要能读到新图片")
        self.assertEqual((pixmap.width(), pixmap.height()), (96, 96))
        self.assertEqual(self.warnings, [])

    def test_huge_source_is_downscaled_before_editing(self) -> None:
        source = self.root / "huge.png"
        self.assertTrue(self._image(4096, 1229).save(str(source), "PNG"))
        self._edit(source)
        edited = self.dialogs[0]
        self.assertEqual((edited.image.width(), edited.image.height()), (MAX_SOURCE_PX, 614))

    def test_cancel_keeps_everything(self) -> None:
        from app import paths

        source = self.root / "source.png"
        self._image(100, 100).save(str(source), "PNG")
        self.verdict = QDialog.DialogCode.Rejected
        self._edit(source)
        self.assertEqual(self.cat.image, "")
        self.assertFalse((paths.ICONS_DIR / "cat_a.png").exists())
        self.assertEqual(self.refreshed, [])

    def test_unreadable_image_warns_without_opening_the_editor(self) -> None:
        self._edit(self.root / "missing.png")
        self.assertEqual(self.dialogs, [])
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("无法读取", self.warnings[0])
        self.assertEqual(self.refreshed, [])

    def test_reset_returns_to_the_default_icon(self) -> None:
        self.cat.image = str(self.root / "cat_a.png")
        self.controller_module.AppController.reset_category_image(self.stub, "cat_a")
        self.assertEqual(self.cat.image, "")
        self.assertEqual(self.refreshed, [1])
        self.controller_module.AppController.reset_category_image(self.stub, "cat_a")
        self.assertEqual(self.refreshed, [1], "本来就是默认图标时不必再刷新")


class GuardRebuildTests(unittest.TestCase):
    """桌面外壳（explorer）重启后，图标窗口随宿主被系统销毁 → 看门狗必须整个重建。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def test_windows_destroyed_with_the_desktop_shell_are_rebuilt(self) -> None:
        overlay, cfg, cats = _make_overlay(MODE_ROW, "cat_a", "cat_b")
        self.addCleanup(overlay.stop)
        old = dict(overlay.windows)
        # 离屏窗口的原生句柄是 1、2 这样的假句柄，IsWindow 必然为假 = "已被系统销毁"
        dead = overlay._dead_windows(list(old.values()))
        self.assertEqual(sorted(w.cat_id for w in dead), ["cat_a", "cat_b"])
        before = {cid: (p.x, p.y, p.w, p.h) for cid, p in overlay._placements.items()}
        with mock.patch.object(overlay_module.DesktopHost, "find_host", return_value=None):
            overlay._rebuild_windows(dead)
        self.assertEqual(sorted(overlay.windows), ["cat_a", "cat_b"], "图标一个不少地重建")
        self.assertTrue(all(overlay.windows[cid] is not old[cid] for cid in old), "是全新的窗口对象")
        self.assertEqual({cid: (p.x, p.y, p.w, p.h) for cid, p in overlay._placements.items()}, before,
                         "重建后落位与之前一致")

    def test_guard_tick_rebuilds_instead_of_reparenting_dead_windows(self) -> None:
        overlay, _cfg, _cats = _make_overlay(MODE_ROW, "cat_a", "cat_b")
        self.addCleanup(overlay.stop)
        old = dict(overlay.windows)
        overlay._embedded, overlay._host = True, 12345
        with mock.patch.object(overlay_module.DesktopHost, "find_host", return_value=None), \
                mock.patch.object(overlay_module.DesktopHost, "enter_layer", return_value=False), \
                mock.patch.object(overlay_module.DesktopHost, "is_alive", return_value=False):
            overlay._guard_tick()
        self.assertTrue(all(overlay.windows[cid] is not old[cid] for cid in old))
        self.assertEqual(sorted(overlay.windows), ["cat_a", "cat_b"])

    def test_live_windows_are_not_touched(self) -> None:
        overlay, _cfg, _cats = _make_overlay(MODE_ROW, "cat_a")
        self.addCleanup(overlay.stop)
        old = dict(overlay.windows)
        with mock.patch.object(overlay_module.DesktopHost, "is_alive", return_value=True):
            self.assertEqual(overlay._dead_windows(list(old.values())), [])


class QtDialogLanguageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def test_color_dialog_is_chinese(self) -> None:
        if not install_qt_translator(self.app):
            self.skipTest(f"本机没有 Qt 中文翻译文件：{translation_file()}")
        translator = self.app.findChild(QTranslator)
        self.addCleanup(self.app.removeTranslator, translator)
        dialog = QColorDialog()
        self.addCleanup(dialog.deleteLater)
        words = {button.text() for button in dialog.findChildren(QAbstractButton)}
        self.assertIn("确定", words)
        self.assertIn("取消", words)
        self.assertNotIn("OK", words)


class DismissProtectsDialogsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def test_click_inside_dialog_keeps_popup_open(self) -> None:
        popup = QWidget()
        popup.setGeometry(QRect(100, 100, 200, 100))
        popup.show()
        dialog = QDialog()
        dialog.setGeometry(QRect(500, 500, 200, 100))
        dialog.show()
        for widget in (popup, dialog):
            self.addCleanup(widget.close)
            self.addCleanup(widget.deleteLater)
        watcher = MenuDismissWatcher(lambda: [popup], FakeSource(True, True, QPoint(600, 540)))
        self.addCleanup(watcher.stop)
        watcher._grace_until = 0.0
        self.assertFalse(watcher.poll_once(now=10.0), "从浮窗打开的对话框里点击不能关掉浮窗")
        watcher.source = FakeSource(True, True, QPoint(150, 150))
        self.assertFalse(watcher.poll_once(now=10.0), "点浮窗自己不关")
        watcher.source = FakeSource(True, True, QPoint(1400, 1400))
        self.assertTrue(watcher.poll_once(now=10.0), "点到别处就关")


if __name__ == "__main__":
    unittest.main()
