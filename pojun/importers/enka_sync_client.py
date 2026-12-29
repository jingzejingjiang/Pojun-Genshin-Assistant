"""
enka_sync_client.py — Enka.Network 公开展示柜只读同步客户端（零硬编码、零注入）。

遵循 Enka.Network 最新公开 API 规范：
1. 请求端点：https://enka.network/api/uid/{uid}/
2. 必须携带自定义 User-Agent。
3. 严格遵守响应 ttl 字段缓存，ttl 未到期前直接返回缓存，避免高频请求触发 429。
4. 优雅处理 HTTP 424 (maintenance)、HTTP 429 (rate limit)、profile_unavailable、
   upstream_timeout、展示柜未公开/为空等场景，绝不伪造数据或返回演示角色。
5. 通过外部注入的 avatar_id_to_key 映射与 good_importer.NameResolver 转换为
   account_characters 写入格式（标记 source="enka_showcase"，与全量 GOOD 导出区分）。
"""

from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from .good_importer import NameResolver, ParsedCharacter, build_schema_sql

ENKA_UID_URL_TEMPLATE = "https://enka.network/api/uid/{uid}/"
DEFAULT_USER_AGENT = "Pojun-Genshin-Assistant/1.0 (read-only showcase sync; +https://enka.network/)"
DEFAULT_TTL_SECONDS = 60
MAX_TTL_SECONDS = 3600

# 返回 (http_status, headers_dict, body_text)
HttpGetFn = Callable[[str, Mapping[str, str], float], Tuple[int, Mapping[str, str], str]]


@dataclass
class EnkaSyncIssue:
    severity: str  # "error" | "warning"
    code: str
    message: str


@dataclass
class EnkaSyncResult:
    ok: bool
    uid: str
    status: str  # "ok" | "cached" | "maintenance" | "rate_limited" | "profile_unavailable" | "upstream_timeout" | "showcase_empty" | "invalid_uid" | "error"
    source: str = "enka_showcase"
    ttl: int = 0
    retry_after: Optional[int] = None
    from_cache: bool = False
    nickname: Optional[str] = None
    characters: List[ParsedCharacter] = field(default_factory=list)
    account_characters_rows: List[Dict[str, Any]] = field(default_factory=list)
    issues: List[EnkaSyncIssue] = field(default_factory=list)
    fetched_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "uid": self.uid,
            "status": self.status,
            "source": self.source,
            "ttl": self.ttl,
            "retry_after": self.retry_after,
            "from_cache": self.from_cache,
            "nickname": self.nickname,
            "characters_count": len(self.characters),
            "account_characters_rows": self.account_characters_rows,
            "issues": [asdict(i) for i in self.issues],
            "fetched_at": self.fetched_at,
        }


def _default_http_get(
    url: str, headers: Mapping[str, str], timeout: float
) -> Tuple[int, Mapping[str, str], str]:
    req = urllib.request.Request(url, headers=dict(headers))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), dict(resp.headers.items()), raw
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        return int(exc.code), dict(exc.headers.items()) if exc.headers else {}, body


def _get_header_ci(headers: Mapping[str, str], name: str) -> Optional[str]:
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return str(v)
    return None


def _parse_int(val: Any, default: int = 0) -> int:
    try:
        if isinstance(val, bool):
            return default
        return int(val)
    except (TypeError, ValueError):
        return default


