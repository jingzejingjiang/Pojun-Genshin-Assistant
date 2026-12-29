"""Dual-engine open-source avatar recognizer (zero hardcoded character data).

Engines:
  1. Primary: BetterGI ``AvatarGridIcon/avatar.onnx``
     - Dual inputs: ``input_image`` (1x3x115x115) + ``input_element_image`` (1x3x64x64)
     - Requests ONLY ``["embedding", "element_logits"]`` outputs
     - Forces ``CPUExecutionProvider`` to avoid DirectML NaN caused by empty ``rarity_logits``
       (BetterGI issue #3663)
     - Cosine similarity threshold: 0.7
  2. Fallback: ``t9749/mobilenetv3-small-features-onnx`` (``mnv3s_feat_fp16.onnx``, Apache-2.0)
     - Single input: 1x3x224x224 ImageNet-normalized NCHW -> 1x1024 embedding
     - Supports zero-training vector gallery from official ``UI_AvatarIcon_*.png`` icons

Gray-state / disabled-card upgrade (merged from ``staging_modules/avatar_upgrade``):
  - Detects desaturated/dimmed disabled slots via HSV saturation/value (``is_disabled`` / ``is_gray``).
  - Applies LAB-CLAHE luminance contrast recovery and routes matching to the desaturated
    ``avatar_gray_gallery.npz`` (when present, ``allow_pickle=False``), falling back cleanly
    to the primary RGB gallery otherwise.
  - On ``trial`` / ``support`` corner-badged cards whose unmasked score is below threshold,
    retries once with interior median-color corner badge attenuation.
  - Strict non-finite / zero-norm vector rejection via ``try_l2_normalize``.
  - Preserves ``is_loaded()`` / ``release()`` for 75s idle RAM unload.

No character names, opening orders, or run-specific demo data are hardcoded here.
"""
from __future__ import annotations

import base64
import csv
import gc
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np

try:
    import cv2  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore

try:
    import onnxruntime as ort  # type: ignore
except Exception:  # pragma: no cover
    ort = None  # type: ignore

DEFAULT_RECOGNITION_CONFIG_PATHS: tuple[str, ...] = (
    "data/theater_recognition.json",
    "assets/theater_recognition.json",
)
DEFAULT_ICON_PREFIX = "UI_AvatarIcon_"
DEFAULT_ICON_LABEL_MAP_NAME = "icon_to_zh.json"
DEFAULT_MODELS_RELPATH = "models/avatar"


def _load_recognition_overrides(
    config_paths: Sequence[str | Path] | None = None,
) -> dict[str, Any]:
    """Load optional recognition thresholds (first readable match wins); silent fallback on error."""
    root = Path(__file__).resolve().parents[2]
    candidates = config_paths if config_paths is not None else DEFAULT_RECOGNITION_CONFIG_PATHS
    for raw_rel in candidates:
        p = Path(raw_rel)
        path = p if p.is_absolute() else (root / p)
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            section = raw.get("avatar_matcher") if isinstance(raw, dict) else None
            if isinstance(section, dict):
                return section
        except Exception:
            continue
    return {}


_RECOGNITION_OVERRIDES = _load_recognition_overrides()


def _cfg_float(key: str, default: float, overrides: dict[str, Any] | None = None) -> float:
    src = _RECOGNITION_OVERRIDES if overrides is None else overrides
    val = src.get(key)
    if val is None or isinstance(val, bool):
        return default
    try:
        return float(val)
    except Exception:
        return default


# BetterGI AvatarGridIcon constants
PRIMARY_SUBDIR_NAME = "avatar_bettergi"
PRIMARY_MODEL_NAME = "avatar.onnx"
PRIMARY_CSV_NAME = "avatar.csv"
PRIMARY_PROTOTYPES_NAME = "avatar_prototypes.npz"
PRIMARY_LABELS_NAME = "avatar_labels.json"
GRAY_GALLERY_NAME = "avatar_gray_gallery.npz"
PRIMARY_IMAGE_SIZE = 115
PRIMARY_ELEMENT_SIZE = 64
PRIMARY_COSINE_THRESHOLD = _cfg_float("primary_cosine_threshold", 0.7)
PRIMARY_GRAY_COSINE_THRESHOLD = _cfg_float("primary_gray_cosine_threshold", 0.70)
PRIMARY_MARGIN_MIN = _cfg_float("primary_margin_min", 0.04)
PRIMARY_GRAY_MARGIN_MIN = _cfg_float("primary_gray_margin_min", 0.05)
PRIMARY_OUTPUT_NAMES = ["embedding", "element_logits"]

# Minimum brightness / luminance std guards against blank, pitch-black, or flat slots
MIN_SLOT_BRIGHTNESS = _cfg_float("min_slot_brightness", 45.0)
MIN_SLOT_LUMA_STD = _cfg_float("min_slot_luma_std", 6.0)

# Fallback MobileNetV3-Small ONNX constants
FALLBACK_MODEL_NAME = "mnv3s_feat_fp16.onnx"
FALLBACK_GALLERY_NAME = "mnv3s_gallery.npz"
FALLBACK_LABELS_NAME = "mnv3s_labels.json"
FALLBACK_IMAGE_SIZE = 224
FALLBACK_COSINE_THRESHOLD = 0.65
FALLBACK_GRAY_COSINE_THRESHOLD = 0.58
FALLBACK_MARGIN_MIN = 0.04
FALLBACK_GRAY_MARGIN_MIN = 0.03

# Gray-state disabled card preprocessing defaults
GRAY_DIM_FACTOR_DEFAULT = 0.58

IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def default_models_dir(relpath: str | Path | None = None) -> Path:
    """Resolve ``<repo>/models/avatar`` (or custom relpath/absolute path)."""
    target = Path(relpath) if relpath is not None else Path(DEFAULT_MODELS_RELPATH)
    if target.is_absolute():
        return target
    return Path(__file__).resolve().parents[2] / target


@dataclass(frozen=True)
class AvatarMatcherConfig:
    """Explicit AvatarMatcher configuration injected by a game plugin or caller."""

    models_dir: str | Path | None = None
    icon_prefix: str = DEFAULT_ICON_PREFIX
    icon_label_map_name: str = DEFAULT_ICON_LABEL_MAP_NAME
    recognition_config_paths: tuple[str | Path, ...] | None = None
    primary_subdir_name: str = PRIMARY_SUBDIR_NAME
    primary_model_name: str = PRIMARY_MODEL_NAME
    primary_csv_name: str = PRIMARY_CSV_NAME
    gray_gallery_name: str = GRAY_GALLERY_NAME
    fallback_model_name: str = FALLBACK_MODEL_NAME


@dataclass(frozen=True)
class BadgeResult:
    """Visual badge and state detection for a single character slot."""

    badge: str | None = None  # "trial" | "support" | None
    is_disabled: bool = False
    mean_sat: float = 0.0
    mean_val: float = 0.0
    luma_std: float = 0.0
    trial_pixel_ratio: float = 0.0
    support_pixel_ratio: float = 0.0

    @property
    def is_gray(self) -> bool:
        """Alias for ``is_disabled`` so upstream callers can query either name."""
        return self.is_disabled

    @property
    def badge_zh(self) -> str:
        if self.badge == "trial":
            return "试用"
        if self.badge == "support":
            return "助演"
        return ""


