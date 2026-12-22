"""边框颜色 + 文字透明度（第 20 批）。

用户口径：
- 「边框颜色…」按钮放在「无边框模式」这一行的右边；
- 「文字透明度」拉条放在「文字颜色…」按钮的上方；
- 两项都要进「应用至全局」的覆盖范围。
"""

from __future__ import annotations

import math
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication, QCheckBox, QHBoxLayout  # noqa: E402

from app.desktop_icons import MODE_RING  # noqa: E402
from app.desktop_icons.config import DesktopIconsConfig, IconSlot  # noqa: E402
from app.desktop_icons.context_menu import ContextMenuBuilder  # noqa: E402
from app.desktop_icons.icon_window import IconWindow  # noqa: E402
from app.desktop_icons.layout import compute  # noqa: E402
from app.desktop_icons.ring_window import RingWindow  # noqa: E402
from tests.test_desktop_icons_layout import PRIMARY, _config, _slot  # noqa: E402
from tests.test_desktop_icons_ring_content import RING_CATS, RedCache, _render  # noqa: E402

_APP = QApplication.instance() or QApplication(sys.argv[:1])


def _ring_scene():
    cfg = _config(MODE_RING, slots=[_slot(i, cat.id) for i, cat in enumerate(RING_CATS)])
    for slot in cfg.slots:
        slot.background_style = "transparent"
    placed = compute(cfg, RING_CATS, [PRIMARY])
    win = RingWindow(RING_CATS, RedCache(), 64)
    win.set_placements(placed)
    win.resize(600, 600)
    win.set_backgrounds({c.id: ("transparent", "#3BA7FF", 0) for c in RING_CATS})
    return cfg, win


def _pixels(image: QImage, predicate) -> list[tuple[int, int, int, int, int]]:
    hits = []
    for y in range(image.height()):
        for x in range(image.width()):
            c = image.pixelColor(x, y)
            if c.alpha() > 30 and predicate(c):
                hits.append((x, y, c.red(), c.green(), c.blue()))
    return hits


class ConfigFieldTests(unittest.TestCase):
    def test_border_color_and_label_opacity_round_trip(self) -> None:
        slot = IconSlot.from_dict({
            "cat_id": "cat_a",
            "border_color": "#ff00aa",
            "label_opacity": 40,
        })
        self.assertEqual(slot.border_color, "#FF00AA")
        self.assertEqual(slot.label_opacity, 40)
        data = slot.to_dict()
        self.assertEqual(data["border_color"], "#FF00AA")
        self.assertEqual(data["label_opacity"], 40)

    def test_invalid_border_color_is_dropped(self) -> None:
        slot = IconSlot.from_dict({"cat_id": "cat_a", "border_color": "红色"})
        self.assertIsNone(slot.border_color)
        slot = IconSlot.from_dict({"cat_id": "cat_a", "label_opacity": 999})
        self.assertEqual(slot.label_opacity, 100, "越界值夹到 100，而不是保留 999")

    def test_setters_and_apply_all(self) -> None:
        cfg = DesktopIconsConfig(slots=[
            IconSlot(index=0, cat_id="cat_a"),
            IconSlot(index=1, cat_id="cat_b"),
        ])
        cfg.set_icon_border_color("cat_a", "#00ff88")
        self.assertEqual(cfg.icon_border_color("cat_a"), "#00FF88")
        self.assertIsNone(cfg.icon_border_color("cat_b"))
        cfg.set_icon_border_color("cat_a", "#123456", apply_all=True)
        self.assertEqual(cfg.icon_border_color("cat_b"), "#123456")

        self.assertEqual(cfg.icon_label_opacity("cat_a"), 100)
        cfg.set_icon_label_opacity("cat_a", 30)
        self.assertEqual(cfg.icon_label_opacity("cat_a"), 30)
        self.assertEqual(cfg.icon_label_opacity("cat_b"), 100)
        cfg.set_icon_label_opacity("cat_a", None, apply_all=True)
        self.assertEqual(cfg.icon_label_opacity("cat_a"), 100)
        cfg.set_icon_border_color("cat_a", None, apply_all=True)
        self.assertIsNone(cfg.icon_border_color("cat_b"))

    def test_slot_swap_carries_border_color_and_label_opacity(self) -> None:
        cfg = DesktopIconsConfig(slots=[
            IconSlot(index=0, cat_id="cat_a", border_color="#111111", label_opacity=20),
            IconSlot(index=1, cat_id="cat_b", border_color="#222222", label_opacity=80),
        ])
        self.assertTrue(cfg.move_to_slot_index("cat_a", 1))
        # 互换的是"槽位内容"：图标带着自己的外观一起换位，不会被目标槽位的设置覆盖
        self.assertEqual(cfg.slot_for("cat_a").index, 1)
        self.assertEqual(cfg.icon_border_color("cat_a"), "#111111")
        self.assertEqual(cfg.icon_label_opacity("cat_a"), 20)
        self.assertEqual(cfg.icon_border_color("cat_b"), "#222222")
        self.assertEqual(cfg.icon_label_opacity("cat_b"), 80)


