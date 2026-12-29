import json
import threading
from types import SimpleNamespace

from pojun.games.genshin_theater import online_choice as online
from pojun.games.genshin_theater.request_time import RequestTime
from pojun.games.genshin_theater.live_session import LiveTheaterSession


class Stream:
    model = "fast"
    provider = "custom"
    api_key = "example"
    base_url = "https://example.invalid/v1"
    _parse_json_content = staticmethod(json.loads)

    def _stream_request(self, body, *, timeout, on_content):
        self.body = body
        assert timeout <= 12
        guide = '{"guide":["起手","输出","应变"]'
        on_content(guide[:13])
        on_content(guide)
        complete = guide + ',"blocks":[["甲","E"],["乙","E"],["丙","Q"],["丁","重击@3.2"]]}'
        on_content(complete)
        return {"choices":[{"message":{"content":complete},"finish_reason":"stop"}]}


def test_preview_is_display_only():
    timer = RequestTime()
    previews = []
    timer.on_content = lambda text: previews.append(online.partial_guide(text))
    analyst = Stream()
    keys = timer.run(online.ask_rotation, analyst, list("甲乙丙丁"), {"act":3})
    assert not previews[0] and previews[1] == ("起手","输出","应变")
    assert list(keys)==["甲 E","乙 E","丙 Q","丁 重击@3.2"]
    assert analyst.body["stream"] and len(analyst.body["messages"])==1
    assert timer.text().endswith("秒")
    assert not online.partial_guide('{"guide":["https://example.com"]}')
    assert not online.partial_guide('{"guide":["a",42]}')


def test_retry_only_for_selected_party_without_current_rotation():
    s = SimpleNamespace(_selected=tuple("甲乙丙丁"), _selected_confirmed=True,
                        _last_screen_type="battle_team", _retry_hand=threading.Event(),
                        _coach=SimpleNamespace(has_rotation=lambda _: False))
    assert LiveTheaterSession.retry_hand(s) and s._retry_hand.is_set()
    s._selected_confirmed = False
    assert not LiveTheaterSession.retry_hand(s)
    s._selected_confirmed = True
    s._coach.has_rotation = lambda _: True
    assert not LiveTheaterSession.retry_hand(s)


def test_incomplete_stream_groups_get_one_bounded_repair():
    class Incomplete(Stream):
        calls = 0
        def _stream_request(self, body, *, timeout, on_content):
            self.calls += 1
            if self.calls == 1:
                return {"choices":[{"message":{"content":'{"blocks":[["甲","E"]]}'}}]}
            assert timeout == 6 and "上次分组无效" in body["messages"][0]["content"]
            return super()._stream_request(body,timeout=timeout,on_content=on_content)
    analyst = Incomplete()
    assert len(online.ask_rotation(analyst,list("甲乙丙丁"),{}))==4
    assert analyst.calls==2


def test_live_setting_changes_only_future_requests(tmp_path):
    from pojun.games.genshin_theater.deepseek_analyst import DeepSeekTheaterAnalyst
    from pojun.overlay_settings import settings_path, write_settings
    from unittest.mock import Mock
    path = tmp_path / "test.json"
    a = DeepSeekTheaterAnalyst(base_url=Stream.base_url,provider="custom",model="fast",
                               api_key="example",config_path=path)
    def reply(text):
        return {"choices":[{"message":{"content":text},"finish_reason":"stop"}]}
    a._stream_request = Mock(return_value=reply('{"pick":2,"reason":"ok"}'))
    a._request = Mock(return_value=reply('{"pick":1,"reason":"ok"}'))
    data = {"options":["甲","乙"]}
    assert online.ask_choice(a,"伙伴",data)[0]==1
    assert len(a._stream_request.call_args.args[0]["messages"])==1
    write_settings(settings_path(path),{"fast_requests":False})
    assert online.ask_choice(a,"伙伴",data)[0]==0
    assert len(a._request.call_args.args[0]["messages"])==2
    write_settings(settings_path(path),{"fast_requests":True})
    a._stream_request.return_value=reply('{"team":["甲","乙","丙","丁"]}')
    assert online.ask_team(a,{"available":dict.fromkeys("甲乙丙丁",{})})[0]==list("甲乙丙丁")
    assert a._request.call_count==1 and a._stream_request.call_count==2


def test_gateway_rejecting_stream_uses_single_message_json_for_session():
    from urllib.error import HTTPError
    from unittest.mock import Mock
    a = Stream()
    a._stream_request = Mock(side_effect=HTTPError(a.base_url,415,"rejected",{},None))
    a._request = Mock(return_value={"choices":[{"message":{"content":'{"pick":1}'}}]})
    for _ in range(2):
        assert online.ask_choice(a,"选卡",{"options":["a","b"]})[0]==0
    assert a._stream_request.call_count==1 and a._request.call_count==2
    assert not a._request.call_args.args[0]["stream"]
