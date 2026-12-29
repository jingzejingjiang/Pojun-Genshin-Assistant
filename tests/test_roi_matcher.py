import tempfile
from pathlib import Path
import unittest

from PIL import Image, ImageDraw

from pojun.roi_matcher import (
    PARTY_PORTRAIT_BOXES,
    PortraitTemplateBank,
    compute_sharpness,
    extract_layer1_details,
    scan_boss_hp_ratio,
)


def _synth_720p_combat() -> Image.Image:
    img = Image.new("RGB", (1280, 720), (35, 45, 65))
    draw = ImageDraw.Draw(img)
    # Sharp grid texture in center so sharpness > 100
    for x in range(260, 1020, 24):
        draw.line([(x, 150), (x, 560)], fill=(190, 200, 220), width=2)
    # Boss HP bar at top (~60% filled crimson red)
    draw.rectangle([410, 35, 686, 44], fill=(215, 45, 45))
    # Distinct synthetic portrait patterns in slots 1..4
    colors = [(230, 80, 80), (70, 170, 240), (90, 210, 140), (235, 200, 75)]
    for idx, box in enumerate(PARTY_PORTRAIT_BOXES):
        px1, py1, px2, py2 = box.to_pixels(1280, 720)
        draw.rectangle([px1, py1, px2, py2], fill=colors[idx])
        draw.ellipse([px1 + 8, py1 + 8, px2 - 8, py2 - 8], fill=(255, 255, 255))
    return img


class RoiMatcherTests(unittest.TestCase):
    def test_720p_quality_gate_and_boss_hp_scan(self) -> None:
        img_720 = _synth_720p_combat()
        details = extract_layer1_details(img_720)
        self.assertTrue(details.quality_ok)
        self.assertGreater(details.sharpness_score, 100.0)
        self.assertIsNotNone(details.boss_hp_ratio)
        assert details.boss_hp_ratio is not None
        self.assertAlmostEqual(details.boss_hp_ratio, 0.60, delta=0.06)

        # Low-res 360p must fail quality_ok gate
        img_360 = img_720.resize((640, 360))
        details_low = extract_layer1_details(img_360)
        self.assertFalse(details_low.quality_ok)

    def test_portrait_template_bank_matching_and_roundtrip(self) -> None:
        img = _synth_720p_combat()
        with tempfile.TemporaryDirectory() as tmp:
            bank_dir = Path(tmp) / "bank"
            bank_dir.mkdir()
            names = ["Neuvillette", "Furina", "Kazuha", "Baizhu"]
            for name, box in zip(names, PARTY_PORTRAIT_BOXES):
                img.crop(box.to_pixels(1280, 720)).save(bank_dir / f"{name}.png")

            bank = PortraitTemplateBank.from_directory(bank_dir)
            json_path = Path(tmp) / "portraits.json"
            bank.save_json(json_path)
            loaded = PortraitTemplateBank.from_json(json_path)

            details = extract_layer1_details(img, bank=loaded)
            self.assertEqual([m.character for m in details.party_matches], names)
            self.assertTrue(all(m.score > 0.95 for m in details.party_matches))


if __name__ == "__main__":
    unittest.main()
