"""内置风格图标素材 + 「风格选择」浮窗。

覆盖：
1. 素材：老五套 5 × 12 张齐全；新加的三套（soft/night/outline）各 7 张核心分类；
2. 分类中文名 → 素材 slug 的映射（含 "AI 工具" 与 "AI工具"、"系统工具" 这类别称）；
3. 浮窗行为：8 个风格按钮、按各套实际张数出图、切风格重建、"本类"高亮、单击发路径；
4. 设置面板：原来那行标题「图标图片」变成了「风格选择」按钮，点开浮窗、关面板连带关浮窗；
5. 控制器：单击素材直接写进 ``.icons\\<cat_id>.png``，不进裁剪编辑器。
"""

from __future__ import annotations

import json
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QImage  # noqa: E402

from app import paths  # noqa: E402
from app.desktop_icons import preset_icons  # noqa: E402
from app.desktop_icons.context_menu import ContextMenuBuilder  # noqa: E402
from tests.qt_support import qt_app  # noqa: E402
from tests.test_desktop_icons_layout import Cat, _config, _slot  # noqa: E402

PRESET_ROOT = Path(__file__).resolve().parents[1] / "icon_presets"

#: 老五套是 12 类全量，新加的三套只给核心 7 类（用户提供的 DesktopIconPack）
LEGACY_STYLES = ("neon", "clay", "flat", "pixel", "sticker")
NEW_STYLES = ("soft", "night", "outline")


class PresetAssetTests(unittest.TestCase):
    """素材本体：张数、尺寸、透明通道。"""

    def test_legacy_styles_are_complete(self) -> None:
        for style in LEGACY_STYLES:
            slugs = {p.stem for p in (PRESET_ROOT / style).glob("*.png")}
            expected = {slug for slug, _ in preset_icons.PRESET_CATEGORIES}
            self.assertEqual(slugs, expected, f"{style} 素材不全：{sorted(expected - slugs)}")

    def test_new_styles_cover_core_categories(self) -> None:
        for style in NEW_STYLES:
            slugs = {p.stem for p in (PRESET_ROOT / style).glob("*.png")}
            self.assertEqual(slugs, set(preset_icons.CORE_SLUGS), f"{style} 覆盖不对：{sorted(slugs)}")

    def test_every_style_has_something(self) -> None:
        for style in preset_icons.STYLE_IDS:
            self.assertTrue(preset_icons.icons_in_style(style), f"{style} 一张图都没有")

    def test_legacy_png_is_square_and_has_alpha(self) -> None:
        image = QImage(str(PRESET_ROOT / "neon" / "game.png"))
        self.assertFalse(image.isNull(), "素材读不出来")
        self.assertEqual((image.width(), image.height()), (384, 384))
        self.assertTrue(image.hasAlphaChannel(), "素材应当是透明底的圆角方图")

    def test_new_pack_png_is_256_and_has_alpha(self) -> None:
        for style in NEW_STYLES:
            image = QImage(str(PRESET_ROOT / style / "ai.png"))
            self.assertFalse(image.isNull(), f"{style} 素材读不出来")
            self.assertEqual((image.width(), image.height()), (256, 256), f"{style} 尺寸不对")
            self.assertTrue(image.hasAlphaChannel(), f"{style} 应当是透明底")

    def test_total_count(self) -> None:
        total = len(list(PRESET_ROOT.rglob("*.png")))
        expected = sum(len(preset_icons.icons_in_style(s)) for s in preset_icons.STYLE_IDS)
        self.assertEqual(total, expected)
        # 5×12 + 3×7 = 81
        self.assertEqual(total, len(LEGACY_STYLES) * 12 + len(NEW_STYLES) * 7)


