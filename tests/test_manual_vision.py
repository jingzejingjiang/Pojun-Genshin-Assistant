"""Manual screenshots must be opt-in, masked, and secondary to validated text."""
import base64
import io
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

import pytest
from PIL import Image

from pojun.games.genshin_theater import manual_vision as mv
from pojun.games.genshin_theater.live_session import LiveStep


@pytest.fixture
def setup(monkeypatch):
    jobs = []

    def queue(*, target, args, **kwargs):
        return SimpleNamespace(start=lambda: jobs.append(lambda: target(*args)))

    monkeypatch.setattr(mv, "threading", SimpleNamespace(
        Thread=queue, Lock=threading.Lock, Event=threading.Event))
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(mv, "time", SimpleNamespace(monotonic=lambda: clock.now))
    reply = dict(options=["甲", "乙"], pick=2, tip="选乙", scene="选卡", reason="补足队伍")
    model = SimpleNamespace(
        provider="custom", base_url="https://example.invalid/v1", model="test", api_key="mock",
        _request=Mock(return_value={"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps(reply)}}]}), _parse_json_content=json.loads)
    return mv.ManualVision(model, Mock()), Image.new("RGB", (80, 45), "white"), jobs, clock


def test_online_image_keeps_matching_card_portraits_even_after_text_error(setup):
    from pojun.games.genshin_theater.runtime_engine import live_step_to_overlay_state
    reader, frame, jobs, _ = setup
    assert reader.request() and reader.begin(frame, 0)
    partner = dict(cards=[dict(name="甲",level=80),dict(name="乙",level=90)])
    waiting = LiveStep(False,"planning","规划中",stage_label="在线识图",partner=partner)
    reader.resolve(frame,100,waiting)
    jobs.pop()()
    answer = reader.resolve(frame,1500,None)
    assert answer.card_index==1 and answer.partner==partner
    state=live_step_to_overlay_state(answer)
    assert state.portraits==( ("甲","甲 Lv.80",False), ("乙","乙 Lv.90",True) )
    waiting.stage_label="在线错误"
    assert reader.resolve(frame,2000,waiting).card_index==1
    partner["cards"].reverse()
    assert reader.resolve(frame,2100,waiting).card_index is None


def primary():
    return LiveStep(False, "planning", "建议第 1 张", detail="文字依据",
                    stage_label="伙伴招募", source="在线规划", card_index=0,
                    partner={"options": ["甲", "乙"]}, boss_counter_tip="花足够")


def test_team_screenshot_cannot_suggest_missing_character(setup):
    reader, frame, jobs, _ = setup
    assert reader.request() and reader.begin(frame, 0)
    reading = LiveStep(False, "planning", "读图", stage_label="在线识图", source="在线规划",
                       partner={"battle":{"act":1}, "roster":[{"name":n,"vigor":1} for n in "甲丙丁戊"]})
    reader.resolve(frame, 100, reading)
    jobs.pop()()
    answer = reader.resolve(frame, 1300, None)
    assert "未通过" in answer.summary and "乙" not in answer.summary
    reading.squad = list("甲丙丁戊")
    reading.stage_label = "配队"
    assert reader.resolve(frame, 1500, reading) is reading


def test_only_one_explicit_request_sends_one_redacted_frame(setup):
    reader, _, jobs, clock = setup
    frame = Image.new("RGB", (1920, 1080), "white")
    local = primary()
    for now in range(20):
        assert not reader.begin(frame, now)
        assert reader.resolve(frame, now, local) is local
    assert not jobs and not reader.analyst._request.called
    assert reader.request()
    clock.now += 1
    assert not reader.request()  # queued
    assert reader.begin(frame, 1000) and not reader.begin(frame, 1010)
    assert reader.log.emit.call_args.args[0] == "manual_start"
    clock.now += 1
    assert not reader.request()  # in flight
    assert len(jobs) == 1
    jobs.pop()()
    assert not reader.request()  # completed, unconsumed
    reader.analyst._request.assert_called_once()
    body = reader.analyst._request.call_args.args[0]
    assert len(body["messages"]) == 1
    content = body["messages"][0]["content"]
    assert [part["type"] for part in content] == ["text", "image_url"]
    prefix, encoded = content[1]["image_url"]["url"].split(",", 1)
    assert prefix == "data:image/jpeg;base64"
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as jpg:
        assert jpg.size == (1600, 900)
        assert max(jpg.getpixel((1510, 846))) < 6
        assert max(jpg.getpixel((30, 750))) < 6
        assert min(jpg.getpixel((800, 450))) > 245
    assert frame.getpixel((1850, 1060)) == (255, 255, 255)
    assert reader.resolve(frame, 1100, None) is None
    assert reader.resolve(frame, 2250, None).stage_label == "截图识别"
    assert reader.request()


@pytest.mark.parametrize("order", ["text_first", "image_first", "same"])
def test_text_wins_conflict_without_losing_screenshot(setup, order):
    reader, frame, jobs, _ = setup
    local = primary()
    assert reader.request() and reader.begin(frame, 0)
    if order == "text_first":
        assert reader.resolve(frame, 30, local) is local
    jobs.pop()()
    if order == "image_first":
        shown = reader.resolve(frame, 1300, None)
        assert shown.summary == "建议第 2 张 · 乙" and shown.card_index is None
        assert shown.detail == "补足队伍"
    step = reader.resolve(frame, 1600, None if order == "text_first" else local)
    assert step.card_index == 0 and step.summary == local.summary
    assert step.partner == local.partner and step.boss_counter_tip == local.boss_counter_tip
    assert "文字依据" in step.detail and "以文字推荐为准" in step.detail
    assert "截图参考 · 建议第 2 张 · 乙" in step.detail
    assert local.detail == "文字依据"
    assert reader.resolve(frame, 1700, None) is None
    assert reader.resolve(frame, 1750, step).detail.count("截图参考") == 1
    for stage in ("在线错误", "在线识图", "待命", "配队", "伙伴招募"):
        weak = LiveStep(False, "planning", "等候", source="在线规划", stage_label=stage)
        assert reader.resolve(frame, 1800, weak) is None


@pytest.mark.parametrize("exception, reason", [
    (HTTPError("url", 401, "private", {}, None), "HTTP 401"),
    (URLError(TimeoutError("private")), "识图超时"),
    (URLError("private"), "无法连接"),
    (ValueError("private"), "无法解析"),
])
def test_sanitized_errors_and_successful_party(setup, exception, reason):
    reader, frame, jobs, _ = setup
    reader.analyst._request.side_effect = exception
    assert reader.request() and reader.begin(frame, 0)
    jobs.pop()()
    step = reader.resolve(frame, 1300, None)
    assert step.stage_label == "在线错误" and reason in step.detail
    assert "private" not in str(reader.log.emit.call_args_list) + step.detail
    squad = ["甲", "乙", "丙", "丁"]
    party = LiveStep(False, "planning", "建议阵容", source="在线规划", squad=squad, stage_label="配队")
    step = reader.resolve(frame, 1800, party)
    assert step.squad == squad and step.summary == "建议阵容"
    assert "截图识别失败" in step.detail


@pytest.mark.parametrize("ready", [False, True])
@pytest.mark.parametrize("change", ["page", "expiry"])
def test_page_change_and_expiry_invalidate_even_after_return(setup, ready, change):
    reader, frame, jobs, _ = setup
    assert reader.request() and reader.begin(frame, 0)
    if ready:
        jobs.pop()()
    new_page = frame if change == "expiry" else Image.new("RGB", frame.size, "black")
    now = 31_000 if change == "expiry" else 1300
    local = primary()
    assert reader.resolve(new_page, now, local) is local
    if not ready:
        jobs.pop()()
        reader.analyst._request.assert_not_called()
    assert reader.resolve(frame, now + 10, None) is None
    assert reader.result is None
    assert reader.log.emit.call_args.args[0] == "manual_discard"


def test_screen_changed_while_gateway_was_processing(setup):
    reader, frame, jobs, clock = setup

    def page_change(*args, **kwargs):
        reader.resolve(Image.new("RGB", frame.size, "black"), 1300, None)
        return reader.analyst._request.return_value

    reader.analyst._request.side_effect = page_change
    assert reader.request() and reader.begin(frame, 0)
    jobs.pop()()
    assert reader.resolve(frame, 1600, None) is None and reader.result is None
    clock.now += 2
    assert reader.request()


def test_thread_failure_can_be_retried_and_does_not_lose_primary(setup, monkeypatch):
    reader, frame, jobs, clock = setup
    monkeypatch.setattr(mv.threading, "Thread", Mock(side_effect=RuntimeError("private")))
    assert reader.request() and reader.begin(frame, 0)
    step = reader.resolve(frame, 20, primary())
    assert step.card_index == 0 and "线程未能启动" in step.detail
    assert "private" not in str(reader.log.emit.call_args_list)
    assert not reader.request()  # rapid double-click even after immediate failure
    clock.now += 1
    assert reader.request() and not jobs


def test_click_expires_if_no_valid_frame_and_no_key_never_sends(setup):
    reader, frame, jobs, clock = setup
    assert reader.request()
    clock.now += 4
    assert not reader.begin(frame, 4000)
    assert not jobs
    reader.analyst.api_key = ""
    assert reader.request() and reader.begin(frame, 4200)
    jobs.pop()()
    assert not reader.analyst._request.called
    assert "请配置" in reader.resolve(frame, 5500, None).detail


@pytest.mark.parametrize("bad_pick", [0, 3, True, "2", None])
def test_weak_text_falls_back_to_image_without_invalid_index(setup, bad_pick):
    reader, frame, jobs, _ = setup
    data = {"pick": bad_pick, "options": ["甲", "乙"], "tip": "请查看右下角 123456789"}
    reader.analyst._request.return_value["choices"][0]["message"]["content"] = json.dumps(data)
    assert reader.request() and reader.begin(frame, 0)
    weak = LiveStep(False, "planning", "文字错误", source="error", stage_label="在线错误")
    assert reader.resolve(frame, 100, weak).stage_label == "在线识图"
    jobs.pop()()
    shown = reader.resolve(frame, 1400, None)
    assert shown.summary == "请查看右下角" and shown.card_index is None
    assert "123456789" not in str(reader.log.emit.call_args_list)
