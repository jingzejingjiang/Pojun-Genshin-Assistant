"""Game-agnostic core engine for real-time 1080p vision & decision assistants."""

import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

from .capture import (
    DEFAULT_ALLOWED_EXES,
    DEFAULT_WINDOW_TITLES,
    CaptureConfig,
    CaptureMetrics,
    MockCaptureSource,
    Win32BitBltCapture,
    enable_per_monitor_v2_dpi,
)
from .hardware import ProviderPlan, detect_available_ort_providers, select_execution_provider
from .hud_model import (
    DEFAULT_NEUTRAL_THEME_ID,
    BadgeStyle,
    HudSlotGroup,
    HudSlotItem,
    HudStepItem,
    HudViewModel,
    ThemeProfile,
    default_neutral_theme,
)
from .hud_probe import (
    FIXED_OCR_WIDTH_BUCKETS,
    RECOMMENDED_ONNX_OPSET,
    InferenceGuardStats,
    SerializedInferenceGuard,
    bright_pixel_ratio,
    bucket_ocr_width,
    colored_glow_ratio,
    crop_relative,
    unblend_alpha_rgb,
)
from .plugin import (
    CANONICAL_HEIGHT,
    CANONICAL_WIDTH,
    FALLBACK_MIN_HEIGHT,
    ActionCommand,
    ExecutionBackend,
    FrameQuality,
    GameAdapter,
    HudSnapshot,
    OverlayOnlyBackend,
    RelativeRect,
)
from .storage import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_DB_PATH,
    DEFAULT_GAME_ID,
    GameAccountStore,
    StoredAccountProfile,
    StoredCharacter,
)

__all__ = [
    "CANONICAL_WIDTH",
    "CANONICAL_HEIGHT",
    "FALLBACK_MIN_HEIGHT",
    "RECOMMENDED_ONNX_OPSET",
    "FIXED_OCR_WIDTH_BUCKETS",
    "RelativeRect",
    "FrameQuality",
    "HudSnapshot",
    "ActionCommand",
    "GameAdapter",
    "ExecutionBackend",
    "OverlayOnlyBackend",
    "DEFAULT_WINDOW_TITLES",
    "DEFAULT_ALLOWED_EXES",
    "CaptureConfig",
    "CaptureMetrics",
    "Win32BitBltCapture",
    "MockCaptureSource",
    "enable_per_monitor_v2_dpi",
    "ProviderPlan",
    "detect_available_ort_providers",
    "select_execution_provider",
    "DEFAULT_NEUTRAL_THEME_ID",
    "BadgeStyle",
    "ThemeProfile",
    "HudSlotItem",
    "HudSlotGroup",
    "HudStepItem",
    "HudViewModel",
    "default_neutral_theme",
    "InferenceGuardStats",
    "SerializedInferenceGuard",
    "bucket_ocr_width",
    "unblend_alpha_rgb",
    "crop_relative",
    "bright_pixel_ratio",
    "colored_glow_ratio",
    "DEFAULT_DB_PATH",
    "DEFAULT_CONFIG_PATH",
    "DEFAULT_GAME_ID",
    "GameAccountStore",
    "StoredAccountProfile",
    "StoredCharacter",
]