class MappingTests(unittest.TestCase):
    """分类名 → 素材：用户改过名字就只是少个「本类」标记，不影响挑图。"""

    def test_known_labels(self) -> None:
        self.assertEqual(preset_icons.slug_for_label("游戏加速"), "game")
        self.assertEqual(preset_icons.slug_for_label("影音娱乐"), "media")
        self.assertEqual(preset_icons.slug_for_label("文档下载"), "download")
        self.assertEqual(preset_icons.slug_for_label("财务办公"), "finance")

    def test_spaces_are_ignored(self) -> None:
        self.assertEqual(preset_icons.slug_for_label("AI 工具"), "ai")
        self.assertEqual(preset_icons.slug_for_label("AI\u3000工具"), "ai")
        self.assertEqual(preset_icons.slug_for_label("ai工具"), "ai")

    def test_aliases(self) -> None:
        # 用户的分类叫"系统工具"，素材表里原本写的是"系统硬件"
        self.assertEqual(preset_icons.slug_for_label("系统工具"), "system")
        self.assertEqual(preset_icons.slug_for_label("游戏娱乐"), "game")

    def test_unknown_label(self) -> None:
        self.assertIsNone(preset_icons.slug_for_label("我的杂项"))
        self.assertIsNone(preset_icons.slug_for_label(""))
        self.assertIsNone(preset_icons.slug_for_label(None))

    def test_icons_in_style_order_and_existence(self) -> None:
        icons = preset_icons.icons_in_style("sticker")
        self.assertEqual(len(icons), len(preset_icons.PRESET_CATEGORIES))
        self.assertEqual([slug for slug, _n, _p in icons],
                         [slug for slug, _n in preset_icons.PRESET_CATEGORIES])
        for _slug, _name, path in icons:
            self.assertTrue(path.is_file(), f"缺素材 {path}")

    def test_partial_style_returns_only_existing(self) -> None:
        icons = preset_icons.icons_in_style("soft")
        self.assertEqual([slug for slug, _n, _p in icons], list(preset_icons.CORE_SLUGS))
        for _slug, _name, path in icons:
            self.assertTrue(path.is_file(), f"缺素材 {path}")

    def test_describe_counts(self) -> None:
        desc = preset_icons.describe()
        self.assertEqual([style for style, _n, _c in desc], list(preset_icons.STYLE_IDS))
        for style, _name, count in desc:
            self.assertEqual(count, len(preset_icons.icons_in_style(style)))
        self.assertEqual(len(desc), len(LEGACY_STYLES) + len(NEW_STYLES))


class StylePickerTests(unittest.TestCase):
    """浮窗：五套风格 + 每组 12 张图 + 单击发路径。"""

    def _picker(self, label: str = "影音娱乐"):
        from app.desktop_icons.style_picker import IconStylePicker

        qt_app()
        picker = IconStylePicker(label)
        self.addCleanup(picker.close)
        return picker

    def test_all_style_buttons(self) -> None:
        picker = self._picker()
        names = [btn.text() for btn in picker._style_buttons.values()]  # noqa: SLF001
        self.assertEqual(names, [name for _s, name in preset_icons.STYLES])
        self.assertEqual(len(names), 8, "现在应当是 8 套风格")
        self.assertEqual(picker.style(), preset_icons.STYLE_IDS[0])

    def test_grid_shows_every_category_of_that_style(self) -> None:
        picker = self._picker()
        self.assertEqual(len(picker.thumbs()), len(preset_icons.icons_in_style(picker.style())))
        picker.set_style("soft")
        self.assertEqual(len(picker.thumbs()), len(preset_icons.CORE_SLUGS))

    def test_switch_style_rebuilds_grid(self) -> None:
        picker = self._picker()
        picker.set_style("pixel")
        self.assertEqual(picker.style(), "pixel")
        self.assertTrue(picker._style_buttons["pixel"].isChecked())  # noqa: SLF001
        self.assertFalse(picker._style_buttons["neon"].isChecked())  # noqa: SLF001
        self.assertEqual(len(picker.thumbs()), len(preset_icons.PRESET_CATEGORIES))

    def test_switch_to_new_pack_shrinks_grid(self) -> None:
        picker = self._picker()
        tall = picker._scroll.height()  # noqa: SLF001
        picker.set_style("outline")
        self.assertEqual(len(picker.thumbs()), len(preset_icons.CORE_SLUGS))
        self.assertLess(picker._scroll.height(), tall, "7 张图应当比 12 张图矮")  # noqa: SLF001

    def test_current_category_is_marked(self) -> None:
        picker = self._picker("影音娱乐")
        marked = [b for b in picker.thumbs() if b.property("current") == "true"]
        self.assertEqual(len(marked), 1)
        self.assertIn("本类", marked[0].toolTip())

    def test_unknown_category_marks_nothing(self) -> None:
        picker = self._picker("我的杂项")
        self.assertEqual([b for b in picker.thumbs() if b.property("current") == "true"], [])

    def test_click_emits_preset_path(self) -> None:
        received: list[str] = []
        picker = self._picker("游戏加速")
        picker.picked.connect(received.append)
        picker.thumbs()[0].click()
        self.assertEqual(len(received), 1)
        self.assertTrue(Path(received[0]).is_file())
        self.assertEqual(Path(received[0]).stem, preset_icons.PRESET_CATEGORIES[0][0])


