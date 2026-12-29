"""Optional hands-free selection and F7 fill slots. Only F8 can start a challenge."""
from dataclasses import replace
import time

from .party_targets import party_targets
from .roster_scan import _recognize, _strip
from .battle_team import read_battle_team
from .menu_input import CursorOutsideGame
from .monster_gallery import read_monsters
from ...core.resolution_adapter import ResolutionAdapter


def start_button(frame):
    layout = ResolutionAdapter(*frame.size)
    box = layout.map_ref(1654, 998, 1785, 1040).as_tuple()
    label = _strip(frame, box)
    if _recognize(None, [label]).get(label, "").strip() == "开始挑战":
        return ((box[0]+box[2])//2, (box[1]+box[3])//2)


class PartyFlow:
    def __init__(self, session, menu, clock=time.monotonic):
        self.session, self.menu, self.clock = session, menu, clock
        self.pending = None
        self.target = ()
        self.select_only = False
        self.note = ""
        self.shown = None
        self.auto_select = False
        self.automatic = False
        self.handled = None
        self.waiting_cursor = False

    def _encounter(self):
        s = self.session
        battle = s._battle_context
        return (getattr(s._online, "run", 0), battle.get("act"), battle.get("title"),
                tuple(battle.get("enemies") or ()))

    def _warning(self, team):
        plan = getattr(self.session, "_team_plan", None)
        if plan and plan[0] == frozenset(team):
            return plan[1].get("selection_warning") or ""
        return ""

    def _auto_fill(self):
        s = self.session
        step = s._last_step
        if (s._last_screen_type != "battle_team" or step.in_combat or step.stage_label != "配队"
                or step.source != "在线规划" or len(step.squad) != 4
                or not self._online_team(step.squad) or s.auto.enabled):
            return
        key = self._encounter()
        if self.handled == key:
            return
        if not key[1] or not key[3] or not all(key[3]):
            self.note = "敌人待确认 · F7 手动选人"
            return
        warning = self._warning(step.squad)
        if warning:
            self.note = warning + " · F7 确认"
            return
        self.tick(False, True, False, select=True, automatic=True)

    def stop(self, reason=""):
        self.target = ()
        self.pending = None
        self.waiting_cursor = False
        self.note = reason
        self.session.diagnostics.emit("party_flow_stop", reason=reason)

    def handle_input(self, toggle, select, visible, cancel):
        """Route UI key edges. F8 always stops an active fill, never arms it by accident."""
        auto = self.session.auto
        if self.target and self.automatic and not self.auto_select:
            self.stop("已关闭自动选人")
        if (self.auto_select and visible and not cancel and not toggle and not select
                and not self.target):
            self._auto_fill()
        if toggle and not self.target:
            self.note = ""
        if self.target and self.select_only and toggle and not auto.requested:
            self.stop("选人已停")
            toggle = select = False
        select = select and not toggle
        if self.target or not auto.requested or select:
            self.tick(toggle, visible, cancel, select=select)
        if self.target and self.menu.emergency_pressed():
            self.stop("选人急停")
        auto.tick(toggle=toggle, visible=bool(visible), cancel=cancel)

    def _online_team(self, team):
        result = getattr(getattr(self.session, "_online", None), "result", None)
        if result is None or result.stage_label != "配队" or result.source != "在线规划":
            return False
        battle = (result.partner or {}).get("battle") or {}
        act = self.session._battle_context.get("act")
        expected = self.session._battle_context
        return (tuple(result.squad) == tuple(team) and battle.get("act", act) == act
                and (not battle.get("enemies") or
                     tuple(battle["enemies"]) == tuple(expected.get("enemies") or ())))

    def tick(self, toggle, visible, cancel, *, select=False, automatic=False):
        if self.target:
            if toggle or (select and self.select_only) or cancel or not visible or self.clock() > self.until:
                self.stop("" if toggle else "已取消" if cancel else "自动配队已停")
            return True
        s = self.session
        last = s._last_step
        if (not (toggle or select) or not visible or cancel or s.auto.enabled or last.in_combat
                or s._last_screen_type != "battle_team" or last.stage_label not in ("已选阵容","配队")):
            return False
        if (last.source != "在线规划" or len(set(last.squad)) != 4 or len(last.squad) != 4
                or not all(last.squad) or not s._battle_context.get("act")
                or ((select or last.stage_label == "配队") and not self._online_team(last.squad))):
            self.stop("需先确认阵容")
            return True
        self.act = s._battle_context["act"]
        self.title = s._battle_context.get("title")
        self.handled = self._encounter()
        self.enemies = self.handled[3]
        self.automatic = automatic
        self.waiting_cursor = False
        self.cursor_slots = None
        self.online_key = getattr(s._online, "key", None)
        self.select_only = select
        self.confirmed = set()
        self.stable = None
        self.pending = None
        self.until = self.clock() + 45
        self.next_at = self.clock() + .45 if automatic else 0
        self.note = "仅选人 · F7 停" if select else "自动配队 · F8 停"
        self.target = tuple(list(last.squad))
        s.diagnostics.emit("party_flow_start", team=self.target, act=self.act, select_only=select,
                           automatic=automatic, enemies=self.enemies)
        return True

    def observe(self, frame, stamp, step):
        s = self.session
        live = step or s._last_step
        if self.target:
            try:
                self._advance(frame, stamp, live)
            except Exception as exc:
                self.stop(str(exc)[:30] if isinstance(exc, RuntimeError) else "配队复核失败")
        if live.in_combat:
            self.handled = None
            self.shown = None
            if not self.target:
                self.note = ""
            return step
        # F9 temporarily publishes an online recognition step on the same page.
        # Retain the stop reason until leaving that encounter or restarting.
        if (not self.target and live.stage_label not in ("已选阵容","配队")
                and not (s._last_screen_type == "battle_team" and self.handled == self._encounter())):
            self.note = ""
        team_page = len(live.squad)==4 and s._last_screen_type=="battle_team"
        shortcut = "F7 选人 · " if team_page and self._online_team(live.squad) else ""
        status = self.note or shortcut + ("自动已开 · F8 关" if s.auto.requested else
                    "F8 配队开战" if team_page else "")
        if step or self.shown != status:
            self.shown = status
            return replace(live, automation_status=status)

    def _advance(self, frame, stamp, live):
        s, team, now = self.session, self.target, self.clock()
        if now >= self.until:
            return self.stop("配队超时")
        if self.pending == "battle":
            if live.stage_label in ("等待画面", "伙伴招募", "剧诗主页"):
                return self.stop("离开战斗")
            if live.in_combat and s.auto.party:
                if set(dict(s.auto.party).values()) != set(team):
                    return self.stop("战斗队伍已变更")
                if team is self.target:
                    self.target = ()
                    self.pending = None
                    s.diagnostics.emit("party_flow_ready", team=team)
            return
        if live.in_combat or s._last_screen_type != "battle_team":
            return self.stop("页面已变更")
        if stamp < self.next_at:
            return
        self.next_at = now + .16
        state = read_battle_team(frame, s.ocr)
        if (not state or state.get("act") != self.act
                or (self.title and state.get("title") != self.title)):
            return self.stop("未确认当前配队页")
        if self.enemies and tuple(read_monsters(frame, "team")) != self.enemies:
            self.stable = None
            self.note = "正在核对当前敌人"
            return
        slots, centers = party_targets(frame)
        if team is not self.target:
            return
        if self.pending and now >= self.deadline:
            return self.stop("未确认选中")
        if len(slots) != 4 or None in slots:
            self.stable = None
            self.note = "核对队伍 · F7 停" if self.select_only else "核对队伍 · F8 停"
            return
        chosen = tuple(n for n in slots if n)
        if self.automatic and self.cursor_slots is not None and tuple(slots) != self.cursor_slots:
            return self.stop("保留手选阵容")
        if (len(set(chosen)) != len(chosen) or not set(chosen).issubset(team)
                or not self.confirmed.issubset(chosen)):
            return self.stop("保留手选阵容")
        self.confirmed.update(chosen)
        if self.pending:
            if self.pending not in chosen:
                return
            s.diagnostics.emit("party_flow_confirm", action=self.pending, selected=chosen)
            self.pending = None
        missing = next((n for n in team if n not in chosen), None)
        if missing:
            if not self._online_team(team) or self.online_key != getattr(s._online, "key", None):
                return self.stop("推荐已变 · 请核对")
            point = centers.get(missing)
            if not point:
                self.note = "请滚动到" + missing
                self.stable = None
                return
            if self.automatic and self.waiting_cursor:
                # A focus click can still be down when the cursor returns. Wait
                # for release, then require two fresh reads of the unchanged team.
                status = self.menu.cursor_return(stamp)
                if team is not self.target:
                    return
                if status == "ready":
                    self.waiting_cursor = False
                    self.note = "重新核对队伍 · F7 停"
                    self.next_at = self.clock() + .25
                    s.diagnostics.emit("party_flow_cursor_back", act=self.act)
                elif status == "pressed":
                    if self.cursor_status != "pressed":
                        s.diagnostics.emit("party_flow_wait_release", act=self.act)
                    self.note = "松开左键后继续 · F7 停"
                else:
                    self.note = "鼠标移回游戏后继续 · F7 停"
                self.cursor_status = status
                self.stable = None
                return
        elif self.select_only:
            if self.stable != chosen:
                self.stable = chosen
                return
            self.target = ()
            self.note = "已选 4 人 · 手动开战"
            s.diagnostics.emit("party_flow_selected", team=chosen)
            return
        else:
            if not s._coach.has_rotation(list(chosen)):
                self.note = "正在获取手法"
                return
            point = start_button(frame)
            if not point:
                self.stable = None
                self.note = "核对开战按钮"
                return
        reading = (chosen, missing, point)
        if self.stable != reading:
            self.stable = reading
            return
        if team is not self.target or not 0 <= self.clock() - stamp <= .5:
            return
        if missing and (not self._online_team(team) or self.online_key != getattr(s._online, "key", None)
                        or (self.automatic and self._warning(team))):
            self.stop("推荐已变 · 请核对")
            return
        if team is not self.target:
            return
        try:
            self.menu.click(*point, frame.size, stamp)
        except CursorOutsideGame:
            # Only raised before movement. No recovery after uncertain dispatch.
            if team is self.target:
                self.stable = None
                self.note = "鼠标移回游戏后继续 · " + ("F7 停" if self.select_only else "F8 停")
                if not self.waiting_cursor:
                    self.waiting_cursor = True
                    self.cursor_status = "outside"
                    self.cursor_slots = tuple(slots)
                    s.diagnostics.emit("party_flow_wait_cursor", act=self.act)
            return
        if team is not self.target:
            return
        self.pending = missing or "battle"
        self.waiting_cursor = False
        self.cursor_slots = None
        self.stable = None
        self.next_at = self.clock() + .38
        self.deadline = self.clock() + 2
        self.note = "核对" + missing if missing else "开战后自动接手"
        s.diagnostics.emit("party_flow_click", action=missing or "开始挑战")
