from PIL import Image, ImageDraw
import pytest

from pojun.games.genshin_theater.battle_team import opponent_offset
from pojun.games.genshin_theater.party_reader import PartyReader


@pytest.mark.parametrize("width", [1280,1920,2560])
@pytest.mark.parametrize("dy", [0,44,82])
def test_follow_opponent_info_icon(width,dy):
    image = Image.new("RGB", (2560,1440), "#282830")
    assert opponent_offset(image) is None
    ImageDraw.Draw(image).ellipse((2284,724+dy,2335,775+dy), fill="#ebe6de")
    assert abs(opponent_offset(image.resize((width,width*9//16))) - dy) <= 2


def test_complete_live_party_can_confirm_history_but_change_needs_two_frames():
    reader = PartyReader(None,None)
    names = list("甲乙丙丁")
    reader.remember(names)
    seen = dict(enumerate(names,1))
    reader._merge(reader._state, seen, {})
    assert reader.visible_party == seen
    changed = {**seen, 4:"戊"}
    reader._merge(reader._state, changed, {})
    assert not reader.visible_party
    reader._merge(reader._state, changed, {})
    assert reader.visible_party == changed
