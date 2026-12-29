"""Menu scheduling without a running overlay, user account, or online requests."""
import threading
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from PIL import Image

from pojun.games.genshin_theater import live_session as live


def screen(level):
    return Image.new("RGB", (960, 540), (level,) * 3)


class MenuScheduleTests(unittest.TestCase):
    def setUp(self):
        s = self.session = live.LiveTheaterSession.__new__(live.LiveTheaterSession)
        s._lock = threading.Lock()
        s._queued_menu = s._previous_probe = s._grid_sig = None
        s._last_screen_ocr_ms = s._last_grid_check = -1e9
        s._screen_ocr_in_flight = s._in_flight = False
        s._last_screen_type = ""
        s._menu_misses = 0
        s._event_tiles = {}
        self.started = []
        s._start_menu_read = self.started.append
        self.probe = s._maybe_detect_menu_screen
        self.dark, self.mid, self.light = map(screen, (10, 100, 220))

    def run_unknown(self, previous="unknown"):
        s = self.session
        s._uid = ""
        s._online = s.diagnostics = s._log_live = s._track_selected = Mock()
        s._scene_gate = live.SceneGate(debounce_frames=2)
        s._scene_gate.current_state = previous
        s.ocr = Mock(_custom_fn=None)
        s._read_crop_safe = Mock(return_value="")
        with ExitStack() as stack:
            for module, fn in (("battle_team", "read_battle_team"),
                               ("battle_detail", "read_battle_detail"),
                               ("settlement", "read_settlement")):
                stack.enter_context(patch(f"{live.__package__}.{module}.{fn}", return_value=None))
            for fn in ("read_partner_choice", "read_partner_detail", "scan_confirmation",
                       "read_event_screen", "_recognize"):
                stack.enter_context(patch.object(live, fn, return_value={}))
            s._menu_screen_worker(self.started[-1].frame)
        s._read_crop_safe.assert_not_called()

    def test_newest_frame_runs_after_busy_read_without_forcing_online(self):
        self.probe(self.dark, 0)
        self.probe(self.mid, 120)
        self.probe(self.light, 240)
        self.assertEqual(len(self.started), 1)
        self.run_unknown()
        self.assertEqual(len(self.started), 2)
        self.assertEqual(self.started[-1].at_ms, 240)
        self.assertFalse(self.started[-1].force)
        self.assertIsNone(self.session._queued_menu)
        self.assertTrue(self.session._screen_ocr_in_flight)

    def test_transient_animation_drops_on_return(self):
        self.probe(self.dark, 0)
        self.probe(self.mid, 120)
        self.probe(self.dark, 240)
        self.run_unknown()
        self.assertEqual(len(self.started), 1)
        self.assertFalse(self.session._screen_ocr_in_flight)

    def test_manual_request_bypasses_probe_interval_and_remains_forced(self):
        self.probe(self.dark, 0)
        self.probe(self.dark, 1, force=True)
        self.probe(self.mid, 130)
        self.run_unknown()
        self.assertEqual(len(self.started), 2)
        self.assertTrue(self.started[-1].force)

    def test_unknown_backoff_and_fast_switch(self):
        self.probe(self.dark, 0)
        self.run_unknown()
        self.assertEqual(self.session._last_screen_type, "idle")
        self.probe(self.dark, 300)
        self.assertEqual(len(self.started), 1)
        self.probe(self.dark, 480)
        self.run_unknown()
        self.probe(self.dark, 1320)
        self.assertEqual(len(self.started), 2)
        self.probe(self.mid, 1440)
        self.probe(self.mid, 1560)
        self.assertEqual(len(self.started), 3)

    def test_animation_cannot_pin_unknown_ocr(self):
        self.probe(self.dark, 0)
        self.session._screen_ocr_in_flight = False
        self.session._menu_misses = 3
        for i in range(1, 9):
            self.probe(self.light if i % 2 else self.mid, i * 120)
        self.assertEqual(len(self.started), 1)
        self.probe(self.light, 1080)
        self.assertEqual(len(self.started), 2)

    def test_debounce_requests_second_observation_without_waiting_for_static_timeout(self):
        self.probe(self.dark, 0)
        self.run_unknown(previous="theater_home")
        self.probe(self.dark, 120)
        self.assertEqual(len(self.started), 2)
        self.assertFalse(self.started[-1].force)

    def test_repeated_unknown_backoff_has_a_deadline(self):
        self.probe(self.dark, 0)
        self.session._screen_ocr_in_flight = False
        self.session._menu_misses = 4
        self.probe(self.dark, 4800)
        self.assertEqual(len(self.started), 1)
        self.probe(self.dark, 5040)
        self.assertEqual(len(self.started), 2)

    def test_static_confirmation_and_recruitment_border(self):
        self.probe(self.dark, 0)
        self.session._screen_ocr_in_flight = False
        self.session._last_screen_type = "partner_choice"
        self.dark.paste("white", (0, 0, 120, 540))
        self.probe(self.dark, 120)
        self.assertEqual(len(self.started), 1)
        self.session._last_screen_ocr_ms = -1e9
        self.probe(self.dark, 240)
        self.assertEqual(len(self.started), 2)

    def test_analysis_dispatches_queued_frame(self):
        s = self.session
        s._in_flight = True
        s._read_cards = Mock(return_value=([], "test"))
        s._run_analysis = Mock(return_value=None)
        self.probe(self.mid, 0)
        self.assertEqual(len(self.started), 0)
        s._analysis_worker(self.dark)
        self.assertEqual(len(self.started), 1)
        self.assertFalse(self.started[0].force)