def _extract_talent_levels(item: Mapping[str, Any]) -> Tuple[int, int, int]:
    """Extract (normal_attack, elemental_skill, elemental_burst) levels.

    Uses Enka's `skillOrder` when present to preserve exact slot mapping; falls
    back to ascending numeric `skillId` order when `skillOrder` is absent or incomplete.
    """
    raw_map = item.get("skillLevelMap")
    if not isinstance(raw_map, Mapping) or not raw_map:
        return 1, 1, 1
    skill_map: Dict[str, int] = {str(k): _parse_int(v, 1) for k, v in raw_map.items()}
    ordered_ids: List[str] = []
    skill_order = item.get("skillOrder")
    if isinstance(skill_order, list):
        for sid in skill_order:
            sid_str = str(sid)
            if sid_str in skill_map and sid_str not in ordered_ids:
                ordered_ids.append(sid_str)
    if len(ordered_ids) < 3:
        for k in sorted(skill_map.keys(), key=lambda x: (_parse_int(x, 0), x)):
            if k not in ordered_ids:
                ordered_ids.append(k)
    vals = [skill_map[k] for k in ordered_ids]
    t_auto = vals[0] if len(vals) > 0 else 1
    t_skill = vals[1] if len(vals) > 1 else 1
    t_burst = vals[2] if len(vals) > 2 else 1
    return t_auto, t_skill, t_burst