class QuickSettingsStyleButtonTests(unittest.TestCase):
    """设置面板：标题变按钮、点开浮窗、关面板连带关浮窗。"""

    def _panel(self, label: str = "影音娱乐"):
        from app.desktop_icons.quick_settings import IconQuickSettings

        qt_app()
        cfg = _config()
        cfg.slots = [_slot(0, "cat_a")]
        cfg.ensure_slot("cat_a")
        cats = [Cat("cat_a", label)]
        panel = IconQuickSettings("cat_a", label, cfg, cats, lambda *_a: None)
        self.addCleanup(panel.close)
        return panel

    @staticmethod
    def _button_texts(panel) -> list[str]:
        from PySide6.QtWidgets import QPushButton

        return [b.text() for b in panel.findChildren(QPushButton)]

    def test_title_became_button(self) -> None:
        texts = self._button_texts(self._panel())
        self.assertIn("风格选择", texts)
        self.assertNotIn("图标图片", texts, "「图标图片」应当已经不是标题了")
        # 同行的老按钮还在
        for text in ("选择图片", "恢复默认图标", "恢复图标默认参数"):
            self.assertIn(text, texts)

    def test_click_opens_picker_and_close_closes_it(self) -> None:
        panel = self._panel()
        panel._open_style_picker()  # noqa: SLF001
        picker = panel._style_picker  # noqa: SLF001
        self.assertIsNotNone(picker)
        self.assertTrue(picker.isVisible())
        panel.close()
        self.assertIsNone(panel._style_picker)  # noqa: SLF001
        self.assertFalse(picker.isVisible(), "面板关了，风格浮窗不能留着")

    def test_pick_dispatches_preset_action(self) -> None:
        from app.desktop_icons.quick_settings import IconQuickSettings

        qt_app()
        cfg = _config()
        cfg.slots = [_slot(0, "cat_a")]
        cfg.ensure_slot("cat_a")
        calls: list[tuple[str, object]] = []
        panel = IconQuickSettings(
            "cat_a", "影音娱乐", cfg, [Cat("cat_a", "影音娱乐")],
            lambda action, value: calls.append((action, value)),
        )
        self.addCleanup(panel.close)
        panel._apply_preset(str(PRESET_ROOT / "neon" / "media.png"))  # noqa: SLF001
        self.assertEqual(calls[0][0], ContextMenuBuilder.ACTION_SET_ICON_PRESET)
        self.assertEqual(calls[0][1]["cat_id"], "cat_a")


class ControllerPresetApplyTests(unittest.TestCase):
    """控制器：单击素材直接写进 .icons，并记住到配置里。"""

    @classmethod
    def setUpClass(cls) -> None:
        from tests import sandbox

        cls._sandbox = sandbox
        cls.real = sandbox.snapshot_real()
        cls.root = sandbox.sandbox_paths(prefix="dbx_preset_icon_")
        paths.ensure_base_dirs()
        (cls.root / "data" / "影音娱乐").mkdir(parents=True, exist_ok=True)
        paths.CONFIG_PATH.write_text(
            json.dumps(
                {
                    "version": 1,
                    "app": {},
                    "categories": [{
                        "id": "cat_media", "dir": "影音娱乐", "label": "影音娱乐",
                        "image": "", "visible": True,
                    }],
                },
                ensure_ascii=False, indent=2,
            ),
            encoding="utf-8",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.root, ignore_errors=True)
        ok, detail = cls._sandbox.guard_real_untouched(cls.real)
        assert ok, f"测试污染了真实用户配置: {detail}"

    def setUp(self) -> None:
        from app.controller import AppController

        self.controller = AppController(qt_app())
        self.addCleanup(self._cleanup)

    def _cleanup(self) -> None:
        self.controller.close_panel()
        self.controller._save_timer.stop()  # noqa: SLF001
        self.controller.deleteLater()

    def test_preset_is_copied_into_icons_dir(self) -> None:
        src = PRESET_ROOT / "clay" / "media.png"
        self.controller.apply_preset_category_image("cat_media", str(src))
        dest = paths.ICONS_DIR / "cat_media.png"
        self.assertTrue(dest.is_file(), "素材没有落到 .icons")
        cat = self.controller.cfg.find("cat_media")
        self.assertEqual(cat.image, str(dest))
        self.assertEqual(dest.stat().st_size, src.stat().st_size)

    def test_missing_source_is_ignored(self) -> None:
        before = self.controller.cfg.find("cat_media").image
        self.controller.apply_preset_category_image("cat_media", str(self.root / "nope.png"))
        self.assertEqual(self.controller.cfg.find("cat_media").image, before)

    def test_unknown_category_is_ignored(self) -> None:
        self.controller.apply_preset_category_image("cat_ghost", str(PRESET_ROOT / "neon" / "game.png"))
        self.assertIsNone(self.controller.cfg.find("cat_ghost"))


if __name__ == "__main__":
    unittest.main()
