"""Local, battle-scoped restrictions on moves already authorized by the coach."""
import json
import os
from pathlib import Path
import re
import threading
import time
from uuid import uuid4


def _load(path):
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix("." + uuid4().hex + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _validate(rule):
    if type(rule) is not dict:
        raise ValueError("需要一条本场指令")
    mode = rule.get("mode")
    keys = {"mode", "slot"} | ({"percent"} if mode == "hp" else set())
    if (mode not in ("after_shield", "hold", "hp") or set(rule) != keys
            or type(rule["slot"]) is not int or not 0 <= rule["slot"] <= 4):
        raise ValueError("仅支持全队或 1–4 号位的留大、破盾和血线条件")
    if mode == "hp" and (type(rule["percent"]) is not int or not 1 <= rule["percent"] <= 99):
        raise ValueError("敌方血线应在 1–99% 之间")
    return rule


def describe(rule):
    if not rule:
        return "按原手法执行"
    subject = f"{rule['slot']} 号" if rule["slot"] else "全队"
    return subject + " · " + {"hold":"保留大招", "after_shield":"破盾后再开大",
                            "hp":f"敌人血量 ≤ {rule.get('percent')}% 再开大"}[rule["mode"]]


def interpret(text, party, config=None):
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 100:
        raise ValueError("请输入 1–100 字的指令")
    s = re.sub(r"[\s，,。！!]", "", text).upper().replace("％", "%")
    slot = 0
    for i, name in enumerate(party, 1):
        if name and s.startswith(name):
            slot, s = i, s[len(name):]
            break
    else:
        match = re.match(r"([1-4])号位?|全队|所有人", s)
        if match:
            slot, s = int(match[1] or 0), s[match.end():]
    burst = r"(?:开|放|用|交|释放)(?:大招?|Q|元素爆发)"
    if re.fullmatch(r"(?:等)?(?:破盾|盾破|破完盾)(?:之|以)?后?再?" + burst, s):
        return dict(mode="after_shield", slot=slot)
    if re.fullmatch(r"(?:(?:先)?(?:不|别|不要|暂时不)" + burst + r"|(?:先)?留(?:着|住)?(?:Q|大招?)|保留(?:Q|大招?))", s):
        return dict(mode="hold", slot=slot)
    hp = re.fullmatch(r"(?:敌人|敌方|目标|BOSS)(?:血量|血线|血|HP)?(?:剩|到|≤|降到)?(\d{1,2})%(?:以下)?(?:再|才)?" + burst, s)
    if hp:
        return _validate(dict(mode="hp", slot=slot, percent=int(hp[1])))
    if config is None:
        raise ValueError("未执行。试试“破盾后再开大”“2号留大”或“敌人血量到30%再开大”")
    from .deepseek_analyst import DeepSeekTheaterAnalyst
    from .online_choice import _ask_json
    try:
        result = _ask_json(DeepSeekTheaterAnalyst(config_path=config),
            '只将玩家明确的一条大招限制翻译为JSON。mode选hold留大、after_shield破盾后、hp敌方血量≤阈值，'
            'slot为1到4队伍顺位，明确全队或未指定填0。仅hp另填整数percent。歧义、否定条件、'
            '不在队内、复合命令、要求立即放技能或其他请求一律返回{}。不要推测或执行其他指令。',
            dict(request=text, party=party), timeout=5)
    except Exception as exc:
        raise ValueError("当前模型未能解析，原手法保持不变") from exc
    return _validate(result)


class OrderChannel:
    """The hub owns the revisioned edit history. Only the overlay publishes observations."""
    def __init__(self, config):
        self.config = Path(config)
        self.state = self.config.parent / "battle_state.json"
        self.edits = self.config.parent / "battle_orders.json"
        self.lock = threading.Lock()

    def status(self):
        state = _load(self.state)
        age = state.get("at")
        if not state.get("session") or type(age) not in (int, float) or not 0 <= time.time()-age <= 2:
            return dict(active=False)
        edits = _load(self.edits)
        same = edits.get("session") == state["session"]
        revision = edits.get("revision") if same else 0
        history = edits.get("history") if same else []
        if type(revision) is not int or type(history) is not list or revision < state.get("applied", 0):
            return dict(active=False)
        try:
            rule = _validate(history[-1]) if history and history[-1] is not None else None
        except ValueError:
            return dict(active=False)
        return dict(state, active=True, revision=revision, pending=revision != state.get("applied"),
                    rule=rule, order=describe(rule), can_undo=bool(history))

    def apply(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("指令格式不符")
        op = payload.get("op")
        if op not in ("set", "undo", "clear", "chat"):
            raise ValueError("不支持此操作")
        allowed = {"session", "revision", "op"}
        if op == "set":
            allowed.add("rule")
        if op == "chat":
            allowed.update(("text", "online"))
        if set(payload)-allowed or type(payload.get("revision")) is not int:
            raise ValueError("请使用当前战斗版本和受支持的字段")

        def current():
            status = self.status()
            if not status["active"] or payload.get("session") != status["session"]:
                raise ValueError("战斗已切换或暂时无法核实，请刷新战况")
            if payload["revision"] != status["revision"]:
                raise ValueError("指令已有变动，请核对后再试")
            return status

        if op == "chat":
            rule = interpret(payload.get("text"), current()["party"],
                             self.config if payload.get("online") is True else None)
        elif op == "set":
            rule = _validate(payload.get("rule"))
        with self.lock:
            status = current()  # A late model reply must never overwrite newer intent.
            history = []
            if status["revision"]:
                edit = _load(self.edits)
                if (edit.get("session") != status["session"] or edit.get("revision") != status["revision"]
                        or not isinstance(edit.get("history"), list)):
                    raise ValueError("指令记录已有变动，请刷新战况")
                history = edit["history"]
            if op == "undo":
                if not history:
                    raise ValueError("没有可撤销的指令")
                history.pop()
            else:
                history.append(None if op == "clear" else rule)
            _save(self.edits, dict(session=status["session"], revision=status["revision"]+1, history=history[-32:]))
            return self.status()


class BattleOrders:
    def __init__(self, channel):
        self.channel = channel
        self.session = None
        self.reset()

    def reset(self):
        if self.session and _load(self.channel.state).get("session") == self.session:
            try:
                _save(self.channel.state, {})
            except OSError:
                pass  # Short expiry also handles the overlay exiting unexpectedly.
        self.session = self.track = self.rule = self.last_cast = None
        self.revision = 0
        self.shield_seen = False
        self.element_track = None
        self.read_at = self.publish_at = -float("inf")

    def update(self, now, names, context, reading, checks, target, *, snapshot=None):
        if not self.session:
            self.session = uuid4().hex
        track = reading.get("boss_track")
        if track is not None and track != self.track:
            self.track, self.shield_seen = track, False
        shield = checks.get("shield_state")
        if shield == "present" and track is not None:
            self.shield_seen = True
        broken = track is not None and self.shield_seen and shield == "absent"
        bar = reading.get("element_bar")
        if track is not None or reading.get("visible_count") != 1:
            self.element_track = None
        elif bar:
            self.element_track = bar["track"]
        elif self.element_track is not None and reading.get("element_break") == self.element_track:
            broken = True
        if now-self.read_at >= 80:
            self.read_at = now
            edit = _load(self.channel.edits)
            if edit.get("session") == self.session and type(edit.get("revision")) is int and edit["revision"] > self.revision:
                try:
                    last = edit["history"][-1] if edit["history"] else None
                    self.rule = _validate(last) if last is not None else None
                except (ValueError, KeyError, TypeError, IndexError):
                    pass
                else:
                    self.revision = edit["revision"]
                    self.publish_at = -float("inf")
        hp = checks.get("target_hp")
        hold = ""
        if self.rule:
            mode = self.rule["mode"]
            if mode == "hold" or (mode == "after_shield" and not broken) or (
                    mode == "hp" and (hp is None or hp > self.rule["percent"])):
                hold = describe(self.rule)
                checks["hold_q"] = self.rule["slot"]
                checks["hold_reason"] = hold
        if now-self.publish_at >= 300:
            self.publish_at = now
            def signal(key):
                value = getattr(snapshot, key, None)
                return value if type(value) is bool else None

            _save(self.channel.state, dict(at=time.time(), session=self.session, applied=self.revision,
                  slot=getattr(snapshot, "active_slot", None), skill_ready=signal("skill_ready"),
                  burst_ready=signal("burst_ready"), last_cast=self.last_cast,
                  act=context.get("act"), party=list(names), enemies=context.get("enemies") or [],
                  shield="broken" if broken else shield, shield_percent=checks.get("shield_percent"),
                  element_bar=reading.get("element_bar"), target_hp=hp, target=target, blocking=hold))