class EnkaShowcaseClient:
    """带 TTL 缓存与规范错误处理的 Enka.Network 公开展示柜只读客户端。"""

    def __init__(
        self,
        *,
        resolver: Optional[NameResolver] = None,
        avatar_id_to_key: Optional[Mapping[str, str]] = None,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout_sec: float = 12.0,
        http_get: Optional[HttpGetFn] = None,
        clock: Callable[[], float] = time.time,
        cache_dir: Optional[Union[str, Path]] = None,
    ) -> None:
        if not user_agent or not user_agent.strip():
            raise ValueError("Enka.Network 规范要求提供非空的自定义 User-Agent")
        self.resolver = resolver or NameResolver.empty()
        self.avatar_id_to_key: Dict[str, str] = {
            str(k): str(v) for k, v in (avatar_id_to_key or {}).items()
        }
        self.user_agent = user_agent.strip()
        self.timeout_sec = float(timeout_sec)
        self._http_get = http_get or _default_http_get
        self._clock = clock
        self._cache: Dict[str, Tuple[float, EnkaSyncResult]] = {}
        self._rate_limit_until: float = 0.0
        self._cache_dir = Path(cache_dir) if cache_dir else None

    def _rate_limit_state_path(self) -> Optional[Path]:
        if not self._cache_dir:
            return None
        return self._cache_dir / "enka_rate_limit.json"

    def _get_rate_limit_remaining(self) -> int:
        now = self._clock()
        until = self._rate_limit_until
        state_path = self._rate_limit_state_path()
        if state_path and state_path.exists():
            try:
                raw = json.loads(state_path.read_text(encoding="utf-8"))
                disk_until = float(raw.get("retry_after_until", 0.0))
                if disk_until > until:
                    until = disk_until
                    self._rate_limit_until = disk_until
            except Exception:
                pass
        if now < until:
            return max(1, int(math.ceil(until - now)))
        if self._rate_limit_until > 0.0 and now >= self._rate_limit_until:
            self._rate_limit_until = 0.0
        return 0

    def _set_rate_limit(self, retry_after: int) -> int:
        clamped = max(1, min(MAX_TTL_SECONDS, int(retry_after or DEFAULT_TTL_SECONDS)))
        until = self._clock() + clamped
        if until > self._rate_limit_until:
            self._rate_limit_until = until
        state_path = self._rate_limit_state_path()
        if state_path:
            try:
                state_path.parent.mkdir(parents=True, exist_ok=True)
                state_path.write_text(
                    json.dumps(
                        {
                            "retry_after_until": self._rate_limit_until,
                            "retry_after": clamped,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except Exception:
                pass
        return clamped

    def _validate_uid(self, uid: str) -> str:
        clean = str(uid or "").strip()
        if not re.fullmatch(r"\d{9,10}", clean):
            return ""
        return clean

    def _load_cache(self, uid: str) -> Optional[EnkaSyncResult]:
        now = self._clock()
        entry = self._cache.get(uid)
        if entry:
            expires_at, res = entry
            if now < expires_at:
                return self._mark_cached(res, int(max(0, expires_at - now)))
            self._cache.pop(uid, None)
        if self._cache_dir:
            p = self._cache_dir / f"enka_{uid}.json"
            if p.exists():
                try:
                    raw = json.loads(p.read_text(encoding="utf-8"))
                    expires_at = float(raw.get("expires_at", 0))
                    if now < expires_at and isinstance(raw.get("payload"), dict):
                        parsed = self._parse_payload(uid, raw["payload"])
                        parsed.from_cache = True
                        parsed.status = "cached"
                        parsed.ttl = int(max(0, expires_at - now))
                        self._cache[uid] = (expires_at, parsed)
                        return parsed
                except Exception:
                    return None
        return None

    def _store_cache(self, uid: str, raw_payload: Mapping[str, Any], result: EnkaSyncResult) -> None:
        ttl = max(0, min(MAX_TTL_SECONDS, int(result.ttl or DEFAULT_TTL_SECONDS)))
        expires_at = self._clock() + ttl
        self._cache[uid] = (expires_at, result)
        if self._cache_dir:
            self._cache_dir.mkdir(parents=True, exist_ok=True)
            p = self._cache_dir / f"enka_{uid}.json"
            p.write_text(
                json.dumps(
                    {"expires_at": expires_at, "payload": dict(raw_payload)},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

    @staticmethod
    def _mark_cached(res: EnkaSyncResult, remaining_ttl: int) -> EnkaSyncResult:
        return EnkaSyncResult(
            ok=res.ok,
            uid=res.uid,
            status="cached",
            source=res.source,
            ttl=remaining_ttl,
            retry_after=res.retry_after,
            from_cache=True,
            nickname=res.nickname,
            characters=list(res.characters),
            account_characters_rows=[dict(r) for r in res.account_characters_rows],
            issues=list(res.issues),
            fetched_at=res.fetched_at,
        )

    def _parse_payload(self, uid: str, payload: Mapping[str, Any]) -> EnkaSyncResult:
        now_iso = datetime.now(timezone.utc).isoformat()
        ttl = _parse_int(payload.get("ttl"), DEFAULT_TTL_SECONDS)
        issues: List[EnkaSyncIssue] = []

        # Enka 文档化错误码（如 profile_unavailable / upstream_timeout）
        err_code = str(payload.get("error") or payload.get("message") or "").strip().lower()
        if "profile_unavailable" in err_code:
            return EnkaSyncResult(
                ok=False,
                uid=uid,
                status="profile_unavailable",
                ttl=ttl,
                issues=[
                    EnkaSyncIssue(
                        "error",
                        "profile_unavailable",
                        "该 UID 暂无法获取公开档案（profile_unavailable），请改用 GOOD.json 或快速勾选。",
                    )
                ],
                fetched_at=now_iso,
            )
        if "upstream_timeout" in err_code:
            return EnkaSyncResult(
                ok=False,
                uid=uid,
                status="upstream_timeout",
                ttl=ttl,
                issues=[
                    EnkaSyncIssue(
                        "error",
                        "upstream_timeout",
                        "Enka 上游游戏服务器响应超时（upstream_timeout），请稍后重试。",
                    )
                ],
                fetched_at=now_iso,
            )

        player_info = payload.get("playerInfo") if isinstance(payload.get("playerInfo"), Mapping) else {}
        nickname = str(player_info.get("nickname")) if player_info.get("nickname") else None
        avatar_list = payload.get("avatarInfoList")

        if not isinstance(avatar_list, list) or len(avatar_list) == 0:
            return EnkaSyncResult(
                ok=False,
                uid=uid,
                status="showcase_empty",
                ttl=ttl,
                nickname=nickname,
                issues=[
                    EnkaSyncIssue(
                        "warning",
                        "showcase_empty",
                        "公开展示柜为空或未开启「显示角色详情」，未写入任何角色。",
                    )
                ],
                fetched_at=now_iso,
            )

        characters: List[ParsedCharacter] = []
        rows: List[Dict[str, Any]] = []

        for item in avatar_list:
            if not isinstance(item, Mapping):
                continue
            avatar_id = str(item.get("avatarId") or "").strip()
            if not avatar_id:
                continue

            mapped_key = self.avatar_id_to_key.get(avatar_id)
            if mapped_key:
                ckey, name_zh, name_en, matched = self.resolver.resolve("characters", mapped_key)
                if not matched and self.resolver is not None:
                    issues.append(
                        EnkaSyncIssue(
                            "warning",
                            "name_map_miss",
                            f"外部 NameResolver 未收录 key={mapped_key}（avatarId={avatar_id}），保留原值。",
                        )
                    )
            else:
                ckey = f"Avatar_{avatar_id}"
                name_zh = ckey
                name_en = ckey
                issues.append(
                    EnkaSyncIssue(
                        "warning",
                        "unknown_avatar_id",
                        f"未知 avatarId={avatar_id}，已保留占位 key={ckey}，未伪造角色名。",
                    )
                )

            prop_map = item.get("propMap") if isinstance(item.get("propMap"), Mapping) else {}
            ascension = _parse_int((prop_map.get("1002") or {}).get("val"), 0)
            level = _parse_int((prop_map.get("4001") or {}).get("val"), 1)
            level = max(1, min(100, level))
            ascension = max(0, min(6, ascension))

            talents_raw = item.get("talentIdList")
            constellation = len(talents_raw) if isinstance(talents_raw, list) else 0
            constellation = max(0, min(6, constellation))

            t_auto, t_skill, t_burst = _extract_talent_levels(item)

            char = ParsedCharacter(
                key=ckey,
                name_zh=name_zh,
                name_en=name_en,
                level=level,
                constellation=constellation,
                ascension=ascension,
                talent_auto=max(1, min(15, t_auto)),
                talent_skill=max(1, min(15, t_skill)),
                talent_burst=max(1, min(15, t_burst)),
            )
            characters.append(char)
            rows.append(
                {
                    "uid": uid,
                    "char_key": char.key,
                    "name_zh": char.name_zh,
                    "name_en": char.name_en,
                    "level": char.level,
                    "constellation": char.constellation,
                    "ascension": char.ascension,
                    "talent_auto": char.talent_auto,
                    "talent_skill": char.talent_skill,
                    "talent_burst": char.talent_burst,
                    "source": "enka_showcase",
                }
            )

        return EnkaSyncResult(
            ok=True,
            uid=uid,
            status="ok",
            source="enka_showcase",
            ttl=ttl,
            nickname=nickname,
            characters=characters,
            account_characters_rows=rows,
            issues=issues,
            fetched_at=now_iso,
        )

    def fetch_showcase(self, uid: str, force_refresh: bool = False) -> EnkaSyncResult:
        now_iso = datetime.now(timezone.utc).isoformat()
        clean_uid = self._validate_uid(uid)
        if not clean_uid:
            return EnkaSyncResult(
                ok=False,
                uid=str(uid or ""),
                status="invalid_uid",
                issues=[EnkaSyncIssue("error", "invalid_uid", "UID 必须为 9~10 位数字。")],
                fetched_at=now_iso,
            )

        if not force_refresh:
            cached = self._load_cache(clean_uid)
            if cached is not None:
                return cached

        cooldown_remaining = self._get_rate_limit_remaining()
        if cooldown_remaining > 0:
            return EnkaSyncResult(
                ok=False,
                uid=clean_uid,
                status="rate_limited",
                retry_after=cooldown_remaining,
                from_cache=True,
                issues=[
                    EnkaSyncIssue(
                        "error",
                        "rate_limited",
                        f"处于 Enka.Network 限流冷却期（HTTP 429 Retry-After），请 {cooldown_remaining}s 后再试。",
                    )
                ],
                fetched_at=now_iso,
            )

        url = ENKA_UID_URL_TEMPLATE.format(uid=clean_uid)
        headers = {"User-Agent": self.user_agent, "Accept": "application/json"}

        try:
            status_code, resp_headers, body = self._http_get(url, headers, self.timeout_sec)
        except TimeoutError as exc:
            return EnkaSyncResult(
                ok=False,
                uid=clean_uid,
                status="upstream_timeout",
                issues=[EnkaSyncIssue("error", "upstream_timeout", f"请求 Enka.Network 超时: {exc}")],
                fetched_at=now_iso,
            )
        except Exception as exc:
            return EnkaSyncResult(
                ok=False,
                uid=clean_uid,
                status="error",
                issues=[EnkaSyncIssue("error", "network_error", f"请求 Enka.Network 失败: {exc}")],
                fetched_at=now_iso,
            )

        if status_code == 424:
            return EnkaSyncResult(
                ok=False,
                uid=clean_uid,
                status="maintenance",
                issues=[
                    EnkaSyncIssue(
                        "error",
                        "maintenance",
                        "游戏或 Enka.Network 处于维护状态（HTTP 424），请稍后重试或使用离线导入。",
                    )
                ],
                fetched_at=now_iso,
            )

        if status_code == 429:
            retry_after_raw = _get_header_ci(resp_headers, "Retry-After")
            retry_after = _parse_int(retry_after_raw, DEFAULT_TTL_SECONDS) if retry_after_raw else DEFAULT_TTL_SECONDS
            retry_after = self._set_rate_limit(retry_after)
            return EnkaSyncResult(
                ok=False,
                uid=clean_uid,
                status="rate_limited",
                retry_after=retry_after,
                issues=[
                    EnkaSyncIssue(
                        "error",
                        "rate_limited",
                        f"触发 Enka.Network 限流（HTTP 429），建议退避 {retry_after}s 后再试。",
                    )
                ],
                fetched_at=now_iso,
            )

        try:
            payload = json.loads(body) if body else {}
        except Exception as exc:
            return EnkaSyncResult(
                ok=False,
                uid=clean_uid,
                status="error",
                issues=[EnkaSyncIssue("error", "invalid_json", f"Enka 响应 JSON 解析失败: {exc}")],
                fetched_at=now_iso,
            )

        if status_code >= 400:
            # 识别 400/404/504 中携带的 profile_unavailable / upstream_timeout
            body_text = json.dumps(payload, ensure_ascii=False).lower()
            if "profile_unavailable" in body_text:
                return EnkaSyncResult(
                    ok=False,
                    uid=clean_uid,
                    status="profile_unavailable",
                    issues=[
                        EnkaSyncIssue(
                            "error",
                            "profile_unavailable",
                            "UID 档案不可用（profile_unavailable），请改用 GOOD.json 或快速勾选。",
                        )
                    ],
                    fetched_at=now_iso,
                )
            if "upstream_timeout" in body_text or status_code == 504:
                return EnkaSyncResult(
                    ok=False,
                    uid=clean_uid,
                    status="upstream_timeout",
                    issues=[
                        EnkaSyncIssue(
                            "error",
                            "upstream_timeout",
                            "Enka 上游响应超时（upstream_timeout），请稍后重试。",
                        )
                    ],
                    fetched_at=now_iso,
                )
            return EnkaSyncResult(
                ok=False,
                uid=clean_uid,
                status="error",
                issues=[
                    EnkaSyncIssue(
                        "error",
                        f"http_{status_code}",
                        f"Enka.Network 返回 HTTP {status_code}。",
                    )
                ],
                fetched_at=now_iso,
            )

        if not isinstance(payload, Mapping):
            return EnkaSyncResult(
                ok=False,
                uid=clean_uid,
                status="error",
                issues=[EnkaSyncIssue("error", "invalid_payload", "Enka 响应顶层不是 JSON 对象。")],
                fetched_at=now_iso,
            )

        result = self._parse_payload(clean_uid, payload)
        if result.ok or result.status == "showcase_empty":
            self._store_cache(clean_uid, payload, result)
        return result


__all__ = [
    "EnkaShowcaseClient",
    "EnkaSyncIssue",
    "EnkaSyncResult",
    "DEFAULT_USER_AGENT",
    "build_schema_sql",
]
