"""No capture, model or game input is used in these asynchronous meter tests."""
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from pojun.games.genshin_theater import battle_meter as bm


class BattleMeterTests(TestCase):
    def setUp(self):
        self.log = Mock()
        self.meter = bm.BattleMeter(self.log)
        for name, default in (("_progress", {}), ("_health", [])):
            mock = patch.object(bm, name, return_value=default)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def submit(self, now):
        self.meter.observe(object(), now)
        self.meter._worker.join(2)
        self.assertFalse(self.meter._worker.is_alive())
        return self.meter.observe(None, now)

    @patch.object(bm, "_defense")
    def test_defense_pair_and_expiry(self, defense):
        self._progress.return_value = dict(elapsed=170)
        defense.side_effect = [None, (59,35,170), (59,35,160), (58,35,0)]
        self.assertEqual(self.submit(0), "")
        self.assertFalse(self.meter.active(0))
        self.assertEqual(self.submit(400), "镇石 59% · 明星≥35% · 剩 02:50")
        self.assertFalse(self.meter.active(400))
        self.submit(800)
        self.assertTrue(self.meter.active(800))
        self.assertEqual(self.meter.objective_snapshot(800)["defense_remaining_s"],160)
        self.assertIsNone(self.log.emit.call_args.kwargs["elapsed_clock_s"])
        self.submit(1200)
        self.assertFalse(self.meter.active(1200))

    @patch.object(bm, "_defense")
    def test_defense_isolated_target_change_is_ignored(self, defense):
        self._progress.return_value = dict(elapsed=180)
        defense.side_effect = [(75,35,182), (74,35,181), (71,85,180)]
        for t in (0,400,800):
            self.submit(t)
        self.assertEqual(self.meter.objective_snapshot(800)["monolith_target"],35)
        self.assertEqual(self.meter.objective_snapshot(800)["monolith_age_ms"],400)

    @patch.object(bm, "_defense")
    def test_defense_inconsistent_frames_do_not_arm(self, defense):
        self._progress.return_value = dict(elapsed=160)
        defense.side_effect = [(59,35,160), (60,35,159), (59,35,164), (58,40,160), (0,40,156)]
        for t in range(0,2000,400):
            self.submit(t)
            self.assertFalse(self.meter.active(t))

    def test_confirmation_hold_and_expiry(self):
        self._progress.return_value = dict(defeated=1, total=4, remaining=26, limit=75)
        self._health.return_value = [46,81]
        self.assertEqual(self.submit(0), "击败 1/4 · 挑战剩 26秒 · 敌血 46%/81%")
        self.assertFalse(self.meter.active(0))
        self.submit(400)
        self.assertTrue(self.meter.active(400))
        self._progress.return_value = {}
        self._health.return_value = []
        self.assertEqual(self.submit(800), "击败 1/4 · 挑战剩 26秒 · 敌血 46%/81%")
        self.assertTrue(self.meter.active(800))
        reading = self.meter.objective_snapshot(800)
        self.assertEqual((reading["star_remaining_s"],reading["star_limit_s"],reading["star_age_ms"]), (26,75,400))
        self.assertFalse(self.meter.active(1600))
        self.assertEqual(self.submit(2200), "")
        self.assertIsNone(self.meter.objective_snapshot(2200)["star_remaining_s"])

    def test_visible_geometry_does_not_use_held_hp_after_gap(self):
        self.assertEqual(self.meter.feedback(0), {})
        bar = dict(x=600, y=320, width=220, height=12, percent=90)
        self._health.return_value = [bar]
        self.submit(0)
        self._health.return_value = [dict(bar, percent=70)]
        self.submit(400)
        data = self.log.emit.call_args.kwargs
        self.assertEqual(data["visible_count"], 1)
        self.assertEqual(data["compared_count"], 1)
        self.assertEqual(data["enemy_bars"][0]["drop_pp"], 20)
        self.assertEqual(self.meter.feedback(450), dict(visible_count=1, lowest_hp=70,
                                                      drop_pp=20, compared_count=1, age_ms=50))
        self._health.return_value = []
        self.assertEqual(self.submit(800), "敌血 70%")
        self.assertEqual(self.log.emit.call_args.kwargs["visible_count"], 0)
        self.assertEqual(self.log.emit.call_args.kwargs["enemy_bars"], [])
        self.assertEqual(self.meter.feedback(830), dict(visible_count=0, lowest_hp=None,
                                                      drop_pp=None, compared_count=0, age_ms=30))
        self._health.return_value = [dict(bar, percent=30)]
        self.submit(1200)
        self.assertEqual(self.log.emit.call_args.kwargs["compared_count"], 0)
        self.assertIsNone(self.log.emit.call_args.kwargs["enemy_bars"][0]["drop_pp"])
        self.assertEqual(self.meter.feedback(2300), {})
        self.meter.reset()
        self.assertEqual(self.meter.feedback(1210), {})

    def test_only_health_or_unreadable_never_opens_gate(self):
        self._health.return_value = [None, -1, 46, 101]
        self._progress.return_value = dict(defeated=None, total=4, remaining=None)
        self.assertEqual(self.submit(0), "敌血 46%")
        self.submit(400)
        self.assertFalse(self.meter.active(400))
        self._progress.side_effect = RuntimeError("OCR unavailable")
        self._health.side_effect = ValueError
        self.assertEqual(self.submit(2000), "")
        self.assertFalse(self.meter.active(2000))
        self.assertEqual(len(self.log.emit.call_args.kwargs["errors"]), 2)
        self.assertEqual(self.meter.feedback(2010), {})

    def test_count_only_completion_and_reset(self):
        self._progress.return_value = dict(defeated=0,total=4)
        self.assertEqual(self.submit(0), "击败 0/4")
        self.submit(350)
        self.assertTrue(self.meter.active(350))
        self._progress.return_value = dict(defeated=4,total=4)
        self.assertEqual(self.submit(700), "击败 4/4")
        self.assertFalse(self.meter.active(700))
        self.meter.reset()
        self.assertEqual(self.meter.observe(None,800), "")

    def test_clock_only_rejects_jump_then_expires(self):
        self._progress.return_value = dict(elapsed=49,limit=75,remaining=26)
        self.assertEqual(self.submit(0), "挑战剩 26秒")
        self._progress.return_value = dict(remaining=25,limit=75)
        self.submit(500)
        self.assertTrue(self.meter.active(500))
        self._progress.return_value = dict(remaining=95,limit=75)
        self.assertEqual(self.submit(900), "挑战剩 25秒")
        self._progress.return_value = dict(remaining=0,limit=75)
        self.submit(1300)
        self.assertFalse(self.meter.active(1300))

    def test_elapsed_alone_does_not_infer_star_timer(self):
        self._progress.return_value = dict(elapsed=49,limit=75)
        self.assertEqual(self.submit(0), "")
        self.assertEqual(self.submit(400), "")
        self.assertFalse(self.meter.active(400))

    def test_star_timeout_does_not_end_combat(self):
        self._progress.return_value = dict(remaining=1, defeated=1, total=4)
        self.submit(0)
        self.submit(400)
        self._progress.return_value = dict(remaining=0, defeated=2, total=4)
        self.assertEqual(self.submit(800), "击败 2/4 · 挑战剩 0秒")
        self.assertTrue(self.meter.active(800))
        self._progress.return_value = dict(defeated=3, total=4)
        self.submit(1500)
        self.assertTrue(self.meter.active(1500))
        self._progress.return_value = dict(defeated=4, total=4)
        self.submit(1900)
        self.assertFalse(self.meter.active(1900))

    def test_no_reentry_late_or_previous_session_result(self):
        for reset in (False,True):
            with self.subTest(reset=reset):
                self.meter.reset()
                started, release = Event(), Event()
                def wait_for_result(frame):
                    started.set()
                    release.wait(2)
                    return dict(defeated=0,total=4)
                self._progress.side_effect = wait_for_result
                self._progress.reset_mock()
                self.meter.observe(object(), 0)
                self.assertTrue(started.wait(1))
                self.meter.observe(object(), 400)
                self.assertEqual(self._progress.call_count,1)
                if reset:
                    self.meter.reset()
                else:
                    self.meter.observe(None, 2000)
                release.set()
                self.meter._worker.join(2)
                self.assertEqual(self.meter.observe(None,0), "")
                self.assertFalse(self.meter.active(0))
