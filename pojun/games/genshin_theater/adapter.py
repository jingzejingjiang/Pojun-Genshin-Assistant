"""Genshin Impact Imaginarium Theater GameAdapter implementation."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from PIL import Image

from ...core.plugin import ActionCommand, FrameQuality, HudSnapshot
from .avatar_catalog import AvatarCatalog
from .hud_geometry import (
    GENSHIN_1080P_HUD,
    GenshinHudGeometry,
    detect_active_slot,
    detect_burst_ready,
    detect_offfield_burst_slots,
    detect_skill_ready_cc,
    scan_boss_hp_ratio,
)


class GenshinTheaterAdapter:
    game_id: str = "genshin_theater"
    window_titles: tuple[str, ...] = ("原神", "Genshin Impact", "云·原神")
    allowed_exes: tuple[str, ...] = ("YuanShen.exe", "GenshinImpact.exe")

    def __init__(
        self,
        party_names: Sequence[str] = (),
        combat_avatar_json: str | Path | None = None,
        hud: GenshinHudGeometry = GENSHIN_1080P_HUD,
    ) -> None:
        self.hud = hud
        self.catalog = AvatarCatalog.load_default(combat_avatar_json)
        self.party_slots: dict[int, str] = {
            idx: name for idx, name in enumerate(party_names[:4], start=1) if name
        }

    def set_party(self, party_names: Sequence[str]) -> None:
        self.party_slots = {
            idx: name for idx, name in enumerate(party_names[:4], start=1) if name
        }

    def analyze_hud(self, rgb_image: Image.Image) -> HudSnapshot:
        w, h = rgb_image.size
        quality = FrameQuality.evaluate(w, h)
        active_slot = detect_active_slot(rgb_image, self.hud)
        boss_hp = scan_boss_hp_ratio(rgb_image, self.hud)

        # Red scene art alone must never trigger skill prompts or arm an act.
        scene = "combat" if active_slot is not None else "unknown"
        if active_slot is not None:
            burst_ready_slots = detect_offfield_burst_slots(
                rgb_image, self.hud, active_slot=active_slot
            )
            e_ready = detect_skill_ready_cc(rgb_image, self.hud.e_ready_probe_rect)
            q_ready = detect_burst_ready(rgb_image, self.hud)
        else:
            e_ready = False
            q_ready = False
            burst_ready_slots = ()
        active_name = self.party_slots.get(active_slot or 0, "")
        active_spec = self.catalog.resolve(active_name) if active_name else None

        return HudSnapshot(
            game_id=self.game_id,
            scene=scene,
            active_slot=active_slot,
            burst_ready_slots=burst_ready_slots,
            skill_ready=e_ready,
            burst_ready=q_ready,
            boss_hp_ratio=boss_hp,
            frame_tier=quality.tier,
            extra={
                "is_16_9": quality.is_16_9,
                "active_name": active_name,
                "skill_cd_ref": active_spec.skill_cd if active_spec else None,
                "burst_cd_ref": active_spec.burst_cd if active_spec else None,
            },
        )

    def recommend(self, snapshot: HudSnapshot) -> list[ActionCommand]:
        if snapshot.scene != "combat":
            return [ActionCommand(kind="wait", reason="非战斗界面，暂停排轴提示", priority=0)]

        cmds: list[ActionCommand] = []
        active_label = snapshot.extra.get("active_name") or (
            f"槽位{snapshot.active_slot}" if snapshot.active_slot else "当前角色"
        )

        if snapshot.burst_ready:
            cmds.append(
                ActionCommand(
                    kind="cast_burst",
                    target=active_label,
                    reason=f"{active_label} 元素爆发就绪，优先开 Q",
                    priority=100,
                )
            )
        if snapshot.skill_ready:
            cd_ref = snapshot.extra.get("skill_cd_ref")
            cd_hint = f" (CD {cd_ref:g}s)" if cd_ref else ""
            cmds.append(
                ActionCommand(
                    kind="cast_skill",
                    target=active_label,
                    reason=f"{active_label} 战技就绪，释放 E 产球{cd_hint}",
                    priority=80,
                )
            )
        if snapshot.burst_ready_slots:
            nxt = snapshot.burst_ready_slots[0]
            nxt_name = self.party_slots.get(nxt, f"槽位{nxt}")
            cmds.append(
                ActionCommand(
                    kind="switch_slot",
                    target=str(nxt),
                    reason=f"后台 {nxt_name} 大招已亮，切 {nxt} 号位接循环",
                    priority=70,
                )
            )
        if not cmds:
            cmds.append(
                ActionCommand(
                    kind="hint",
                    target=active_label,
                    reason=f"{active_label} 站场输出/平A，等待下一技能转好",
                    priority=10,
                )
            )
        return sorted(cmds, key=lambda c: c.priority, reverse=True)