@dataclass(frozen=True)
class AvatarMatchResult:
    """Result from ``match_avatar``."""

    matched: bool
    character_key: str | None
    score: float
    engine: str  # "bettergi_avatar_onnx" | "mobilenetv3_small_onnx" | "none"
    element_logits: list[float] | None = None
    embedding_dim: int = 0
    badge: BadgeResult | None = None
    reason: str = ""
    is_disabled: bool = False
    is_gray: bool = False
    gallery_route: str = "rgb_primary"  # "rgb_primary" | "gray_fallback"
    embedding: np.ndarray | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SlotMatch:
    """Ordered slot entry for opening 1..6 row or standby grid."""

    index: int
    row: int
    col: int
    character_key: str | None
    score: float
    matched: bool
    badge: str | None
    badge_zh: str
    is_disabled: bool
    engine: str
    gallery_route: str = "rgb_primary"

    @property
    def is_gray(self) -> bool:
        """Alias for ``is_disabled`` so upstream callers can query either name."""
        return self.is_disabled


def _resize_bgr(img_bgr: np.ndarray, size: int) -> np.ndarray:
    if img_bgr.ndim != 3 or img_bgr.shape[2] < 3:
        raise ValueError(f"Expected HxWx3 BGR image, got shape {img_bgr.shape}")
    bgr = img_bgr[:, :, :3]
    if bgr.shape[0] == size and bgr.shape[1] == size:
        return bgr
    if cv2 is not None:
        return cv2.resize(bgr, (size, size), interpolation=cv2.INTER_AREA)
    # Minimal numpy nearest-neighbor fallback if cv2 is unavailable
    ys = (np.linspace(0, bgr.shape[0] - 1, size)).astype(np.int32)
    xs = (np.linspace(0, bgr.shape[1] - 1, size)).astype(np.int32)
    return bgr[ys][:, xs]


def _bgr_to_rgb_chw(
    img_bgr: np.ndarray,
    size: int,
    *,
    imagenet_norm: bool = False,
    neg1_pos1: bool = False,
) -> np.ndarray:
    resized = _resize_bgr(img_bgr, size)
    rgb = resized[:, :, ::-1].astype(np.float32) / 255.0
    if imagenet_norm:
        rgb = (rgb - IMAGENET_MEAN) / IMAGENET_STD
    elif neg1_pos1:
        rgb = (rgb - 0.5) / 0.5
    chw = np.transpose(rgb, (2, 0, 1))
    return np.expand_dims(chw, axis=0).astype(np.float32)


def try_l2_normalize(vec: np.ndarray, eps: float = 1e-6) -> tuple[np.ndarray | None, str | None]:
    """Safely L2-normalize a 1D vector, rejecting NaN, Inf, and near-zero norms."""
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return None, "empty_vector"
    if not np.all(np.isfinite(arr)):
        bad = int(arr.size - np.sum(np.isfinite(arr)))
        return None, f"non_finite_values:{bad}"
    norm = float(np.linalg.norm(arr))
    if not np.isfinite(norm) or norm < eps:
        return None, f"zero_or_degenerate_norm:{norm:.3e}"
    return (arr / norm).astype(np.float32, copy=False), None


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    normed, _ = try_l2_normalize(vec)
    if normed is None:
        return np.zeros_like(np.asarray(vec, dtype=np.float32).reshape(-1), dtype=np.float32)
    return normed


def _bgr_to_hsv_float(bgr: np.ndarray) -> np.ndarray:
    """Return HSV with OpenCV conventions: H in [0,180), S in [0,255], V in [0,255]."""
    img = bgr[:, :, :3]
    if cv2 is not None:
        return cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    # Pure-numpy HSV fallback
    rgb = img[:, :, ::-1].astype(np.float32) / 255.0
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin
    h = np.zeros_like(cmax)
    nz = delta > 1e-6
    rmask = nz & (cmax == r)
    gmask = nz & (cmax == g)
    bmask = nz & (cmax == b)
    h[rmask] = (60.0 * ((g[rmask] - b[rmask]) / delta[rmask]) + 360.0) % 360.0
    h[gmask] = (60.0 * ((b[gmask] - r[gmask]) / delta[gmask]) + 120.0) % 360.0
    h[bmask] = (60.0 * ((r[bmask] - g[bmask]) / delta[bmask]) + 240.0) % 360.0
    s = np.where(cmax > 1e-6, delta / np.maximum(cmax, 1e-6), 0.0)
    return np.stack([h * 0.5, s * 255.0, cmax * 255.0], axis=-1).astype(np.float32)


def enhance_disabled_card(bgr: np.ndarray) -> np.ndarray:
    """Recover local luminance contrast on dimmed/grayscale cards via LAB-CLAHE."""
    if cv2 is None or bgr is None or bgr.size == 0 or bgr.ndim != 3:
        return bgr
    lab = cv2.cvtColor(bgr[:, :, :3], cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(4, 4))
    l_enh = clahe.apply(l_ch)
    merged = cv2.merge((l_enh, a_ch, b_ch))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def to_gray_disabled(
    bgr: np.ndarray,
    dim_factor: float = GRAY_DIM_FACTOR_DEFAULT,
    apply_clahe: bool = True,
) -> np.ndarray:
    """Convert an RGB/BGR avatar image into a desaturated, dimmed disabled gray-state card."""
    img = bgr[:, :, :3]
    if cv2 is not None:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        dim = np.clip(gray.astype(np.float32) * float(dim_factor), 0, 255).astype(np.uint8)
        out = cv2.cvtColor(dim, cv2.COLOR_GRAY2BGR)
    else:
        lum = (
            0.114 * img[:, :, 0].astype(np.float32)
            + 0.587 * img[:, :, 1].astype(np.float32)
            + 0.299 * img[:, :, 2].astype(np.float32)
        )
        dim = np.clip(lum * float(dim_factor), 0, 255).astype(np.uint8)
        out = np.stack([dim, dim, dim], axis=-1)
    if apply_clahe:
        out = enhance_disabled_card(out)
    return out


def mask_corner_badges(
    bgr: np.ndarray,
    corner_ratio_h: float = 0.20,
    corner_ratio_w: float = 0.30,
) -> np.ndarray:
    """Attenuate top-left and top-right badge regions (``试用`` / ``助演`` pills) using
    the image's interior median color so corner overlays do not dominate embeddings."""
    if bgr is None or bgr.size == 0 or bgr.ndim != 3 or bgr.shape[2] < 3:
        return bgr
    h, w = bgr.shape[:2]
    if h < 8 or w < 8:
        return bgr
    out = bgr[:, :, :3].copy()
    cy0, cy1 = int(h * 0.25), max(int(h * 0.75), int(h * 0.25) + 1)
    cx0, cx1 = int(w * 0.25), max(int(w * 0.75), int(w * 0.25) + 1)
    fill_color = np.median(out[cy0:cy1, cx0:cx1].reshape(-1, 3), axis=0).astype(np.uint8)
    bh = max(1, int(h * corner_ratio_h))
    bw = max(1, int(w * corner_ratio_w))
    out[0:bh, 0:bw] = fill_color
    out[0:bh, w - bw : w] = fill_color
    return out


