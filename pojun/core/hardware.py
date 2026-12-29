"""Cross-vendor GPU/CPU Execution Provider selector (NVIDIA / AMD / Intel / CPU)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class ProviderPlan:
    vendor: str
    provider: str
    provider_options: dict[str, object]
    requires_global_lock: bool
    static_shape_required: bool
    recommended_opset: int = 21
    reason: str = ""


def detect_available_ort_providers() -> tuple[str, ...]:
    try:
        import onnxruntime as ort  # type: ignore

        return tuple(ort.get_available_providers())
    except Exception:
        return ("CPUExecutionProvider",)


def select_execution_provider(
    preference: str = "auto",
    available_providers: Sequence[str] | None = None,
    allow_intel_npu: bool = False,
) -> ProviderPlan:
    pref = preference.strip().lower()
    avail = set(
        available_providers if available_providers is not None else detect_available_ort_providers()
    )

    if pref == "cpu":
        return ProviderPlan(
            vendor="cpu",
            provider="CPUExecutionProvider",
            provider_options={},
            requires_global_lock=False,
            static_shape_required=False,
            reason="Pure CPU mode (0 VRAM contention, safe for Baidu Cloud & low-VRAM PCs)",
        )

    if pref in ("nvidia", "auto") and "CUDAExecutionProvider" in avail:
        return ProviderPlan(
            vendor="nvidia",
            provider="CUDAExecutionProvider",
            provider_options={"arena_extend_strategy": "kSameAsRequested"},
            requires_global_lock=False,
            static_shape_required=False,
            reason="NVIDIA CUDA EP (requires ONNX opset 21 to avoid silent CPU Conv fallback)",
        )

    if pref in ("intel", "auto") and "OpenVINOExecutionProvider" in avail:
        device_type = "NPU_FP16" if allow_intel_npu else "GPU_FP16"
        return ProviderPlan(
            vendor="intel",
            provider="OpenVINOExecutionProvider",
            provider_options={"device_type": device_type},
            requires_global_lock=False,
            static_shape_required=True,
            reason="Intel OpenVINO EP with fixed-shape bucketing (NPU off by default)",
        )

    if pref in ("amd", "nvidia", "intel", "auto") and "DmlExecutionProvider" in avail:
        vendor = pref if pref in ("amd", "nvidia", "intel") else "amd"
        return ProviderPlan(
            vendor=vendor,
            provider="DmlExecutionProvider",
            provider_options={"device_id": 0},
            requires_global_lock=True,
            static_shape_required=False,
            reason="Windows DirectML EP guarded by global lock + auto CPU fallback",
        )

    return ProviderPlan(
        vendor="cpu",
        provider="CPUExecutionProvider",
        provider_options={},
        requires_global_lock=False,
        static_shape_required=False,
        reason="Fallback to CPUExecutionProvider (no GPU EP available)",
    )
