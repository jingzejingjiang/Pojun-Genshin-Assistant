import tempfile
from pathlib import Path
import unittest

from pojun.brain_state import TheaterBrainState, import_good_json


class BrainStateTests(unittest.TestCase):
    def test_good_import_and_roundtrip(self) -> None:
        good_payload = """{
          "format": "GOOD",
          "version": 2,
          "characters": [
            {"key": "Neuvillette", "level": 90, "constellation": 1},
            {"key": "Charlotte", "level": 60, "constellation": 0}
          ],
          "weapons": [
            {"key": "TomeOfTheEternalFlow", "level": 90, "refinement": 1, "location": "Neuvillette"}
          ],
          "artifacts": [
            {"setKey": "MarechausseeHunter", "slotKey": "flower", "mainStatKey": "hp", "level": 20, "location": "Neuvillette"},
            {"setKey": "MarechausseeHunter", "slotKey": "plume", "mainStatKey": "atk", "level": 20, "location": "Neuvillette"},
            {"setKey": "MarechausseeHunter", "slotKey": "sands", "mainStatKey": "hp_", "level": 20, "location": "Neuvillette"},
            {"setKey": "MarechausseeHunter", "slotKey": "goblet", "mainStatKey": "hydro_dmg_", "level": 20, "location": "Neuvillette"}
          ]
        }"""
        with tempfile.TemporaryDirectory() as tmp:
            gp = Path(tmp) / "good.json"
            sp = Path(tmp) / "state.json"
            gp.write_text(good_payload, encoding="utf-8")
            st = import_good_json(gp)
            self.assertEqual(st.roster["Neuvillette"].power_tier, 3)
            self.assertEqual(st.roster["Charlotte"].power_tier, 1)
            self.assertIn("TomeOfTheEternalFlow", st.roster["Neuvillette"].weapon)
            st.save(sp)
            loaded = TheaterBrainState.load(sp)
            self.assertEqual(len(loaded.roster["Neuvillette"].artifacts), 4)


if __name__ == "__main__":
    unittest.main()