def detect_badge(slot_bgr: np.ndarray) -> BadgeResult:
    """Detect ``试用`` / ``助演`` corner badges and grayed-out disabled state.

    Uses pure HSV saturation/value/hue statistics — zero hardcoded character names.
    """
    if slot_bgr is None or slot_bgr.size == 0 or slot_bgr.ndim != 3 or slot_bgr.shape[2] < 3:
        return BadgeResult()

    h, w = slot_bgr.shape[:2]
    if h < 8 or w < 8:
        return BadgeResult()
    hsv = _bgr_to_hsv_float(slot_bgr)

    # Center portrait region for disabled/grayed-out detection
    cy1, cy2 = int(h * 0.22), max(int(h * 0.78), int(h * 0.22) + 1)
    cx1, cx2 = int(w * 0.18), max(int(w * 0.82), int(w * 0.18) + 1)
    center = hsv[cy1:cy2, cx1:cx2]
    mean_sat = float(np.mean(center[:, :, 1]))
    mean_val = float(np.mean(center[:, :, 2]))
    luma_std = float(np.std(center[:, :, 2]))
    is_disabled = (mean_sat < 26.0 and mean_val < 135.0) or mean_val < 62.0

    # Upper-right corner region where 试用 (pink/magenta) and 助演 (cyan/blue) badges sit
    ry1, ry2 = 0, max(int(h * 0.30), 1)
    rx1, rx2 = min(int(w * 0.55), w - 1), w
    corner = hsv[ry1:ry2, rx1:rx2]
    ch, cs, cv = corner[:, :, 0], corner[:, :, 1], corner[:, :, 2]

    # Pink/magenta badge ("试用"): H roughly [145..179] or [0..6] with elevated S & V
    trial_mask = (((ch >= 145.0) & (ch <= 180.0)) | (ch <= 6.0)) & (cs >= 85.0) & (cv >= 130.0)
    # Cyan/blue badge ("助演"): H roughly [85..120] with elevated S & V
    support_mask = (ch >= 85.0) & (ch <= 120.0) & (cs >= 85.0) & (cv >= 120.0)

    trial_ratio = float(np.mean(trial_mask))
    support_ratio = float(np.mean(support_mask))

    badge: str | None = None
    if trial_ratio >= 0.10 and trial_ratio >= support_ratio:
        badge = "trial"
    elif support_ratio >= 0.10 and support_ratio > trial_ratio:
        badge = "support"

    return BadgeResult(
        badge=badge,
        is_disabled=is_disabled,
        mean_sat=round(mean_sat, 2),
        mean_val=round(mean_val, 2),
        luma_std=round(luma_std, 2),
        trial_pixel_ratio=round(trial_ratio, 4),
        support_pixel_ratio=round(support_ratio, 4),
    )


def _is_empty_or_low_contrast_slot(badge: BadgeResult) -> bool:
    """Return True for pitch-black/very-dark or flat low-saturation empty slots."""
    if badge.mean_val < MIN_SLOT_BRIGHTNESS:
        return True
    if badge.luma_std < MIN_SLOT_LUMA_STD and badge.mean_sat < 26.0:
        return True
    return False


