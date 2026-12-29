"""No network. Events hold gateway calls until a chosen screen is active."""
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pojun.games.genshin_theater.online_choice import OnlineChoice, ask_choice, ask_rotation


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.timeouts = []
        self.workers = []
        self.events = []
        self.started = [threading.Event() for _ in range(5)]
        self.release = [threading.Event() for _ in self.started]
        self.answers = [{"pick": 1, "reason": str(i)} for i in range(5)]
        self.analyst = SimpleNamespace(
            base_url="https://gateway.example.org", model="deepseek-test", api_key="dummy",
            provider="custom", _request=self.request, _parse_json_content=json.loads)
        self.session = SimpleNamespace(
            _lock=threading.Lock(), _pending=None, _coach=Mock(), analyst=self.analyst,
            progress=SimpleNamespace(current_act=1))
        self.choices = OnlineChoice(self.session, self)

    def tearDown(self):
        for gate in self.release:
            gate.set()
        self.choices.leave()
        for worker in self.workers:
            if worker is not threading.current_thread():
                worker.join(2)

    def request(self, body, timeout):
        i = len(self.sent)
        self.timeouts.append(timeout)
        self.sent.append(body)
        self.workers.append(threading.current_thread())
        self.started[i].set()
        if not self.release[i].wait(4):
            raise TimeoutError()
        return {"choices": [{"message": {"content": json.dumps(self.answers[i])}}],
                "usage": {"completion_tokens_details": {"reasoning_tokens": 88}}}

    def emit(self, event, **fields):
        self.events.append((event, fields))

    def submit(self, label, force=False, pill=""):
        return self.choices.submit("选卡", {"options": [label]}, [label], pill, {}, force)

    def finish(self, i):
        self.release[i].set()
        thread = self.workers[i]
        thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_measured_time_stops_even_if_automation_has_status(self):
        from pojun.games.genshin_theater.request_time import RequestTime,timed_request
        from pojun.games.genshin_theater.hud_theme import build_genshin_hud_view_model
        from pojun.overlay_v2 import OverlayV2State
        timer=RequestTime()
        state=OverlayV2State(request_timer=timer,automation_status="自动已开 · F8 关",stage_label="在线识图")
        with patch("pojun.games.genshin_theater.request_time.time") as clock:
            clock.monotonic.return_value=7
            def run(*a,**kw):
                clock.monotonic.return_value=9.1
                self.assertIn("2.1秒",build_genshin_hud_view_model(state).status_text)
                clock.monotonic.return_value=11.8
                raise TimeoutError
            with self.assertRaises(TimeoutError):
                timer.run(timed_request,SimpleNamespace(_request=run),{},25)
            clock.monotonic.return_value=21
            state.stage_label="在线错误"
            self.assertIn("在线规划 4.8秒",build_genshin_hud_view_model(state).status_text)

    def test_same_roster_reuses_choice_with_run_context(self):
        self.session.season_db=SimpleNamespace(get_active_season=lambda:SimpleNamespace(
            season_id="test",elements=["Geo"],boss_schedule=[dict(act=3,name="目标")]))
        facts=dict(options=[dict(name="甲",level=80),dict(name="乙",level=90)],available=[dict(name="丙",vigor=1)])
        def submit():
            return self.choices.submit("演出结算",facts,list("甲乙"),"",{},True)
        submit()
        self.assertTrue(self.started[0].wait(2))
        self.finish(0)
        payload=json.loads(self.sent[0]["messages"][1]["content"])
        self.assertEqual(payload["run"]["season_boss_reference"],[dict(act=3,name="目标")])
        self.assertEqual(submit().card_index,0)
        self.assertEqual(len(self.sent),1)
        facts["available"].append(dict(name="丁",vigor=2))
        submit()
        self.assertTrue(self.started[1].wait(2))
        self.finish(1)

    @patch("pojun.games.genshin_theater.offline_hint.suggest",return_value=(0,"提示"))
    def test_offline_is_explicit_only(self,suggest):
        for i,on in enumerate((False,True)):
            self.session.offline_enabled=lambda:on
            self.answers[i]={}
            self.submit("甲",force=True)
            self.assertTrue(self.started[i].wait(2))
            self.finish(i)
            self.assertEqual(self.session._pending.stage_label,"离线参考" if on else "在线错误")
        suggest.assert_called_once()

    def test_new_page_overtakes_slow_page_and_late_reply_does_not_replace(self):
        self.submit("甲")
        self.assertTrue(self.started[0].wait(2))
        self.submit("乙")
        self.assertTrue(self.started[1].wait(2))
        self.finish(1)
        self.assertIn("乙", self.session._pending.summary)
        self.finish(0)
        self.assertIn("乙", self.session._pending.summary)
        self.assertTrue(any(e == "discard" for e, _ in self.events))
        self.assertTrue(any(e == "request" and "queue_ms" in d for e, d in self.events))
        self.assertTrue(any(e == "decision" and d.get("reasoning_count") == 88 for e, d in self.events))

    def test_two_active_only_newest_waits(self):
        for i, label in enumerate("甲乙"):
            self.submit(label)
            self.assertTrue(self.started[i].wait(2))
        self.submit("丙")
        self.submit("丁")
        self.assertEqual(len(self.sent), 2)
        self.release[0].set()
        self.assertTrue(self.started[2].wait(2))
        self.assertIn("丁", self.sent[2]["messages"][1]["content"])
        self.assertTrue(any(e == "queued" for e, _ in self.events))

    def test_reenter_inflight_then_reuse_success_with_fresh_pill(self):
        self.submit("甲")
        self.assertTrue(self.started[0].wait(2))
        self.choices.leave()
        self.submit("甲", pill="第二次")
        self.finish(0)
        self.assertEqual(self.session._pending.boss_counter_tip, "第二次")
        self.choices.leave()
        self.assertIsNone(self.session._pending)
        step = self.submit("甲", pill="第三次")
        self.assertEqual(step.boss_counter_tip, "第三次")
        self.assertEqual(len(self.sent), 1)
        self.choices.leave()
        self.session.progress.current_act = 2
        self.submit("甲")
        self.assertTrue(self.started[1].wait(2))

    def test_force_retries_same_facts_and_supersedes_first(self):
        self.submit("甲")
        self.assertTrue(self.started[0].wait(2))
        self.submit("甲", force=True)
        self.assertTrue(self.started[1].wait(2))
        self.finish(1)
        self.finish(0)
        self.assertTrue(self.session._pending.detail.startswith("1"))

    def test_no_reuse_after_expiry_or_invalid_answer(self):
        self.choices.CACHE_SECONDS = 0
        self.submit("甲")
        self.assertTrue(self.started[0].wait(2))
        self.finish(0)
        self.choices.leave()
        self.choices.CACHE_SECONDS = 30
        self.answers[1] = {"pick": 3}
        self.submit("甲")
        self.assertTrue(self.started[1].wait(2))
        self.finish(1)
        self.assertEqual(self.session._pending.stage_label, "在线错误")
        self.choices.leave()
        self.submit("甲")
        self.assertTrue(self.started[2].wait(2))
        self.choices.leave()
        self.finish(2)
        self.assertIsNone(self.session._pending)

    def test_team_and_rotation_only_from_current_result(self):
        names = list("甲乙丙丁")
        actions = ["甲 E", "乙 Q", "丙 长按E@0.7", "丁 普攻@4.5"]
        self.answers[0] = dict(team=names, keys=actions)
        facts = {"available": {n: {"name": n, "vigor": 1, "level": 80} for n in names},
                 "page": 2, "pages": 4}
        self.choices.submit("配队", facts, names, "", {})
        self.assertTrue(self.started[0].wait(2))
        self.finish(0)
        step, self.session._pending = self.session._pending, None
        self.assertIsNone(self.choices.submit("配队", dict(facts, page=None, pages=None), names, "", {}))
        self.assertIsNone(self.session._pending)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(step.squad, names)
        self.session._coach.set_online_rotation.assert_called_once_with(names, actions)
        self.choices.leave()
        self.assertEqual(self.choices.submit("配队", facts, names, "", {}).squad, names)
        self.assertEqual(self.choices.submit("配队", facts, names, "", {}, True).squad, names)
        self.assertEqual(len(self.sent), 1)
        self.choices.reset_run()
        self.assertFalse(self.choices.cache)
        self.assertIsInstance(self.sent[0]["messages"][1]["content"], str)
        self.assertIn("普攻@最短秒数~最长秒数", self.sent[0]["messages"][0]["content"])
        self.assertEqual(self.sent[0]["thinking"], {"type": "disabled"})
        self.answers[1] = dict(team=list("甲甲乙丙"))
        self.release[1].set()
        with self.assertRaisesRegex(ValueError, "四人队"):
            ask_choice(self.analyst, "配队", facts, team=True)

    def test_detail_draft_survives_transition_and_prefetches_rotation(self):
        names=list("甲乙丙丁")
        self.session._prepare_team_rotation=Mock()
        self.answers[0]=dict(team=names,reason="协作")
        available={n:dict(name=n,vigor=1) for n in names}
        facts=dict(available=available,act=2,star_seconds=75,enemies=["目标"])
        def submit(data):
            return self.choices.submit("配队",data,names,"",dict(battle=data))
        submit(dict(facts,detail="演出详情"))
        self.assertTrue(self.started[0].wait(2))
        self.choices.leave()
        self.finish(0)
        self.assertIsNone(self.session._pending)
        team=dict(facts,available={n:dict(c,level=90) for n,c in available.items()})
        self.assertEqual(submit(team).squad,names)
        self.assertEqual(len(self.sent),1)
        self.assertNotIn("blocks",self.sent[0]["messages"][0]["content"])
        self.session._prepare_team_rotation.assert_called_once_with(names)
        self.assertIsNone(submit(team))
        submit(dict(team,star_seconds=90))
        self.assertTrue(self.started[1].wait(2))

    def test_inflight_preload_and_roster_changes(self):
        names=list("甲乙丙丁")
        self.session._prepare_team_rotation=Mock()
        self.answers[0]=dict(team=names)
        facts=dict(available={n:dict(name=n,vigor=1) for n in names},act=2,enemies=["目标"])
        self.choices.submit("配队",dict(facts,detail="演出详情"),names,"",dict(battle=facts))
        self.assertTrue(self.started[0].wait(2))
        self.choices.submit("配队",facts,names,"新页面",dict(battle=facts))
        self.finish(0)
        self.assertEqual(len(self.sent),1)
        self.assertEqual(self.session._pending.boss_counter_tip,"新页面")
        self.assertEqual(self.session._pending.squad,names)
        from pojun.games.genshin_theater.online_choice import _same_battle
        for delta in (dict(act=4),dict(enemies=["别的"]),dict(available={}),
                      dict(available={**facts["available"],"甲":{"vigor":0}})):
            self.assertFalse(_same_battle(facts,dict(facts,**delta)))

    def test_reserve_is_explicit_and_never_becomes_a_key(self):
        from pojun.games.genshin_theater.online_choice import _valid_rotation
        from pojun.games.genshin_theater.combat_coach import CombatCoach
        names = list("甲乙丙丁")
        keys = ["甲 E", "乙 Q", "丙 待命", "丁 待命"]
        self.assertTrue(_valid_rotation(names, keys))
        coach = CombatCoach(online_only=True)
        self.assertTrue(coach.set_online_rotation(names, keys))
        self.assertEqual(coach.preview(names),"1 E → 2 Q")
        for bad in (keys+["丁 E"], keys+["丁 待命"], keys[:-1], [n+" 待命" for n in names]):
            self.assertFalse(_valid_rotation(names,bad))

    def test_send_enemy_facts_and_actual_failed_sequence(self):
        from pojun.games.genshin_theater.online_choice import _feedback_facts
        facts = dict(enemies=["魔像禁卫","未知"], missed_challenge=dict(previous="1 E → 2 E",feedback={"slot_changes":20}))
        data = _feedback_facts(facts)
        self.assertEqual(set(data["enemy_mechanics"]),{"魔像禁卫"})
        self.assertEqual(data["missed_challenge"]["failed_rotation_by_slot"],"1 E → 2 E")
        self.assertEqual(data["combat_feedback"]["slot_changes"],20)
        self.assertIn("previous",facts["missed_challenge"])

    def test_skill_only_and_optional_attack_contract(self):
        from pojun.games.genshin_theater.online_choice import _valid_rotation
        names = list("甲乙丙丁")
        base = ["甲 E","乙 Q","丙 E","丁 Q"]
        self.assertTrue(_valid_rotation(names,base))
        self.assertTrue(_valid_rotation(names,base+["丁 普攻@0.3~2","丁 E"]))
        for tail in ("普攻@3~2","普攻@0.1~3","普攻@1~11","长按E@1~2","重击@1~2"):
            self.assertFalse(_valid_rotation(names,base+["丁 "+tail]))
        self.assertFalse(_valid_rotation(names,base+["丁 普攻@1~3","丁 重击@1"]))
        self.assertFalse(_valid_rotation(names,[n+" 普攻@1" for n in names]))

    def test_grouped_rotation_keeps_order_once_per_actor(self):
        from pojun.games.genshin_theater.online_choice import _rotation_keys
        names = list("甲乙丙丁")
        groups = [["丁","E","Q"],["丙","E"],["甲","Q"],["乙","普攻@0.4~2","E"]]
        self.answers[0] = {"blocks":groups}
        self.release[0].set()
        self.assertEqual(ask_rotation(self.analyst,names,{}),
                         ["丁 E","丁 Q","丙 E","甲 Q","乙 普攻@0.4~2","乙 E"])
        self.assertFalse(_rotation_keys({"keys":["丁 E","甲 Q","丁 Q","丙 Q","乙 E"]},names))
        for bad in ([],groups*2,groups[1:]+[groups[1]],groups[1:]+[["戊","E"]],
                    groups[1:]+[["丁"]],groups[1:]+[["丁",[]]]):
            self.assertFalse(_rotation_keys({"blocks":bad,"keys":["甲 E"]},names))
        valid = groups+[["丙","Q"],["丁","重击@2"]]
        self.assertEqual(_rotation_keys({"blocks":valid},names)[-2:],["丙 Q","丁 重击@2"])
        for invalid in (groups+[["乙","Q"]],groups+[["甲","待命"]],valid+[["甲","E"]]):
            self.assertFalse(_rotation_keys({"blocks":invalid},names))

    def test_actual_team_rotation_only(self):
        names = list("甲乙丙丁")
        actions = ["甲 EQ", "乙 Q", "丙 长按E@0.2", "丁 普攻@10", "丁 重击@1.2"]
        self.answers[0] = {"keys": actions}
        self.release[0].set()
        self.assertEqual(ask_rotation(self.analyst, names, {"act": 3}), actions)
        sent = json.loads(self.sent[0]["messages"][1]["content"])
        self.assertEqual(sent["team"], names)
        self.assertEqual(sent["context"]["act"], 3)
        with self.assertRaises(ValueError):
            ask_rotation(self.analyst, names[1:], {})
        with self.assertRaises(ValueError):
            ask_rotation(self.analyst, names, {"uid": "player"})
        self.assertEqual(len(self.sent), 1)

    def test_reject_skill_seconds_and_joined_names_with_actionable_error(self):
        for i, (invalid, reason) in enumerate((("丁E@15", "空格"), ("丁 Q@12", "点按"))):
            self.answers[i] = {"keys":["甲 E","乙 Q","丙 E",invalid]}
            self.release[i].set()
            with self.assertRaisesRegex(ValueError, reason):
                ask_rotation(self.analyst, list("甲乙丙丁"), {"star_seconds":85})
            payload = json.loads(self.sent[i]["messages"][1]["content"])
            self.assertEqual(payload["context"]["star_seconds"],85)
            self.assertEqual(len(payload["output"]["blocks"]),4)

    def test_rotation_rejects_fifth_character_incomplete_or_untimed(self):
        for i, tail in enumerate(("戊 E", "丁 重击", "丁 普攻@10.1", "丁 长按E@0.1", "甲 E")):
            self.answers[i] = dict(keys=["甲 E", "乙 E", "丙 重击@1.2", tail])
            self.release[i].set()
            with self.assertRaisesRegex(ValueError, "模型"):
                ask_rotation(self.analyst, list("甲乙丙丁"), {})

    def test_invalid_rotation_preserves_team(self):
        names = list("甲乙丙丁")
        self.answers[0] = dict(team=names, keys=["丁 普攻"])
        self.release[0].set()
        self.assertEqual(ask_choice(self.analyst, "配队", {"available": dict.fromkeys(names)}, team=True),
                         (names, "", []))

    @patch("pojun.games.genshin_theater.online_choice._review_rotation")
    def test_feedback_hints_do_not_retry(self, review):
        review.return_value = {"hints": ["冷却信息"]}
        names = list("甲乙丙丁")
        keys = [n + " E" for n in names]
        self.answers[0] = {"keys": keys}
        self.release[0].set()
        context = {"combat_feedback": {"interrupted": 2}}
        self.assertEqual(ask_rotation(self.analyst, names, context), keys)
        review.assert_called_once_with(names, keys)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(json.loads(self.sent[0]["messages"][1]["content"])["context"], context)

    @patch("pojun.games.genshin_theater.online_choice._review_rotation")
    def test_preview_before_one_bounded_repair_and_cache(self, review):
        report = {"risks": ["丁缺少触发动作"], "hints": ["注意生效窗口"]}
        review.side_effect = [report, {}]
        names = list("甲乙丙丁")
        keys = [n + " E" for n in names]
        revised = keys + ["丁 普攻@0.5"]
        facts = {"available": dict.fromkeys(names), "combat_feedback": {"missed": 1}}
        self.answers[0] = {"team": names, "keys": keys}
        self.answers[1] = {"keys": revised}
        self.release[0].set()
        self.choices.submit("配队", facts, names, "", {})
        self.assertTrue(self.started[1].wait(2))
        self.assertEqual(self.session._pending.squad, names)
        self.assertIn("复核", self.session._pending.summary)
        self.session._coach.set_online_rotation.assert_not_called()
        self.assertLessEqual(self.timeouts[1], 8)
        payload = json.loads(self.sent[1]["messages"][1]["content"])
        self.assertEqual(payload["risks"], report["risks"])
        self.assertEqual(payload["previous"], keys)
        self.assertEqual(payload["context"]["combat_feedback"], facts["combat_feedback"])
        self.finish(1)
        self.session._coach.set_online_rotation.assert_called_once_with(names, revised)
        self.choices.leave()
        self.assertEqual(self.choices.submit("配队", facts, names, "", {}).squad, names)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(review.call_count, 2)

    @patch("pojun.games.genshin_theater.online_choice._review_rotation")
    def test_no_retry_loop_or_bad_revision(self, review):
        review.return_value = {"risks": ["动作冲突"]}
        names = list("甲乙丙丁")
        for i in range(4):
            self.answers[i] = {"team": names, "keys": [n + " E" for n in names]}
            self.release[i].set()
        with self.assertRaisesRegex(ValueError, "动作冲突"):
            ask_rotation(self.analyst, names, {})
        self.assertEqual(len(self.sent), 2)
        self.answers[3]["team"] = list("甲乙丙戊")
        self.assertEqual(ask_choice(self.analyst, "配队", {"available": dict.fromkeys(names)}, team=True),
                         (names, "", []))
        self.assertEqual(len(self.sent), 4)

    @patch("pojun.games.genshin_theater.online_choice._review_rotation")
    def test_leaving_during_review_never_changes_active_coach(self, review):
        review.side_effect = [{"risks": ["核对触发"]}, {}]
        names = list("甲乙丙丁")
        keys = [n + " E" for n in names]
        self.answers[0] = {"team": names, "keys": keys}
        self.answers[1] = {"keys": keys + ["丁 Q"]}
        self.release[0].set()
        self.choices.submit("配队", {"available": dict.fromkeys(names)}, names, "", {})
        self.assertTrue(self.started[1].wait(2))
        self.choices.leave()
        self.finish(1)
        self.session._coach.set_online_rotation.assert_not_called()
        self.assertIsNone(self.session._pending)
        self.assertFalse(self.choices.cache)