class BorderColorPaintTests(unittest.TestCase):
    def _boundary_color(self, win: RingWindow, cat_id: str):
        """取该扇形外弧中点的描边像素颜色（避开红色图标本体）。"""
        placed = next(p for p in win._placements if p.cat_id == cat_id)
        inner, outer = win._sector_radii(placed)
        center = win._shape_center(placed)
        angle = placed.angle
        image = _render(win)
        best = None
        for offset in (0.75, 1.25, 1.75):
            x = int(round(center.x() + (outer - offset) * math.cos(angle)))
            y = int(round(center.y() + (outer - offset) * math.sin(angle)))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    c = image.pixelColor(x + dx, y + dy)
                    if c.alpha() > 60 and best is None:
                        best = c
        return best

    def test_ring_sector_uses_custom_border_color(self) -> None:
        _cfg, win = _ring_scene()
        self.addCleanup(win.close)
        cat_id = RING_CATS[0].id
        win.set_border_colors({cat_id: "#FF0000"})
        color = self._boundary_color(win, cat_id)
        self.assertIsNotNone(color, "边界上没取到描边像素")
        self.assertGreater(color.red(), 150)
        self.assertLess(color.green(), 90)

    def test_ring_sector_defaults_to_background_derived_border(self) -> None:
        _cfg, win = _ring_scene()
        self.addCleanup(win.close)
        cat_id = RING_CATS[0].id
        color = self._boundary_color(win, cat_id)
        self.assertIsNotNone(color)
        self.assertFalse(
            color.red() > 150 and color.green() < 90,
            "默认边框不该是红色（那是自定义色）",
        )
        self.assertGreater(color.blue(), 150)

    def test_row_window_uses_custom_border_color(self) -> None:
        win = IconWindow(RING_CATS[0], RedCache(), 64)
        self.addCleanup(win.close)
        win.resize(140, 120)
        win.set_background("transparent", "#3BA7FF", 0)
        win.set_border_color("#00FF00")
        image = _render(win)
        greens = _pixels(image, lambda c: c.green() > 170 and c.red() < 110 and c.blue() < 110)
        self.assertTrue(greens, "横条窗口的自定义边框颜色没有生效")


