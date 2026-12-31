"""Two-brain live session & run state machine for Imaginarium Theater (v0.6.0).

Single integration point between capture frames and the V2 overlay:
* **Small brain (combat)**: `GenshinTheaterAdapter` reads the 1080p HUD in a few
  milliseconds (pure CPU, no network) and emits keycap/rotation commands.
* **Big brain (planning, async worker)**: on a settled non-combat card screen,
  BOTH `LightweightCardOcr.read_event_cards` AND `DeepSeekTheaterAnalyst` run in
  a background daemon worker thread so the capture loop and UI thread never block.
* **Run state machine**: requires sustained combat and repeated victory banners to
  automatically deduct vigor from the active 4-character party, advance `current_act`,
  and persist progress to `data/accounts.db`. Also syncs brain-recommended squads
  back to `adapter.set_party(...)` so combat HUD slot names stay accurate.
* **Zero-config account refresh**: UID watermark OCR is cooldown-throttled and
  run off-thread; GOOD JSON is auto-discovered or re-imported on mtime change;
  new UIDs without a GOOD export are seeded with the active season's trial
  Opening Characters so planning never fails on an empty roster.
"""

from __future__ import annotations

import json
import logging
import pathlib
import re
from pojun.core.logging_setup import (
    RedactingFilter,
    redact_text,
    setup_app_logging,
)
from pojun.core.resolution_adapter import ResolutionAdapter
from pojun.core.scene_gate import SceneGate

logger = logging.getLogger(__name__)
if not any(isinstance(f, RedactingFilter) for f in logger.filters):
    logger.addFilter(RedactingFilter())

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image

from ...core.plugin import ActionCommand, HudSnapshot
from .account_store import (
    AccountStore,
    LiveTheaterProgress,
    extract_uid_from_frame,
)
from .adapter import GenshinTheaterAdapter
from .act_result import ActResult
from .event_reader import read_event_screen, blessing_changes
from .partner_reader import read_partner_detail
from .partner_choice import card_label, read_partner_choice
from .combat_coach import CombatCoach
from .party_reader import PartyReader
from .roster_scan import scan_roster, scan_roster_details, read_extra_slots, scan_confirmation, _strip, _recognize
from .card_ocr import LightweightCardOcr, detect_card_screen_heuristic
from .deepseek_analyst import DeepSeekTheaterAnalyst, LiveDecisionResult
from .event_gate import NonCombatEventGate
from .season_db import SeasonDatabase
from .zero_config import seed_opening_cast_if_empty
from .account_sync import watermark, read_watermark, read_uid, sync_local, remember_seen


def _load_recognition_overrides() -> dict:
    """Load optional recognition config (data/ overrides assets/); silent fallback on error."""
    root = Path(__file__).resolve().parents[3]
    for rel in ("data/theater_recognition.json", "assets/theater_recognition.json"):
        path = root / rel
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            section = raw.get("live_session") if isinstance(raw, dict) else None
            if isinstance(section, dict):
                return section
        except Exception:
            continue
    return {}


_RECOGNITION_CFG = _load_recognition_overrides()
_TIMING_CFG = _RECOGNITION_CFG.get("timing") if isinstance(_RECOGNITION_CFG.get("timing"), dict) else {}
_CROPS_CFG = _RECOGNITION_CFG.get("menu_crops") if isinstance(_RECOGNITION_CFG.get("menu_crops"), dict) else {}
_KEYWORDS_CFG = _RECOGNITION_CFG.get("keywords") if isinstance(_RECOGNITION_CFG.get("keywords"), dict) else {}


def _cfg_float(d: dict, key: str, default: float) -> float:
    val = d.get(key)
    if val is None or isinstance(val, bool):
        return default
    try:
        return float(val)
    except Exception:
        return default


def _cfg_int(d: dict, key: str, default: int) -> int:
    val = d.get(key)
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except Exception:
        return default


