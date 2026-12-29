from importlib.util import find_spec
from unittest import TestCase, skipUnless
from unittest.mock import patch

from pojun.games.genshin_theater.enemy_tracker import EnemyTracker


def bar(x=100, hp=90):
    return dict(x=x, y=250, width=240, height=12, percent=hp)


class TrackerTests(TestCase):
    def test_missing_backend_falls_back(self):
        key = "pojun.vendor.sv_bytetrack.core"
        with patch.dict("sys.modules", {key: None}):
            tracker = EnemyTracker("bytetrack")
            self.assertIsNone(tracker._byte)
            tracker.update([bar()], 0, None)
        self.assertEqual(tracker.backend, "light")
        self.assertEqual(tracker.fallback, "ModuleNotFoundError")

    @skipUnless(find_spec("scipy"), "Optional SciPy is not installed")
    def test_bytetrack_is_actually_running(self):
        tracker = EnemyTracker("bytetrack")
        tracker.update([bar()], 0, None)
        second, = tracker.update([bar(120, 82)], 400, None)
        self.assertEqual(tracker.backend, "bytetrack")
        self.assertEqual(tracker._byte.frame_id, 2)
        self.assertEqual(second["track_frames"], 2)
        self.assertEqual(second["drop_pp"], 8)

    def test_no_loss_across_missing_frames_or_changes(self):
        for backend in ("light", "bytetrack"):
            with self.subTest(backend=backend):
                tracker = EnemyTracker(backend)
                tracker.update([bar()], 0, None)
                tracker.update([], 300, None)
                for t,size in [(600,None),(1600,None),(1900,(1080,720))]:
                    row, = tracker.update([bar(100, 55)], t, size)
                    self.assertIsNone(row["drop_pp"])
                    self.assertEqual(row["track_frames"], 1)
                tracker.reset()
                tracker.update([bar(), bar(200)], 3000, None)
                result = tracker.update([bar(150, 70), bar(230, 63)], 3300, None)
                self.assertTrue(all(r["drop_pp"] is None for r in result))
