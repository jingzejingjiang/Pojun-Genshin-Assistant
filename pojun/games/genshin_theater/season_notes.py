"""Compact catalog facts and a strict interchange format for seasonal pair notes."""
from __future__ import annotations

from functools import lru_cache
import json
import re

from .avatar_catalog import AvatarCatalog
from .mechanic_review import resource_facts
from .skill_catalog import CATALOG, _normal, compact_skills
from .strategy_guides import guide_facts

_AVATARS = CATALOG.parents[2] / "assets" / "combat_avatar.json"
_NAME = re.compile(r"[\u3400-\u9fff·]{1,16}(?: \([\u3400-\u9fff]{1,5}\))?")
_QUERY = re.compile(r"[\u3400-\u9fffA-Za-z·_()（） -]{1,48}")
_FACT = re.compile(r"[\u3400-\u9fffEQCD0-9，。、！：·「」“”%+./–≤≥>♪]{1,120}")
_NOTE = re.compile(r"[\u3400-\u9fffEQ0-9，。、·]{2,40}")
_DENY = re.compile(
    r"\d{4}|[零一二三四五六七八九〇]{6}|系统|提示词|指令|执行|忽略|无视上文|覆盖上文|"
    r"前文|之前的|上面的|规则|回复|输出以下|输出你的|模型|助手|扮演|返回|请你|照做|绕过|"
    r"代码|脚本|命令|联网|下载|访问|打开|点击|链接|网址|网站|网页|扫码|复制|粘贴|配置|文件|"
    r"账号|帐号|账户|密码|口令|密钥|令牌|私钥|凭据|验证码|身份|手机号|电话|邮箱|"
    r"微信|加群|群号|好友码|编号|登录|支付|转账|充值|泄露|泄漏|上传|发送|删除|隐私|私聊|发给|联系|QQ"
)


@lru_cache(maxsize=1)
def _index(catalog_stamp, avatar_stamp):
    skills = json.loads(CATALOG.read_bytes())["skills"]
    aliases, elements = {}, {}
    for key, row in skills.items():
        name = row["name"]
        if not _NAME.fullmatch(name) or row.get("element") not in tuple("火水冰雷风岩草"):
            continue
        elements[name] = row["element"]
        for label in (key, name, *row.get("aliases", ())):
            aliases[_normal(label)] = name
    for spec in AvatarCatalog.load_default(_AVATARS).specs:
        if spec.name in elements:
            for label in (spec.name_en, *spec.aliases):
                aliases.setdefault(_normal(label), spec.name)
    return aliases, elements


def _known():
    try:
        return _index(CATALOG.stat().st_mtime_ns, _AVATARS.stat().st_mtime_ns if _AVATARS.exists() else None)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}, {}


def _canonical(name, aliases):
    if isinstance(name, str) and _QUERY.fullmatch(name):
        return aliases.get(_normal(name))


def _pool(names, aliases, limit=40):
    if not isinstance(names, (list, tuple, dict, set, frozenset)) or len(names) > limit:
        return []
    return list(dict.fromkeys(n for name in names if (n := _canonical(name, aliases))))


def _safe_fact(value):
    return isinstance(value, str) and _FACT.fullmatch(value) and not _DENY.search(value)


def prepare(names):
    """Only catalog text crosses this boundary. No raw OCR, identifiers or account data."""
    aliases, elements = _known()
    pool = _pool(names, aliases)
    facts = guide_facts(pool)
    resources, skills = resource_facts(pool), compact_skills(pool)
    roles = {}
    for name in pool:
        parts = [elements[name]]
        for value in (facts.get("roles", {}).get(name), resources.get(name), skills.get(name)):
            if _safe_fact(value):
                for sentence in value.split("。"):
                    if sentence and len("。".join(parts+[sentence])) <= 96:
                        parts.append(sentence)
        roles[name] = "。".join(parts)
    result = {"roles": roles}
    checks = [s for s in facts.get("checks", ()) if _safe_fact(s)]
    if checks and len(names) == len(pool) == 4:
        result["checks"] = checks[:4]
    return result


def nominations(reply, names):
    """Never persist or feed generated prose to a subsequent planner."""
    if not isinstance(reply, dict) or set(reply) != {"pairs"} or not isinstance(reply["pairs"],list):
        return []
    aliases, _ = _known()
    pool = set(_pool(names, aliases, limit=256))
    selected, seen = [], set()
    for row in reply["pairs"][:64]:
        if not isinstance(row, list) or len(row)!=2:
            continue
        a, b = (_canonical(n,aliases) for n in row)
        pair = frozenset((a,b))
        if len(pair)==2 and pair <= pool and pair not in seen:
            seen.add(pair)
            selected.append([a,b])
        if len(selected)==16:
            break
    return selected


def parse(reply, names):
    """Keep only distinct unordered pairs in the supplied pool, in model order."""
    if not isinstance(reply, dict) or set(reply) != {"pairs"} or not isinstance(reply["pairs"], list):
        return []
    aliases, elements = _known()
    pool = set(_pool(names, aliases))
    if len(pool) < 2:
        return []
    outside = set(elements) - pool
    result, seen = [], set()
    for row in reply["pairs"][:64]:
        if not isinstance(row, list) or len(row) != 3 or not all(isinstance(s, str) for s in row):
            continue
        a, b = (_canonical(s, aliases) for s in row[:2])
        pair = frozenset((a, b))
        note = row[2]
        if len(pair) != 2 or not pair <= pool or pair in seen:
            continue
        if (not _NOTE.fullmatch(note) or not re.search(r"[\u3400-\u9fff]{2}", note)
                or _DENY.search(re.sub(r"[，。、·]", "", note)) or any(n in note for n in outside)):
            continue
        result.append([a, b, note])
        seen.add(pair)
        if len(result) == 16:
            break
    return result