class LabelOpacityPaintTests(unittest.TestCase):
    def _label_alpha(self, opacity: int) -> int:
        cat = type(RING_CATS[0])("ring_label", "影音娱乐")
        win = IconWindow(cat, RedCache(), 64)
        self.addCleanup(win.close)
        win.set_placement(0, 0, 180, 150)
        win.resize(180, 150)
        win.set_background("transparent", "#3BA7FF", 0)
        win.set_label_color("#FFFFFF")
        win.set_label_opacity(opacity)
        image = _render(win)
        # 文字区在图标区下方；白色文字像素的 alpha 峰值即文字不透明度
        best = 0
        for y in range(image.height()):
            for x in range(image.width()):
                c = image.pixelColor(x, y)
                if c.alpha() > 10 and c.red() > 200 and c.green() > 200 and c.blue() > 200:
                    best = max(best, c.alpha())
        return best

    def test_label_opacity_scales_text_alpha(self) -> None:
        full = self._label_alpha(100)
        half = self._label_alpha(40)
        self.assertGreater(full, 100, "100% 时应当有实心文字像素")
        self.assertLess(half, full * 0.75, f"40% 文字没有变淡：{full} → {half}")
        self.assertGreater(half, 0, "40% 时文字不应完全消失")


class QuickSettingsLayoutTests(unittest.TestCase):
    """控件位置：边框颜色按钮在无边框这一行右侧；文字透明度在文字颜色按钮上方。"""

    def _panel(self):
        from app.desktop_icons.quick_settings import IconQuickSettings

        cfg, win = _ring_scene()
        self.addCleanup(win.close)
        panel = IconQuickSettings(
            cat_id=RING_CATS[0].id,
            cat_label=str(getattr(RING_CATS[0], "label", "") or "分类"),
            config=cfg,
            categories=RING_CATS,
            dispatch=lambda *_a, **_k: None,
        )
        self.addCleanup(panel.close)
        return panel

    def _rows(self, panel) -> list[list]:
        """把浮窗主体按"行"拆开：每个 QLayout 项就是一行，单控件也是一行。"""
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

    def test_border_section_row_order(self) -> None:
        """「边框设置」一行：标题 → 边框颜色 → 恢复默认边框 → 无边框模式。"""
        panel = self._panel()
        rows = self._rows(panel)
        target = next((row for row in rows if panel._border_color_btn in row), None)
        self.assertIsNotNone(target, "没找到边框颜色按钮那一行")
        for widget in (panel._reset_border_btn, panel._borderless):
            self.assertIn(widget, target, "三个按钮要在同一行")
        self.assertLess(target.index(panel._border_color_btn), target.index(panel._reset_border_btn),
                        "恢复默认边框在边框颜色右边")
        self.assertLess(target.index(panel._reset_border_btn), target.index(panel._borderless),
                        "无边框模式在恢复默认边框右边")
        # 标题字样「边框设置」，和无边框模式都改成按钮了
        labels = [w.text() for w in target if hasattr(w, "text")]
        self.assertIn("边框设置", labels)
        self.assertEqual(panel._borderless.text(), "无边框模式")
        # 旧的「默认」与「恢复边框尺寸」都不在了
        self.assertNotIn("默认", labels)
        self.assertNotIn("恢复边框尺寸", labels)

    def test_border_section_sits_under_font_slider_with_frame_slider_below(self) -> None:
        panel = self._panel()
        rows = self._rows(panel)
        border_index = next(i for i, row in enumerate(rows) if panel._borderless in row)
        font_index = next(i for i, row in enumerate(rows) if panel._font_slider in row)
        frame_index = next(i for i, row in enumerate(rows) if panel._frame_slider in row)
        self.assertGreater(border_index, font_index, "边框设置要在文字大小拉条下面")
        self.assertEqual(frame_index, border_index + 1, "边框大小拉条紧跟在边框设置下面")
        self.assertEqual(panel._frame_slider.value(), panel._default_frame_pct(),
                         "没改过边框时拉条停在默认位置")

    def test_frame_slider_dispatches_frame_size(self) -> None:
        panel = self._panel()
        calls: list[tuple[str, object]] = []
        panel._dispatch = lambda action, value: calls.append((action, value))
        # 现在是 0% = 最小边框、100% = 最大边框（见 test_frame_slider_range）
        panel._frame_slider.setValue(50)
        action, payload = calls[-1]
        self.assertEqual(action, "set_icon_frame")
        self.assertEqual(payload["width"], panel._frame_metrics(50)[0])
        self.assertEqual(payload["height"], panel._frame_metrics(50)[1])
        self.assertGreater(payload["width"], 0)
        self.assertFalse(payload["apply_all"], "没勾全局时只改当前图标")
        panel._frame_slider.setValue(0)
        self.assertEqual(calls[-1][1]["width"], panel._frame_metrics(0)[0])
        self.assertEqual(calls[-1][1]["height"], panel._frame_metrics(0)[1])

    def test_frame_slider_follows_apply_all(self) -> None:
        """「应用至全局」也要管边框大小拉条。"""
        panel = self._panel()
        calls: list[tuple[str, object]] = []
        panel._dispatch = lambda action, value: calls.append((action, value))
        panel._apply_all.setChecked(True)
        calls.clear()
        panel._frame_slider.setValue(140)
        self.assertEqual(calls[-1][0], "set_icon_frame")
        self.assertTrue(calls[-1][1]["apply_all"], "勾了全局，拉条要一起应用")
        self.assertIn("边框大小", panel._apply_all.toolTip())

    def test_reset_border_button_dispatches_and_resets_ui(self) -> None:
        panel = self._panel()
        calls: list[tuple[str, object]] = []
        panel._dispatch = lambda action, value: calls.append((action, value))
        panel._apply_all.setChecked(False)
        panel._borderless.setChecked(True)
        panel._reset_border_btn.click()
        self.assertEqual(calls[-1][0], "reset_icon_border")
        self.assertEqual(calls[-1][1]["cat_id"], RING_CATS[0].id)
        self.assertFalse(calls[-1][1]["apply_all"])
        self.assertFalse(panel._borderless.isChecked(), "无边框模式要跟着复位")
        self.assertEqual(panel._frame_slider.value(), panel._default_frame_pct(),
                         "拉条回到默认位置")

    def test_label_opacity_slider_exists_below_label_color(self) -> None:
        panel = self._panel()
        self.assertIsNotNone(panel._label_opacity_slider)
        self.assertEqual(panel._label_opacity_slider.value(), 100)
        # 板内顺序：文字颜色/自动颜色在"图标文字"标题行，文字透明度拉条在其下方一行
        body = panel._body
        rows = []
        for i in range(body.count()):
            item = body.itemAt(i)
            widgets = []
            if item.layout() is not None:
                lay = item.layout()
                widgets = [lay.itemAt(j).widget() for j in range(lay.count())]
            elif item.widget() is not None:
                widgets = [item.widget()]
            rows.append([w for w in widgets if w is not None])
        slider_index = next(
            i for i, row in enumerate(rows) if panel._label_opacity_slider in row
        )
        color_index = next(
            i for i, row in enumerate(rows) if panel._label_color_name in row
        )
        self.assertGreater(slider_index, color_index, "文字透明度要放在文字颜色下方")

    def test_apply_all_checkbox_mentions_new_options(self) -> None:
        panel = self._panel()
        # 勾选框只留短标题，「应用至全局」下方不再有那段范围解释
        self.assertEqual(panel._apply_all.text(), "应用至全局")
        self.assertFalse(hasattr(panel, "_apply_all_detail"))
        self.assertIn("边框颜色", panel._apply_all.toolTip())