def _load_bettergi_csv(csv_path: Path) -> tuple[np.ndarray | None, list[str], list[dict[str, str]]]:
    """Load BetterGI official ``avatar.csv`` (base64 little-endian float32 embeddings)."""
    if not csv_path.exists():
        return None, [], []
    try:
        embs: list[np.ndarray] = []
        labels: list[str] = []
        meta: list[dict[str, str]] = []
        with csv_path.open("r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                emb_b64 = (row.get("embedding") or "").strip()
                if not emb_b64:
                    continue
                raw = base64.b64decode(emb_b64)
                vec = np.frombuffer(raw, dtype="<f4").copy()
                normed, err = try_l2_normalize(vec)
                if normed is None or err is not None:
                    continue
                name = (row.get("character_name") or row.get("variant_id") or "").strip()
                if not name:
                    continue
                embs.append(normed)
                labels.append(name)
                meta.append(
                    {
                        "variant_id": str(row.get("variant_id", "")),
                        "character_id": str(row.get("character_id", "")),
                        "character_name": name,
                        "skin_name": str(row.get("skin_name", "")),
                        "element_type": str(row.get("element_type", "")),
                        "weapon_type": str(row.get("weapon_type", "")),
                        "rarity": str(row.get("rarity", "")),
                    }
                )
        if not embs:
            return None, [], []
        mat = np.stack(embs, axis=0).astype(np.float32)
        return mat, labels, meta
    except Exception:
        return None, [], []


def _load_gallery(npz_path: Path, labels_path: Path) -> tuple[np.ndarray | None, list[str]]:
    if not npz_path.exists():
        return None, []
    try:
        with np.load(str(npz_path), allow_pickle=False) as data:
            if "embeddings" in data:
                embs = np.asarray(data["embeddings"], dtype=np.float32)
            elif "arr_0" in data:
                embs = np.asarray(data["arr_0"], dtype=np.float32)
            else:
                return None, []
            labels: list[str] = []
            if "labels" in data:
                labels = [str(x) for x in data["labels"].tolist()]
            elif labels_path.exists():
                raw = json.loads(labels_path.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    labels = [str(x) for x in raw]
        if embs.ndim != 2 or embs.shape[0] == 0 or not np.all(np.isfinite(embs)):
            return None, []
        norms = np.linalg.norm(embs, axis=1, keepdims=True)
        norms = np.where(norms > 1e-12, norms, 1.0)
        embs = embs / norms
        return embs, labels
    except Exception:
        return None, []


def _project_and_normalize_vec(
    vec: np.ndarray,
    mean: np.ndarray | None = None,
    abtt_comps: np.ndarray | None = None,
) -> tuple[np.ndarray | None, str | None]:
    """Optional mean-centering + ABTT projection followed by strict L2 normalization."""
    normed, err = try_l2_normalize(vec)
    if normed is None or err is not None:
        return None, err
    changed = False
    if mean is not None and mean.ndim == 1 and mean.shape == normed.shape and np.all(np.isfinite(mean)):
        normed = normed - mean
        changed = True
    if (
        abtt_comps is not None
        and abtt_comps.ndim == 2
        and abtt_comps.shape[1] == normed.shape[0]
        and np.all(np.isfinite(abtt_comps))
    ):
        normed = normed - (normed @ abtt_comps.T) @ abtt_comps
        changed = True
    if changed:
        return try_l2_normalize(normed)
    return normed, None


def _project_and_normalize_mat(
    mat: np.ndarray,
    mean: np.ndarray | None = None,
    abtt_comps: np.ndarray | None = None,
) -> np.ndarray:
    """Apply optional mean-centering + ABTT projection to each row and L2-normalize."""
    out = np.asarray(mat, dtype=np.float32)
    norms = np.linalg.norm(out, axis=1, keepdims=True)
    norms = np.where(norms > 1e-12, norms, 1.0)
    out = out / norms
    changed = False
    if mean is not None and mean.ndim == 1 and mean.shape[0] == out.shape[1] and np.all(np.isfinite(mean)):
        out = out - mean.reshape(1, -1)
        changed = True
    if (
        abtt_comps is not None
        and abtt_comps.ndim == 2
        and abtt_comps.shape[1] == out.shape[1]
        and np.all(np.isfinite(abtt_comps))
    ):
        out = out - (out @ abtt_comps.T) @ abtt_comps
        changed = True
    if changed:
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        norms = np.where(norms > 1e-12, norms, 1.0)
        out = out / norms
    return out.astype(np.float32, copy=False)


def _load_gray_gallery(npz_path: Path) -> dict[str, Any]:
    """Load pickle-free ``avatar_gray_gallery.npz`` for gray/disabled-card fallback routing.

    Supports optional isotropic projection statistics (``grid_gray_mean``,
    ``grid_gray_abtt_comps``, ``mnv3_gray_mean``). Legacy galleries without these
    fields load cleanly and fall back to raw L2-normalized cosine matching.
    """
    if not npz_path.exists():
        return {}
    try:
        with np.load(str(npz_path), allow_pickle=False) as data:
            if "names" not in data:
                return {}
            names = [str(x) for x in data["names"].tolist()]
            if not names:
                return {}
            out: dict[str, Any] = {"names": names}
            if "meta_json" in data:
                out["meta"] = json.loads(str(data["meta_json"].item()))
            for key in ("grid_rgb_embeddings", "grid_gray_embeddings", "mnv3_rgb_embeddings", "mnv3_gray_embeddings"):
                if key not in data:
                    continue
                mat = np.asarray(data[key], dtype=np.float32)
                if mat.ndim != 2 or mat.shape[0] != len(names) or not np.all(np.isfinite(mat)):
                    continue
                out[key] = _project_and_normalize_mat(mat)

            # Optional mean-centering / ABTT projection statistics (backward-compatible)
            if "grid_gray_embeddings" in out:
                g_dim = int(out["grid_gray_embeddings"].shape[1])
                g_mean: np.ndarray | None = None
                g_comps: np.ndarray | None = None
                if "grid_gray_mean" in data:
                    cand = np.asarray(data["grid_gray_mean"], dtype=np.float32).reshape(-1)
                    if cand.shape == (g_dim,) and np.all(np.isfinite(cand)):
                        g_mean = cand.astype(np.float32, copy=False)
                        out["grid_gray_mean"] = g_mean
                if "grid_gray_abtt_comps" in data:
                    cand = np.asarray(data["grid_gray_abtt_comps"], dtype=np.float32)
                    if cand.ndim == 2 and cand.shape[1] == g_dim and cand.shape[0] > 0 and np.all(np.isfinite(cand)):
                        g_comps = cand.astype(np.float32, copy=False)
                        out["grid_gray_abtt_comps"] = g_comps
                if g_mean is not None or g_comps is not None:
                    out["grid_gray_embeddings"] = _project_and_normalize_mat(
                        out["grid_gray_embeddings"], mean=g_mean, abtt_comps=g_comps
                    )

            if "mnv3_gray_embeddings" in out:
                m_dim = int(out["mnv3_gray_embeddings"].shape[1])
                m_mean: np.ndarray | None = None
                if "mnv3_gray_mean" in data:
                    cand = np.asarray(data["mnv3_gray_mean"], dtype=np.float32).reshape(-1)
                    if cand.shape == (m_dim,) and np.all(np.isfinite(cand)):
                        m_mean = cand.astype(np.float32, copy=False)
                        out["mnv3_gray_mean"] = m_mean
                if m_mean is not None:
                    out["mnv3_gray_embeddings"] = _project_and_normalize_mat(
                        out["mnv3_gray_embeddings"], mean=m_mean
                    )

            return out
    except Exception:
        return {}


class AvatarMatcher:
    """Unified dual-engine avatar recognizer with gray-state fallback gallery support."""

    def __init__(
        self,
        models_dir: str | Path | None = None,
        *,
        config: AvatarMatcherConfig | None = None,
        icon_prefix: str | None = None,
        icon_label_map_name: str | None = None,
        recognition_config_paths: Sequence[str | Path] | None = None,
        primary_subdir_name: str | None = None,
        primary_threshold: float | None = None,
        fallback_threshold: float = FALLBACK_COSINE_THRESHOLD,
        primary_gray_threshold: float | None = None,
        fallback_gray_threshold: float = FALLBACK_GRAY_COSINE_THRESHOLD,
        primary_margin_min: float | None = None,
        fallback_margin_min: float = FALLBACK_MARGIN_MIN,
        primary_gray_margin_min: float | None = None,
        fallback_gray_margin_min: float = FALLBACK_GRAY_MARGIN_MIN,
    ) -> None:
        resolved_cfg_paths = (
            tuple(recognition_config_paths)
            if recognition_config_paths is not None
            else (config.recognition_config_paths if config is not None else None)
        )
        cfg_overrides = (
            _load_recognition_overrides(resolved_cfg_paths)
            if resolved_cfg_paths is not None
            else _RECOGNITION_OVERRIDES
        )
        resolved_models_dir = (
            models_dir
            if models_dir is not None
            else (config.models_dir if config is not None else None)
        )
        self.models_dir = Path(resolved_models_dir) if resolved_models_dir is not None else default_models_dir()
        self.icon_prefix = (
            icon_prefix
            if icon_prefix is not None
            else (config.icon_prefix if config is not None else DEFAULT_ICON_PREFIX)
        )
        self.icon_label_map_name = (
            icon_label_map_name
            if icon_label_map_name is not None
            else (config.icon_label_map_name if config is not None else DEFAULT_ICON_LABEL_MAP_NAME)
        )
        self.primary_subdir_name = (
            primary_subdir_name
            if primary_subdir_name is not None
            else (config.primary_subdir_name if config is not None else PRIMARY_SUBDIR_NAME)
        )
        self.recognition_config_paths = (
            tuple(resolved_cfg_paths)
            if resolved_cfg_paths is not None
            else DEFAULT_RECOGNITION_CONFIG_PATHS
        )

        self.primary_threshold = float(
            primary_threshold
            if primary_threshold is not None
            else _cfg_float("primary_cosine_threshold", PRIMARY_COSINE_THRESHOLD, cfg_overrides)
        )
        self.fallback_threshold = float(fallback_threshold)
        self.primary_gray_threshold = float(
            primary_gray_threshold
            if primary_gray_threshold is not None
            else _cfg_float("primary_gray_cosine_threshold", PRIMARY_GRAY_COSINE_THRESHOLD, cfg_overrides)
        )
        self.fallback_gray_threshold = float(fallback_gray_threshold)
        self.primary_margin_min = float(
            primary_margin_min
            if primary_margin_min is not None
            else _cfg_float("primary_margin_min", PRIMARY_MARGIN_MIN, cfg_overrides)
        )
        self.fallback_margin_min = float(fallback_margin_min)
        self.primary_gray_margin_min = float(
            primary_gray_margin_min
            if primary_gray_margin_min is not None
            else _cfg_float("primary_gray_margin_min", PRIMARY_GRAY_MARGIN_MIN, cfg_overrides)
        )
        self.fallback_gray_margin_min = float(fallback_gray_margin_min)

        primary_model_name = config.primary_model_name if config is not None else PRIMARY_MODEL_NAME
        primary_csv_name = config.primary_csv_name if config is not None else PRIMARY_CSV_NAME
        gray_gallery_name = config.gray_gallery_name if config is not None else GRAY_GALLERY_NAME
        fallback_model_name = config.fallback_model_name if config is not None else FALLBACK_MODEL_NAME

        self.primary_path = self.models_dir / primary_model_name
        self.primary_csv_path = self.models_dir / primary_csv_name
        self.gray_gallery_path = self.models_dir / gray_gallery_name
        # Prefer isolated primary official model directory (<models>/<primary_subdir_name>)
        primary_dir = self.models_dir.parent / self.primary_subdir_name
        if (primary_dir / primary_model_name).exists():
            self.primary_path = primary_dir / primary_model_name
            self.primary_csv_path = primary_dir / primary_csv_name
            self.gray_gallery_path = primary_dir / gray_gallery_name
        self.fallback_path = self.models_dir / fallback_model_name

        self._primary_session: Any = None
        self._primary_embeddings: np.ndarray | None = None
        self._primary_labels: list[str] = []
        self._primary_meta: list[dict[str, str]] = []
        self._primary_gray_embeddings: np.ndarray | None = None
        self._primary_gray_labels: list[str] = []
        self._primary_gray_mean: np.ndarray | None = None
        self._primary_gray_abtt_comps: np.ndarray | None = None
        self._primary_error: str = ""

        self._fallback_session: Any = None
        self._fallback_input_name: str = ""
        self._fallback_embeddings: np.ndarray | None = None
        self._fallback_labels: list[str] = []
        self._fallback_gray_embeddings: np.ndarray | None = None
        self._fallback_gray_labels: list[str] = []
        self._fallback_gray_mean: np.ndarray | None = None
        self._fallback_error: str = ""

        self._init_sessions()

    def _init_sessions(self) -> None:
        if ort is None:
            self._primary_error = "onnxruntime not installed"
            self._fallback_error = "onnxruntime not installed"
            return

        gray_data = _load_gray_gallery(self.gray_gallery_path)
        gray_names: list[str] = gray_data.get("names", [])

        # 1. Primary: BetterGI AvatarGridIcon/avatar.onnx (forced CPU!)
        if self.primary_path.exists():
            try:
                so = ort.SessionOptions()
                so.intra_op_num_threads = 1
                so.inter_op_num_threads = 1
                so.enable_cpu_mem_arena = False
                self._primary_session = ort.InferenceSession(
                    str(self.primary_path),
                    sess_options=so,
                    providers=["CPUExecutionProvider"],
                )
                if self.primary_csv_path.exists():
                    self._primary_embeddings, self._primary_labels, self._primary_meta = _load_bettergi_csv(
                        self.primary_csv_path
                    )
                if self._primary_embeddings is None or not self._primary_labels:
                    self._primary_embeddings, self._primary_labels = _load_gallery(
                        self.models_dir / PRIMARY_PROTOTYPES_NAME,
                        self.models_dir / PRIMARY_LABELS_NAME,
                    )
                    self._primary_meta = []
                if "grid_gray_embeddings" in gray_data and gray_names:
                    self._primary_gray_embeddings = gray_data["grid_gray_embeddings"]
                    self._primary_gray_labels = list(gray_names)
                    self._primary_gray_mean = gray_data.get("grid_gray_mean")
                    self._primary_gray_abtt_comps = gray_data.get("grid_gray_abtt_comps")
            except Exception as exc:
                self._primary_session = None
                self._primary_error = str(exc)
        else:
            self._primary_error = f"missing {self.primary_path.name}"

        # 2. Fallback: t9749/mobilenetv3-small-features-onnx (lazy-loaded on demand
        # to avoid keeping two ORT sessions resident and hitting bad allocation).
        if self._primary_session is None:
            self._ensure_fallback_loaded(gray_data=gray_data)

    def _ensure_fallback_loaded(self, gray_data: dict[str, Any] | None = None) -> bool:
        """Lazily initialize the MobileNetV3-Small fallback ONNX session."""
        if self._fallback_session is not None:
            return True
        if ort is None:
            self._fallback_error = "onnxruntime not installed"
            return False
        if not self.fallback_path.exists():
            self._fallback_error = f"missing {self.fallback_path.name}"
            return False
        try:
            so = ort.SessionOptions()
            so.intra_op_num_threads = 1
            so.inter_op_num_threads = 1
            so.enable_cpu_mem_arena = False
            self._fallback_session = ort.InferenceSession(
                str(self.fallback_path),
                sess_options=so,
                providers=["CPUExecutionProvider"],
            )
            self._fallback_input_name = self._fallback_session.get_inputs()[0].name
            self._fallback_embeddings, self._fallback_labels = _load_gallery(
                self.models_dir / FALLBACK_GALLERY_NAME,
                self.models_dir / FALLBACK_LABELS_NAME,
            )
            gd = gray_data if gray_data is not None else _load_gray_gallery(self.gray_gallery_path)
            gray_names: list[str] = gd.get("names", [])
            if "mnv3_gray_embeddings" in gd and gray_names:
                self._fallback_gray_embeddings = gd["mnv3_gray_embeddings"]
                self._fallback_gray_labels = list(gray_names)
                self._fallback_gray_mean = gd.get("mnv3_gray_mean")
            self._fallback_error = ""
            return True
        except Exception as exc:
            self._fallback_session = None
            self._fallback_error = str(exc)
            return False

    @property
    def active_engine(self) -> str:
        if self._primary_session is not None:
            return "bettergi_avatar_onnx"
        if self._fallback_session is not None:
            return "mobilenetv3_small_onnx"
        return "none"

    def is_loaded(self) -> bool:
        return self._primary_session is not None or self._fallback_session is not None

    def release(self) -> bool:
        """Drop ONNXRuntime sessions & RGB/gray gallery arrays to free RAM during idle windows."""
        if (
            not self.is_loaded()
            and self._primary_embeddings is None
            and self._primary_gray_embeddings is None
            and self._fallback_embeddings is None
            and self._fallback_gray_embeddings is None
        ):
            return False
        self._primary_session = None
        self._primary_embeddings = None
        self._primary_labels = []
        self._primary_meta = []
        self._primary_gray_embeddings = None
        self._primary_gray_labels = []
        self._primary_gray_mean = None
        self._primary_gray_abtt_comps = None
        self._fallback_session = None
        self._fallback_embeddings = None
        self._fallback_labels = []
        self._fallback_gray_embeddings = None
        self._fallback_gray_labels = []
        self._fallback_gray_mean = None
        gc.collect()
        return True

    def status_summary(self) -> dict[str, Any]:
        if self._primary_gray_embeddings is None:
            p_proj = "none"
        elif self._primary_gray_abtt_comps is not None:
            p_proj = f"abtt_{int(self._primary_gray_abtt_comps.shape[0])}"
        elif self._primary_gray_mean is not None:
            p_proj = "mean_center"
        else:
            p_proj = "raw"
        if self._fallback_gray_embeddings is None:
            f_proj = "none"
        elif self._fallback_gray_mean is not None:
            f_proj = "mean_center"
        else:
            f_proj = "raw"
        return {
            "models_dir": str(self.models_dir),
            "active_engine": self.active_engine,
            "primary_ready": self._primary_session is not None,
            "primary_gallery_size": len(self._primary_labels),
            "primary_gray_gallery_size": len(self._primary_gray_labels),
            "primary_gray_projection": p_proj,
            "primary_error": self._primary_error,
            "fallback_ready": self._fallback_session is not None,
            "fallback_gallery_size": len(self._fallback_labels),
            "fallback_gray_gallery_size": len(self._fallback_gray_labels),
            "fallback_gray_projection": f_proj,
            "fallback_error": self._fallback_error,
        }

    def _cosine_search_with_margin(
        self,
        emb: np.ndarray,
        gallery: np.ndarray | None,
        labels: Sequence[str],
        threshold: float,
        margin_min: float = 0.0,
    ) -> tuple[bool, str | None, float, str]:
        if gallery is None or len(labels) == 0 or emb.size == 0:
            return False, None, 0.0, "gallery_empty"
        if gallery.shape[1] != emb.size:
            return False, None, 0.0, "gallery_empty"
        sims = np.asarray(gallery @ emb, dtype=np.float32)
        if not np.any(np.isfinite(sims)):
            return False, None, 0.0, "below_threshold"
        finite_sims = np.where(np.isfinite(sims), sims, -np.inf)
        best_idx = int(np.argmax(finite_sims))
        best_score = float(finite_sims[best_idx])
        if not np.isfinite(best_score):
            return False, None, 0.0, "below_threshold"
        if best_score < threshold or best_idx >= len(labels):
            return False, None, round(best_score, 4), "below_threshold"

        best_label = labels[best_idx]
        if margin_min > 0.0:
            n_cmp = min(len(labels), int(finite_sims.shape[0]))
            second_score = -np.inf
            for i in range(n_cmp):
                if labels[i] != best_label:
                    val = float(finite_sims[i])
                    if val > second_score:
                        second_score = val
            if np.isfinite(second_score) and (best_score - second_score) < margin_min:
                return False, None, round(best_score, 4), "ambiguous_margin"

        return True, best_label, round(best_score, 4), ""

    def _cosine_search(
        self,
        emb: np.ndarray,
        gallery: np.ndarray | None,
        labels: Sequence[str],
        threshold: float,
        margin_min: float = 0.0,
    ) -> tuple[bool, str | None, float]:
        matched, key, score, _reason = self._cosine_search_with_margin(
            emb, gallery, labels, threshold, margin_min=margin_min
        )
        return matched, key, score

    def _embed_primary(
        self, crop_bgr: np.ndarray, elem_bgr: np.ndarray | None = None
    ) -> tuple[np.ndarray | None, list[float] | None, str | None]:
        # BetterGI AvatarGridIcon/avatar.onnx expects [-1, 1] normalization ((x - 0.5) / 0.5),
        # verified against official avatar.csv (4x higher Top-1 & max cosine 0.9156 vs 0.7571).
        img_tensor = _bgr_to_rgb_chw(crop_bgr, PRIMARY_IMAGE_SIZE, neg1_pos1=True)
        if elem_bgr is None or elem_bgr.size == 0:
            elem_tensor = np.zeros((1, 3, PRIMARY_ELEMENT_SIZE, PRIMARY_ELEMENT_SIZE), dtype=np.float32)
        else:
            elem_tensor = _bgr_to_rgb_chw(elem_bgr, PRIMARY_ELEMENT_SIZE, neg1_pos1=True)

        # Request ONLY ["embedding", "element_logits"] (never rarity_logits!)
        outputs = self._primary_session.run(
            PRIMARY_OUTPUT_NAMES,
            {
                "input_image": img_tensor,
                "input_element_image": elem_tensor,
            },
        )
        emb, err = try_l2_normalize(outputs[0])
        elem_logits = np.asarray(outputs[1], dtype=np.float32).reshape(-1).tolist()
        return emb, elem_logits, err

    def _embed_fallback(self, crop_bgr: np.ndarray) -> tuple[np.ndarray | None, str | None]:
        img_tensor = _bgr_to_rgb_chw(crop_bgr, FALLBACK_IMAGE_SIZE, imagenet_norm=True)
        outputs = self._fallback_session.run(None, {self._fallback_input_name: img_tensor})
        return try_l2_normalize(outputs[0])

    def _run_primary(
        self,
        crop_bgr: np.ndarray,
        elem_bgr: np.ndarray | None,
        badge: BadgeResult,
    ) -> AvatarMatchResult:
        use_gray = (
            badge.is_disabled
            and self._primary_gray_embeddings is not None
            and len(self._primary_gray_labels) > 0
        )
        gallery = self._primary_gray_embeddings if use_gray else self._primary_embeddings
        labels = self._primary_gray_labels if use_gray else self._primary_labels
        threshold = self.primary_gray_threshold if use_gray else self.primary_threshold
        margin_min = self.primary_gray_margin_min if use_gray else self.primary_margin_min
        route = "gray_fallback" if use_gray else "rgb_primary"

        infer_crop = enhance_disabled_card(crop_bgr) if badge.is_disabled else crop_bgr
        if _is_empty_or_low_contrast_slot(badge):
            return AvatarMatchResult(
                matched=False,
                character_key=None,
                score=0.0,
                engine="bettergi_avatar_onnx",
                badge=badge,
                reason="empty_or_low_contrast_slot",
                is_disabled=badge.is_disabled,
                is_gray=badge.is_disabled,
                gallery_route=route,
            )
        emb, elem_logits, err = self._embed_primary(infer_crop, elem_bgr)
        if emb is not None and use_gray and (
            self._primary_gray_mean is not None or self._primary_gray_abtt_comps is not None
        ):
            emb, err = _project_and_normalize_vec(
                emb, mean=self._primary_gray_mean, abtt_comps=self._primary_gray_abtt_comps
            )
        if emb is None:
            return AvatarMatchResult(
                matched=False,
                character_key=None,
                score=0.0,
                engine="bettergi_avatar_onnx",
                element_logits=elem_logits,
                badge=badge,
                reason=err or "invalid_embedding",
                is_disabled=badge.is_disabled,
                is_gray=badge.is_disabled,
                gallery_route=route,
            )

        matched, key, score, reason = self._cosine_search_with_margin(
            emb, gallery, labels, threshold, margin_min=margin_min
        )

        # If corner badge (试用/助演) caused below-threshold or ambiguous score, retry once with badge mask
        if not matched and badge.badge in ("trial", "support"):
            masked_crop = mask_corner_badges(infer_crop)
            m_emb, m_logits, m_err = self._embed_primary(masked_crop, elem_bgr)
            if m_emb is not None and m_err is None and use_gray and (
                self._primary_gray_mean is not None or self._primary_gray_abtt_comps is not None
            ):
                m_emb, m_err = _project_and_normalize_vec(
                    m_emb, mean=self._primary_gray_mean, abtt_comps=self._primary_gray_abtt_comps
                )
            if m_emb is not None and m_err is None:
                m_matched, m_key, m_score, m_reason = self._cosine_search_with_margin(
                    m_emb, gallery, labels, threshold, margin_min=margin_min
                )
                if m_matched or m_score > score:
                    emb, elem_logits = m_emb, m_logits
                    matched, key, score, reason = m_matched, m_key, m_score, m_reason

        return AvatarMatchResult(
            matched=matched,
            character_key=key,
            score=score,
            engine="bettergi_avatar_onnx",
            element_logits=elem_logits,
            embedding_dim=int(emb.size),
            badge=badge,
            reason=reason,
            is_disabled=badge.is_disabled,
            is_gray=badge.is_disabled,
            gallery_route=route,
            embedding=emb,
        )

    def _run_fallback(self, crop_bgr: np.ndarray, badge: BadgeResult) -> AvatarMatchResult:
        use_gray = (
            badge.is_disabled
            and self._fallback_gray_embeddings is not None
            and len(self._fallback_gray_labels) > 0
        )
        gallery = self._fallback_gray_embeddings if use_gray else self._fallback_embeddings
        labels = self._fallback_gray_labels if use_gray else self._fallback_labels
        threshold = self.fallback_gray_threshold if use_gray else self.fallback_threshold
        margin_min = self.fallback_gray_margin_min if use_gray else self.fallback_margin_min
        route = "gray_fallback" if use_gray else "rgb_primary"

        infer_crop = enhance_disabled_card(crop_bgr) if badge.is_disabled else crop_bgr
        if _is_empty_or_low_contrast_slot(badge):
            return AvatarMatchResult(
                matched=False,
                character_key=None,
                score=0.0,
                engine="mobilenetv3_small_onnx",
                badge=badge,
                reason="empty_or_low_contrast_slot",
                is_disabled=badge.is_disabled,
                is_gray=badge.is_disabled,
                gallery_route=route,
            )
        emb, err = self._embed_fallback(infer_crop)
        if emb is not None and use_gray and self._fallback_gray_mean is not None:
            emb, err = _project_and_normalize_vec(emb, mean=self._fallback_gray_mean)
        if emb is None:
            return AvatarMatchResult(
                matched=False,
                character_key=None,
                score=0.0,
                engine="mobilenetv3_small_onnx",
                badge=badge,
                reason=err or "invalid_embedding",
                is_disabled=badge.is_disabled,
                is_gray=badge.is_disabled,
                gallery_route=route,
            )

        matched, key, score, reason = self._cosine_search_with_margin(
            emb, gallery, labels, threshold, margin_min=margin_min
        )

        if not matched and badge.badge in ("trial", "support"):
            masked_crop = mask_corner_badges(infer_crop)
            m_emb, m_err = self._embed_fallback(masked_crop)
            if m_emb is not None and m_err is None and use_gray and self._fallback_gray_mean is not None:
                m_emb, m_err = _project_and_normalize_vec(m_emb, mean=self._fallback_gray_mean)
            if m_emb is not None and m_err is None:
                m_matched, m_key, m_score, m_reason = self._cosine_search_with_margin(
                    m_emb, gallery, labels, threshold, margin_min=margin_min
                )
                if m_matched or m_score > score:
                    emb = m_emb
                    matched, key, score, reason = m_matched, m_key, m_score, m_reason

        return AvatarMatchResult(
            matched=matched,
            character_key=key,
            score=score,
            engine="mobilenetv3_small_onnx",
            element_logits=None,
            embedding_dim=int(emb.size),
            badge=badge,
            reason=reason,
            is_disabled=badge.is_disabled,
            is_gray=badge.is_disabled,
            gallery_route=route,
            embedding=emb,
        )

    def match_avatar(
        self, crop_bgr: np.ndarray, elem_bgr: np.ndarray | None = None
    ) -> AvatarMatchResult:
        """Match a single character portrait crop using primary engine or fallback."""
        if crop_bgr is None or crop_bgr.size == 0:
            return AvatarMatchResult(
                matched=False,
                character_key=None,
                score=0.0,
                engine="none",
                badge=BadgeResult(),
                reason="empty_crop",
                is_disabled=False,
                is_gray=False,
            )
        if crop_bgr.ndim != 3 or crop_bgr.shape[2] < 3 or min(crop_bgr.shape[0], crop_bgr.shape[1]) < 8:
            return AvatarMatchResult(
                matched=False,
                character_key=None,
                score=0.0,
                engine="none",
                badge=BadgeResult(),
                reason="invalid_crop_shape",
                is_disabled=False,
                is_gray=False,
            )
        badge = detect_badge(crop_bgr)
        if self._primary_session is not None:
            try:
                return self._run_primary(crop_bgr, elem_bgr, badge)
            except Exception as exc:
                self._primary_error = str(exc)
        if self._ensure_fallback_loaded():
            try:
                return self._run_fallback(crop_bgr, badge)
            except Exception as exc:
                self._fallback_error = str(exc)
        return AvatarMatchResult(
            matched=False,
            character_key=None,
            score=0.0,
            engine="none",
            badge=badge,
            reason=self._primary_error or self._fallback_error or "no_engine_available",
            is_disabled=badge.is_disabled,
            is_gray=badge.is_disabled,
        )

    def match_opening_row(
        self,
        slots_bgr: Sequence[np.ndarray],
        elem_slots_bgr: Sequence[np.ndarray | None] | None = None,
    ) -> list[SlotMatch]:
        """Match ordered opening characters (left -> right, preserving 1..6 slot order)."""
        results: list[SlotMatch] = []
        for idx, crop in enumerate(slots_bgr):
            elem = elem_slots_bgr[idx] if elem_slots_bgr and idx < len(elem_slots_bgr) else None
            res = self.match_avatar(crop, elem)
            b = res.badge or BadgeResult()
            results.append(
                SlotMatch(
                    index=idx + 1,
                    row=0,
                    col=idx,
                    character_key=res.character_key,
                    score=res.score,
                    matched=res.matched,
                    badge=b.badge,
                    badge_zh=b.badge_zh,
                    is_disabled=res.is_disabled,
                    engine=res.engine,
                    gallery_route=res.gallery_route,
                )
            )
        return results

    def match_standby_grid(
        self,
        grid_rows_bgr: Sequence[Sequence[np.ndarray]],
        elem_grid_bgr: Sequence[Sequence[np.ndarray | None]] | None = None,
    ) -> list[SlotMatch]:
        """Match standby character grid rows, preserving ``(row, col)`` and linear order."""
        results: list[SlotMatch] = []
        linear_idx = 0
        for r_idx, row_crops in enumerate(grid_rows_bgr):
            for c_idx, crop in enumerate(row_crops):
                linear_idx += 1
                elem = None
                if elem_grid_bgr and r_idx < len(elem_grid_bgr) and c_idx < len(elem_grid_bgr[r_idx]):
                    elem = elem_grid_bgr[r_idx][c_idx]
                res = self.match_avatar(crop, elem)
                b = res.badge or BadgeResult()
                results.append(
                    SlotMatch(
                        index=linear_idx,
                        row=r_idx,
                        col=c_idx,
                        character_key=res.character_key,
                        score=res.score,
                        matched=res.matched,
                        badge=b.badge,
                        badge_zh=b.badge_zh,
                        is_disabled=res.is_disabled,
                        engine=res.engine,
                        gallery_route=res.gallery_route,
                    )
                )
        return results

    def _discover_icon_files(self, icon_dir: str | Path, icon_prefix: str | None = None) -> tuple[list[Path], str]:
        prefix = self.icon_prefix if icon_prefix is None else icon_prefix
        icon_root = Path(icon_dir)
        files = sorted(icon_root.glob(f"{prefix}*.png")) if prefix else sorted(icon_root.glob("*.png"))
        if not files and prefix:
            files = sorted(icon_root.glob("*.png"))
        return files, prefix

    def build_fallback_gallery_from_icons(
        self,
        icon_dir: str | Path,
        *,
        out_npz: str | Path | None = None,
        out_labels: str | Path | None = None,
        icon_prefix: str | None = None,
    ) -> int:
        """Compute zero-training MobileNetV3-Small embeddings for icon PNGs."""
        if not self._ensure_fallback_loaded():
            raise RuntimeError(f"Fallback engine unavailable: {self._fallback_error}")
        if cv2 is None:
            raise RuntimeError("opencv-python is required to load PNG icon files")

        files, prefix = self._discover_icon_files(icon_dir, icon_prefix)
        if not files:
            return 0

        embs: list[np.ndarray] = []
        labels: list[str] = []
        for f in files:
            img = cv2.imdecode(np.fromfile(str(f), dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            emb, err = self._embed_fallback(img)
            if emb is not None and err is None:
                embs.append(emb)
                labels.append(f.stem.replace(prefix, "") if prefix else f.stem)

        if not embs:
            return 0

        mat = np.stack(embs, axis=0).astype(np.float32)
        npz_target = Path(out_npz) if out_npz else (self.models_dir / FALLBACK_GALLERY_NAME)
        lbl_target = Path(out_labels) if out_labels else (self.models_dir / FALLBACK_LABELS_NAME)
        npz_target.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(str(npz_target), embeddings=mat, labels=np.array(labels))
        lbl_target.write_text(json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8")

        self._fallback_embeddings = mat
        self._fallback_labels = labels
        return len(labels)

    def build_gray_gallery_from_icons(
        self,
        icon_dir: str | Path,
        *,
        icon_to_zh_path: str | Path | None = None,
        out_npz: str | Path | None = None,
        dim_factor: float = GRAY_DIM_FACTOR_DEFAULT,
        apply_clahe: bool = True,
        icon_prefix: str | None = None,
    ) -> int:
        """Build pickle-free ``avatar_gray_gallery.npz`` using already-loaded ONNX sessions.

        If ``icon_label_map_name`` (default ``icon_to_zh.json``) is present, maps icon stems
        to localized names dynamically without hardcoding any character names in code.
        """
        if not self.is_loaded():
            raise RuntimeError("No ONNX avatar model loaded")
        if cv2 is None:
            raise RuntimeError("opencv-python is required to load PNG icon files")

        files, prefix = self._discover_icon_files(icon_dir, icon_prefix)
        if not files:
            return 0

        zh_map: dict[str, str] = {}
        map_path = Path(icon_to_zh_path) if icon_to_zh_path else (self.models_dir / self.icon_label_map_name)
        if map_path.is_file():
            raw_map = json.loads(map_path.read_text(encoding="utf-8"))
            if isinstance(raw_map, dict):
                zh_map = {str(k): str(v) for k, v in raw_map.items()}

        names: list[str] = []
        g_rgb_list: list[np.ndarray] = []
        g_gray_list: list[np.ndarray] = []
        m_rgb_list: list[np.ndarray] = []
        m_gray_list: list[np.ndarray] = []

        for f in files:
            img = cv2.imdecode(np.fromfile(str(f), dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            gray_img = to_gray_disabled(img, dim_factor=dim_factor, apply_clahe=apply_clahe)

            g_r = g_g = m_r = m_g = None
            if self._primary_session is not None:
                g_r, _, err_r = self._embed_primary(img)
                g_g, _, err_g = self._embed_primary(gray_img)
                if g_r is None or g_g is None or err_r is not None or err_g is not None:
                    continue
            if self._fallback_session is not None:
                m_r, err_mr = self._embed_fallback(img)
                m_g, err_mg = self._embed_fallback(gray_img)
                if m_r is None or m_g is None or err_mr is not None or err_mg is not None:
                    continue

            fallback_label = f.stem.replace(prefix, "") if prefix else f.stem
            label = zh_map.get(f.stem) or fallback_label
            names.append(label)
            if self._primary_session is not None and g_r is not None and g_g is not None:
                g_rgb_list.append(g_r)
                g_gray_list.append(g_g)
            if self._fallback_session is not None and m_r is not None and m_g is not None:
                m_rgb_list.append(m_r)
                m_gray_list.append(m_g)

        if not names:
            return 0

        save_dict: dict[str, Any] = {
            "names": np.array(names, dtype="<U128"),
        }
        if g_rgb_list:
            g_rgb_mat = np.stack(g_rgb_list, axis=0).astype(np.float32)
            g_gray_mat = np.stack(g_gray_list, axis=0).astype(np.float32)
            save_dict["grid_rgb_embeddings"] = g_rgb_mat
            save_dict["grid_gray_embeddings"] = g_gray_mat
            self._primary_gray_embeddings = g_gray_mat
            self._primary_gray_labels = list(names)
        if m_rgb_list:
            m_rgb_mat = np.stack(m_rgb_list, axis=0).astype(np.float32)
            m_gray_mat = np.stack(m_gray_list, axis=0).astype(np.float32)
            save_dict["mnv3_rgb_embeddings"] = m_rgb_mat
            save_dict["mnv3_gray_embeddings"] = m_gray_mat
            self._fallback_gray_embeddings = m_gray_mat
            self._fallback_gray_labels = list(names)

        meta = {
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "count": len(names),
            "dim_factor": float(dim_factor),
            "apply_clahe": bool(apply_clahe),
            "has_grid": bool(g_rgb_list),
            "has_mnv3": bool(m_rgb_list),
            "safe_outputs": list(PRIMARY_OUTPUT_NAMES),
        }
        save_dict["meta_json"] = np.array(json.dumps(meta, ensure_ascii=False))

        target = Path(out_npz) if out_npz else self.gray_gallery_path
        target.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(str(target), **save_dict)
        return len(names)


_DEFAULT_MATCHER: AvatarMatcher | None = None
_DEFAULT_MATCHER_LOCK = threading.Lock()


def release_default_matcher() -> bool:
    """Release the module-level cached ``AvatarMatcher`` to free ONNXRuntime memory."""
    global _DEFAULT_MATCHER
    with _DEFAULT_MATCHER_LOCK:
        matcher = _DEFAULT_MATCHER
        if matcher is None:
            return False
        _DEFAULT_MATCHER = None
        return matcher.release()


def default_matcher() -> AvatarMatcher:
    """Load the shared matcher once, including during concurrent first use."""
    global _DEFAULT_MATCHER
    matcher = _DEFAULT_MATCHER
    if matcher is None:
        with _DEFAULT_MATCHER_LOCK:
            matcher = _DEFAULT_MATCHER
            if matcher is None:
                matcher = AvatarMatcher()
                _DEFAULT_MATCHER = matcher
    return matcher


def match_avatar(crop_bgr: np.ndarray, elem_bgr: np.ndarray | None = None) -> AvatarMatchResult:
    """Module-level convenience wrapper using the cached default ``AvatarMatcher``."""
    return default_matcher().match_avatar(crop_bgr, elem_bgr=elem_bgr)
