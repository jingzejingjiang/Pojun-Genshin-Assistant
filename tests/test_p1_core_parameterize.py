"""Unit tests for P1: parameterization of core/capture.py, core/avatar_matcher.py, and core/scene_gate.py."""

from __future__ import annotations

import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun.core.avatar_matcher import (  # noqa: E402
    DEFAULT_ICON_LABEL_MAP_NAME,
    DEFAULT_ICON_PREFIX,
    DEFAULT_MODELS_RELPATH,
    DEFAULT_RECOGNITION_CONFIG_PATHS,
    AvatarMatcher,
    AvatarMatcherConfig,
    _load_recognition_overrides,
    default_models_dir,
)
from pojun.core.capture import (  # noqa: E402
    DEFAULT_ALLOWED_EXES,
    DEFAULT_WINDOW_TITLES,
    CaptureConfig,
    Win32BitBltCapture,
)
from pojun.core.scene_gate import (  # noqa: E402
    DEFAULT_SCENE_CONFIG_RELPATH,
    DEFAULT_UNKNOWN_LABEL_ZH,
    SceneGate,
    SceneGateConfig,
    SceneRule,
    default_config_path,
)
from pojun.games.genshin_theater.adapter import GenshinTheaterAdapter  # noqa: E402


class _MockOtherGamePlugin:
    game_id = "other_rpg"
    window_titles = ("Other RPG", "Other RPG CN")
    allowed_exes = ("OtherRPG.exe", "OtherLauncher.exe")


class TestNoReverseImports(unittest.TestCase):
    def test_core_modules_have_no_games_imports(self) -> None:
        for rel in ("capture.py", "avatar_matcher.py", "scene_gate.py"):
            path = ROOT / "pojun" / "core" / rel
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(path))
            offenders: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if "games" in alias.name.split("."):
                            offenders.append(f"import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if "games" in mod.split("."):
                        offenders.append(f"from {mod} import ...")
            self.assertEqual(offenders, [], f"Forbidden reverse imports in {rel}: {offenders}")


class TestCaptureParameterization(unittest.TestCase):
    def test_zero_arg_uses_compat_defaults(self) -> None:
        cap = Win32BitBltCapture()
        self.assertEqual(cap.window_titles, DEFAULT_WINDOW_TITLES)
        self.assertEqual(cap.allowed_exes, DEFAULT_ALLOWED_EXES)
        self.assertTrue(cap.allow_print_window_fallback)
        self.assertIsInstance(cap.config, CaptureConfig)

    def test_config_injection(self) -> None:
        cfg = CaptureConfig(
            window_titles=("Demo Game",),
            allowed_exes=("DemoGame.exe",),
            allow_print_window_fallback=False,
        )
        cap = Win32BitBltCapture(config=cfg)
        self.assertEqual(cap.window_titles, ("Demo Game",))
        self.assertEqual(cap.allowed_exes, ("DemoGame.exe",))
        self.assertFalse(cap.allow_print_window_fallback)

    def test_plugin_injection_and_explicit_override(self) -> None:
        plugin = _MockOtherGamePlugin()
        cap = Win32BitBltCapture(plugin=plugin)
        self.assertEqual(cap.window_titles, plugin.window_titles)
        self.assertEqual(cap.allowed_exes, plugin.allowed_exes)

        overridden = Win32BitBltCapture(
            window_titles=("Explicit Title",),
            allowed_exes=(),
            plugin=plugin,
        )
        self.assertEqual(overridden.window_titles, ("Explicit Title",))
        self.assertEqual(overridden.allowed_exes, ())

    def test_genshin_adapter_injects_titles_and_exes(self) -> None:
        adapter = GenshinTheaterAdapter()
        cap = Win32BitBltCapture(plugin=adapter)
        self.assertEqual(cap.window_titles, adapter.window_titles)
        self.assertEqual(cap.allowed_exes, adapter.allowed_exes)
        self.assertIn("YuanShen.exe", cap.allowed_exes)


class TestAvatarMatcherParameterization(unittest.TestCase):
    def test_default_models_dir_and_custom_relpath(self) -> None:
        self.assertTrue(str(default_models_dir()).replace("\\", "/").endswith(DEFAULT_MODELS_RELPATH))
        self.assertTrue(
            str(default_models_dir("custom_models/heroes")).replace("\\", "/").endswith("custom_models/heroes")
        )
        abs_path = Path(tempfile.gettempdir()) / "abs_models_dir"
        self.assertEqual(default_models_dir(abs_path), abs_path)

    def test_custom_config_and_threshold_json_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            models_dir = tmp_path / "models" / "heroes"
            models_dir.mkdir(parents=True)
            cfg_file = tmp_path / "custom_recognition.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "avatar_matcher": {
                            "primary_cosine_threshold": 0.83,
                            "primary_gray_cosine_threshold": 0.77,
                            "primary_margin_min": 0.09,
                            "primary_gray_margin_min": 0.11,
                        }
                    }
                ),
                encoding="utf-8",
            )
            overrides = _load_recognition_overrides((cfg_file,))
            self.assertEqual(overrides["primary_cosine_threshold"], 0.83)

            cfg = AvatarMatcherConfig(
                models_dir=models_dir,
                icon_prefix="Hero_",
                icon_label_map_name="heroes_zh.json",
                recognition_config_paths=(cfg_file,),
                primary_subdir_name="heroes_primary",
            )
            matcher = AvatarMatcher(config=cfg)
            self.assertEqual(matcher.models_dir, models_dir)
            self.assertEqual(matcher.icon_prefix, "Hero_")
            self.assertEqual(matcher.icon_label_map_name, "heroes_zh.json")
            self.assertEqual(matcher.primary_subdir_name, "heroes_primary")
            self.assertAlmostEqual(matcher.primary_threshold, 0.83, places=6)
            self.assertAlmostEqual(matcher.primary_gray_threshold, 0.77, places=6)
            self.assertAlmostEqual(matcher.primary_margin_min, 0.09, places=6)
            self.assertAlmostEqual(matcher.primary_gray_margin_min, 0.11, places=6)

    def test_missing_override_file_falls_back_silently(self) -> None:
        missing = Path(tempfile.gettempdir()) / "nonexistent_recognition_config_xyz.json"
        self.assertEqual(_load_recognition_overrides((missing,)), {})

    def test_discover_icon_files_custom_prefix_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            icon_dir = tmp_path / "icons"
            icon_dir.mkdir()
            for name in ("Hero_Alpha.png", "Hero_Beta.png", "Other_Gamma.png"):
                Image.new("RGB", (8, 8), color=(10, 20, 30)).save(icon_dir / name)

            matcher = AvatarMatcher(
                models_dir=tmp_path / "empty_models",
                icon_prefix="Hero_",
                recognition_config_paths=(),
            )
            self.assertEqual(matcher.icon_prefix, "Hero_")
            files, used_prefix = matcher._discover_icon_files(icon_dir)
            self.assertEqual(used_prefix, "Hero_")
            self.assertEqual([f.name for f in files], ["Hero_Alpha.png", "Hero_Beta.png"])

            # Empty prefix matches all PNGs without stripping
            all_files, empty_prefix = matcher._discover_icon_files(icon_dir, icon_prefix="")
            self.assertEqual(empty_prefix, "")
            self.assertEqual(len(all_files), 3)

            # Unmatched prefix falls back cleanly to *.png
            fb_files, fb_prefix = matcher._discover_icon_files(icon_dir, icon_prefix="NoSuch_")
            self.assertEqual(fb_prefix, "NoSuch_")
            self.assertEqual(len(fb_files), 3)

    def test_defaults_preserved(self) -> None:
        self.assertEqual(DEFAULT_ICON_PREFIX, "UI_AvatarIcon_")
        self.assertEqual(DEFAULT_ICON_LABEL_MAP_NAME, "icon_to_zh.json")
        self.assertGreaterEqual(len(DEFAULT_RECOGNITION_CONFIG_PATHS), 1)


