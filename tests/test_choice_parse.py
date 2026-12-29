"""Synthetic JSON replies only; no model or network calls."""
from unittest.mock import patch

import pytest

from pojun.games.genshin_theater.online_choice import ask_choice


def parse(reply, options=None, metrics=None):
    if options is None:
        options = [{"name": name, "level": 90} for name in "甲乙丙"]
    with patch("pojun.games.genshin_theater.online_choice._ask_json", return_value=reply) as request:
        answer = ask_choice(None, "伙伴招募", {"options": options}, metrics=metrics)
        request.assert_called_once()
        assert '{"pick":1,' in request.call_args.args[1]
        return answer


@pytest.mark.parametrize("reply", [
    {"pick": 2}, {"pick": "2"}, {"pick": " 乙 "}, {"pick": {"name": "乙"}},
    {"pick": {"index": 2, "name": "乙"}}, {"choice": "乙"}, {"name": "乙"},
    {"character": "乙"}, {"pick": "第 2 张"}, {"pick": 2, "name": "乙"},
])
def test_unique_second_option(reply):
    assert parse(dict(reply, reason="理由")) == (1, "理由")


@pytest.mark.parametrize("reply", [
    {"pick": True}, {"pick": 2.0}, {"pick": 0}, {"pick": "4"}, {"pick": -1},
    {"pick": None}, {"pick": [1, 2]}, {"pick": "甲或乙"}, {"pick": "甲 Lv.90"},
    {"pick": {"index": 1, "name": "乙"}}, {"pick": {"name": "乙", "choice": []}},
    {"pick": 1, "choice": "乙"}, {"pick": "乙", "index": 0}, {"index": "乙"},
    {"name": 2}, {"pick": {}}, {"reason": "推荐第 2 张"}, {},
])
def test_invalid_or_conflicting_values(reply):
    with pytest.raises(ValueError, match="唯一有效"):
        parse(reply)


def test_repeated_names_require_explicit_number():
    cards = ["战斗", "战斗", "增益"]
    assert parse({"pick": 1}, cards) == (0, "")
    assert parse({"pick": "增益"}, cards) == (2, "")
    with pytest.raises(ValueError):
        parse({"pick": "战斗"}, cards)


def test_metrics_exclude_invalid_value():
    metrics = {}
    with pytest.raises(ValueError) as err:
        parse({"pick": "private-value"}, metrics=metrics)
    assert metrics == {"pick_type": "str"}
    assert "private-value" not in str(err.value)