class ResetButtonsTest(unittest.TestCase):
    """三个「恢复默认」按钮：图标参数 / 背景 / 文字颜色（连带文字透明度）。"""

    def _panel(self, calls: list):
        from app.desktop_icons.quick_settings import IconQuickSettings

        cfg, win = _ring_scene()
        self.addCleanup(win.close)
        panel = IconQuickSettings(
            cat_id=RING_CATS[0].id,
            cat_label=str(getattr(RING_CATS[0], "label", "") or "分类"),
            config=cfg,
            categories=RING_CATS,
            dispatch=lambda action, value: calls.append((action, value)),
        )
        self.addCleanup(panel.close)
        return panel, cfg

    @staticmethod
    def _row_of(panel, widget) -> int:
        body = panel._body
        for i in range(body.count()):
            item = body.itemAt(i)
            if item.layout() is not None:
                lay = item.layout()
                for j in range(lay.count()):
                    if lay.itemAt(j).widget() is widget:
                        return i
            elif item.widget() is widget:
                return i
        return -1

    def test_font_slider_sits_in_label_section_and_is_named_wen_zi_da_xiao(self) -> None:
        panel, _cfg = self._panel([])
        # 名字就叫「文字大小」，且排在「文字透明度」下面（属于图标文字区）
        self.assertGreater(
            self._row_of(panel, panel._font_slider),
            self._row_of(panel, panel._label_opacity_slider),
        )
        body = panel._body
        labels = [w.text() for w in panel.findChildren(type(panel._name_label))]
        self.assertIn("文字大小", labels)
        self.assertNotIn("图标下方文字大小", labels)
        self.assertNotIn("图标大小、文字大小（只改内容，不改边框）", labels)
        self.assertTrue(body.count() > 0)

    def test_reset_icon_defaults_sets_size_and_opacity(self) -> None:
        calls: list = []
        panel, cfg = self._panel(calls)
        panel._pad_slider.setValue(96)
        panel._icon_opacity_slider.setValue(30)
        calls.clear()
        panel._reset_icon_defaults()
        metrics = [v for a, v in calls if a == ContextMenuBuilder.ACTION_SET_ICON_METRICS]
        opacity = [v for a, v in calls if a == ContextMenuBuilder.ACTION_SET_ICON_OPACITY]
        self.assertTrue(metrics and "icon_px" in metrics[-1])
        self.assertEqual(metrics[-1]["icon_px"], 64, "图标大小回默认 64")
        self.assertEqual(opacity[-1]["opacity"], 100, "图标透明度回 100")

    def test_reset_background_restores_default_style_and_opacity(self) -> None:
        calls: list = []
        panel, cfg = self._panel(calls)
        calls.clear()
        panel._reset_background()
        payload = [v for a, v in calls if a == ContextMenuBuilder.ACTION_SET_ICON_BACKGROUND]
        self.assertTrue(payload)
        self.assertEqual(payload[-1]["style"], "glass")
        self.assertEqual(payload[-1]["opacity"], 55)
        self.assertEqual(payload[-1]["color"], cfg.background_color)

    def test_reset_label_color_clears_color_and_restores_opacity(self) -> None:
        calls: list = []
        panel, cfg = self._panel(calls)
        panel._label_opacity_slider.setValue(25)
        calls.clear()
        panel._reset_label_color()
        colors = [v for a, v in calls if a == ContextMenuBuilder.ACTION_SET_ICON_LABEL_COLOR]
        opacity = [v for a, v in calls if a == ContextMenuBuilder.ACTION_SET_ICON_LABEL_OPACITY]
        self.assertIsNone(colors[-1]["color"], "恢复默认文字颜色 = 回到自动")
        self.assertEqual(opacity[-1]["opacity"], 100, "同时把文字透明度重置为 100")

    def test_auto_color_button_leaves_no_auto_text(self) -> None:
        panel, _cfg = self._panel([])
        panel._set_label_color(None)
        self.assertEqual(panel._label_color_name.text(), "", "自动颜色时不要显示字样")


class ActionWiringTests(unittest.TestCase):
    def test_action_constants_exist(self) -> None:
        self.assertEqual(
            ContextMenuBuilder.ACTION_SET_ICON_BORDER_COLOR, "set_icon_border_color"
        )
        self.assertEqual(
            ContextMenuBuilder.ACTION_SET_ICON_LABEL_OPACITY, "set_icon_label_opacity"
        )


if __name__ == "__main__":
    unittest.main()
