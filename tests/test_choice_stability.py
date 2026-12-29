from threading import Lock
from unittest.mock import Mock

from PIL import Image, ImageDraw
import pytest

from pojun.games.genshin_theater.battle_detail import _advantages
from pojun.games.genshin_theater.partner_choice import _level_centers, choice_samples, same_choice
from pojun.games.genshin_theater.flight_phase import LandingRecovery
from pojun.games.genshin_theater.live_session import LiveTheaterSession


@pytest.mark.parametrize("mode", ["pending", "ready", "error", "forced", "update", "new_run"])
def test_same_choice_keeps_current_result_only_when_valid(mode):
    frame = Image.new("RGB", (1280, 720))
    session = LiveTheaterSession.__new__(LiveTheaterSession)
    session._lock = Lock()
    session._take_menu_locked = lambda: None
    session._last_screen_type = "partner_choice"
    session._uid = "test"
    session._good_mtime = 1
    session._online = Mock()
    token = (1, "伙伴事件", "facts")
    session._online.key = token
    session._online._scope.return_value = 2 if mode == "new_run" else 1
    session._online.result = None if mode == "pending" else Mock(card_index=None if mode=="error" else 0)
    session._partner_samples = token, 3, choice_samples(frame,3), ("test",1)
    session.diagnostics = Mock()
    session._pending = prior = object()
    if mode == "update":
        session._good_mtime += 1
    class ReadAgain(BaseException):
        pass
    reader = Mock(side_effect=ReadAgain)
    session._read_team_page = reader
    if mode in ("pending","ready"):
        session._menu_screen_worker(frame)
        assert session._pending is prior
        assert not session._screen_ocr_in_flight
        reader.assert_not_called()
    else:
        with pytest.raises(ReadAgain):
            session._menu_screen_worker(frame, force=mode=="forced")
        assert session._partner_samples is None


def test_badges_are_read_from_text():
    assert _advantages("甲角色优势乙攻击优势") == "甲角色优势、乙攻击优势"
    assert _advantages("乙攻击优势、乙攻击优势") == "乙攻击优势"
    assert _advantages("未识别") is None


def test_hover_gutter_does_not_join_cards():
    band = Image.new("RGB", (1920, 16))
    draw = ImageDraw.Draw(band)
    for x in (692,884,1076):
        draw.rectangle((x,0,x+163,15), fill=(237,234,224))
    draw.rectangle((856,0,868,15),fill=(255,230,177))
    assert _level_centers(band) == [1094,1286,1478]


@pytest.mark.parametrize("rect", [(1042,840,1120,894), (1460,953,1482,970),
                                  (942,641,964,667), (1190,346,1370,400)])
def test_choice_reuse_ignores_tick_but_checks_order_level_roster_and_title(rect):
    frame = Image.new("RGB", (2560,1440))
    samples = choice_samples(frame,3)
    draw = ImageDraw.Draw(frame)
    draw.rectangle((1138,776,1174,810),fill="green")
    assert same_choice(samples,frame,3)
    assert not same_choice(samples,frame,2)
    draw.rectangle(rect,fill="white")
    assert not same_choice(samples,frame,3)


def test_landing_delay_only_after_matching_retry():
    gate = LandingRecovery()
    gate.ground("甲",2,1000)
    gate.pressed(1,1060)
    assert not gate.retry(2,3,1800,650)
    assert not gate.guard
    gate.ground("甲",2,2000)
    gate.pressed(1,2060)
    gate.retry(2,1,2800,650)
    gate.ground("甲",2,3000)
    assert gate.pending("甲",2,3400)
    assert not gate.pending("乙",2,3400)
    assert not gate.pending("甲",3,3400)
    assert not gate.pending("甲",2,3430)
    gate.clear()
    assert not gate.pending("甲",2,3400)
