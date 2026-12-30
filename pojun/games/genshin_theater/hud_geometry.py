"""Genshin Impact 1920x1080 primary (720p fallback) combat HUD geometry & probes."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from PIL import Image

from ...core.hud_probe import crop_relative
from ...core.plugin import CANONICAL_HEIGHT, CANONICAL_WIDTH, RelativeRect


@dataclass(frozen=True)
class GenshinHudGeometry:
    team_rect: RelativeRect
    avatar_side_icons: tuple[RelativeRect, ...]
    avatar_index_badges: tuple[RelativeRect, ...]
    avatar_offfield_q: tuple[RelativeRect, ...]
    e_icon_rect: RelativeRect
    e_cd_ocr_rect: RelativeRect
    e_ready_probe_rect: RelativeRect
    q_icon_rect: RelativeRect
    q_ready_probe_rect: RelativeRect
    boss_hp_bar_rect: RelativeRect

    def shifted_y(self, shift_1080_px: int) -> "GenshinHudGeometry":
        if shift_1080_px == 0:
            return self
        dy = shift_1080_px / CANONICAL_HEIGHT

        def _shift(r: RelativeRect) -> RelativeRect:
            return RelativeRect(r.x, max(0.0, r.y + dy), r.w, r.h)

        return GenshinHudGeometry(
            team_rect=self.team_rect,
            avatar_side_icons=tuple(_shift(r) for r in self.avatar_side_icons),
            avatar_index_badges=tuple(_shift(r) for r in self.avatar_index_badges),
            avatar_offfield_q=tuple(_shift(r) for r in self.avatar_offfield_q),
            e_icon_rect=self.e_icon_rect,
            e_cd_ocr_rect=self.e_cd_ocr_rect,
            e_ready_probe_rect=self.e_ready_probe_rect,
            q_icon_rect=self.q_icon_rect,
            q_ready_probe_rect=self.q_ready_probe_rect,
            boss_hp_bar_rect=self.boss_hp_bar_rect,
        )


GENSHIN_1080P_HUD = GenshinHudGeometry(
    team_rect=RelativeRect.from_1080p(1565, 220, 355, 465),
    avatar_side_icons=(
        RelativeRect.from_1080p(1765, 225, 76, 76),
        RelativeRect.from_1080p(1765, 315, 76, 76),
        RelativeRect.from_1080p(1765, 410, 76, 76),
        RelativeRect.from_1080p(1765, 500, 76, 76),
    ),
    avatar_index_badges=(
        RelativeRect.from_1080p(1858, 264, 28, 24),
        RelativeRect.from_1080p(1858, 355, 28, 24),
        RelativeRect.from_1080p(1858, 446, 28, 24),
        RelativeRect.from_1080p(1858, 538, 28, 24),
    ),
    avatar_offfield_q=(
        RelativeRect.from_1080p(1584, 234, 64, 84),
        RelativeRect.from_1080p(1584, 325, 64, 84),
        RelativeRect.from_1080p(1584, 416, 64, 84),
        RelativeRect.from_1080p(1584, 508, 64, 84),
    ),
    e_icon_rect=RelativeRect.from_1080p(1653, 948, 77, 77),
    e_cd_ocr_rect=RelativeRect.from_1080p(1679, 983, 41, 18),
    e_ready_probe_rect=RelativeRect.from_1080p(1688, 988, 22, 12),
    q_icon_rect=RelativeRect.from_1080p(1763, 915, 110, 110),
    q_ready_probe_rect=RelativeRect.from_1080p(1809, 968, 30, 15),
    boss_hp_bar_rect=RelativeRect.from_1080p(580, 62, 760, 12),
)


def detect_verdant_dew_shift_px(
    img: Image.Image,
    hud: GenshinHudGeometry = GENSHIN_1080P_HUD,
) -> int:
    w, h = img.size
    sx = w / CANONICAL_WIDTH
    sy = h / CANONICAL_HEIGHT
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    white_hits = 0
    for badge in hud.avatar_index_badges:
        left, top, _, _ = badge.to_pixels(w, h)
        qx = max(0, min(w - 1, int(round(left + 2 * sx))))
        qy = max(0, min(h - 1, int(round(top - 5 * sy))))
        # Sample a 3x3 neighborhood to tolerate 1px jitter / JPEG ringing.
        found = False
        for ny in range(max(0, qy - 1), min(h, qy + 2)):
            for nx in range(max(0, qx - 1), min(w, qx + 2)):
                r, g, b = rgb.getpixel((nx, ny))
                if r >= 245 and g >= 245 and b >= 245:
                    found = True
                    break
            if found:
                break
        if found:
            white_hits += 1
    return -14 if white_hits >= 3 else 0


def _badge_white_scores(crop: Image.Image) -> tuple[float, float, float]:
    gray = crop.convert("L")
    w, h = gray.size
    if w <= 0 or h <= 0:
        return (0.0, 0.0, 0.0)
    data = gray.tobytes()
    n = len(data)
    white = sum(1 for v in data if v >= 251)
    digit_dark = sum(1 for v in data if 50 <= v <= 54)

    border_total = 0
    border_white = 0
    for x in range(w):
        border_total += 2
        if data[x] >= 251:
            border_white += 1
        if data[(h - 1) * w + x] >= 251:
            border_white += 1
    for y in range(1, h - 1):
        border_total += 2
        if data[y * w] >= 251:
            border_white += 1
        if data[y * w + (w - 1)] >= 251:
            border_white += 1

    return (
        white / n,
        (white + digit_dark) / n,
        (border_white / border_total) if border_total else 0.0,
    )


def detect_active_slot(
    img: Image.Image,
    hud: GenshinHudGeometry = GENSHIN_1080P_HUD,
) -> int | None:
    shift = detect_verdant_dew_shift_px(img, hud)
    active_hud = hud.shifted_y(shift)

    scores = []
    for idx, rect in enumerate(active_hud.avatar_index_badges, start=1):
        crop = crop_relative(img, rect)
        w_ratio, wd_ratio, b_ratio = _badge_white_scores(crop)
        is_inactive = (w_ratio > 0.50) or (wd_ratio > 0.35 and b_ratio > 0.45)
        scores.append((idx, is_inactive, w_ratio))

    active_candidates = [idx for idx, inactive, _ in scores if not inactive]
    # Exactly three white number keys belong to the other three party members.
    # A single bright icon in a menu is not evidence for any particular slot.
    if len(active_candidates) == 1:
        active = active_candidates[0]
        if min(w for _, inactive, w in scores if inactive) - scores[active - 1][2] > 0.18:
            return active
    return None


def count_white_components(crop: Image.Image, threshold: int = 250) -> int:
    rgb = crop.convert("RGB")
    w, h = rgb.size
    if w <= 0 or h <= 0:
        return 0
    px = rgb.load()
    visited = [[False] * w for _ in range(h)]
    components = 0
    for y in range(h):
        for x in range(w):
            if visited[y][x]:
                continue
            r, g, b = px[x, y]
            if r >= threshold and g >= threshold and b >= threshold:
                components += 1
                q = deque([(x, y)])
                visited[y][x] = True
                while q:
                    cx, cy = q.popleft()
                    for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                        if 0 <= nx < w and 0 <= ny < h and not visited[ny][nx]:
                            nr, ng, nb = px[nx, ny]
                            if nr >= threshold and ng >= threshold and nb >= threshold:
                                visited[ny][nx] = True
                                q.append((nx, ny))
    return components


def detect_skill_ready_cc(
    img: Image.Image,
    probe_rect: RelativeRect,
    threshold: int = 250,
) -> bool:
    crop = crop_relative(img, probe_rect)
    return count_white_components(crop, threshold=threshold) <= 1


def _icon_signals(icon: Image.Image) -> tuple[float, float, float]:
    """Return colour coverage, pale glyph coverage and surrounding colour."""
    rgb = icon.convert("RGB").resize((24, 24), Image.Resampling.BILINEAR)
    px = rgb.load()
    chroma = glyph = inner = outer_color = outer = 0
    for y in range(24):
        for x in range(24):
            r, g, b = px[x, y]
            hi, lo = max(r, g, b), min(r, g, b)
            colored = hi - lo >= 60 and hi >= 145
            radius2 = (x - 11.5) ** 2 + (y - 11.5) ** 2
            if radius2 < 8 ** 2:
                chroma += colored
                glyph += lo >= 176 and hi - lo < 74
                inner += 1
            elif radius2 >= 11 ** 2:
                outer_color += colored
                outer += 1
    return chroma / inner, glyph / inner, outer_color / outer


def detect_burst_ready(img: Image.Image, hud: GenshinHudGeometry) -> bool:
    # A dim, empty burst button also has zero countdown components. Require
    # elemental colour behind the glyph when the ability UI is visible, and
    # reject flat dark/uniform frames (e.g. loading black screens).
    q_color, q_glyph, _ = _icon_signals(crop_relative(img, hud.q_icon_rect))
    _, e_glyph, _ = _icon_signals(crop_relative(img, hud.e_icon_rect))
    if max(e_glyph, q_glyph) > 0.045:
        if q_color < 0.42 or q_glyph < 0.05:
            return False
    elif q_color < 0.15:
        return False
    return detect_skill_ready_cc(img, hud.q_ready_probe_rect)


def detect_offfield_burst_slots(
    img: Image.Image,
    hud: GenshinHudGeometry = GENSHIN_1080P_HUD,
    active_slot: int | None = None,
    glow_threshold: float = 0.14,
) -> list[int]:
    ready: list[int] = []
    aligned = hud.shifted_y(detect_verdant_dew_shift_px(img, hud))
    for idx, rect in enumerate(aligned.avatar_offfield_q, start=1):
        if active_slot is not None and idx == active_slot:
            continue
        crop = crop_relative(img, rect)
        # A bright wall behind a character often covers the full probe.
        # Look for the foreground glyph or a well-isolated glowing disc.
        color, glyph, surround = _icon_signals(crop)
        if color >= max(glow_threshold, 0.60) and (
            glyph > 0.045 or (color >= 0.70 and surround < 0.08)
        ):
            ready.append(idx)
    return ready


def scan_boss_hp_ratio(
    img: Image.Image,
    hud: GenshinHudGeometry = GENSHIN_1080P_HUD,
) -> float | None:
    crop = crop_relative(img, hud.boss_hp_bar_rect).convert("RGB")
    w, h = crop.size
    if w < 16 or h < 1:
        return None
    px = crop.load()
    # Evaluate a vertical band instead of a single mid_y row so 1px scanline
    # dropouts or minor vertical jitter do not erase the health bar.
    min_rows = 1 if h < 3 else 2
    start = None
    last = -1
    for x in range(w):
        hits = 0
        for y in range(h):
            r, g, b = px[x, y]
            if r >= 150 and g <= 105 and b <= 105 and (r - g) >= 75:
                hits += 1
                if hits >= min_rows:
                    break
        if hits >= min_rows:
            if start is None:
                start = x
            last = x
        elif start is not None and x - last > max(2, w // 200):
            break
    # Ignore red menu art, particles and unrelated damage numbers. A health
    # bar extends continuously from the left end of the expected track.
    if start is None or start > w * 0.10 or last - start + 1 < max(8, int(w * 0.03)):
        return None
    return round(min(1.0, (last + 1) / w), 4)
