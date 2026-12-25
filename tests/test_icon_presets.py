"""内置风格图标素材 + 「风格选择」浮窗。

素材只是一堆可挑的图，**不跟分类名绑定**（用户的分类名字是自己取的，图标想用哪张用哪张）。

覆盖：
1. 素材：8 套风格，老五套各 12 张、新加三套各 7 张，合计 81 张；
2. 尺寸与透明通道：老素材 384×384、新图标包 256×256；
3. 浮窗：8 个风格按钮、按当前这套实际张数出图、切风格重建并收缩高度、
   **没有任何"本类"标记或分类名对应**、单击发路径；
4. 设置面板：「风格选择」按钮点开浮窗、关面板连带关浮窗；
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

#: 老五套各 12 张（384×384）；新加的 DesktopIconPack 三套各 7 张（256×256）
LEGACY_STYLES = ("neon", "clay", "flat", "pixel", "sticker")
NEW_STYLES = ("soft", "night", "outline")


class PresetAssetTests(unittest.TestCase):
    """素材本体：张数、尺寸、透明通道。"""

    def test_every_style_has_images(self) -> None:
        for style, name in preset_icons.STYLES:
            self.assertTrue(preset_icons.icons_in_style(style), f"{name} 一张图都没有")

    def test_counts(self) -> None:
        for style in LEGACY_STYLES:
            self.assertEqual(len(preset_icons.icons_in_style(style)), 12, style)
        for style in NEW_STYLES:
            self.assertEqual(len(preset_icons.icons_in_style(style)), 7, style)

    def test_total_count(self) -> None:
        total = len(list(PRESET_ROOT.rglob("*.png")))
        self.assertEqual(total, 5 * 12 + 3 * 7)

    def test_legacy_png_is_square_and_has_alpha(self) -> None:
        image = QImage(str(preset_icons.icons_in_style("neon")[0][1]))
        self.assertFalse(image.isNull(), "素材读不出来")
        self.assertEqual((image.width(), image.height()), (384, 384))
        self.assertTrue(image.hasAlphaChannel(), "素材应当是透明底的方图")

    def test_new_pack_png_is_256_and_has_alpha(self) -> None:
        for style in NEW_STYLES:
            image = QImage(str(preset_icons.icons_in_style(style)[0][1]))
            self.assertFalse(image.isNull(), f"{style} 素材读不出来")
            self.assertEqual((image.width(), image.height()), (256, 256), f"{style} 尺寸不对")
            self.assertTrue(image.hasAlphaChannel(), f"{style} 应当是透明底")

    def test_icons_listed_by_filename(self) -> None:
        names = [name for name, _path in preset_icons.icons_in_style("soft")]
        self.assertEqual(names, sorted(names), "同一套里应当按文件名排序")

    def test_describe_counts(self) -> None:
        desc = preset_icons.describe()
        self.assertEqual([style for style, _n, _c in desc], list(preset_icons.STYLE_IDS))
        for style, _name, count in desc:
            self.assertEqual(count, len(preset_icons.icons_in_style(style)))


class NoCategoryBindingTests(unittest.TestCase):
    """分类名与素材之间**没有**任何对应关系。"""

    def test_no_slug_api_left(self) -> None:
        for legacy in ("slug_for_label", "PRESET_CATEGORIES", "CATEGORY_NAMES", "CORE_SLUGS"):
            self.assertFalse(hasattr(preset_icons, legacy), f"{legacy} 应当已经删掉")

    def test_picker_marks_nothing(self) -> None:
        from app.desktop_icons.style_picker import IconStylePicker

        qt_app()
        # 就算分类名跟老素材名一模一样，也不该出现「本类」
        picker = IconStylePicker("游戏加速")
        self.addCleanup(picker.close)
        self.assertEqual([b for b in picker.thumbs() if b.property("current") == "true"], [])
        for btn in picker.thumbs():
            self.assertNotIn("本类", btn.toolTip())


class StylePickerTests(unittest.TestCase):
    """浮窗：8 套风格 + 按实际张数出图 + 切风格收缩 + 单击发路径。"""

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

    def test_grid_shows_every_image_of_that_style(self) -> None:
        picker = self._picker()
        self.assertEqual(len(picker.thumbs()), len(preset_icons.icons_in_style(picker.style())))
        picker.set_style("soft")
        self.assertEqual(len(picker.thumbs()), 7)

    def test_switch_style_rebuilds_grid(self) -> None:
        picker = self._picker()
        picker.set_style("pixel")
        self.assertEqual(picker.style(), "pixel")
        self.assertTrue(picker._style_buttons["pixel"].isChecked())  # noqa: SLF001
        self.assertFalse(picker._style_buttons["neon"].isChecked())  # noqa: SLF001
        self.assertEqual(len(picker.thumbs()), 12)

    def test_switch_to_new_pack_shrinks_grid(self) -> None:
        picker = self._picker()
        tall = picker._scroll.height()  # noqa: SLF001
        picker.set_style("outline")
        self.assertEqual(len(picker.thumbs()), 7)
        self.assertLess(picker._scroll.height(), tall, "7 张图应当比 12 张图矮")  # noqa: SLF001

    def test_click_emits_preset_path(self) -> None:
        received: list[str] = []
        picker = self._picker()
        picker.picked.connect(received.append)
        first = preset_icons.icons_in_style(picker.style())[0][1]
        picker.thumbs()[0].click()
        self.assertEqual(len(received), 1)
        self.assertEqual(Path(received[0]), first)
        self.assertTrue(Path(received[0]).is_file())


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
        sample = preset_icons.icons_in_style("neon")[0][1]
        panel._apply_preset(str(sample))  # noqa: SLF001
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
        src = preset_icons.icons_in_style("clay")[0][1]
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
        src = preset_icons.icons_in_style("neon")[0][1]
        self.controller.apply_preset_category_image("cat_ghost", str(src))
        self.assertIsNone(self.controller.cfg.find("cat_ghost"))


if __name__ == "__main__":
    unittest.main()
