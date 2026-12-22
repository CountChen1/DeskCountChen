"""文字显示位置（上方 / 下方 / 左边 / 右边）。

用户口径：
- 每个图标的右键设置浮窗里都能选文字显示位置，这一行放在「边框设置」上方；
- 上方 / 下方 = 横排文字，左边 / 右边 = 竖排文字；
- 文字绝不与边框打架：装不下的部分直接裁掉，超出边框的部分不显示。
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
from app.desktop_icons.icon_window import IconWindow  # noqa: E402
from app.desktop_icons.layout import (  # noqa: E402
    BORDER_WIDTH_PX,
    HOVER_BORDER_WIDTH_PX,
    ICON_PADDING_PX,
    LABEL_HEIGHT_PX,
    LABEL_SIDE_DEFAULT,
    LABEL_SIDES,
    frame_size,
    normalize_label_side,
    slot_frame,
)
from tests.test_desktop_icons_ring_content import RedCache, _render  # noqa: E402

_APP = QApplication.instance() or QApplication(sys.argv[:1])

_CAT_TYPE = type("SideCat", (), {})


def _cat(cat_id: str = "cat_a", label: str = "社交通讯"):
    cat = _CAT_TYPE()
    cat.id = cat_id
    cat.label = label
    return cat


def _window(side: str, cat_id: str = "cat_a", label: str = "社交通讯") -> IconWindow:
    cat = _cat(cat_id, label)
    win = IconWindow(cat, RedCache(), 64)
    win.set_placement(0, 0, 64, 64)
    win.resize(64, 64)
    win.set_background("transparent", "#3BA7FF", 0)
    win.set_label_color("#FFFFFF")
    win.set_label_side(side)
    w, h = frame_size(64, 64, side=side)
    win.set_placement(0, 0, w, h)
    win.resize(w, h)
    return win


class FrameSizeTests(unittest.TestCase):
    def test_bottom_and_top_add_a_row(self) -> None:
        pad, line = ICON_PADDING_PX, LABEL_HEIGHT_PX
        for side in ("bottom", "top"):
            width, height = frame_size(64, 64, side=side)
            self.assertEqual(width, 64 + 2 * pad)
            self.assertEqual(height, 64 + 2 * pad + line)

    def test_left_and_right_add_a_column(self) -> None:
        pad, line = ICON_PADDING_PX, LABEL_HEIGHT_PX
        for side in ("left", "right"):
            width, height = frame_size(64, 64, side=side)
            self.assertEqual(width, 64 + 2 * pad + line)
            self.assertEqual(height, 64 + 2 * pad)

    def test_default_side_is_bottom(self) -> None:
        self.assertEqual(frame_size(64, 64), frame_size(64, 64, side="bottom"))
        self.assertEqual(LABEL_SIDE_DEFAULT, "bottom")

    def test_normalize_accepts_only_known_sides(self) -> None:
        for side in LABEL_SIDES:
            self.assertEqual(normalize_label_side(side), side)
        self.assertEqual(normalize_label_side(""), "bottom")
        self.assertEqual(normalize_label_side(None), "bottom")
        self.assertEqual(normalize_label_side("diagonal"), "bottom")

    def test_slot_frame_follows_slot_side(self) -> None:
        slot = IconSlot(cat_id="cat_a", index=0, label_side="left", size_px=64)
        width, height = slot_frame(slot, 64)
        self.assertEqual(width, 64 + 2 * ICON_PADDING_PX + LABEL_HEIGHT_PX)
        self.assertEqual(height, 64 + 2 * ICON_PADDING_PX)


class ConfigTests(unittest.TestCase):
    def _cfg(self) -> DesktopIconsConfig:
        return DesktopIconsConfig(mode=MODE_FREE, slots=[
            IconSlot(cat_id="cat_a", index=0),
            IconSlot(cat_id="cat_b", index=1),
        ])

    def test_round_trip(self) -> None:
        slot = IconSlot.from_dict({"cat_id": "cat_a", "label_side": "right"})
        self.assertEqual(slot.label_side, "right")
        self.assertEqual(slot.to_dict().get("label_side"), "right")

    def test_invalid_value_falls_back_to_default(self) -> None:
        slot = IconSlot.from_dict({"cat_id": "cat_a", "label_side": "sideways"})
        self.assertIsNone(slot.label_side)
        cfg = DesktopIconsConfig(mode=MODE_FREE, slots=[slot])
        self.assertEqual(cfg.icon_label_side("cat_a"), "bottom")

    def test_set_per_icon_only(self) -> None:
        cfg = self._cfg()
        cfg.set_icon_label_side("cat_a", "left")
        self.assertEqual(cfg.icon_label_side("cat_a"), "left")
        self.assertEqual(cfg.icon_label_side("cat_b"), "bottom")

    def test_set_apply_all(self) -> None:
        cfg = self._cfg()
        cfg.set_icon_label_side("cat_a", "top", apply_all=True)
        self.assertEqual(cfg.icon_label_side("cat_a"), "top")
        self.assertEqual(cfg.icon_label_side("cat_b"), "top")

    def test_back_to_bottom_clears_field(self) -> None:
        cfg = self._cfg()
        cfg.set_icon_label_side("cat_a", "top")
        cfg.set_icon_label_side("cat_a", "bottom")
        slot = cfg.slot_for("cat_a")
        self.assertIsNone(slot.label_side)
        self.assertEqual(cfg.icon_label_side("cat_a"), "bottom")


class ContentRectTests(unittest.TestCase):
    """文字条只在被选中的那条边，并且让开边框描边。"""

    def _rects(self, side: str):
        win = _window(side)
        self.addCleanup(win.close)
        return win, win.rect(), win._content_rects()

    def test_label_strip_sits_on_the_chosen_edge(self) -> None:
        for side in LABEL_SIDES:
            win, rect, (_icon, label) = self._rects(side)
            self.assertTrue(rect.contains(label), f"{side}: 文字区超出外框 {label}")
            if side == "bottom":
                self.assertGreaterEqual(label.bottom(), rect.bottom() - LABEL_HEIGHT_PX)
            elif side == "top":
                self.assertLessEqual(label.top(), LABEL_HEIGHT_PX)
            elif side == "left":
                self.assertLessEqual(label.left(), LABEL_HEIGHT_PX)
                self.assertLess(label.width(), label.height(), "左边应当是竖条")
            else:
                self.assertGreaterEqual(label.right(), rect.right() - LABEL_HEIGHT_PX)
                self.assertLess(label.width(), label.height(), "右边应当是竖条")

    def test_label_never_touches_the_border_stroke(self) -> None:
        margin = int(HOVER_BORDER_WIDTH_PX) + 1
        for side in LABEL_SIDES:
            _win, rect, (_icon, label) = self._rects(side)
            gaps = {
                "bottom": rect.bottom() - label.bottom(),
                "top": label.top() - rect.top(),
                "left": label.left() - rect.left(),
                "right": rect.right() - label.right(),
            }
            self.assertGreaterEqual(gaps[side], margin,
                                    f"{side}: 文字贴到边框线上了（间距 {gaps[side]}px）")
            self.assertGreaterEqual(gaps[side], int(BORDER_WIDTH_PX),
                                    "至少要让开描边线宽")

    def test_icon_stays_centered(self) -> None:
        for side in LABEL_SIDES:
            _win, rect, (icon, _label) = self._rects(side)
            self.assertLessEqual(abs(icon.center().x() - rect.center().x()), 1)
            self.assertLessEqual(abs(icon.center().y() - rect.center().y()), 1)


class PaintClipTests(unittest.TestCase):
    """文字超出文字条就被裁掉，不会画到别的边上。"""

    def _white_hits(self, image) -> list[tuple[int, int]]:
        hits = []
        for y in range(image.height()):
            for x in range(image.width()):
                c = image.pixelColor(x, y)
                if c.alpha() > 60 and c.red() > 200 and c.green() > 200 and c.blue() > 200:
                    hits.append((x, y))
        return hits

    def _render_side(self, side: str, label: str):
        cat = _cat(label=label)
        win = IconWindow(cat, RedCache(), 64)
        self.addCleanup(win.close)
        win.resize(64, 64)
        win.set_background("transparent", "#3BA7FF", 0)
        win.set_label_color("#FFFFFF")
        win.set_label_side(side)
        width, height = frame_size(64, 64, side=side)
        win.set_placement(0, 0, width, height)
        win.resize(width, height)
        return win, _render(win)

    def test_vertical_text_stays_inside_left_strip(self) -> None:
        win, image = self._render_side("left", "工作学习资料文件夹")
        _icon, label = win._content_rects()
        hits = self._white_hits(image)
        self.assertTrue(hits, "左边竖排文字一个像素都没画出来")
        outside = [p for p in hits if p[0] > label.right()]
        self.assertFalse(outside, f"文字跑出左边文字条：{outside[:5]}")

    def test_long_label_is_clipped_not_spilling(self) -> None:
        win, image = self._render_side("bottom", "这是一个特别特别长的分类名字用来测试裁剪")
        _icon, label = win._content_rects()
        hits = self._white_hits(image)
        self.assertTrue(hits, "下方文字没画出来")
        outside = [p for p in hits if not label.contains(*p)]
        self.assertFalse(outside, f"文字超出文字条没有被裁掉：{outside[:5]}")


class QuickSettingsRowTests(unittest.TestCase):
    def _panel(self):
        from app.desktop_icons.quick_settings import IconQuickSettings

        cfg = DesktopIconsConfig(mode=MODE_FREE, slots=[IconSlot(cat_id="cat_a", index=0)])
        cats = [_cat("cat_a", "社交通讯")]
        panel = IconQuickSettings(
            cat_id="cat_a",
            cat_label="社交通讯",
            config=cfg,
            categories=cats,
            dispatch=lambda *_a, **_k: None,
        )
        self.addCleanup(panel.close)
        return panel, cfg

    def _rows(self, panel) -> list[list]:
        body = panel._body
        rows = []
        for i in range(body.count()):
            item = body.itemAt(i)
            if item.layout() is not None:
                lay = item.layout()
                rows.append([lay.itemAt(j).widget() for j in range(lay.count())])
            elif item.widget() is not None:
                rows.append([item.widget()])
            else:
                rows.append([])
        return [[w for w in row if w is not None] for row in rows]

    def test_row_sits_above_border_section(self) -> None:
        panel, _cfg = self._panel()
        rows = self._rows(panel)
        side_row = next((row for row in rows if panel._label_side_btns["top"] in row), None)
        border_row = next((row for row in rows if panel._border_color_btn in row), None)
        self.assertIsNotNone(side_row, "没找到「文字显示位置」这一行")
        self.assertIsNotNone(border_row, "没找到「边框设置」这一行")
        self.assertLess(rows.index(side_row), rows.index(border_row),
                        "「文字显示位置」要在「边框设置」上方")
        labels = [w.text() for w in side_row if hasattr(w, "text")]
        self.assertIn("文字显示位置", labels)
        for text in ("上方", "下方", "左边", "右边"):
            self.assertIn(text, labels)

    def test_buttons_are_exclusive_and_default_bottom(self) -> None:
        panel, _cfg = self._panel()
        checked = [side for side, btn in panel._label_side_btns.items() if btn.isChecked()]
        self.assertEqual(checked, ["bottom"])
        panel._label_side_btns["left"].click()
        checked = [side for side, btn in panel._label_side_btns.items() if btn.isChecked()]
        self.assertEqual(checked, ["left"])

    def test_click_dispatches_live_action(self) -> None:
        from app.desktop_icons.context_menu import ContextMenuBuilder
        from app.desktop_icons.quick_settings import IconQuickSettings

        cfg = DesktopIconsConfig(mode=MODE_FREE, slots=[IconSlot(cat_id="cat_a", index=0)])
        calls: list[tuple[str, dict]] = []
        panel = IconQuickSettings(
            cat_id="cat_a",
            cat_label="社交通讯",
            config=cfg,
            categories=[_cat("cat_a", "社交通讯")],
            dispatch=lambda action, payload: calls.append((action, payload)),
        )
        self.addCleanup(panel.close)
        panel._label_side_btns["right"].click()
        hits = [c for c in calls
                if c[0] == ContextMenuBuilder.ACTION_SET_ICON_LABEL_SIDE]
        self.assertTrue(hits, "点「右边」没有派发文字显示位置动作")
        self.assertEqual(hits[-1][1]["side"], "right")
        self.assertEqual(hits[-1][1]["cat_id"], "cat_a")


class OverlaySideTests(unittest.TestCase):
    """设置浮窗改位置 → 落到配置 + 下发给图标窗口，且不动邻居。"""

    def _overlay(self, mode: str = MODE_FREE):
        from tests.test_desktop_icon_personalization import _make_overlay

        overlay, cfg, _cats = _make_overlay(mode, "cat_a", "cat_b")
        self.addCleanup(overlay.stop)
        return overlay, cfg

    def test_change_reaches_icon_window_without_moving_neighbours(self) -> None:
        overlay, cfg = self._overlay()
        before = {cid: (p.x, p.y) for cid, p in overlay._placements.items()}
        overlay.set_icon_label_side("cat_a", {"side": "left"})
        self.assertEqual(cfg.icon_label_side("cat_a"), "left")
        self.assertEqual(cfg.icon_label_side("cat_b"), "bottom")
        win = overlay.windows["cat_a"]
        self.assertEqual(win._label_side, "left")
        self.assertGreater(win.width(), win.height(), "左边竖排：外框应当更宽（多一条文字列）")
        after = {cid: (p.x, p.y) for cid, p in overlay._placements.items()}
        self.assertEqual(after["cat_b"], before["cat_b"], "邻居图标不许被挪动")

    def test_apply_all_sets_every_icon(self) -> None:
        overlay, cfg = self._overlay()
        overlay.set_icon_label_side("", {"side": "top", "apply_all": True})
        for slot in cfg.slots:
            self.assertEqual(cfg.icon_label_side(slot.cat_id), "top")
        for win in overlay.windows.values():
            self.assertEqual(win._label_side, "top")

    def test_switching_orientation_keeps_the_picture_in_place(self) -> None:
        """上下 ↔ 左右 切换时，图片中心必须原地不动（用户实测反馈）。"""
        overlay, _cfg = self._overlay()
        before = {cid: (p.x + p.w / 2.0, p.y + p.h / 2.0)
                  for cid, p in overlay._placements.items()}
        for side in ("left", "top", "right", "bottom"):
            overlay.set_icon_label_side("cat_a", {"side": side})
            after = overlay._placements["cat_a"]
            cx, cy = before["cat_a"]
            self.assertLessEqual(abs(after.x + after.w / 2.0 - cx), 1,
                                 f"{side}: 图片被横向挪走了")
            self.assertLessEqual(abs(after.y + after.h / 2.0 - cy), 1,
                                 f"{side}: 图片被纵向挪走了")

    def test_switching_orientation_in_band_layout_keeps_centres(self) -> None:
        from app.desktop_icons import MODE_ROW

        overlay, _cfg = self._overlay(mode=MODE_ROW)
        before = {cid: (p.x + p.w / 2.0, p.y + p.h / 2.0)
                  for cid, p in overlay._placements.items()}
        overlay.set_icon_label_side("cat_a", {"side": "left"})
        for cid, (cx, cy) in before.items():
            placed = overlay._placements[cid]
            self.assertLessEqual(abs(placed.x + placed.w / 2.0 - cx), 1,
                                 f"{cid}: 横条布局下换方向，图片横向挪走了")
            self.assertLessEqual(abs(placed.y + placed.h / 2.0 - cy), 1,
                                 f"{cid}: 横条布局下换方向，图片纵向挪走了")

    def test_apply_all_also_keeps_pictures_in_place(self) -> None:
        overlay, _cfg = self._overlay()
        before = {cid: (p.x + p.w / 2.0, p.y + p.h / 2.0)
                  for cid, p in overlay._placements.items()}
        overlay.set_icon_label_side("", {"side": "left", "apply_all": True})
        for cid, (cx, cy) in before.items():
            placed = overlay._placements[cid]
            self.assertLessEqual(abs(placed.x + placed.w / 2.0 - cx), 1, f"{cid}: 横向挪走了")
            self.assertLessEqual(abs(placed.y + placed.h / 2.0 - cy), 1, f"{cid}: 纵向挪走了")

    def test_switch_relayouts_only_once(self) -> None:
        """换方向只能重排一次：先重排再回补会把中间态画出来，就是"抖一下"。"""
        overlay, _cfg = self._overlay()
        calls: list[int] = []
        original = overlay.apply_layout

        def counting() -> None:
            calls.append(1)
            original()

        overlay.apply_layout = counting
        overlay.set_icon_label_side("cat_a", {"side": "left"})
        self.assertEqual(len(calls), 1, f"换方向重排了 {len(calls)} 次，会抖动")
        overlay.set_icon_label_side("", {"side": "top", "apply_all": True})
        self.assertEqual(len(calls), 2, "应用至全局也只能再重排一次")

    def test_dispatch_routes_the_menu_action(self) -> None:
        from app.desktop_icons.context_menu import ContextMenuBuilder

        overlay, cfg = self._overlay()
        overlay._dispatch_menu(
            ContextMenuBuilder.ACTION_SET_ICON_LABEL_SIDE,
            {"cat_id": "cat_b", "side": "right"},
        )
        self.assertEqual(cfg.icon_label_side("cat_b"), "right")
        self.assertEqual(overlay.windows["cat_b"]._label_side, "right")


if __name__ == "__main__":
    unittest.main()
