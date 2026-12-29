"""Pure unittest verification for scripts/simulate_theater_stress.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import simulate_theater_stress as sim


class TestTheaterStressSimulator(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.season_data, cls.bosses = sim.load_season_bosses()
        cls.profiles = sim.build_stress_profiles(cls.season_data)

    def test_season_bosses_loaded_from_official_json(self) -> None:
        acts = [b.act for b in self.bosses]
        self.assertEqual(acts, [3, 6, 8, 10])
        self.assertTrue(any(b.needs_breaker for b in self.bosses if b.act == 6))
        self.assertTrue(any(b.needs_healer for b in self.bosses if b.act == 8))

    def test_planned_reserve_outperforms_naive_under_redundancy(self) -> None:
        prof = self.profiles["balanced"]
        naive = sim.run_batch(prof, self.bosses, strategy="naive", execution_efficiency=0.80, runs=500, seed=42)
        planned = sim.run_batch(
            prof, self.bosses, strategy="planned_reserve", execution_efficiency=0.80, runs=500, seed=42
        )
        self.assertGreaterEqual(planned["act10_rate"], naive["act10_rate"])
        self.assertLessEqual(planned["carry_drought_rate"], naive["carry_drought_rate"])

    def test_efficiency_monotonicity(self) -> None:
        prof = self.profiles["balanced"]
        r70 = sim.run_batch(prof, self.bosses, strategy="planned_reserve", execution_efficiency=0.70, runs=500, seed=7)
        r80 = sim.run_batch(prof, self.bosses, strategy="planned_reserve", execution_efficiency=0.80, runs=500, seed=7)
        r90 = sim.run_batch(prof, self.bosses, strategy="planned_reserve", execution_efficiency=0.90, runs=500, seed=7)
        self.assertLessEqual(r70["act10_rate"], r80["act10_rate"])
        self.assertLessEqual(r80["act10_rate"], r90["act10_rate"])

    def test_extreme_scenarios_degrade_relative_to_balanced(self) -> None:
        base = sim.run_batch(
            self.profiles["balanced"],
            self.bosses,
            strategy="planned_reserve",
            execution_efficiency=0.80,
            runs=500,
            seed=99,
        )
        no_guest = sim.run_batch(
            self.profiles["no_guest"],
            self.bosses,
            strategy="planned_reserve",
            execution_efficiency=0.80,
            runs=500,
            seed=99,
        )
        unlucky = sim.run_batch(
            self.profiles["unlucky_weak"],
            self.bosses,
            strategy="planned_reserve",
            execution_efficiency=0.80,
            runs=500,
            seed=99,
        )
        self.assertLessEqual(no_guest["act10_rate"], base["act10_rate"])
        self.assertLessEqual(unlucky["act10_rate"], base["act10_rate"])


if __name__ == "__main__":
    unittest.main()
