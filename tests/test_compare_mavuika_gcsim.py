import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless

from scripts.compare_mavuika_gcsim import CASES, COMMIT, WINDOW, config, summarize


class CompareMavuikaTests(TestCase):
    def test_all_cases_share_build_and_window(self):
        headers = set()
        for case in CASES:
            text = config(case, 1000, 0)
            headers.add(text.split("active ")[0])
            self.assertEqual(text.count("cons=0 talent=6,8,8"), 4)
            self.assertEqual(text.count("refine=1 lvl=90/90"), 4)
            self.assertEqual(text.count("wait(3000);"), 1)
            self.assertIn("start_energy=0", text)
            self.assertIn("duration=24", text)
        self.assertEqual(len(headers), 1)

    def test_single_change_controls(self):
        self.assertEqual(CASES["guide_normals"].replace("attack:11", "charge:8"), CASES["guide"])
        self.assertEqual(CASES["original_1"].replace("charge, ", ""), CASES["original_1_no_toggle"])
        self.assertEqual(CASES["guide_extra_n1"].replace("burst, attack;", "burst;"), CASES["guide"])

    def test_boundaries(self):
        for n, spirit in ((0, 0), (10001, 200), (10, -1), (10, 201)):
            with self.assertRaises(ValueError):
                config("guide", n, spirit)
        self.assertIn("start_energy=200", config("guide", 1, 200))

    def test_reject_missing_burst(self):
        raw = dict(sim_version=COMMIT, character_details=[dict(name=n) for n in
                   ("mavuika", "furina", "xilonen", "bennett")],
                   statistics=dict(iterations=2, warnings={}, duration=dict(min=WINDOW, max=WINDOW),
                                   character_actions=[dict(sources={})]))
        with self.assertRaisesRegex(ValueError, "burst"):
            summarize(raw, {}, "guide", 2)

    @skipUnless(os.environ.get("GCSIM_REPLAY"), "set GCSIM_REPLAY to a local benchmark directory")
    def test_replay_cli_outputs(self):
        root = Path(os.environ["GCSIM_REPLAY"])
        report = json.loads((root / "summary.json").read_bytes())
        for case, saved in zip(CASES, report["cases"], strict=True):
            with self.subTest(case=case):
                result = json.loads((root / f"{case}.json").read_bytes())
                sample = json.loads((root / f"{case}.sample.json").read_bytes())
                n = report["iterations_per_case"]
                self.assertEqual(result["config_file"].strip().replace("\r", ""),
                                 config(case, n, report["start_spirit"]).strip())
                self.assertEqual(saved, summarize(result, sample, case, n))