def _cfg_crop(key: str, default: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    val = _CROPS_CFG.get(key)
    if isinstance(val, (list, tuple)) and len(val) == 4:
        try:
            return tuple(float(x) for x in val)  # type: ignore[return-value]
        except Exception:
            return default
    return default


def _cfg_str_tuple(key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    val = _KEYWORDS_CFG.get(key)
    if isinstance(val, (list, tuple)):
        items = tuple(str(x) for x in val if isinstance(x, str) and x)
        if items:
            return items
    return default


_UID_RETRY_INTERVAL_MS = _cfg_float(_TIMING_CFG, "uid_retry_interval_ms", 5000.0)
_MENU_OCR_COOLDOWN_MS = _cfg_float(_TIMING_CFG, "menu_ocr_cooldown_ms", 2000.0)
_IDLE_RELEASE_S = _cfg_float(_TIMING_CFG, "idle_release_s", 75.0)
_MIN_COMBAT_FRAMES_FOR_ACT = _cfg_int(_TIMING_CFG, "min_combat_frames_for_act", 15)
_EXIT_COMBAT_FRAMES_FOR_ACT = _cfg_int(_TIMING_CFG, "exit_combat_frames_for_act", 10)

_MODE_CROP = _cfg_crop("mode_crop", (0.03, 0.09, 0.65, 0.62))
_INVITE_CROP = _cfg_crop("invite_crop", (0.06, 0.22, 0.46, 0.43))
_ROSTER_CROP = _cfg_crop("roster_crop", (0.06, 0.43, 0.48, 0.88))
_SIDEBAR_CROP = _cfg_crop("sidebar_crop", (0.52, 0.18, 0.95, 0.72))

_TEAM_HEADER_KEYS = _cfg_str_tuple(
    "team_header_keys",
    ("队伍配置", "伍配", "队配", "配置", "演出阵容", "选择演出", "角色配置", "编队", "阵容"),
)
_DIFFICULTY_HEADER_KEYS = _cfg_str_tuple("difficulty_header_keys", ("难度选择", "难度"))
_DIFFICULTY_MODE_KEYS = _cfg_str_tuple("difficulty_mode_keys", ("月谕模式", "卓越模式"))
_TEAM_CONFIRM_MODAL_KEY = (
    str(_KEYWORDS_CFG["team_confirm_modal_key"])
    if isinstance(_KEYWORDS_CFG.get("team_confirm_modal_key"), str) and _KEYWORDS_CFG["team_confirm_modal_key"]
    else "挑战开始后"
)
_TEAM_SETUP_MODE_KEYS = _cfg_str_tuple("team_setup_mode_keys", ("月谕模式", "卓越模式", "挑战开始后"))
_CARD_SELECT_HEADER_KEYS = _cfg_str_tuple("card_select_header_keys", ("演出选择", "选择事件", "辉彩祝福", "事件选择"))


@dataclass
class _MenuRead:
    frame: Image.Image
    signature: tuple[bytes, bytes]
    at_ms: float
    force: bool


def _menu_signature(frame: Image.Image) -> tuple[bytes, bytes]:
    # Sample first so neither cropping nor greyscale conversion copies a 4K frame.
    # Keep both regions comparable even when the previous worker changes scene.
    thumb = frame.resize((288, 176), Image.Resampling.NEAREST,
                         (0, 0, frame.width, frame.height * .89)).convert("L")
    return (thumb.resize((72, 44), Image.Resampling.BOX).tobytes(),
            thumb.resize((72, 44), Image.Resampling.BOX, (72, 40, 216, 138)).tobytes())


@dataclass
class LiveSessionConfig:
    uid: str = ""
    good_path: str = ""
    auto_discover_good: bool = False
    current_act: int = 1
    max_act: int = 10
    fantasia_flowers: int = 160
    friend_support: str = ""
    card_count: int = 3
    ocr_enabled: bool = True
    refresh_good_on_change: bool = True
    blocking_analysis: bool = False  # True for deterministic tests/self-check
    simulate_rotations: bool = False
    uid_retry_interval_ms: float = _UID_RETRY_INTERVAL_MS
    auto_track_acts: bool = True
    min_combat_frames_for_act: int = _MIN_COMBAT_FRAMES_FOR_ACT
    exit_combat_frames_for_act: int = _EXIT_COMBAT_FRAMES_FOR_ACT
    idle_release_s: float = _IDLE_RELEASE_S
    battle_config: str = ""


@dataclass
class LiveStep:
    """UI-agnostic result of one live frame."""

    in_combat: bool
    brain: str  # "combat" | "planning"
    summary: str
    detail: str = ""
    source: str = ""
    squad: list[str] = field(default_factory=list)
    card_index: int | None = None
    commands: list[ActionCommand] = field(default_factory=list)
    snapshot: HudSnapshot | None = None
    decision: LiveDecisionResult | None = None
    uid: str = ""
    uid_locked: bool = False
    stage_label: str = ""
    rotation_steps: list[dict] = field(default_factory=list)
    boss_counter_tip: str = ""
    active_step_idx: int = -1
    partner: dict | None = None
    combat_progress_text: str = ""
    automation_status: str = ""
    rotation_panel: tuple = ()
    request_timer: Any = None


def _theater_replay_act(frame):
    """Identify the horizontal replay menu by its title and button labels."""
    w,h = frame.size
    scale = min(w/640,h/360)
    if scale < 1:
        return None
    def point(x,y):
        return round(w/2+(x-320)*scale),round(h/2+(y-180)*scale)
    # Reject other frames before invoking the cached local line recognizer.
    if (any(min(frame.getpixel(point(x,150))[:3]) < 170 for x in (120,520))
            or any(max(frame.getpixel(point(x,310))[:3]) > 150 for x in (170,287,410))):
        return None
    from .roster_scan import _recognize, _strip
    lines = [_strip(frame, (*point(x,y), *point(right,bottom))) for x,y,right,bottom in (
        (278,72,362,89), (178,302,224,319), (415,302,461,319))]
    words = _recognize(None,lines)
    title, end, resume = (words.get(line,"").replace(" ","") for line in lines)
    match = re.fullmatch(r"正[于在]第([1-9]\d?)幕战斗", title)
    if match and end=="结束表演" and resume=="继续战斗":
        return int(match[1])


def _world_shortcuts(frame):
    """Require the Paimon icon and separated menu glyphs, absent inside a theater act."""
    w, h = frame.size
    if h < 360 or w < 640:
        return False
    # Menus are anchored to the left/right edges using the viewport UI scale.
    scale = min(w / 1280, h / 720)
    def white(x):
        box = (round(x - 18*scale), round(14*scale), round(x + 18*scale), round(50*scale))
        sample = frame.crop(box).resize((18, 18), Image.Resampling.NEAREST).convert("RGB")
        pixels = iter(sample.tobytes())
        return sum(min(r, g, b) > 228 for r, g, b in zip(pixels, pixels, pixels)) / 324
    if not .21 <= white(40 * scale) < .85:
        return False
    return sum(.13 < white(w - x*scale) < .80 for x in (45, 100, 155, 210, 265)) >= 4


class LiveTheaterSession:
    def __init__(
        self,
        *,
        config: LiveSessionConfig | None = None,
        store: AccountStore | None = None,
        analyst: DeepSeekTheaterAnalyst | None = None,
        adapter: GenshinTheaterAdapter | None = None,
        season_db: SeasonDatabase | None = None,
        ocr: LightweightCardOcr | None = None,
        gate: NonCombatEventGate | None = None,
    ) -> None:
        self.config = config or LiveSessionConfig()
        self.store = store or AccountStore()
        self.analyst = analyst or DeepSeekTheaterAnalyst()
        self.adapter = adapter or GenshinTheaterAdapter()
        self.season_db = season_db or SeasonDatabase()
        self.ocr = ocr or LightweightCardOcr()
        self.gate = gate or NonCombatEventGate()
        self._ocr_lock = threading.Lock()
        self._matcher_lock = threading.Lock()
        self._avatar_matcher = None
        self._scene_gate = SceneGate()
        self._good_mtime = None
        self._good_changes = None
        self._uid_candidate = ""
        self._showcase_attempt = ""
        self._seen_signature = None
        self._seen_new_run = False
        self._boss_preview = []
        self._uid: str = self.config.uid.strip()
        if not self._uid and not self.config.blocking_analysis and not (self.config.auto_discover_good or self.config.good_path):
            try:
                saved_uid = self.store.get_active_uid()
                if saved_uid:
                    self._uid = saved_uid.strip()
            except Exception:
                pass
        self._last_uid_attempt_ms: float = -1e9
        self._uid_in_flight: bool = False
        self._last_step = LiveStep(in_combat=False, brain="planning", summary="等待识别画面")
        self.progress: LiveTheaterProgress | None = None
        self._lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._pending: LiveStep | None = None
        self._in_flight = False

        # Run state machine counters
        self._combat_frames_streak: int = 0
        self._non_combat_frames_streak: int = 0
        self._in_active_combat_act: bool = False
        self._result_gate = ActResult()
        self._coach = CombatCoach(online_only=not self.config.blocking_analysis,
                                  switch_confirm_ms=max(0,_cfg_int(_TIMING_CFG,"switch_confirm_ms",650)),
                                  burst_switch_guard_ms=max(0,_cfg_int(_TIMING_CFG,"burst_switch_guard_ms",800)))
        self.auto = None
        self._rotation_for = ()
        self._selected = ()
        self._selected_confirmed = False
        self._locked_view = None
        self._rotation_bank = {}
        self._burst_reviews = set()
        self._sim_config = None
        if self.config.simulate_rotations:
            from .rotation_sim import policy
            self._sim_config = policy()
        self._sim_result = None
        self._sim_cache = {}
        self._guest_roles = {}
        self._battle_builds = {}
        self._sim_builds = {}
        self._team_plan = None
        self._guide_preview = None
        self._resume_intent = None
        self._retry_hand = threading.Event()
        self._alternate = None
        self.rotation_memory = None
        self._rotation_error = ""
        self._battle_context = {}
        self._observed_miss = None
        self._progress_lock = threading.RLock()
        self._combat_party = {}
        self._act_key = None
        self._manual_party = dict(getattr(self.adapter, "party_slots", {}))
        self._party_reader = PartyReader(getattr(self.adapter, "catalog", None), self._read_crop_safe, ocr=self.ocr)
        from .world_gate import WorldGate
        self._world_gate = WorldGate()
        self._world_active = False
        self._world_last_seen = -1e9
        self._world_engaged = False
        self._theater_until = -1e9
        self._last_screen_type: str = ""
        self._visible_roster = {}
        self._opening = []
        self._last_confirm = None
        self._planning_roster = []
        self._detail_roster = None
        self._event_data = None
        self._pending_partners = None
        self._buff_history = []
        self._event_tiles = {}
        self._event_roster = None
        self._event_candidate = None
        self._event_retry = False
        self._battle_roster_cache = {}
        self._team_reading = None
        self._last_fight_ms = -1e9
        self._gap_start = None
        self._paused = False
        self._resume_plan = None
        self._observed_act = None
        self._observed_at = 0.0
        self._grid_sig = None
        self._last_grid_check = -1e9
        self._last_screen_ocr_ms: float = -1e9
        self._screen_ocr_in_flight: bool = False
        self._queued_menu: _MenuRead | None = None
        self._menu_misses = 0
        self._previous_probe = None
        self._last_team_setup_sig: str = ""
        self._last_team_setup_ms: float = -1e9
        self._team_setup_cache: dict[str, LiveDecisionResult] = {}
        self._last_heavy_use_s: float = time.monotonic()
        data_dir = Path(__file__).resolve().parents[3] / "data"
        from .online_choice import OnlineChoice
        from .live_diagnostics import LiveDiagnostics
        self.diagnostics = LiveDiagnostics(data_dir / "diagnostics")
        bind_timing = getattr(self.analyst, "set_transport_diagnostics", None)
        if callable(bind_timing):
            bind_timing(self.diagnostics.emit)
        self._vision_workers = ()
        self._telemetry_job = None
        self._frame_number = 0
        self._party_reader.diag = self.diagnostics
        from .battle_meter import BattleMeter
        self.meter = BattleMeter(self.diagnostics)
        from .combat_director import CombatDirector
        from .battle_orders import BattleOrders, OrderChannel
        orders = BattleOrders(OrderChannel(self.config.battle_config)) if self.config.battle_config else None
        self._director = CombatDirector(self._coach, self.meter, self.diagnostics, orders=orders)
        self._online = OnlineChoice(self, self.diagnostics)
        self._partner_samples = None
        from .season_library import SeasonLibrary
        directory = getattr(self.analyst, "notes_directory", None)
        self.season_notes = SeasonLibrary(self.analyst, directory if isinstance(directory,Path) else data_dir / "season_notes",
                                          self.diagnostics)
        from .manual_vision import ManualVision
        self.manual = ManualVision(self.analyst, self.diagnostics)
        self._runtime_log_path = data_dir / "runtime_live.log"
        self._app_log_path = data_dir / "pojun.log"
        try:
            setup_app_logging(self._app_log_path)
        except Exception:
            pass

        if self._uid:
            self._load_account(self._uid)

    def _log_live(self, msg: str) -> None:
        safe_msg = redact_text(str(msg))
        try:
            logger.info("%s", safe_msg)
        except Exception:
            pass
        try:
            ts = time.strftime("%H:%M:%S")
            with self._log_lock:
                self._runtime_log_path.parent.mkdir(parents=True, exist_ok=True)
                if self._runtime_log_path.exists() and self._runtime_log_path.stat().st_size > 2 * 1024 * 1024:
                    backup = self._runtime_log_path.with_suffix(".log.1")
                    self._runtime_log_path.replace(backup)
                with self._runtime_log_path.open("a", encoding="utf-8") as f:
                    f.write(f"[{ts}] {safe_msg}\n")
        except Exception:
            pass

    # ------------------------------------------------------------------ account
    def _load_account(self, uid: str) -> None:
        try:
            self.store.set_active_uid(uid)
        except Exception:
            pass
        season_id = self.season_db.get_active_season().season_id
        saved = self.store.get_live_progress(uid=uid, season_id=season_id)
        if saved is not None:
            self.progress = saved
        else:
            self.progress = LiveTheaterProgress(
                uid=uid,
                season_id=season_id,
                current_act=max(1, min(self.config.current_act, self.config.max_act)),
                max_act=self.config.max_act,
                fantasia_flowers=self.config.fantasia_flowers,
            )
        self._maybe_import_good(uid)
        if not self.config.auto_discover_good and not self.config.good_path:
            seed_opening_cast_if_empty(self.store, uid, self.season_db)
        self._init_missing_vigor_entries(uid)

    def _init_missing_vigor_entries(self, uid: str) -> None:
        if self.progress is None:
            return
        acct = self.store.get_account(uid)
        if acct is None:
            return
        self._observe_notes([c.key for c in acct.characters if "trial_opening" not in c.tags])
        changed = False
        for ch in acct.characters:
            if ch.key not in self.progress.vigor_map:
                self.progress.vigor_map[ch.key] = 2
                changed = True
        if changed:
            self.store.save_live_progress(self.progress)

    def _maybe_import_good(self, uid: str, *, force: bool = False) -> None:
        if not (self.config.good_path or self.config.auto_discover_good):
            return
        try:
            path = Path(self.config.good_path) if self.config.good_path else None
            if path:
                stamp = path.stat().st_mtime_ns if path.exists() else 0
            else:
                from ...importers.local_good import ExportChanges
                if self._good_changes is None:
                    self._good_changes = ExportChanges(self.store.db_path.parent)
                stamp = self._good_changes.revision()
            if not force and self._good_mtime is not None and (
                    not self.config.refresh_good_on_change or stamp == self._good_mtime):
                return
            result = sync_local(self.store, uid, path, self.config.friend_support)
            self._good_mtime = stamp
            self.diagnostics.emit("account_sync", status=result["status"], counts=result["counts"])
            if result.get("changed"):
                self._init_missing_vigor_entries(uid)
                self._grid_sig = None
                self._last_screen_ocr_ms = -1e9
        except Exception as exc:
            self._log_live(f"account_sync error={type(exc).__name__}")

    def _record_seen(self, frame, cards):
        uid = self._uid
        if not (self.config.auto_discover_good and uid and cards and self.progress):
            return
        signature = (uid, self.progress.season_id, tuple(sorted(
            (n, c.get("level")) for n,c in cards.items() if n)))
        if signature == self._seen_signature and not self._seen_new_run:
            return
        try:
            # The OCR worker may still hold a frame from the previous login.
            if read_uid(frame) != uid or self._uid != uid:
                return
            remember_seen(self.store, uid, signature[1], cards, new_run=self._seen_new_run)
            self._seen_signature = signature
            self._seen_new_run = False
        except Exception as exc:
            self._log_live(f"account_seen error={type(exc).__name__}")

    def _read_crop_safe(self, crop: Image.Image) -> str:
        self._last_heavy_use_s = time.monotonic()
        with self._ocr_lock:
            return (self.ocr.read_crop(crop) or "").strip()

    def preload_vision(self):
        """Start once from the live launcher. No screen read or network call."""
        if not self.config.ocr_enabled:
            return ()

        def load(asset):
            start = time.monotonic()
            try:
                if asset == "ocr":
                    self.ocr._ensure_rapid()
                    ready = self.ocr.is_loaded()
                elif asset == "monsters":
                    from .monster_gallery import _gallery
                    ready = _gallery() is not None
                else:
                    from ...core.avatar_matcher import default_matcher
                    ready = default_matcher().is_loaded()
            except Exception as exc:
                self.diagnostics.emit("vision_preload_error", asset=asset, reason=type(exc).__name__)
                return
            self.diagnostics.emit("vision_preload", asset=asset, ready=ready,
                                  elapsed_ms=round((time.monotonic()-start)*1000))

        with self._lock:
            if not self._vision_workers:
                self._vision_workers = tuple(
                    threading.Thread(target=load, args=(asset,), daemon=True, name="preload-"+asset)
                    for asset in ("ocr", "monsters", "portraits"))
                for worker in self._vision_workers:
                    worker.start()
            return self._vision_workers

    def maybe_release_idle(self, now_s: float | None = None) -> list[str]:
        """Release heavy ORT sessions (RapidOCR & AvatarMatcher) after idle timeout."""
        idle_limit = float(getattr(self.config, "idle_release_s", _IDLE_RELEASE_S) or 0.0)
        if idle_limit <= 0:
            return []
        cur = time.monotonic() if now_s is None else now_s
        if (cur - self._last_heavy_use_s) < idle_limit:
            return []
        with self._lock:
            if self._screen_ocr_in_flight or self._in_flight or self._uid_in_flight:
                return []
        released: list[str] = []
        if hasattr(self.ocr, "release"):
            with self._ocr_lock:
                if self.ocr.release():
                    released.append("rapidocr")
        with self._matcher_lock:
            matcher = getattr(self, "_avatar_matcher", None)
            if matcher is not None:
                if hasattr(matcher, "release"):
                    matcher.release()
                self._avatar_matcher = None
                released.append("avatar_matcher")
        try:
            from ...core.avatar_matcher import release_default_matcher

            if release_default_matcher():
                released.append("avatar_matcher_default")
        except Exception:
            pass
        if released:
            import gc

            gc.collect()
            self._log_live(f"heavy_services_released idle={cur - self._last_heavy_use_s:.1f}s items={released}")
        return released

    def _reset_login(self):
        self._set_world(False)
        self._online.reset_run()
        self._sim_cache.clear()
        self._sim_result = None
        self._guest_roles.clear()
        self._battle_builds = {}
        self._sim_builds = {}
        self._team_plan = None
        self._party_reader.forget()
        self._coach.set_online_rotation([], [])
        self._rotation_bank.clear()
        self._burst_reviews.clear()
        if self.rotation_memory:
            self.rotation_memory.clear()
        self._rotation_for = self._selected = ()
        self._alternate = None
        self._selected_confirmed = False
        self._rotation_error = ""
        self._battle_context = {}
        self._battle_roster_cache = {}
        self._combat_party = {}
        self._visible_roster = {}
        self._opening = []
        self._planning_roster = []
        self._boss_preview = []
        self._last_confirm = self._last_result = self._detail_roster = None
        self._event_data = self._locked_view = self._team_reading = None
        self._buff_history = []
        self._pending_partners = None
        self._pending = self._queued_menu = self._resume_plan = None
        self._act_key = self._observed_act = self._observed_miss = None
        self._event_tiles.clear()
        self._event_roster = None
        self._last_team_setup_sig = self._last_screen_type = ""
        self._good_mtime = self._seen_signature = None

    def _export_on_login(self, uid):
        # Already on the UID worker. Never block the per-frame OCR or input loop.
        if self._showcase_attempt == uid or not self.config.auto_discover_good:
            return
        from ...importers.showcase_sync import OPT_IN, export_and_import
        if self.store.get_state(OPT_IN) != "1":
            return
        self._showcase_attempt = uid
        result = export_and_import(self.store, uid, cancelled=lambda:
            self._uid != uid or self.store.get_state(OPT_IN) != "1")
        self.diagnostics.emit("showcase_export", status=result["status"], counts=result.get("exported"))
        if result["status"] in ("imported", "unchanged") and self._uid == uid:
            self._init_missing_vigor_entries(uid)
            self._grid_sig = None
            self._last_screen_ocr_ms = -1e9

    def _uid_worker(self, tile):
        try:
            if self.config.uid:
                self._maybe_import_good(self._uid)
                return
            detected = read_watermark(tile)
            previous, self._uid_candidate = self._uid_candidate, detected
            if not detected or previous != detected:
                return
            if detected == self._uid:
                if self.config.auto_discover_good and self.config.refresh_good_on_change:
                    self._maybe_import_good(detected)
                self._export_on_login(detected)
                return
            if self._uid:
                with self._lock:
                    if self._in_flight or self._screen_ocr_in_flight:
                        return
                    self._reset_login()
                    self._uid = ""
            self._load_account(detected)
            self._uid = detected
            self._grid_sig = None
            self._last_screen_ocr_ms = -1e9
            self._export_on_login(detected)
        except Exception as exc:
            self._log_live(f"account_bind error={type(exc).__name__}")
        finally:
            with self._lock:
                self._uid_in_flight = False

    def ensure_account(self, frame: Image.Image, now_ms: float | None = None) -> str:
        """Bind only after two matching live watermark reads. Never wait for login on the HUD thread."""
        now = time.monotonic() * 1000.0 if now_ms is None else now_ms
        if self._uid and self.config.good_path:
            self._maybe_import_good(self._uid)
        if self._uid and (not self.config.auto_discover_good or
                          (self.config.uid and not self.config.refresh_good_on_change)):
            return self._uid
        interval = self.config.uid_retry_interval_ms
        if not self.config.uid and not self.config.blocking_analysis and self._uid_candidate != self._uid:
            interval = min(450, interval)
        if now - self._last_uid_attempt_ms < interval:
            return self._uid
        if self.config.blocking_analysis and not self.config.auto_discover_good:
            self._last_uid_attempt_ms = now
            detected = extract_uid_from_frame(frame, self._read_crop_safe)
            if detected:
                self._uid = detected
                self._load_account(detected)
            return self._uid
        with self._lock:
            if self._uid_in_flight:
                return self._uid
            self._uid_in_flight = True
            self._last_uid_attempt_ms = now
        tile = None if self.config.uid else watermark(frame)
        if self.config.blocking_analysis:
            self._uid_worker(tile)
        else:
            threading.Thread(target=self._uid_worker, args=(tile,), name="theater-uid-ocr", daemon=True).start()
        return self._uid

    @property
    def uid(self) -> str:
        return self._uid

    def advance_act(self, delta: int = 1) -> int:
        with self._progress_lock:
            self._disarm_act()
            self._combat_frames_streak = 0
            act = (self.progress.current_act if self.progress else 1) + delta
            act = max(1, min(act, self.config.max_act))
            if self.progress:
                self.progress.current_act = act
                self.store.save_live_progress(self.progress)
            return act

    @staticmethod
    def _norm_vigor_key(key: str) -> str:
        return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (key or "").lower())

    def _complete_combat_act(self) -> None:
        """Deduct 1 vigor from the active 4-slot party and advance act on combat completion."""
        self._party_reader.forget()
        if not self.config.auto_track_acts or self.progress is None:
            return
        party_names = list(dict.fromkeys(name for _, name in sorted(self._combat_party.items()) if name))
        norm_index: dict[str, str] = {}
        for k, v in self.progress.vigor_map.items():
            nk = self._norm_vigor_key(k)
            if not nk:
                continue
            prev_k = norm_index.get(nk)
            if prev_k is None:
                norm_index[nk] = k
            else:
                prev_v = self.progress.vigor_map.get(prev_k, 0)
                chosen_k = k if v < prev_v else prev_k
                logger.warning(
                    "vigor_norm_key_collision norm=%r keys=(%r:%s, %r:%s) kept=%r",
                    nk,
                    prev_k,
                    prev_v,
                    k,
                    v,
                    chosen_k,
                )
                self._log_live(
                    f"vigor_norm_key_collision norm={nk!r} prev=({prev_k!r}:{prev_v}) "
                    f"curr=({k!r}:{v}) kept={chosen_k!r}"
                )
                norm_index[nk] = chosen_k
        for name in party_names[:4]:
            spec = self.adapter.catalog.resolve(name)
            candidates: list[str] = []
            if spec is not None:
                for cand in (spec.name_en, spec.id, spec.name, *spec.aliases):
                    if cand and cand not in candidates:
                        candidates.append(cand)
            if name not in candidates:
                candidates.append(name)

            matched_key: str | None = None
            for cand in candidates:
                if cand in self.progress.vigor_map:
                    matched_key = cand
                    break
                nk = self._norm_vigor_key(cand)
                if nk and nk in norm_index:
                    matched_key = norm_index[nk]
                    break

            if matched_key is not None:
                self.progress.vigor_map[matched_key] = max(0, self.progress.vigor_map[matched_key] - 1)
            else:
                self._log_live(f"vigor_key_miss name={name!r} candidates={candidates[:4]}")
        if self.progress.current_act < self.config.max_act:
            self.progress.current_act += 1
        self.store.save_live_progress(self.progress)

    def _disarm_act(self):
        self._in_active_combat_act = False
        self._act_key = None
        self._result_gate.reset()

    def _observe_event_progress(self, events, now_ms):
        # Two independent reads of the next act are stronger evidence than
        # fading HUD pixels. An event purchase does not spend party stamina.
        act = events.get("act")
        if not isinstance(act, int) or not 1 <= act <= 12:
            return
        if self._observed_act != act or now_ms - self._observed_at > 15000:
            self._observed_act = act
            self._observed_at = now_ms
            return
        if now_ms - self._observed_at < 250:
            return
        with self._progress_lock:
            p = self.progress
            if p is None or not self.config.auto_track_acts:
                return
            if (self._in_active_combat_act and self._non_combat_frames_streak >= self.config.exit_combat_frames_for_act
                    and self._act_key == (self.uid, p.season_id, p.current_act)
                    and act == p.current_act + 1 and act <= self.config.max_act):
                self._disarm_act()
                self._complete_combat_act()
                self._log_live("act advanced after two next-act observations")
            flowers = events.get("flowers")
            if isinstance(flowers, int) and 0 <= flowers <= 9999 and p.current_act == act:
                p.fantasia_flowers = flowers

    def _read_result(self, crops):
        if getattr(self.ocr, "_custom_fn", None) is not None:
            return " ".join(self._read_crop_safe(c) for c in crops)
        strips = []
        for c in crops:
            w, h = c.size
            for y in (0, h//3, 2*h//3):
                strips.append(_strip(c, (w//5, y, 4*w//5, min(h, y+h//3))))
        return " ".join(_recognize(None, strips).values())

    def _update_combat_state_machine(self, in_combat, frame, now_ms):
        key = (self.uid, self.progress.season_id, self.progress.current_act) if self.progress else None
        if in_combat:
            if self._non_combat_frames_streak:
                self._disarm_act()
            self._combat_frames_streak += 1
            self._non_combat_frames_streak = 0
            if key and self._combat_frames_streak >= self.config.min_combat_frames_for_act:
                self._in_active_combat_act = True
                self._act_key = key
                self._combat_party = self._party_reader.confirmed or dict(self._manual_party)
        else:
            self._non_combat_frames_streak += 1
            self._combat_frames_streak = 0
            if self._non_combat_frames_streak == 4:
                self._coach.reset()
                self._director.reset()
                self.meter.reset()
                # A transition can hide the HUD while a valid request is still running.
                if self._rotation_error:
                    self._rotation_for = ()
                    self._rotation_error = ""
            if self._non_combat_frames_streak == self.config.exit_combat_frames_for_act:
                self._party_reader.reset()
            if not self._in_active_combat_act:
                return
            if key != self._act_key or not self.config.auto_track_acts or not self.config.ocr_enabled:
                self._disarm_act()
                return
            verdict = self._result_gate.observe(
                frame, now_ms, self._read_result, theater=now_ms < self._theater_until,
                blocking=self.config.blocking_analysis,
            )
            if verdict == "cancel":
                self._disarm_act()
            elif verdict == "win" and self._non_combat_frames_streak >= self.config.exit_combat_frames_for_act:
                self._disarm_act()
                self._complete_combat_act()
                self._log_live("act advanced after verified settlement")

    def _update_encounter(self, battle, *, team_roster=None):
        from .rotation_memory import normalize_encounter
        fields = ("act", "title", "advantage", "enemies", "enemy_level", "enemy_state", "star_seconds", "objective", "stage_effect",
                  "star_challenge","blessing_level","blessing_levels","blessing_effect")
        incoming = normalize_encounter({k: battle[k] for k in fields if battle.get(k)})
        old = normalize_encounter(self._battle_context)
        # An empty icon label is missing evidence, not a different enemy.
        if "enemies" in incoming and not any(incoming["enemies"]):
            incoming.pop("enemies")
        same_act = not incoming.get("act") or incoming["act"]==old.get("act")
        consistent_icons = False
        if same_act and incoming.get("enemies") and old.get("enemies"):
            before, after = old["enemies"], incoming["enemies"]
            consistent_icons = (len(before)==len(after) and any(a and a==b for a,b in zip(before,after))
                                and all(not a or not b or a==b for a,b in zip(before,after)))
            if consistent_icons:
                incoming["enemies"] = [b or a for a,b in zip(before,after)]
        if same_act and incoming.get("enemies",old.get("enemies"))==old.get("enemies"):
            for field in ("title","objective","advantage"):
                if field in incoming and old.get(field,"").startswith(incoming[field]):
                    incoming.pop(field)
        changed = any(old.get(k) and incoming.get(k) and old[k] != incoming[k] and
                      not (k=="enemies" and consistent_icons)
                      for k in ("act", "title", "enemies", "advantage", "star_seconds"))
        # Switching between objectives and stage effects hides the other tab.
        context = incoming if changed else {**old, **incoming}
        if getattr(self, "rotation_memory", None):
            previous = self.rotation_memory.feedback(context)
            if previous:
                context["missed_challenge"] = previous
                if previous.get("feedback"):
                    context["combat_feedback"] = previous["feedback"]
        if context != old:
            # Keep the bound hand while a tab fades. Replan on the next setup
            # screen if there is new evidence of an actual objective shortfall.
            if (old and all(context.get(k)==old.get(k) for k in fields)
                    and not (context.get("missed_challenge",{}).get("team")
                             and old.get("missed_challenge") != context["missed_challenge"])):
                self._battle_context = context
                return
            # The old reply may arrive during portrait/build reads. Revoke its UI
            # and hand binding before switching to a different encounter context.
            online = getattr(self, "_online", None)
            if old and online is not None:
                # The team tab reveals blessings absent from the stage detail.
                # Preserve a completed or in-flight hand only across that handoff.
                if team_roster is not None:
                    from .online_choice import _BLESSING_FIELDS
                    delta = {k for k in old.keys() | context.keys() if old.get(k) != context.get(k)}
                    if (delta and delta.issubset(_BLESSING_FIELDS) and delta.isdisjoint(old)
                            and online.detail_matches_team({**battle, **context}, team_roster)):
                        self._battle_context = context
                        return
                online.leave()
            self._battle_context = context
            if changed and hasattr(self, "_party_reader"):
                self._party_reader.forget()
            self._team_plan = None
            self._rotation_for = ()
            self._rotation_error = ""
            self._locked_view = None
            self._coach.set_online_rotation([], [])

    def _read_builds(self, cards, *, battle=False):
        """Read equipment on the menu worker. Never query SQLite in the combat loop."""
        from .build_context import build_context
        for name, card in cards.items():
            if card.get("trial"):
                self._guest_roles[name] = "试用"
            if card.get("is_friend_support") or name == self.config.friend_support:
                self._guest_roles[name] = "助演"
        owned = [n for n in cards if n not in self._guest_roles]
        local = {}
        builds = build_context(self.store, self._uid, owned, simulation=local if battle and self._sim_config else None)
        builds = {n:b for n,b in builds.items() if n in cards and
                  (not cards[n].get("level") or cards[n]["level"] == b.get("等级"))}
        local = {name:local[name] for name in builds if name in local}
        if battle and (builds != self._battle_builds or local != self._sim_builds):
            old_local, self._sim_builds = self._sim_builds, local
            prior, self._battle_builds = self._battle_builds, builds
            affected = set(self._rotation_for)
            active = self._coach.rotation_token
            if active:
                affected.update(active[0])
            if self._team_plan and self._team_plan[0] <= affected:
                affected.update(self._team_plan[1].get("candidate",{}).get("team",[]))
            if any(prior.get(n) != builds.get(n) or old_local.get(n) != local.get(n) for n in affected):
                self._rotation_for = ()
                self._locked_view = self._team_plan = self._guide_preview = None
                self._coach.set_online_rotation([], [])
            self.diagnostics.emit("build_context", matched=len(builds), visible=len(cards),
                                  equipped=sum("武器" in b for b in builds.values()))
        extra = {}
        if builds:
            extra["builds"] = builds
        guests = {n:self._guest_roles[n] for n in cards if n in self._guest_roles}
        if guests:
            extra["guest_roles"] = guests
        return extra

    def _accept_team_plan(self, team, intent):
        if self._last_step.in_combat:
            return
        plan = (frozenset(team), intent)
        if plan != self._team_plan and (set(self._rotation_for) == set(team)
                                        or self._coach.has_rotation(list(team))):
            self._rotation_for = ()
            self._guide_preview = None
            self._coach.set_online_rotation([], [])
        self._team_plan = plan

    def _rotation_context(self, names, now):
        if now >= self._theater_until:
            return {}
        context = dict(self._battle_context)
        if self._team_plan and self._team_plan[0] == frozenset(names):
            context["team_plan"] = self._team_plan[1]
        builds = {n:self._battle_builds[n] for n in names if n in self._battle_builds}
        if builds:
            context["builds"] = builds
        return context

    def _remember_review(self, party, now):
        """Only a live, boundary-approved revision may replace the matching hand."""
        from .request_time import route_model
        from .rotation_memory import signature
        names = [party[i] for i in range(1,5)]
        context = self._rotation_context(names, now)
        keys = self._coach.review_hand(names)
        if not keys or not context.get("act") or not any(context.get("enemies") or ()):
            return
        model = route_model(self.analyst, "rotation")
        self._rotation_bank[signature(model,context,names)] = keys
        memory = self.rotation_memory
        if not memory:
            return
        token = self._coach.rotation_token
        def save():
            if memory is self.rotation_memory and token is self._coach.rotation_token:
                try:
                    memory.remember(model,context,names,keys)
                except Exception as exc:
                    self.diagnostics.emit("rotation_cache_error", reason=type(exc).__name__)
        threading.Thread(target=save,name="save-reviewed-rotation",daemon=True).start()

    def _prepare_inline_rotation(self, team, keys):
        """Install a validated hand without confirming party slots or sending input."""
        if (self._last_screen_type not in ("battle_team", "battle_detail")
                or self._last_step.in_combat or self._selected):
            return False
        self._ensure_rotation(dict(enumerate(team, 1)), time.monotonic()*1000, inline=keys)
        return self._coach.has_rotation(list(team))

    def _prepare_team_rotation(self, team):
        # Speculative preparation never confirms slots or authorizes input.
        if (self._last_screen_type in ("battle_team","battle_detail") and not self._selected
                and not self._last_step.in_combat):
            self._ensure_rotation(dict(enumerate(team,1)), time.monotonic()*1000)

    def restore_event_roster(self, last):
        """Transfer observed availability across a live reload, never the suggested pick."""
        if not isinstance(last,dict) or type(last.get("act")) is not int:
            return
        rows = last.get("available")
        if not isinstance(rows,list) or not rows or len(rows)>40:
            return
        cards = {}
        for row in rows:
            if not isinstance(row,dict) or not isinstance(row.get("name"),str):
                return
            name = row["name"]
            if not re.fullmatch(r"[一-鿿·]{1,16}",name) or row.get("vigor") not in (1,2):
                return
            cards[name] = dict(name=name,vigor=row["vigor"])
        self._event_roster = last["act"],cards,time.monotonic()

    def _observe_notes(self, names):
        notes = getattr(self, "season_notes", None)
        if notes and names:
            notes.observe(self.season_db.get_active_season(), names)

    def planning_pairs(self, names):
        notes = getattr(self, "season_notes", None)
        return notes.relevant(self.season_db.get_active_season().season_id, names) if notes else []

    def _remember_roster(self, cards, *, detail=False):
        self._event_roster = None
        prior = {c["name"]:c for c in self._planning_roster}
        if detail:
            # The row scrolls horizontally. Only combine readings of the
            # same encounter, never standby or previously recommended actors.
            key = (self._battle_context.get("act"),tuple(self._battle_context.get("enemies") or ()))
            if key[0] and key[1]:
                if self._detail_roster and self._detail_roster[0]==key:
                    cards = {**self._detail_roster[1],**cards}
                self._detail_roster = (key,cards)
        else:
            self._detail_roster = None
        records = {}
        for n,card in cards.items():
            level = (card.get("level") or prior.get(n,{}).get("level")
                     or self._visible_roster.get(n,{}).get("level"))
            records[n] = dict(name=n,vigor=card.get("vigor"))
            if level:
                records[n]["level"] = level
        self._opening = list(records)
        self._planning_roster = list(records.values())
        self._observe_notes(records)
        return records

    def _prefetch_selected(self):
        # The slot strip can be dragged. Use only two agreeing complete reads.
        # Combat input still requires independent confirmation in the live HUD.
        names = self._selected
        if self._selected_confirmed and len(names) == 4 and self._last_screen_type == "battle_team":
            pending = getattr(self, "_resume_intent", None)
            if pending:
                self._resume_intent = None
                from .request_time import route_model
                from .rotation_memory import recover_intent
                intent = recover_intent(pending, names, self._battle_context, route_model(self.analyst, "rotation"))
                if intent and not self._team_plan:
                    self._accept_team_plan(names, intent)
                    self.diagnostics.emit("rotation_intent_restored", primary=intent["primary"], team=names)
            self._party_reader.remember(names)
            self._ensure_rotation(dict(enumerate(names, 1)), time.monotonic()*1000)

    def _track_selected(self, names):
        if not names:
            self._locked_view = None
        current = tuple(names)
        if set(current) != set(self._selected):
            # An empty strip also occurs during the transition into combat.
            # Keep an existing request, but never use it for a different team.
            if current and set(current) != set(self._rotation_for):
                self._rotation_for = ()
                self._rotation_error = ""
            self._selected_confirmed = False
            self._selected = current
            if current:
                self._last_screen_ocr_ms = -1e9
            self.diagnostics.emit("team_slots", team=current)
        elif current:
            self._selected = current
            self._selected_confirmed = True

    def request_alternate(self):
        """Explicitly reconsider the displayed four. No screenshot or game input."""
        step = self._last_step
        if (step.in_combat or self._last_screen_type!="battle_team" or
                step.stage_label not in ("配队","已选阵容") or len(set(step.squad or []))!=4):
            return False
        context = self._battle_context
        scope = (context.get("act"),context.get("title"),tuple(context.get("enemies") or []))
        self._alternate = (scope,tuple(step.squad))
        self.diagnostics.emit("alternate_requested",team=step.squad,act=scope[0])
        self._retry_hand.set()
        return True

    def retry_hand(self):
        """Re-read actual slots before retrying. A pending request is shared."""
        if (self._last_screen_type == "battle_team" and self._selected_confirmed and
                len(self._selected) == 4 and not self._coach.has_rotation(list(self._selected))):
            self._retry_hand.set()
            return True
        return False

    def _simulation_for(self, team):
        result = self._sim_result
        if (result and self._rotation_for is result[0] and set(result[0]) == set(team)
                and self._coach.rotation_token is result[1]):
            return result[2]
        return None

    def simulation_caption(self, team):
        from .rotation_sim import caption
        report = self._simulation_for(team)
        return caption(report) if report else ""

    def simulation_labels(self, team):
        from .rotation_sim import caption, detail
        report = self._simulation_for(team)
        return (caption(report),detail(report)) if report else ("","")

    def _schedule_simulation(self, names, keys, context):
        if not self._sim_config or self._rotation_for is not names:
            return
        from .rotation_sim import benchmark
        candidate = getattr(keys,"candidate",None)
        allowed = set(names).intersection(context.get("builds",{}))
        if candidate:
            allowed.update(set(candidate["team"]).intersection(self._battle_builds))
        equipment = {n:self._sim_builds[n] for n in allowed if n in self._sim_builds}
        token = self._coach.rotation_token
        alternative = getattr(keys,"alternative",None)
        def worker():
            try:
                start = time.monotonic()
                encounter = {k:context.get(k) for k in ("act","title","enemies","enemy_level","enemy_state","star_seconds",
                                                        "objective","stage_effect","star_challenge")}
                hands = (keys, alternative, (candidate or {}).get("keys"))
                conditions = [(getattr(hand,"burst_if",None), getattr(hand,"q_policy",{})) for hand in hands]
                cache_key = json.dumps([keys,conditions,alternative,candidate,
                                        equipment,self._sim_config,encounter],sort_keys=True)
                report = self._sim_cache.get(cache_key)
                cached = report is not None
                if not cached:
                    report = benchmark(list(names), keys, equipment, context, self._sim_config)
                if self._rotation_for is not names or self._coach.rotation_token is not token:
                    self.diagnostics.emit("simulation_discard", reason="阵容或手法已变")
                    return
                # Do not freeze a transient timeout or incomplete comparison in cache.
                complete = (report.get("status")=="ok" and (not candidate or "candidate" in report)
                            and (not alternative or "alternative" in report)
                            and (not self._sim_config.get("cycles") or all(
                                report[slot].get("cycles",{}).get("status")=="ok"
                                for slot in ("main","alternative","candidate") if slot in report)))
                if not cached and complete:
                    if len(self._sim_cache)>=24:
                        self._sim_cache.pop(next(iter(self._sim_cache)),None)
                    self._sim_cache[cache_key] = report
                self._sim_result = names, token, report
                self.diagnostics.emit("rotation_simulation", team=names, report=report, cached=cached,
                                      elapsed_ms=round((time.monotonic()-start)*1000))
            except Exception as exc:
                self.diagnostics.emit("simulation_error", reason=type(exc).__name__)
        try:
            threading.Thread(target=worker,name="theater-simulation",daemon=True).start()
        except RuntimeError:
            self.diagnostics.emit("simulation_error", reason="worker_unavailable")

    def _complete_burst_plan(self, names, keys, context, model, cache_key):
        """A supplementary answer can never delay or reset a running rotation."""
        from .request_time import RequestTime, fast_requests, split_team
        from . import burst_supplement
        if (not fast_requests(self.analyst) or not split_team(self.analyst)
                or not (context.get("team_plan") or {}).get("primary")
                or cache_key in self._burst_reviews or not context.get("enemies")):
            return
        options = burst_supplement.missing(names, keys)
        token = self._coach.rotation_token
        def current():
            return (self._rotation_for is names and self._coach.rotation_token is token
                    and not self._last_step.in_combat and self._last_screen_type in ("battle_team","battle_detail"))
        if not options or not current():
            return
        self._burst_reviews.add(cache_key)
        # The validated hand is live already. Let the side request use the
        # configured planning budget, interrupting it as soon as play starts.
        timer = RequestTime("补核Q")
        timer.is_current = current
        def worker():
            if not current():
                return
            self.diagnostics.emit("burst_review_start", trace=timer.trace, options=options)
            try:
                revised = timer.run(burst_supplement.review, self.analyst, list(names), context, keys)
                if not current() or not self._coach.set_online_rotation(list(names), revised):
                    self.diagnostics.emit("burst_review_discard", trace=timer.trace)
                    return
                self._rotation_bank[cache_key] = revised
                self._last_screen_ocr_ms = -1e9
                self._locked_view = None
                self.diagnostics.emit("burst_review_ready", trace=timer.trace, rotation=list(revised),
                    q_hold=revised.q_hold, q_policy=revised.q_policy,
                    elapsed_ms=round((time.monotonic()-timer.created)*1000))
                if not self._selected:
                    self._online.rotation_ready(names, "起手 "+self._coach.preview(list(names)))
                if self.rotation_memory and self._rotation_for is names:
                    self.rotation_memory.remember(model, context, list(names), revised)
                if revised != keys and self._rotation_for is names:
                    self._schedule_simulation(names, revised, context)
            except Exception as exc:
                from .deepseek_analyst import gateway_error_code
                self.diagnostics.emit("burst_review_error", trace=timer.trace, reason=type(exc).__name__,
                    error_code=gateway_error_code(exc),
                    elapsed_ms=round((time.monotonic()-timer.created)*1000))
        threading.Thread(target=worker, name="review-missing-bursts", daemon=True).start()

    def _ensure_rotation(self, party, now, *, inline=None, world=False):
        from .online_choice import ask_rotation, partial_guide
        names = tuple(party[i] for i in range(1,5))
        if inline is None and set(self._rotation_for) == set(names):
            return
        if self._coach.has_rotation(list(names)):
            # Returning to A while a speculative request for B is still pending.
            # Retain the active cursor, but revoke B's permission to publish.
            if self._rotation_for and set(self._rotation_for) != set(names):
                self._rotation_for = ()
                self._guide_preview = None
                self._rotation_error = ""
            return
        self._rotation_for = names
        self._rotation_error = ""
        self._guide_preview = None
        context = {"mode": "overworld"} if world else self._rotation_context(names, now)
        # Capture the backup's equipment at the same time as the main hand,
        # before computing its cache key or dispatching any background work.
        compare = bool(not world and self._sim_config and not self._last_step.in_combat)
        candidate = context.get("team_plan",{}).get("candidate")
        if compare and candidate:
            context["candidate_builds"] = {n:self._battle_builds[n] for n in candidate["team"]
                                           if n in self._battle_builds}
        from .rotation_memory import signature
        from .request_time import route_model
        model = route_model(self.analyst, "rotation")
        key = signature(model, context, names)
        if world:
            # Keep daily hands session-local and invalidate on an equipment import.
            key = (key, self._uid, self._good_mtime)
        def publish(keys, source, started):
            # Disk validation and network calls may both outlive the selected four.
            if self._rotation_for is not names:
                self.diagnostics.emit("rotation_discard", source=source, reason="阵容或规划条件已变",
                                      elapsed_ms=round((time.monotonic()-started)*1000))
                return
            if self._coach.has_rotation(list(names)):
                self.diagnostics.emit("rotation_deferred", team=names)
                return
            self._rotation_error = ""
            if not world:
                from .online_choice import rotation_warnings
                warnings = rotation_warnings(keys, context)
                if warnings:
                    self.diagnostics.emit("rotation_support_review", team=names, source=source,
                                          enemies=context.get("enemies", []), warnings=list(warnings))
            accepted = self._coach.set_online_rotation(list(names), keys)
            self._guide_preview = None
            if accepted is False and source in ("online", "disk"):
                raise ValueError("模型动作无法绑定当前四人")
            self._rotation_bank[key] = keys
            if self._locked_view:
                self._last_screen_ocr_ms = -1e9
            if not world:
                self._schedule_simulation(names,keys,context)
            elapsed = round((time.monotonic()-started)*1000)
            if source in ("online", "inline"):
                from .request_time import active_trace
                from .online_choice import _review_rotation
                hints = _review_rotation(list(names),keys).get("hints",[])
                self.diagnostics.emit("rotation", team=names, rotation=keys, source=source,
                                      shield_block=getattr(keys, "shield_block", ()),
                                      q_hold=getattr(keys, "q_hold", {}), q_policy=getattr(keys, "q_policy", {}),
                                      elapsed_ms=elapsed, hints=hints, burst_if=getattr(keys, "burst_if", None),
                                      **active_trace())
            else:
                self.diagnostics.emit("rotation_cache", team=names, act=context.get("act"),
                                      shield_block=getattr(keys, "shield_block", ()),
                                      source=source, elapsed_ms=elapsed, rotation=list(keys),
                                      q_hold=getattr(keys, "q_hold", {}), q_policy=getattr(keys, "q_policy", {}))
            # Memory hits can run inside OnlineChoice._publish with its lock held.
            if (source in ("online", "disk") and self._rotation_for is names and not self._selected
                    and self._last_screen_type in ("battle_team","battle_detail")):
                self._online.rotation_ready(names,"起手 "+self._coach.preview(list(names)))
            if not world and source in ("online", "inline") and self.rotation_memory and self._rotation_for is names:
                def persist():
                    if self._rotation_for is not names:
                        return
                    try:
                        self.rotation_memory.remember(model, context, list(names), keys)
                    except Exception as exc:
                        self.diagnostics.emit("rotation_cache_error", reason=type(exc).__name__)
                if source == "inline":
                    # The caller holds the online choice lock until the UI mailbox is ready.
                    threading.Thread(target=persist, name="save-team-rotation", daemon=True).start()
                else:
                    persist()
            if not world and source in ("online", "disk") and self._rotation_for is names:
                self._complete_burst_plan(names, keys, context, model, key)

        if inline is not None:
            publish(inline, "inline", time.monotonic())
            return
        cached = self._rotation_bank.get(key)
        if cached:
            publish(cached, "memory", time.monotonic())
            return
        from .request_time import RequestTime
        timer = RequestTime("手法规划")
        timer.is_current = lambda: self._rotation_for is names
        prebattle = not world and not self._last_step.in_combat
        # Keep both serial calls linked even if the team screen is replaced
        # by the actual four before the UI consumes its first result.
        team_step = self._online.result
        if (not self._selected and not self._last_step.in_combat and team_step
                and team_step.stage_label == "配队" and set(team_step.squad) == set(names)):
            timer.team_timer = team_step.request_timer
        self._rotation_timer = (names, timer)
        def worker():
            started = time.monotonic()
            first = True
            def preview(text):
                nonlocal first
                if self._rotation_for is not names or not text.strip():
                    return
                if first:
                    first = False
                    self.diagnostics.emit("rotation_first_text",elapsed_ms=round((time.monotonic()-started)*1000))
                if self._guide_preview:
                    return
                lines = partial_guide(text)
                if lines:
                    self._guide_preview = names, lines
                    self.diagnostics.emit("rotation_preview", team=names,
                        elapsed_ms=round((time.monotonic()-started)*1000))
                    self._locked_view = None
                    self._last_screen_ocr_ms = -1e9
            timer.on_content = preview
            try:
                from .request_time import fast_requests
                if world and self._uid:
                    from .build_context import build_context
                    builds = build_context(self.store, self._uid, list(names))
                    if builds:
                        context["builds"] = builds
                    if self._rotation_for is not names:
                        return
                if not world and self.rotation_memory:
                    try:
                        cached = self.rotation_memory.lookup(model, context, list(names))
                    except (ValueError, TypeError, AttributeError, KeyError, OSError) as exc:
                        self.diagnostics.emit("rotation_cache_error", reason=type(exc).__name__)
                        cached = None
                    if cached:
                        publish(cached, "disk", started)
                        return
                    if self._rotation_for is not names:
                        return
                started = time.monotonic()
                self.diagnostics.emit("rotation_request", team=names, trace=timer.trace, model=model, fast_requests=fast_requests(self.analyst),
                                      primary=context.get("team_plan",{}).get("primary"),
                                      build_count=len(context.get("builds",{})))
                # Once slots are locked, never ask for a second squad on the
                # critical path. Keep the same cache identity and main benchmark.
                query = dict(context,simulate_candidates=True) if compare and not self._selected else context
                if not world and getattr(self,"_buff_history",None):
                    query = dict(query,inferred_blessing_cards=list(self._buff_history))
                reference = None
                if prebattle and self.rotation_memory:
                    try:
                        reference = self.rotation_memory.template_reference(names, context, model=model)
                    except (ValueError, TypeError, AttributeError, KeyError, OSError) as exc:
                        self.diagnostics.emit("rotation_template_error", trace=timer.trace, reason=type(exc).__name__)
                    if reference:
                        query = dict(query, template_reference=reference)
                if self._rotation_for is not names:
                    return
                pairs = [] if world else self.planning_pairs(names)
                if pairs:
                    query = dict(query, season_pairs=pairs)
                from .strategy_guides import guide_facts
                from .mechanic_review import resource_facts
                roles = guide_facts(names).get("roles", {})
                primary = context.get("team_plan",{}).get("primary")
                if primary in names and primary in roles and self._rotation_for is names:
                    self._mechanic_hint = names, f"攻略参考 · {primary} " + roles[primary]
                self.diagnostics.emit("rotation_evidence", trace=timer.trace, season_pairs=len(pairs),
                                      template=bool(reference), kqm=list(roles), resources=list(resource_facts(names)))
                if self._rotation_for is not names:
                    return
                keys = ask_rotation(self.analyst, list(names), query)
                publish(keys, "online", started)
            except Exception as exc:
                if self._rotation_for is names:
                    self._guide_preview = None
                    from .deepseek_analyst import GatewayResponseError
                    self._rotation_error = ("复盘失败 · 沿用上次手法" if self._coach.has_rotation(list(names))
                                            else str(exc)[:36] if isinstance(exc, GatewayResponseError)
                                            else "在线手法超时 · F9 重试" if isinstance(exc,TimeoutError)
                                            or isinstance(getattr(exc,"reason",None),TimeoutError)
                                            else "Q 条件或动作无效 · F9 重试" if isinstance(exc,ValueError) and "Q授权" in str(exc)
                                            else "在线手法未通过校验 · F9 重试" if isinstance(exc,ValueError)
                                            else "在线手法请求失败 · F9 重试")
                    self._last_screen_ocr_ms = -1e9
                    self.diagnostics.emit("rotation_error", trace=timer.trace, reason=str(exc)[:80] if type(exc) is ValueError
                                          and str(exc).startswith("模型") else type(exc).__name__,
                                          elapsed_ms=round((time.monotonic()-started)*1000))
            finally:
                timer.on_content = None
                timer.is_current = None
        threading.Thread(target=timer.run, args=(worker,), name="actual-party-rotation", daemon=True).start()

    def _combat_progress(self, progress, party, snapshot, now):
        label = self._coach.cooldown_label(party, snapshot.active_slot, now)
        return " · ".join(filter(None, (progress, label)))

    def _log_combat_frame(self, snapshot, party, cue, now, verified):
        if not getattr(self.diagnostics, "is_full", lambda: False)():
            return
        auto = self.auto
        self.diagnostics.emit("combat_frame", frame_number=self._frame_number,
            hud=snapshot.scene, act=None if self._world_active else self._battle_context.get("act"),
            overworld=self._world_active, verified=verified,
            active_slot=snapshot.active_slot, active_name=party.get(snapshot.active_slot),
            party=[party.get(i) for i in range(1,5)], checks=(snapshot.extra or {}).get("checks",{}),
            skill_ready=snapshot.skill_ready, burst_ready=snapshot.burst_ready,
            burst_ready_slots=list(snapshot.burst_ready_slots or ()),
            predicted_cooldowns_ms=self._coach.cooldowns(now),
            objective=self.meter.objective_snapshot(now), enemies=self.meter.feedback(now),
            offered=cue.get("automation"), running=cue.get("in_progress"),
            confirmed=cue.get("confirmed"), blocked=cue.get("blocked"),
            phase=cue.get("phase"), adjustment=cue.get("adjustment"), prompt=cue.get("summary"),
            requested=auto.requested if auto else False, enabled=auto.enabled if auto else False,
            override=auto.override_label if auto else "", status=auto.status if auto else "")

    def _sample_combat(self, frame, snapshot, party, cue, now, progress):
        # One outstanding frame at most. Slow digit OCR must never delay a key.
        if self._telemetry_job and self._telemetry_job.is_alive():
            return
        if not getattr(self.diagnostics, "should_sample", lambda _: False)("combat_telemetry"):
            return
        sample = dict(frame_number=self._frame_number, active_name=party.get(snapshot.active_slot),
                      **self.meter.objective_snapshot(now),
                      party=[party.get(i) for i in range(1,5)], progress=progress,
                      skill_ready=snapshot.skill_ready, burst_ready=snapshot.burst_ready,
                      burst_ready_slots=list(snapshot.burst_ready_slots or ()),
                      step=(cue.get("automation") or cue.get("in_progress") or {}).get("step"),
                      prompt=cue.get("summary"),
                      automation=self.auto.status if self.auto else "",
                      captured_at_ms=time.time_ns() // 1_000_000)
        feedback = self.meter.feedback(now)

        def measure():
            started = time.monotonic()
            try:
                from .combat_telemetry import collect
                fields = collect(frame, snapshot, enemy_feedback=feedback, read_numbers=True)
                self.diagnostics.emit("combat_telemetry", **sample, **fields,
                                      elapsed_ms=round((time.monotonic()-started)*1000))
            except Exception as exc:
                self.diagnostics.emit("telemetry_error", reason=type(exc).__name__)

        self._telemetry_job = threading.Thread(target=measure, name="theater-hp-sample", daemon=True)
        self._telemetry_job.start()

    def close_diagnostics(self):
        if self._director.orders:
            self._director.orders.reset()
        if self._good_changes is not None:
            self._good_changes.close()
        if self._telemetry_job:
            self._telemetry_job.join(timeout=1)
        self.diagnostics.close()

    def _set_world(self, active):
        if self._world_active == active:
            return
        if self.auto:
            self.auto.lost()
        self._world_active = active
        self._world_engaged = False
        self._world_gate.reset()
        self._world_last_seen = -1e9
        self._party_reader.forget()
        self._rotation_for = ()
        self._rotation_error = ""
        self._guide_preview = None
        self._coach.set_online_rotation([], [])
        self._coach.reset()
        self._director.reset()
        self.meter.reset()
        self._last_fight_ms = -1e9
        if active:
            self._online.leave()
            self._last_screen_type = ""
            self._grid_sig = self._locked_view = None
            self._theater_until = -1e9
            with self._progress_lock:
                self._combat_frames_streak = self._non_combat_frames_streak = 0
                self._disarm_act()
        self.diagnostics.emit("world_mode", active=active)

    def world_capture_gap(self, now, *, lost=False):
        # An empty WGC queue between two frames is not an observed target loss.
        if self._world_active and (lost or now - self._world_last_seen / 1000 >= self._world_gate.MAX_AGE):
            self._world_gate.reset()
            if self.auto and (self.auto.enabled or self.auto.party):
                self.auto.lost()
            if self._world_engaged:
                self._coach.pause_input()
                self._world_engaged = False

    def _world_step(self, frame, snapshot, now):
        """A party strip is visible even when exploring. Never arm on that alone."""
        self._set_world(True)
        self._world_last_seen = now
        manual = self.manual.begin(frame, now)
        vision = self.manual.resolve(frame, now, None)
        reader = self._party_reader
        if self.config.ocr_enabled and reader.catalog:
            reader.submit(frame, now, require_visible=True)
        party = reader.visible_party
        auto = self.auto
        requested = bool(auto and auto.requested)
        gate = self._world_gate
        if party and requested:
            try:
                gate.observe(frame, now / 1000)
            except Exception as exc:
                gate.reset("敌人血条读取失败")
                self.diagnostics.emit("world_read_error", reason=type(exc).__name__)
        else:
            gate.reset("核对四人队伍" if not party else "按 F8 启用遇敌自动战斗")
        target = gate.allowed(time.monotonic())
        if target:
            if manual or self._retry_hand.is_set():
                self._retry_hand.clear()
                self._rotation_for = ()
            self._ensure_rotation(party, now, world=True)
        bound = bool(target and self._coach.has_rotation(list(party.values())))
        if bound and gate.allowed(time.monotonic()) and auto.requested:
            if self._director.orders:
                # A new pack with the same party must not inherit the last pack's orders.
                if now - getattr(self, "_world_order_seen", now) > 3350:
                    self._director.orders.reset()
                    self.meter.reset()
                self._world_order_seen = now
                self.meter.observe(frame, now, health_only=True)
            progress = f"大世界 · 可见敌人 {gate.count}"
            cue = self._director.step(frame, snapshot, party, now, True, auto,
                                      {"mode":"overworld"}, self.analyst, progress)
            self._world_engaged = True
            self._log_combat_frame(snapshot, party, cue, now, True)
            self._sample_combat(frame, snapshot, party, cue, now, progress)
            self._last_step = LiveStep(True, "combat", cue["summary"], source="hud",
                snapshot=snapshot, stage_label="日常战斗", squad=list(party.values()),
                rotation_steps=cue["steps"], active_step_idx=cue["active"],
                rotation_panel=self._coach.upcoming(party, now, snapshot.active_slot, cue),
                combat_progress_text=self._combat_progress(progress, party, snapshot, now), automation_status=auto.status)
        else:
            if auto:
                auto.lost()
            if self._world_engaged:
                self._coach.pause_input()
                self._world_engaged = False
            summary = gate.reason
            if target and not bound:
                summary = self._rotation_error or "已确认敌人 · 在线规划手法"
            if vision and vision.stage_label in ("截图识别", "在线错误"):
                summary = vision.summary
            self._log_combat_frame(snapshot, party, {"blocked":summary}, now, False)
            names = [party[i] for i in range(1,5)] if party else []
            timer = getattr(self, "_rotation_timer", None)
            self._last_step = LiveStep(False, "planning", summary, source="hud", stage_label="日常",
                squad=names, partner={"standby":names}, detail="、".join(names),
                request_timer=timer[1] if target and timer and timer[0] is self._rotation_for else None,
                automation_status="自动已开 · F8 关" if requested else "F8 遇敌战斗")
        return self._last_step

    # ------------------------------------------------------------------- frame
    def step(self, frame: Image.Image, now_ms: float | None = None) -> LiveStep | None:
        now = time.monotonic() * 1000.0 if now_ms is None else now_ms
        self.maybe_release_idle()
        self.ensure_account(frame, now_ms=now)
        snapshot = self.adapter.analyze_hud(frame)
        self._frame_number += 1
        resume, self._resume_plan = self._resume_plan, None
        in_combat = snapshot.scene == "combat"
        if not self.config.blocking_analysis:
            if in_combat and _world_shortcuts(frame):
                return self._world_step(frame, snapshot, now)
            if self._world_active:
                self.world_capture_gap(now / 1000, lost=True)
                # A burst animation can hide every HUD marker. Revoke all input
                # immediately, but preserve the cursor, cooldowns and pending hand.
                if now - self._world_last_seen < 3350 or self._coach.burst_pending(now):
                    self._last_step = LiveStep(False, "planning", "画面暂隐 · 日常战斗已停手",
                                                stage_label="日常", automation_status=self.auto.status if self.auto else "")
                    return self._last_step
                self._set_world(False)
        within_animation = now-self._last_fight_ms < 3350 or self._coach.burst_pending(now)
        if not in_combat:
            self._coach.pause_input()
            if within_animation and not self.config.blocking_analysis:
                self._log_combat_frame(snapshot, {}, {"blocked":"战斗界面暂隐"}, now, False)
        if in_combat:
            self._team_reading = None
            self._alternate = None
            self._locked_view = None
            self._last_fight_ms = now
            self._gap_start = None
            self._paused = False
        elif frame.width >= 640 and (within_animation or self._paused or resume):
            # The burst animation hides the entire party strip for ~2 s.
            # A pause menu instead has four aligned pale buttons with dark gaps.
            w, h = frame.size
            def pale(x, y):
                r,g,b = frame.getpixel((round(w*x/1280),round(h*y/720)))[:3]
                return r>190 and g>181 and b>153 and max(r,g,b)-min(r,g,b)<48
            replay_act = _theater_replay_act(frame) if frame.mode in ("RGB","RGBA") else None
            pause = replay_act or (all(pale(x,y) for x in (535,765) for y in (240,320,400,480))
                     and not any(pale(535,y) for y in (280,360,440)))
            if pause:
                if replay_act and resume and resume[0].get("act") != replay_act:
                    self.diagnostics.emit("rotation_discard", reason="回溯菜单幕次不符",act=replay_act)
                    resume = None
                if resume:
                    restored, team, keys = resume
                    self._battle_context = dict(restored)
                    self._battle_builds = self._battle_context.pop("builds",{})
                    self._battle_builds = {**self._battle_context.pop("candidate_builds",{}),
                                           **self._battle_builds}
                    intent = self._battle_context.pop("team_plan",None)
                    self._team_plan = (frozenset(team),intent) if intent else None
                    self._theater_until = now + 600000
                    self._rotation_for = tuple(team)
                    self._coach.set_online_rotation(team, keys)
                    self._party_reader.remember(team)
                    self.diagnostics.emit("rotation_restored",team=team)
                if self.auto:
                    self.auto.lost()
                if self.manual.event.is_set():
                    self.manual.event.clear()
                    self.diagnostics.emit("manual_discard", reason="演出暂停菜单")
                if self._paused:
                    return None
                self._paused = True
                with self._lock:
                    self._queued_menu = None
                self.diagnostics.emit("pause", reason="回溯演出菜单" if replay_act else "四个暂停菜单按钮")
                saved = self._party_reader.previous_party
                if replay_act and self._battle_context.get("act") != replay_act:
                    saved = {}
                squad = [saved[i] for i in range(1,5)] if saved else []
                preview = self._coach.preview(squad) if squad else ""
                self._last_step = LiveStep(False,"planning","演出菜单 · "+(preview or "继续后恢复提示"),
                                           stage_label="等待画面",source="在线规划",squad=squad,
                                           partner={"battle":self._battle_context} if squad else None)
                return self._last_step
            if self._paused:
                self._paused = False
                # Leaving the pause menu can return directly to team setup.
                # Never extend combat grace by the time spent inside a menu.
                self._last_fight_ms = -1e9
                within_animation = False
                self._grid_sig = None
                self._last_screen_type = ""
                self._online.leave()
            if within_animation and self._gap_start is None:
                self._gap_start = now
                self.diagnostics.emit("hud_gap", reason="队伍栏短时不可见，保留队员和循环进度")
            if within_animation:
                if self.auto:
                    self.auto.lost(animation=True)
                if self._last_step.in_combat and self._last_step.rotation_steps and now-self._gap_start >= 230:
                    from dataclasses import replace
                    last = self.auto.gap_summary(now) if self.auto else ""
                    panel = self._last_step.rotation_panel
                    if panel:
                        panel = (dict(panel[0], mode="画面暂隐 · 暂缓输入"), *panel[1:])
                    self._last_step = replace(self._last_step, summary=last or "队伍栏暂隐 · 保留当前循环",
                                              rotation_panel=panel,
                                              automation_status=self.auto.status if self.auto else "",
                                              rotation_steps=[], commands=[], active_step_idx=-1)
                    return self._last_step
                return None
        if not in_combat and self.auto:
            self.auto.lost()
        with self._progress_lock:
            self._update_combat_state_machine(in_combat, frame, now)
        with self._lock:
            pending, self._pending = self._pending, None
            if in_combat:
                self._queued_menu = None

        if self._retry_hand.is_set():
            self._retry_hand.clear()
            if not in_combat:
                self.diagnostics.emit("rotation_retry", pending=not bool(self._rotation_error))
                self._maybe_detect_menu_screen(frame, now, force=True)
                return None
        manual = self.manual.begin(frame, now)
        pending = self.manual.resolve(frame, now, pending)
        if manual and not in_combat:
            self._maybe_detect_menu_screen(frame, now, force=True)
            if pending is not None:
                self._last_step = pending
                return pending
            return LiveStep(False, "planning", "本地读图 + 在线截图识别中",
                            source="在线规划",stage_label="在线识图",request_timer=getattr(self.manual,"timer",None))
        if in_combat:
            self._online.leave()
            self._last_screen_type = ""
            self._grid_sig = None
            commands = self.adapter.recommend(snapshot) if self.config.blocking_analysis else []
            if (not self.config.blocking_analysis and self.config.ocr_enabled
                    and self._party_reader.catalog and snapshot.active_slot):
                self._party_reader.submit(frame, now)
            party = self._party_reader.confirmed or self._manual_party
            progress = ""
            verified = False
            if not self.config.blocking_analysis:
                progress = self.meter.observe(frame, now)
                verified = len(self._party_reader.confirmed) == 4 and self.meter.active(now)
                if verified:
                    if self.rotation_memory and now < self._theater_until:
                        objective = self.meter.objective_snapshot(now)
                        if objective.get("monolith_percent") is not None:
                            evidence = self.rotation_memory.observe_defense(
                                self._battle_context, [party[i] for i in range(1,5)], objective,
                                now, self._director.report)
                            if evidence:
                                self.diagnostics.emit("defense_pressure", **evidence)
                    match = re.search(r"击败 (\d+)/(\d+) · 挑战剩 0秒", progress)
                    if match and self.rotation_memory and self._battle_context.get("star_seconds"):
                        count = tuple(map(int,match.groups()))
                        names = [party[i] for i in range(1,5)]
                        sequence = self._coach.preview(names)
                        if count[0] < count[1] and sequence and self._observed_miss is None:
                            self._observed_miss = (count,now)
                        elif (self._observed_miss and count == self._observed_miss[0]
                              and now-self._observed_miss[1] >= 400 and sequence):
                            self.rotation_memory.record_miss(self._battle_context, names, *count, sequence,
                                                             feedback=self._director.report.summary(now))
                            self._observed_miss = (count,float("inf"))
                            self.diagnostics.emit("challenge_miss", team=names, message=progress)
                    if manual:
                        self._rotation_for = ()
                    self._ensure_rotation(party, now)
            combat_context = self._rotation_context(tuple(party.values()),now)
            sim_report = self._simulation_for(tuple(party.values()))
            if sim_report and sim_report.get("status") == "ok":
                from .rotation_sim import for_planner
                combat_context["simulation"] = for_planner(sim_report)
            cue = self._director.step(frame,snapshot,party,now,verified,self.auto,
                                      combat_context,
                                      self.analyst,progress,live=not self.config.blocking_analysis)
            if cue.get("review_applied"):
                self._remember_review(party, now)
            if (self._rotation_error and len(party) == 4 and not cue.get("manual_counter")
                    and not self._coach.has_rotation(list(party.values()))):
                cue["summary"] = self._rotation_error
            if not self.config.blocking_analysis:
                self._log_combat_frame(snapshot, party, cue, now, verified)
                self._sample_combat(frame, snapshot, party, cue, now, progress)
            summary = cue["summary"] or (commands[0].reason if commands else "等待战斗状态")
            checks = (snapshot.extra or {}).get("checks",{})
            if checks.get("low_hp"):
                progress = f"我方血量约{checks['hp']}% · " + progress
            if len(party) < 4 and party and not self.config.blocking_analysis:
                missing = "、".join(str(i) for i in range(1,5) if i not in party)
                summary = f"已认 {len(party)}/4 · 复核 {missing} 号位"
                self.diagnostics.emit("party_partial", slots=sorted(party), missing=missing)
            if pending and pending.stage_label in ("截图识别", "在线错误"):
                summary = pending.summary
            if cue.get("counter_tip"):
                progress = cue["counter_tip"] + " · " + progress
            panel = self._coach.upcoming(party, now, snapshot.active_slot, cue)
            if panel:
                mode = "手动接管"
                if self.auto and self.auto.requested:
                    mode = (self.auto.override_label or ("自动中" if self.auto.enabled and
                            not self.auto.suspended else "核对战况"))
                panel[0]["mode"] = cue.get("blocked") or mode
            self._last_step = LiveStep(
                in_combat=True,
                brain="combat",
                summary=summary,
                detail="",
                source="hud",
                commands=commands,
                snapshot=snapshot,
                uid=self._uid,
                uid_locked=bool(self._uid),
                stage_label="战斗中",
                squad=[party.get(i, f"{i}号位") for i in range(1, 5)],
                rotation_steps=cue["steps"],
                rotation_panel=panel,
                combat_progress_text=self._combat_progress(progress, party, snapshot, now),
                automation_status=self.auto.status if self.auto else "",
                active_step_idx=cue["active"],
            )
            return self._last_step

        if pending is not None:
            if self._uid and not pending.uid:
                pending.uid, pending.uid_locked = self._uid, True
            self._last_step = pending
            return pending
        if self._last_step.in_combat and self._non_combat_frames_streak >= 3:
            self._last_step = LiveStep(False, "planning", "正在识别下一画面",
                                       uid=self._uid, uid_locked=bool(self._uid))
            return self._last_step

        if not self.config.blocking_analysis and self.config.ocr_enabled:
            # Strict mutual-exclusion routing by top-left header title FIRST.
            # NEVER run card heuristic / card OCR on 难度选择 or 队伍配置!
            self._maybe_detect_menu_screen(frame, now, force=self._consume_force_recognize_flag())
            return None

        if not self.gate.should_trigger(frame, now, in_combat=False):
            return None

        if not detect_card_screen_heuristic(frame):
            return None

        return self._analyze_card_screen(frame)

    def _season_elements_zh(self) -> str:
        zh = {
            "Pyro": "火",
            "Hydro": "水",
            "Geo": "岩",
            "Electro": "雷",
            "Cryo": "冰",
            "Anemo": "风",
            "Dendro": "草",
        }
        try:
            elems = self.season_db.get_active_season().elements
            return "/".join(zh.get(e, e) for e in elems) if elems else "未知"
        except Exception:
            return "未知"

    def _consume_force_recognize_flag(self) -> bool:
        try:
            flag = pathlib.Path(__file__).resolve().parents[3] / "data" / "force_recognize.flag"
            if flag.exists():
                flag.unlink(missing_ok=True)
                self._last_screen_ocr_ms = 0.0
                self._last_team_setup_sig = ""
                self._log_live("force_recognize_flag consumed -> bypassing cache/cooldown")
                return True
        except Exception:
            pass
        return False

    def _maybe_detect_menu_screen(self, frame: Image.Image, now_ms: float, *, force: bool = False) -> None:
        if not force and self._grid_sig is not None and (now_ms - self._last_grid_check) < 120:
            return
        self._last_grid_check = now_ms
        sig = _menu_signature(frame)
        previous, self._previous_probe = self._previous_probe, sig
        with self._lock:
            # Ignore animated stars at the edges of the recruitment screen.
            region = 1 if self._last_screen_type == "partner_choice" else 0
            def delta(reference):
                return sum(abs(a - b) > 24 for a, b in zip(sig[region], reference[region]))

            queued = self._queued_menu
            busy = self._screen_ocr_in_flight or self._in_flight
            manual = force or bool(queued and queued.force)
            if not manual and self._grid_sig is not None:
                elapsed = now_ms - self._last_screen_ocr_ms
                misses = self._menu_misses
                cooldown = (9000, 450, 1500, 3000, 5000)[min(4, misses)]
                changed = delta(self._grid_sig) >= 20
                if not changed:
                    # A → B → A while A is still being read. Drop obsolete B.
                    self._queued_menu = None
                    if busy or elapsed < cooldown:
                        return
                elif misses >= 2 and not queued and elapsed < 1000 and previous and delta(previous) >= 20:
                    # A moving unknown scene must settle for one probe, or
                    # reach the deadline, before paying for another full OCR.
                    return
            if queued and not force and delta(queued.signature) < 20:
                return
            self._queued_menu = _MenuRead(frame.copy(), sig, now_ms, manual)
            job = self._take_menu_locked()
        if job:
            self._start_menu_read(job)

    def _take_menu_locked(self) -> _MenuRead | None:
        if self._screen_ocr_in_flight or self._in_flight or not self._queued_menu:
            return None
        job, self._queued_menu = self._queued_menu, None
        self._grid_sig = job.signature
        self._last_screen_ocr_ms = job.at_ms
        self._screen_ocr_in_flight = True
        return job

    def _start_menu_read(self, job: _MenuRead) -> None:
        threading.Thread(
            target=self._menu_screen_worker,
            args=(job.frame, job.force),
            name="theater-menu-ocr",
            daemon=True,
        ).start()

    def _extract_visible_chars(self, text: str) -> list[str]:
        if not text:
            return []
        found: list[str] = []
        seen: set[str] = set()
        catalog = getattr(self.adapter, "catalog", None)
        if catalog is None:
            return []
        for spec in getattr(catalog, "specs", ()):
            for alias in (spec.name, *spec.aliases):
                if alias and len(alias) >= 2 and alias in text:
                    label = spec.name or spec.name_en
                    if label and label not in seen:
                        seen.add(label)
                        found.append(label)
                    break
        return found

    def _extract_dynamic_slots(self, frame: Image.Image, boxes) -> list[dict]:
        """Extract ordered portrait slots using AvatarMatcher (zero hardcoded names)."""
        self._last_heavy_use_s = time.monotonic()
        try:
            import numpy as np
            rgb = np.asarray(frame.convert("RGB"))
            bgr = rgb[:, :, ::-1]
            crops = [bgr[b.y1:b.y2, b.x1:b.x2] for b in boxes if b.width > 8 and b.height > 8]
            if not crops:
                return []
            with self._matcher_lock:
                if self._avatar_matcher is None:
                    from pojun.core.avatar_matcher import AvatarMatcher

                    self._avatar_matcher = AvatarMatcher()
                matches = self._avatar_matcher.match_opening_row(crops)
            return [
                {
                    "slot": m.index,
                    "character_key": m.character_key,
                    "badge": m.badge_zh or None,
                    "disabled": m.is_disabled,
                    "engine": m.engine,
                }
                for m in matches
            ]
        except Exception:
            return []

    def _read_team_page(self, frame, layout, force):
        """Overlap portrait work with panel text, committing only after both agree on the page."""
        from concurrent.futures import ThreadPoolExecutor
        from .battle_team import read_battle_team
        from .roster_scan import scan_battle_roster

        thumb = future = pool = None

        def on_panel():
            nonlocal thumb, future, pool
            rect = layout.map_ref(123, 400, 956, 965).as_tuple()
            thumb = frame.resize((108, 72), Image.Resampling.BILINEAR, rect).convert("L").tobytes()
            old = self._battle_roster_cache.get("thumb")
            if not force and old and sum(abs(a-b)>20 for a,b in zip(old,thumb)) < 16:
                return
            pool = ThreadPoolExecutor(1, thread_name_prefix="team-roster")
            future = pool.submit(scan_battle_roster, frame, self.ocr)

        try:
            page = read_battle_team(frame, self.ocr, on_panel=on_panel)
            if not page:
                return None, []
            if future is None:
                return page, self._battle_roster_cache["roster"]
            roster = future.result()
            if roster:
                self._battle_roster_cache = dict(thumb=thumb, roster=roster)
            return page, roster
        finally:
            if pool is not None:
                pool.shutdown()

    def _menu_screen_worker(self, frame_copy: Image.Image, force: bool = False) -> None:
        step: LiveStep | None = None
        missed = False
        try:
            w, h = frame_copy.size
            res_adapter = ResolutionAdapter(w, h)
            header_crop = frame_copy.crop(res_adapter.header_box().as_tuple())
            started = time.monotonic()
            previous = getattr(self, "_partner_samples", None)
            if previous:
                from .partner_choice import same_choice
                token, count, samples, stamp = previous
                if (not force and self._last_screen_type == "partner_choice"
                        and self._online.key is token and self._online._scope() == token[0]
                        and ((self._online.result is None and self._online.loading)
                             or getattr(self._online.result, "card_index", None) is not None)
                        and stamp == (self._uid, self._good_mtime)
                        and same_choice(samples, frame_copy, count)):
                    self._theater_until = time.monotonic()*1000 + 600000
                    self.diagnostics.emit("partner_reuse", scene=token[1], count=count,
                        elapsed_ms=round((time.monotonic()-started)*1000))
                    return
                self._partner_samples = None
            from .battle_detail import read_battle_detail
            from .monster_gallery import read_monsters
            from .partner_portraits import scan_battle_portraits
            team_page, roster = self._read_team_page(frame_copy, res_adapter, force)
            battle = team_page or read_battle_detail(frame_copy, self.ocr)
            if battle:
                self._observed_miss = None
                if getattr(self, "rotation_memory", None):
                    self.rotation_memory.reset_attempt()
                self._theater_until = time.monotonic()*1000 + 600000
                self._last_heavy_use_s = time.monotonic()
                kind = "team" if team_page else "detail"
                battle["enemies"] = read_monsters(frame_copy, kind)
                if not team_page and self._event_data and self._event_data.get("act"):
                    battle["act"] = self._event_data["act"]
                if self._event_data and self._event_data.get("act")==battle.get("act"):
                    for field in ("blessing_level","blessing_levels"):
                        if self._event_data.get(field) is not None and battle.get(field) is None:
                            battle[field] = self._event_data[field]
                if self._buff_history:
                    battle["inferred_blessing_cards"] = list(self._buff_history)
                previous = self._battle_context
                if (team_page and self._last_screen_type == "battle_team" and
                        previous.get("act") == battle.get("act") and previous.get("enemies")
                        and not any(battle["enemies"]) and previous.get("objective")
                        and previous["objective"] != battle.get("objective")
                        and previous["objective"].startswith(battle.get("objective") or "")):
                    self.diagnostics.emit("battle_transition",reason="敌人和目标同时缺失，沿用上帧")
                    self._last_screen_ocr_ms = -1e9
                    return
                self._update_encounter(battle, team_roster=roster if team_page and not force else None)
                if self._last_screen_type != "battle_team" or not team_page:
                    self._team_reading = None
                self._last_screen_type = "battle_" + kind
                if team_page:
                    from .selected_party import read_selected_party
                    chosen = read_selected_party(frame_copy)
                else:
                    roster = scan_battle_portraits(frame_copy)
                available = {r["name"]:r for r in roster if r.get("name") and r.get("vigor")}
                # The selected-slot badge may obscure a previously identified guest.
                for n, card in available.items():
                    if card.get("trial") or card.get("is_friend_support"):
                        self._guest_roles[n] = "试用" if card.get("trial") else "助演"
                if team_page:
                    # Moving a card changes badges, not level or vigor. Those
                    # values remain fixed for the lifetime of a team screen.
                    identity = (battle.get("act"), tuple(battle.get("enemies", [])))
                    previous = self._team_reading
                    if previous and previous[0] == identity and not force:
                        baseline = previous[1]
                        if available.keys() <= baseline.keys():
                            available = baseline
                        else:
                            available = {name:baseline.get(name, card) for name,card in available.items()}
                    if len(available) >= 4:
                        self._team_reading = (identity, available)
                    self._track_selected(chosen if set(chosen) <= available.keys() else [])
                else:
                    self._track_selected([])
                if available:
                    self._record_seen(frame_copy, available)
                    available = self._remember_roster(available, detail=not team_page)
                facts = dict(battle, available=available, **self._read_builds(available,battle=True))
                for k in ("act","title","objective","star_challenge","star_seconds","stage_effect","advantage",
                          "enemies","enemy_level","enemy_state","blessing_effect","blessing_level","blessing_levels",
                          "inferred_blessing_cards"):
                    if self._battle_context.get(k):
                        facts[k] = self._battle_context[k]
                if "missed_challenge" in self._battle_context:
                    facts["missed_challenge"] = self._battle_context["missed_challenge"]
                if self._battle_context.get("combat_feedback"):
                    facts["combat_feedback"] = self._battle_context["combat_feedback"]
                brief = " · ".join(s for s in [f'第{battle["act"]}幕' if battle.get("act") else "",
                                   battle.get("advantage",""), f'{battle["star_seconds"]}秒' if battle.get("star_seconds") else ""] if s)
                pill = brief or battle.get("title","")
                self.diagnostics.emit("battle_ocr", scene=kind, facts=facts,
                                      elapsed_ms=round((time.monotonic()-started)*1000))
                labels = [f'{len(available)}人', "、".join(available)]
                retry = facts.get("missed_challenge") or {}
                retry_teams = retry.get("teams_below_goal") or [retry.get("team") or []]
                suggest_change = (len(available)>4 and self._selected
                                  and any(set(self._selected)==set(t) for t in retry_teams))
                alternate = getattr(self,"_alternate",None)
                if alternate:
                    scope, excluded = alternate
                    if (not team_page or scope!=(facts.get("act"),facts.get("title"),tuple(facts.get("enemies") or []))
                            or not set(excluded)<=available.keys()):
                        self._alternate = None
                    elif len(available)<=4:
                        self._alternate = None
                        step = LiveStep(False,"planning","只有四人可用 · 可调整手法或返回选卡",
                                        squad=list(excluded),stage_label="配队",source="在线规划",
                                        partner=dict(battle=battle,roster=roster))
                        return
                    elif not self._selected or set(self._selected)==set(excluded) or suggest_change:
                        facts["replace_team"] = list(excluded)
                        report = self._simulation_for(excluded)
                        if report and report.get("status")=="ok":
                            from .rotation_sim import for_planner
                            facts["simulation"] = for_planner(report)
                        suggest_change = True
                    else:
                        self._alternate = None
                if team_page and self._selected and not suggest_change:
                    self._online.leave()
                    if force and self._rotation_error:
                        self._rotation_for = ()
                        self._rotation_error = ""
                    self._prefetch_selected()
                    ordered = list(self._selected)
                    ready = self._coach.has_rotation(ordered)
                    preview = self._coach.preview(ordered)
                    tip = ((self._rotation_error or "起手") + " " + preview) if ready else self._rotation_error or "已选 4 人 · 在线规划手法"
                    if not ready and self._guide_preview and self._guide_preview[0] is self._rotation_for:
                        tip = "在线手法草案 · 按键校验中"
                    view = (self._selected, pill, tuple(battle["enemies"]), tip)
                    if view != self._locked_view or force:
                        self._locked_view = view
                        step = LiveStep(False, "planning", tip, squad=ordered, stage_label="已选阵容",
                                        source="在线规划", boss_counter_tip=pill, partner=dict(battle=battle,roster=roster))
                    return
                if len(available) < 4:
                    self._online.leave()
                    step = LiveStep(False, "planning", f"只读到 {len(available)} 人 · 需要 4 人",
                                    detail="、".join(available), source="在线规划", stage_label="配队",
                                    boss_counter_tip=pill)
                else:
                    step = self._online.submit("配队", facts, labels, pill, dict(battle=battle,roster=roster), force)
                    if self._online.result is not None:
                        self._prefetch_selected()
                return
            self._track_selected([])
            self._alternate = None
            from .settlement import read_settlement
            from .event_reader import visible_events, needs_event_recheck
            events = visible_events(frame_copy,res_adapter,self.ocr,self._event_tiles,
                                    force or getattr(self, "_event_candidate", None) is not None)
            settlement = None if events else read_settlement(frame_copy, self.ocr)
            choice = None if events else settlement or read_partner_choice(frame_copy, self.ocr)
            partner = None if events else choice or read_partner_detail(frame_copy, self.ocr)
            if partner:
                from .partner_portraits import scan_available_portraits, scan_partner_portraits
                self._last_heavy_use_s = time.monotonic()
                self._theater_until = time.monotonic()*1000 + 600000
                self._last_screen_type = "partner_choice" if choice else "partner_detail"
                index = None
                if choice:
                    available = choice.get("available_cards") if settlement else scan_available_portraits(frame_copy)
                    available = available or []
                    partner["available_cards"] = available
                    names = [c["name"] for c in available]
                    if available and all(names):
                        self._record_seen(frame_copy, {c["name"]:c for c in available})
                        self._remember_roster({c["name"]:c for c in available})
                    if settlement and settlement.get("time"):
                        self._last_result = dict(elapsed=settlement["time"])
                    if names and all(names):
                        self._opening = names
                    cards = choice["cards"]
                    title = "演出结算" if settlement else "伙伴招募"
                    tip = "候选未读全 · 暂缓选择"
                    line = "   ".join(card_label(c) for c in cards)
                    energy = sum(c["vigor"] or 0 for c in available)
                    pill = f"可出战 {len(names)} 人 · 活力 {energy}" if names else ""
                    if settlement and settlement.get("time"):
                        pill = f'{settlement["time"]} · {len(names)}人 · 活力{energy}'
                    detail = "候选 " + line + "\n可出战 " + "、".join(n or "?" for n in names)
                else:
                    self._online.leave()
                    names = scan_partner_portraits(frame_copy)
                    partner["standby"] = names
                    title = "伙伴详情"
                    tip = partner["title"]
                    if partner.get("draw") and partner.get("choose"):
                        tip += f' · 随机 {partner["draw"]} 选 {partner["choose"]}'
                    cost, flowers = partner["cost"], partner["flowers"]
                    line = "、".join(n or "?" for n in names)
                    detail = "待命候选 " + line
                    pill = f'可出战 {partner["available"]} 人' if partner["available"] is not None else ""
                    if cost is not None and flowers is not None:
                        pill += f" · 花 {flowers} → {flowers-cost}" if flowers >= cost else " · 花不足"
                self.diagnostics.emit("partner", scene=title, readings=partner,
                                      elapsed_ms=round((time.monotonic()-started)*1000))
                if choice:
                    if settlement and settlement.get("next_only"):
                        self._online.leave()
                        step = LiveStep(False, "planning", "演出成功 · 点击下一步", detail="本场阵容 "+"、".join(names),
                                        stage_label=title,source="hud",boss_counter_tip=pill)
                        return
                    if (choice["complete"] and choice["choose"] == 1 and cards
                            and all(c["name"] and c["level"] for c in cards)
                            and len({c["name"] for c in cards}) == len(cards)):
                        pool = {c["name"]:c for c in [*available,*cards] if c.get("name")}
                        if settlement:
                            self._pending_partners = ([c["name"] for c in cards], None)
                        else:
                            self._pending_partners = ([c["name"] for c in cards], (self._event_data or {}).get("act"))
                        context = {}
                        if not settlement and self._event_data:
                            context = {k:self._event_data[k] for k in ("act","blessing_level","blessing_levels")
                                       if k in self._event_data}
                        if self._buff_history:
                            context["inferred_blessing_cards"] = list(self._buff_history)
                        step = self._online.submit(title, dict(options=cards, available=[c for c in available if c.get("name")],
                                                               **context, **self._read_builds(pool)),
                                                   [card_label(c) for c in cards], pill, partner, force)
                        if not settlement and self._online.key and self._online.key[1] == title:
                            from .partner_choice import choice_samples
                            slots = choice.get("slots", len(cards))
                            self._partner_samples = (self._online.key, slots,
                                choice_samples(frame_copy, slots), (self._uid, self._good_mtime))
                        return
                    self.diagnostics.emit("incomplete", scene=title, reason=tip, readings=choice)
                    if (self._online.key and not force and self._last_step.partner
                            and self._last_step.stage_label == title and cards
                            and len(cards) == len(self._last_step.partner.get("cards", []))
                            and all(not c.get("name") or c["name"] == prior.get("name")
                                    for c,prior in zip(cards,self._last_step.partner["cards"]))):
                        return
                    self._online.leave()
                step = LiveStep(False, "planning", tip, detail=detail, card_index=index,
                                source="在线规划", uid=self._uid, uid_locked=bool(self._uid),
                                stage_label=title, boss_counter_tip=pill, partner=partner)
                self._log_live(f"partner_read {tip} {line} {pill} ms={(time.monotonic()-started)*1000:.0f}")
                return
            fast_names = []
            confirm = None if events else scan_confirmation(frame_copy, self.ocr)
            if confirm:
                self._last_heavy_use_s = time.monotonic()
                self._last_confirm = confirm
                self._opening = [c["name"] for c in confirm["opening"]]
                self._remember_roster({c["name"]:c for c in confirm["opening"] if c.get("name")})
                fast_names = [c["name"] for c in confirm["opening"] + confirm["standby"]]
            elif not events and (frame_copy.getpixel((int(w*.048),int(h*.45)))[0] > 150 and
                    frame_copy.getpixel((int(w*.51),int(h*.55)))[0] > 145):
                fast_names = scan_roster(frame_copy)
                if fast_names:
                    self._last_heavy_use_s = time.monotonic()
            if confirm:
                header_text = "确认开始"
            elif len(fast_names) >= 3:
                header_text = "队伍配置"
            else:
                events = events or read_event_screen(frame_copy, self.ocr)
                if events:
                    self._last_heavy_use_s = time.monotonic()
                    if self._event_roster:
                        act, prior, stamp = self._event_roster
                        self._event_roster = None
                        if (act == events.get("act") and not self._planning_roster
                                and time.monotonic()-stamp < 120):
                            self._remember_roster(prior)
                            self.diagnostics.emit("event_roster_restored",act=act,count=len(prior))
                    if self._last_screen_type != "card_select":
                        self._online.leave()
                    if (self._last_screen_type == "card_select" and self._event_data
                            and self._event_data["options"] == events["options"]
                            and self._event_data.get("act") == events.get("act")
                            and self._event_data.get("flowers") == events.get("flowers")):
                        events["costs"] = [new if new is not None else old for new, old in
                                           zip(events["costs"],self._event_data["costs"])]
                    enemies = read_monsters(frame_copy, "events")
                    events["enemies"] = enemies
                    prior = self._event_data if self._last_screen_type == "card_select" else None
                    if (not force and prior and prior.get("act")==events.get("act")
                            and prior["options"] == events["options"] and events.get("flowers") is None):
                        events["flowers"] = prior.get("flowers")
                    if (not force and needs_event_recheck(prior,events)
                            and self._event_candidate != events):
                        self._event_candidate = events.copy()
                        self._last_screen_ocr_ms = -1e9
                        self.diagnostics.emit("event_recheck", scene="选卡",
                            fields=[k for k in ("options","costs","flowers","enemies")
                                    if prior.get(k)!=events.get(k)])
                        return
                    self._event_candidate = None
                    self._observe_event_progress(events, time.monotonic()*1000)
                    changed = events != self._event_data or self._last_screen_type != "card_select"
                    if self._event_data and (events.get("act") or 0)>0 and events["act"]<(self._event_data.get("act") or 0):
                        self._buff_history = []
                    if increase := blessing_changes(self._event_data,events):
                        if increase not in self._buff_history:
                            self._buff_history.append(increase)
                    self._last_screen_type = "card_select"
                    if not changed and not force and not self._event_retry:
                        return
                    self._theater_until = time.monotonic() * 1000 + 600000
                    costs = events.get("costs", [])
                    if None in costs or len(costs)!=len(events["options"]) or events.get("act") is None:
                        self.diagnostics.emit("partial", scene="选卡", readings=events, reason="幕次或花费缺失")
                        if not force and changed and not self._event_retry:
                            self._event_retry = True
                            self._last_screen_ocr_ms = -1e9
                            if not self._online.key:
                                step = LiveStep(False, "planning", "已读到卡牌 · 核对幕次和花费",
                                                detail="  ".join(events["options"]), source="在线规划",
                                                stage_label="选卡")
                            return
                        self._event_retry = False
                        return
                    self._event_data = events
                    self._event_retry = False
                    preview = read_monsters(frame_copy, "boss_preview")
                    if any(preview):
                        self._boss_preview = preview
                    labels = [label + ((" 免费" if costs[i] == 0 else f"{costs[i]:+d}") if i < len(costs) and costs[i] is not None else "")
                              for i,label in enumerate(events["options"])]
                    pill = f"第 {events['act']} 幕" if events.get("act") else ""
                    if events.get("flowers") is not None:
                        pill += f" · 花 {events['flowers']}"
                    facts = dict(options=events["options"], enemies=enemies, costs=costs, act=events.get("act"),
                                 flowers=events.get("flowers"), last_seen_available=self._opening)
                    for field in ("blessing_level","blessing_levels"):
                        if field in events:
                            facts[field] = events[field]
                    pending = getattr(self, "_pending_partners", None)
                    if pending:
                        candidates, act = pending
                        if act not in (None,events.get("act")) or set(candidates).intersection(self._opening):
                            self._pending_partners = None
                        else:
                            facts["unconfirmed_recruit_options"] = candidates
                            self._pending_partners = candidates, events.get("act")
                    facts["planned_final_act"] = self.config.max_act
                    if self._buff_history:
                        facts["inferred_blessing_cards"] = list(self._buff_history)
                    self.diagnostics.emit("event_ocr", scene="选卡", facts=facts,
                                          elapsed_ms=round((time.monotonic()-started)*1000))
                    step = self._online.submit("选卡", facts, labels, pill,
                                               dict(events=events["options"], enemies=enemies), force)
                    return
                strips = [_strip(frame_copy, res_adapter.map_ref(*rect, anchor="top_left").as_tuple())
                          for rect in ((137, 16, 303, 49), (136, 25, 247, 69))]
                matches = _recognize(self.ocr, strips)
                header_text = next((t for t in matches.values() if
                                    self._scene_gate.classify_raw(t).id != "unknown"), "")
                if not header_text:
                    # The slow fallback must not hold up a newer screen.
                    if not force and self._queued_menu is not None:
                        missed = True
                        return
                    lo, hi = header_crop.convert("L").getextrema()
                    if force or hi - lo >= 24 or getattr(self.ocr, "_custom_fn", None):
                        header_text = self._read_crop_safe(header_crop)
                    if not force and self._queued_menu is not None:
                        missed = True
                        return
            self._online.leave()
            header_text = re.sub(r"\s+", "", header_text)
            header_rule = self._scene_gate.classify_raw(header_text, "")
            skip_mode_ocr = bool(fast_names) or header_rule.id in (
                "theater_home",
                "difficulty_select",
                "unknown",
                "arcana_challenge",
                "summary",
                "stage_card_select",
            )
            mode_text = ""
            if not skip_mode_ocr:
                mx1, my1, mx2, my2 = _MODE_CROP
                mode_crop = frame_copy.crop((int(w * mx1), int(h * my1), int(w * mx2), int(h * my2)))
                mode_text = self._read_crop_safe(mode_crop)
            combined = f"{header_text} {mode_text}"
            uid_txt = self._uid or "识别中"
            elem_txt = self._season_elements_zh()
            gate_dec = self._scene_gate.evaluate(header_text, mode_text, force=force or
                header_rule.id == "theater_home" or len(fast_names) >= 3)
            state = gate_dec.state
            if gate_dec.debounced:
                # SceneGate needs another observation even if the screen is static.
                self._last_screen_ocr_ms = -1e9
            self.diagnostics.emit("scene", scene=state, header=header_text[:36], portraits=len(fast_names),
                                  reason="页面标题和候选区均未匹配" if state=="unknown" else "",
                                  elapsed_ms=round((time.monotonic()-started)*1000))
            if state in ("stage_card_select", "arcana_challenge", "team_setup", "run_confirm_modal"):
                self._theater_until = time.monotonic() * 1000 + 600000
            elif state in ("summary", "difficulty_select"):
                self._theater_until = -1e9
            self._log_live(
                f"menu_ocr size={w}x{h} ({res_adapter.aspect_class}) uid={uid_txt} "
                f"state={state} header_state={header_rule.id} "
                f"mode_ocr={'skip' if skip_mode_ocr else 'run'} "
                f"header={header_text!r} forbid_card={gate_dec.forbid_card_ocr}"
            )

            team_header_keys = _TEAM_HEADER_KEYS
            is_team_confirm_modal = bool(confirm) or _TEAM_CONFIRM_MODAL_KEY in combined or state == "run_confirm_modal"
            if header_rule.id == "theater_home":
                if self._last_screen_type != "theater_home":
                    self._online.reset_run()
                    self._party_reader.forget()
                    self._battle_context = {}
                    self._rotation_error = ""
                    self._locked_view = None
                    self._rotation_bank.clear()
                    self._burst_reviews.clear()
                    if self.rotation_memory:
                        self.rotation_memory.clear()
                    self._rotation_for = ()
                    self._coach.set_online_rotation([], [])
                self._seen_new_run = True
                self._guest_roles.clear()
                self._team_plan = None
                self._battle_builds = {}
                self._sim_builds = {}
                self._sim_result = None
                self._sim_cache.clear()
                self._boss_preview = []
                self._last_screen_type = "theater_home"
                self._visible_roster.clear()
                self._planning_roster = []
                self._detail_roster = None
                self._event_data = None
                self._pending_partners = None
                self._buff_history = []
                self._event_tiles.clear()
                self._event_roster = None
                self._last_result = None
                self._opening = []
                self._last_confirm = None
                self._last_team_setup_sig = ""
                self._theater_until = -1e9
                step = LiveStep(False, "planning", "选择右下「演出准备」进入难度选择",
                                detail="左下可查看助演阵容和演出回顾", source="gate",
                                uid=self._uid, uid_locked=bool(self._uid), stage_label="剧诗主页")
            elif state == "difficulty_select" or (
                not is_team_confirm_modal
                and (
                    any(k in header_text for k in _DIFFICULTY_HEADER_KEYS)
                    or (
                        any(k in combined for k in _DIFFICULTY_MODE_KEYS)
                        and not any(k in header_text for k in team_header_keys)
                    )
                )
            ):
                self._last_screen_type = "difficulty_select"
                if "月谕" in combined:
                    mode_label = "月谕模式 (28-32人)"
                elif "卓越" in combined:
                    mode_label = "卓越模式 (22-26人)"
                else:
                    mode_label = "请选择模式"
                try:
                    season = self.season_db.get_active_season()
                    boss_stages = [st for st in season.stages if st.is_boss]
                    boss_tip = f"本期共 {len(boss_stages)} 场 Boss 幕（含圣牌挑战）" if boss_stages else "完成 12 场演出可抽取月谕圣牌"
                    season_title = season.display_name or season.season_id
                except Exception:
                    boss_tip = "完成 12 场演出可抽取月谕圣牌"
                    season_title = "当前赛季"
                detail_lines = [
                    f"• 当前界面：难度选择 · {mode_label}",
                    f"• 账号 UID：{uid_txt}",
                    f"• 本期赛季：{season_title}（元素：{elem_txt}）",
                    f"• 提示：{boss_tip}",
                    "• 下一步：确认模式后点击右下角「队伍配置」",
                ]
                step = LiveStep(
                    in_combat=False,
                    brain="planning",
                    summary=f"{mode_label} · {elem_txt} · 点右下「队伍配置」",
                    detail="\n".join(detail_lines),
                    source="hud",
                    uid=self._uid,
                    uid_locked=bool(self._uid),
                    stage_label="难度选择",
                )
            elif header_rule.id in ("team_setup", "run_confirm_modal") or any(k in header_text for k in team_header_keys) or any(
                k in mode_text for k in _TEAM_SETUP_MODE_KEYS
            ):
                self._last_screen_type = "team_setup"
                if not fast_names and not is_team_confirm_modal:
                    fast_names = scan_roster(frame_copy)
                ix1, iy1, ix2, iy2 = _INVITE_CROP
                rx1, ry1, rx2, ry2 = _ROSTER_CROP
                sx1, sy1, sx2, sy2 = _SIDEBAR_CROP
                invite_crop = frame_copy.crop((int(w * ix1), int(h * iy1), int(w * ix2), int(h * iy2)))
                roster_crop = frame_copy.crop((int(w * rx1), int(h * ry1), int(w * rx2), int(h * ry2)))
                sidebar_crop = frame_copy.crop((int(w * sx1), int(h * sy1), int(w * sx2), int(h * sy2)))
                invite_text = "" if fast_names else self._read_crop_safe(invite_crop)
                roster_text = "" if fast_names else self._read_crop_safe(roster_crop)
                sidebar_text = "" if fast_names else self._read_crop_safe(sidebar_crop)
                cards = (confirm["opening"] + confirm["standby"] if confirm else
                         scan_roster_details(frame_copy, self.ocr) if fast_names else [])
                extra_slots = read_extra_slots(frame_copy, self.ocr) if cards and not confirm else None
                for card in cards:
                    name = card["name"]
                    old = self._visible_roster.get(name, {})
                    if not card["level"]:
                        card["level"] = old.get("level")
                    self._visible_roster[name] = {**old, **card}
                for name in fast_names:
                    self._visible_roster.setdefault(name, {})
                self._record_seen(frame_copy, {c["name"]:c for c in cards if c.get("name")})
                levels = {n:c["level"] for n,c in self._visible_roster.items() if c.get("level")}
                selected = [n for n,c in self._visible_roster.items() if c.get("selected")]
                ocr_chars = list(self._visible_roster) or self._extract_visible_chars(f"{invite_text} {roster_text} {sidebar_text}")
                ocr_side_chars = self._extract_visible_chars(invite_text)

                season = self.season_db.get_active_season()
                trial_chars = list(season.opening_characters or [])
                special_guests = list(season.special_guests or [])
                self._observe_notes([*trial_chars, *ocr_chars])
                acct = self.store.get_account(self._uid) if self._uid else None
                own_db_chars = [c.key for c in acct.characters if "trial_opening" not in c.tags] if acct else []

                sig = f"{self._uid}|{season.season_id}|{state}|{ocr_chars}|{fast_names}|{selected}|{levels}|{extra_slots}|{len(own_db_chars)}"
                now_ms = time.monotonic() * 1000.0
                if force or sig != self._last_team_setup_sig:
                    self._last_team_setup_sig = sig
                    self._last_team_setup_ms = now_ms
                    cached_decision = None if force else self._team_setup_cache.get(sig)
                    if cached_decision is not None:
                        decision = cached_decision
                    else:
                        # Immediately update UI to 队伍配置 BEFORE blocking on the DeepSeek call!
                        loading_step = LiveStep(
                            in_combat=False,
                            brain="planning",
                            summary=f"队伍配置已识别（{elem_txt}）· 开幕推荐推理中…",
                            detail=(
                                f"• 当前界面：队伍配置 · UID {uid_txt}\n"
                                f"• 正在生成当前开幕角色与第 1 幕配队建议…"
                            ),
                            source="deepseek_loading",
                            uid=self._uid,
                            uid_locked=bool(self._uid),
                            stage_label="队伍配置",
                        )
                        with self._lock:
                            self._pending = loading_step
                        opening_slots_dyn = confirm["opening"] if confirm else [] if not is_team_confirm_modal else self._extract_dynamic_slots(
                            frame_copy, res_adapter.confirm_opening_slots()
                        )
                        standby_front_dyn = confirm["standby"] if confirm else [] if not is_team_confirm_modal else self._extract_dynamic_slots(
                            frame_copy, res_adapter.confirm_standby_front_row()
                        )
                        active_pool_dyn = [
                            str(s.get("character_key") or s.get("name") or "").strip()
                            for s in opening_slots_dyn
                            if not s.get("disabled")
                            and str(s.get("character_key") or s.get("name") or "").strip()
                            and str(s.get("character_key")).lower() != "unknown"
                        ]
                        standby_pool_dyn = [
                            str(s.get("character_key") or s.get("name") or "").strip()
                            for s in standby_front_dyn
                            if str(s.get("character_key") or s.get("name") or "").strip()
                            and str(s.get("character_key")).lower() != "unknown"
                        ]
                        target_uid = self._uid
                        progress = self.progress or LiveTheaterProgress(
                            uid=target_uid, season_id=season.season_id
                        )
                        friend_sup = [
                            str(x).strip()
                            for x in (
                                getattr(progress, "friend_support", ""),
                                self.config.friend_support,
                            )
                            if x and str(x).strip()
                        ]
                        support_list = list(dict.fromkeys([*friend_sup, *ocr_side_chars]))
                        extra = {
                            "season_pairs": self.planning_pairs([*trial_chars, *ocr_chars]),
                            "trial_characters": trial_chars,
                            "trial_opening_characters": trial_chars,
                            "support_characters": support_list,
                            "special_guests_and_support": support_list,
                            "own_db_characters": own_db_chars,
                            "visible_screen_ocr_characters": ocr_chars,
                            "visible_levels": levels,
                            "selected_standby": selected,
                            "visible_special_guests": [n for n,c in self._visible_roster.items() if c.get("special")],
                            "visible_invite_raw_text": invite_text[:300],
                            "visible_roster_raw_text": roster_text[:600],
                            "visible_sidebar_raw_text": sidebar_text[:500],
                            "scene_gate_state": "run_confirm_modal" if is_team_confirm_modal else "team_setup",
                            "disabled_special_guests": [] if fast_names else [
                                s
                                for s in self._extract_dynamic_slots(
                                    frame_copy, res_adapter.team_setup_special_guest_slots()
                                )
                                if s.get("disabled")
                            ],
                            "opening_slots_dynamic": opening_slots_dyn,
                            "standby_front_dynamic": standby_front_dyn,
                            "season_elements": list(season.elements),
                            "uid": uid_txt,
                        }
                        if active_pool_dyn:
                            extra["active_pool"] = active_pool_dyn
                        if standby_pool_dyn:
                            extra["standby_pool"] = standby_pool_dyn
                        self._log_live(
                            f"team_setup_call uid={uid_txt} db={len(own_db_chars)} ocr_chars={ocr_chars[:12]} trial={trial_chars}"
                        )
                        decision = self.analyst.analyze_live_decision(
                            store=self.store,
                            uid=target_uid,
                            progress=progress,
                            screen_type="team_setup",
                            card_options=[],
                            db=self.season_db,
                            extra_context=extra,
                        )
                        if decision.source == "deepseek":
                            if len(self._team_setup_cache) >= 32:
                                self._team_setup_cache.clear()
                            self._team_setup_cache[sig] = decision
                        # Keep global_plan strictly in background log/cache (never render to foreground overlay)
                        gp_len = len(getattr(decision, "global_plan", "") or "")
                        self._log_live(
                            f"team_setup_done source={decision.source} latency={decision.latency_ms}ms "
                            f"verdict={decision.short_verdict!r} squad={decision.recommended_squad} "
                            f"global_plan_len={gp_len} err={decision.error!r}"
                        )
                    if decision.recommended_squad and hasattr(self.adapter, "set_party"):
                        self.adapter.set_party(decision.recommended_squad[:4])
                    squad_txt = "、".join(decision.recommended_squad[:4])
                    source_label = {
                        "deepseek": "DeepSeek",
                        "error": "网关异常/未连接",
                        "offline-rules": "离线规则",
                    }.get(decision.source, decision.source or "未连接")
                    detail_lines = [
                        f"• 当前界面：队伍配置 · UID {uid_txt}（{elem_txt}）",
                        f"• 识别到角色（DB {len(own_db_chars)} / 屏幕OCR {len(ocr_chars)}）：{'、'.join(ocr_chars[:12]) if ocr_chars else '未识别到具体角色名'}",
                        f"• 开幕/试用：{'、'.join(trial_chars) if trial_chars else '以屏幕「试用」角标为准'}",
                        f"• 特邀/助演：{'、'.join(special_guests or ocr_side_chars) if (special_guests or ocr_side_chars) else '优先借满命主C'}",
                        f"• 决策来源：{source_label}" + (f" · {decision.latency_ms:.0f}ms" if decision.latency_ms else ""),
                    ]
                    if squad_txt:
                        detail_lines.append(f"• 优先编入：{squad_txt}")
                    if decision.detailed_reasoning:
                        detail_lines.append(decision.detailed_reasoning)
                    if decision.error:
                        detail_lines.append(f"• 网关错误：{decision.error}")
                    if confirm:
                        self._opening = [c["name"] for c in confirm["opening"]]
                    step = LiveStep(
                        in_combat=False,
                        brain="planning",
                        summary=(f"额外待命 {extra_slots[0]}/{extra_slots[1]} 已满 · 可前往挑战"
                                 if extra_slots and extra_slots[0] == extra_slots[1] else decision.short_verdict),
                        detail="\n".join(detail_lines),
                        source=decision.source,
                        squad=(decision.start_4 + decision.keep_2 if decision.start_4 else decision.recommended_squad),
                        decision=decision,
                        uid=self._uid,
                        uid_locked=bool(self._uid),
                        stage_label="试用预案" if not is_team_confirm_modal else "开幕推荐",
                        boss_counter_tip=(f"开幕 {len(self._opening)} 人" if confirm else
                                          f"已读 {len(ocr_chars)} 人 · 已选 {len(selected)}" if ocr_chars else ""),
                    )
                    self._log_live(f"vision_roster n={len(ocr_chars)} visible={len(fast_names)} ms={(time.monotonic()-started)*1000:.0f}")
            elif state == "arcana_challenge":
                self._last_screen_type = "arcana_challenge"
                viewing = "月谕圣牌" in (header_text or "")
                title = "月谕圣牌" if viewing else "圣牌挑战"
                guidance = ("核对已抽圣牌与效果 · 按画面确认" if viewing else
                            "进终幕前核对未完成挑战 · 预留四人活力")
                self._log_live(
                    f"scene_gate_state=arcana_challenge uid={uid_txt} header={header_text!r} card_ocr=skipped"
                )
                step = LiveStep(
                    in_combat=False,
                    brain="planning",
                    summary=f"{title} · {guidance}",
                    detail=(
                        f"• 当前界面：{title} · UID {uid_txt}\n"
                        f"• 标题识别：{header_text or title}\n"
                        f"• {guidance}"
                    ),
                    source="gate",
                    uid=self._uid,
                    uid_locked=bool(self._uid),
                    stage_label=title,
                )
            elif state == "summary":
                self._last_screen_type = "summary"
                self._log_live(
                    f"scene_gate_state=summary uid={uid_txt} header={header_text!r} card_ocr=skipped"
                )
                step = LiveStep(
                    in_combat=False,
                    brain="planning",
                    summary=f"演出结算 · {elem_txt}",
                    detail=(
                        f"• 当前界面：结算画面 · UID {uid_txt}\n"
                        f"• 标题识别：{header_text or '演出结算'}\n"
                        "• 已互斥跳过选卡 OCR，等待下一轮或返回大世界。"
                    ),
                    source="gate",
                    uid=self._uid,
                    uid_locked=bool(self._uid),
                    stage_label="结算",
                )
            elif (
                state == "stage_card_select"
                or any(k in header_text for k in _CARD_SELECT_HEADER_KEYS)
            ) and not gate_dec.forbid_card_ocr:
                self._last_screen_type = "card_select"
                if detect_card_screen_heuristic(frame_copy):
                    card_options, backend = self._read_cards(frame_copy)
                    if card_options:
                        step = self._run_analysis(card_options, backend)
                        step.uid = self._uid
                        step.uid_locked = bool(self._uid)
                        step.stage_label = "选卡"
            else:
                missed = True
                if force or self._last_screen_type != "idle":
                    self._last_screen_type = "idle"
                    step = LiveStep(
                        in_combat=False,
                        brain="planning",
                        summary=f"等待剧诗界面 · {elem_txt}",
                        detail=(
                            f"• 当前画面：{header_text or '未识别到剧诗标题'}\n"
                            "• 支持自动互斥识别：难度选择 → 队伍配置 → 选卡 → 战斗。"
                        ),
                        source="gate",
                        uid=self._uid,
                        uid_locked=bool(self._uid),
                        stage_label="待命",
                    )
        except Exception as exc:
            missed = True
            self.diagnostics.emit("error", scene="menu", reason=type(exc).__name__, message=str(exc)[:120])
            step = LiveStep(False,"planning",f"读图异常 · {type(exc).__name__}",source="在线规划",stage_label="在线错误")
            self._log_live(f"menu_ocr_error: {type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self._menu_misses = min(4, self._menu_misses + 1) if missed else 0
                if step is not None:
                    self._pending = step
                self._screen_ocr_in_flight = False
                job = self._take_menu_locked()
            if job:
                self._start_menu_read(job)

    def _read_cards(self, frame: Image.Image) -> tuple[list[str], str]:
        if not self.config.ocr_enabled:
            return [], "disabled"
        ocr_result = self.ocr.read_event_cards(frame, num_cards=self.config.card_count)
        texts = [t for t in ocr_result.texts if t]
        return (texts if len(texts) >= 2 else []), ocr_result.backend

    def _analyze_card_screen(self, frame: Image.Image) -> LiveStep:
        if not self._uid:
            self._last_step = LiveStep(
                in_combat=False,
                brain="planning",
                summary="正在核对账号 · 请保持右下角 UID 可见",
                detail="右下角 UID 水印 OCR 尚未命中。首次使用可运行 configure_gateway.py 并放入 GOOD JSON。",
                source="account",
            )
            return self._last_step

        if self.config.blocking_analysis:
            card_options, backend = self._read_cards(frame)
            return self._run_analysis(card_options, backend)

        with self._lock:
            if self._in_flight:
                return LiveStep(
                    in_combat=False,
                    brain="planning",
                    summary="大脑分析中 · 请稍候",
                    detail="后台线程正在执行卡牌 OCR 与 DeepSeek 演算；出结果后自动刷新。",
                    source="deepseek",
                )
            self._in_flight = True

        frame_copy = frame.copy()
        threading.Thread(
            target=self._analysis_worker,
            args=(frame_copy,),
            name="theater-big-brain",
            daemon=True,
        ).start()
        return LiveStep(
            in_combat=False,
            brain="planning",
            summary="大脑分析中 · 约 6-10 秒",
            detail="后台线程正在执行卡牌 OCR 与 DeepSeek 演算；主界面不卡顿，出结果后自动替换。",
            source="deepseek",
        )

    def _analysis_worker(self, frame_copy: Image.Image) -> None:
        step: LiveStep | None = None
        try:
            card_options, backend = self._read_cards(frame_copy)
            step = self._run_analysis(card_options, backend)
        except Exception as exc:  # never let a worker kill the overlay
            step = LiveStep(
                in_combat=False,
                brain="planning",
                summary="大脑分析异常 · 已保留上一结论",
                detail=f"{type(exc).__name__}: {exc}",
                source="error",
            )
        finally:
            with self._lock:
                if step is not None:
                    self._pending = step
                self._in_flight = False
                job = self._take_menu_locked()
            if job:
                self._start_menu_read(job)

    def _run_analysis(
        self,
        card_options: list[str],
        backend: str,
        *,
        extra_context: dict | None = None,
    ) -> LiveStep:
        season = self.season_db.get_active_season()
        progress = self.progress or LiveTheaterProgress(
            uid=self._uid, season_id=season.season_id
        )
        trial_chars = list(season.opening_characters or [])
        friend_sup = [
            str(x).strip()
            for x in (
                getattr(progress, "friend_support", ""),
                self.config.friend_support,
            )
            if x and str(x).strip()
        ]
        support_list = list(dict.fromkeys(friend_sup))
        acct = self.store.get_account(self._uid) if self._uid else None
        own_db_chars = [c.key for c in acct.characters if "trial_opening" not in c.tags] if acct else []
        merged_extra: dict = {
            "trial_characters": trial_chars,
            "trial_opening_characters": trial_chars,
            "support_characters": support_list,
            "special_guests_and_support": support_list,
            "own_db_characters": own_db_chars,
            "season_elements": list(season.elements),
            "uid": self._uid or "识别中",
            "card_ocr_backend": backend,
        }
        if extra_context:
            merged_extra.update(extra_context)
        decision = self.analyst.analyze_live_decision(
            store=self.store,
            uid=self._uid,
            progress=progress,
            screen_type="card_select" if card_options else "non_combat",
            card_options=card_options,
            db=self.season_db,
            extra_context=merged_extra,
        )
        self.progress = progress

        # Sync brain-recommended squad directly to the combat small brain!
        if decision.recommended_squad and hasattr(self.adapter, "set_party"):
            self.adapter.set_party(decision.recommended_squad[:4])

        squad = "、".join(decision.recommended_squad[:4])
        pick = f"选第{decision.recommended_card_index + 1}张" if decision.recommended_card_index is not None else ""
        source_label = {
            "deepseek": "DeepSeek",
            "error": "网关异常/未连接",
            "offline-rules": "离线规则",
        }.get(decision.source, decision.source or "未连接")
        detail_lines = [
            f"• 当前进度：第{progress.current_act}/{progress.max_act}幕 · 花 {progress.fantasia_flowers}",
            f"• 卡牌 OCR（{backend}）：{' / '.join(card_options) if card_options else '未读到标题'}",
            f"• 决策来源：{source_label}" + (f" · {decision.latency_ms:.0f}ms" if decision.latency_ms else ""),
        ]
        if pick:
            detail_lines.append(f"• 建议：{pick}")
        if squad:
            detail_lines.append(f"• 推荐配队：{squad}")
        if decision.detailed_reasoning:
            detail_lines.append(decision.detailed_reasoning)
        if decision.error:
            detail_lines.append(f"• 网关错误：{decision.error}")

        return LiveStep(
            in_combat=False,
            brain="planning",
            summary=decision.short_verdict,
            detail="\n".join(detail_lines),
            source=decision.source,
            squad=decision.recommended_squad,
            card_index=decision.recommended_card_index,
            decision=decision,
        )