class TestSceneGateParameterization(unittest.TestCase):
    def test_default_config_path_and_custom_relpath(self) -> None:
        self.assertTrue(
            str(default_config_path()).replace("\\", "/").endswith(DEFAULT_SCENE_CONFIG_RELPATH)
        )
        self.assertTrue(
            str(default_config_path("custom/rules.json")).replace("\\", "/").endswith("custom/rules.json")
        )
        abs_p = Path(tempfile.gettempdir()) / "scene_rules.json"
        self.assertEqual(default_config_path(abs_p), abs_p)

    def test_zero_arg_loads_default_json(self) -> None:
        gate = SceneGate()
        self.assertEqual(gate.config_path, default_config_path())
        self.assertEqual(gate.unknown_label_zh, DEFAULT_UNKNOWN_LABEL_ZH)
        self.assertGreaterEqual(len(gate.rules), 1)

    def test_custom_in_memory_rules_and_priority(self) -> None:
        cfg = SceneGateConfig(
            debounce_frames=2,
            static_threshold=3,
            unknown_label_zh="待机画面",
            rules=(
                SceneRule(
                    id="lobby",
                    priority=100,
                    label_zh="大厅",
                    forbid_card_ocr=True,
                    header_keywords=("开始游戏",),
                ),
                SceneRule(
                    id="reward_modal",
                    priority=900,
                    label_zh="奖励弹窗",
                    forbid_card_ocr=True,
                    banner_keywords=("领取奖励",),
                ),
            ),
        )
        gate = SceneGate(config=cfg)
        self.assertIsNone(gate.config_path)
        self.assertEqual(gate.debounce_frames, 2)
        self.assertEqual(gate.static_threshold, 3)

        # Fallback unknown rule uses custom label
        u = gate.evaluate("unrelated text", force=True)
        self.assertEqual(u.state, "unknown")
        self.assertEqual(u.label_zh, "待机画面")

        # Higher priority banner rule beats header rule
        r = gate.classify_raw("开始游戏", "领取奖励")
        self.assertEqual(r.id, "reward_modal")
        self.assertEqual(r.label_zh, "奖励弹窗")

        # Debounce transitions cleanly
        d1 = gate.evaluate("开始游戏")
        self.assertTrue(d1.debounced)
        self.assertEqual(d1.state, "unknown")
        d2 = gate.evaluate("开始游戏")
        self.assertTrue(d2.changed)
        self.assertEqual(d2.state, "lobby")

    def test_custom_json_config_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "other_game_scenes.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "debounce_frames": 1,
                        "dhash64_static_threshold": 4,
                        "states": [
                            {
                                "id": "shop_panel",
                                "priority": 500,
                                "label_zh": "商店界面",
                                "forbid_card_ocr": True,
                                "header_keywords": ["购买道具"],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            gate = SceneGate(config_path=cfg_path)
            self.assertEqual(gate.config_path, cfg_path)
            self.assertEqual(gate.debounce_frames, 1)
            self.assertEqual(gate.static_threshold, 4)
            d = gate.evaluate("购买道具")
            self.assertEqual(d.state, "shop_panel")
            self.assertEqual(d.label_zh, "商店界面")


if __name__ == "__main__":
    unittest.main()
