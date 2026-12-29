"""Multi-resolution & DPI anchor scaling from a 1920x1080 reference canvas.

Supports 16:9, 16:10, and 21:9 aspect ratios without hardcoding pixel offsets.
"""
from __future__ import annotations

from dataclasses import dataclass

REF_WIDTH = 1920.0
REF_HEIGHT = 1080.0


@dataclass(frozen=True)
class RectBox:
    x1: int
    y1: int
    x2: int
    y2: int

    def as_tuple(self) -> tuple[int, int, int, int]:
        return (self.x1, self.y1, self.x2, self.y2)

    @property
    def width(self) -> int:
        return max(0, self.x2 - self.x1)

    @property
    def height(self) -> int:
        return max(0, self.y2 - self.y1)


class ResolutionAdapter:
    """Maps 1920x1080 normalized/reference ROIs onto any real frame size."""

    def __init__(self, width: int, height: int, dpi_scale: float = 1.0) -> None:
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.dpi_scale = max(0.5, float(dpi_scale))
        self.aspect = self.width / self.height

        # Uniform UI scale anchored to height for 16:9/21:9, width for narrower 16:10
        self.scale_y = self.height / REF_HEIGHT
        self.scale_x = self.width / REF_WIDTH
        self.ui_scale = min(self.scale_x, self.scale_y)
        self.offset_x = (self.width - REF_WIDTH * self.ui_scale) * 0.5
        self.offset_y = (self.height - REF_HEIGHT * self.ui_scale) * 0.5

    @property
    def aspect_class(self) -> str:
        if self.aspect >= 2.1:
            return "21:9"
        if self.aspect <= 1.65:
            return "16:10"
        return "16:9"

    def _clamp(self, x1: float, y1: float, x2: float, y2: float) -> RectBox:
        ix1 = max(0, min(self.width - 1, int(round(x1))))
        iy1 = max(0, min(self.height - 1, int(round(y1))))
        ix2 = max(ix1 + 1, min(self.width, int(round(x2))))
        iy2 = max(iy1 + 1, min(self.height, int(round(y2))))
        return RectBox(ix1, iy1, ix2, iy2)

    def map_ref(
        self,
        rx1: float,
        ry1: float,
        rx2: float,
        ry2: float,
        *,
        anchor: str = "center",
    ) -> RectBox:
        """Map a 1920x1080 reference box using UI anchor (top_left, top_right, center, bottom_right, stretch)."""
        if anchor == "top_left":
            return self._clamp(rx1 * self.ui_scale, ry1 * self.ui_scale, rx2 * self.ui_scale, ry2 * self.ui_scale)
        if anchor == "top_right":
            dx = self.width - REF_WIDTH * self.ui_scale
            return self._clamp(
                dx + rx1 * self.ui_scale,
                ry1 * self.ui_scale,
                dx + rx2 * self.ui_scale,
                ry2 * self.ui_scale,
            )
        if anchor == "bottom_right":
            dx = self.width - REF_WIDTH * self.ui_scale
            dy = self.height - REF_HEIGHT * self.ui_scale
            return self._clamp(
                dx + rx1 * self.ui_scale,
                dy + ry1 * self.ui_scale,
                dx + rx2 * self.ui_scale,
                dy + ry2 * self.ui_scale,
            )
        if anchor == "stretch":
            return self._clamp(rx1 * self.scale_x, ry1 * self.scale_y, rx2 * self.scale_x, ry2 * self.scale_y)
        # Default: center-anchored uniform scaling (best for modals & 21:9 ultrawide)
        return self._clamp(
            self.offset_x + rx1 * self.ui_scale,
            self.offset_y + ry1 * self.ui_scale,
            self.offset_x + rx2 * self.ui_scale,
            self.offset_y + ry2 * self.ui_scale,
        )

    def header_box(self) -> RectBox:
        return self.map_ref(0, 0, 540, 96, anchor="top_left")

    def modal_banner_box(self) -> RectBox:
        return self.map_ref(240, 96, 1680, 670, anchor="center")

    def confirm_opening_slots(self, count: int = 6) -> list[RectBox]:
        """6 ordered opening character portrait slots inside the run-confirmation modal."""
        start_x, end_x = 540.0, 1380.0
        step = (end_x - start_x) / count
        pad = 10.0
        return [
            self.map_ref(start_x + i * step + pad, 344, start_x + (i + 1) * step - pad, 488, anchor="center")
            for i in range(count)
        ]

    def confirm_standby_front_row(self, count: int = 6) -> list[RectBox]:
        """Front row of standby characters inside the run-confirmation modal."""
        start_x, end_x = 540.0, 1380.0
        step = (end_x - start_x) / count
        pad = 10.0
        return [
            self.map_ref(start_x + i * step + pad, 606, start_x + (i + 1) * step - pad, 750, anchor="center")
            for i in range(count)
        ]

    def team_setup_special_guest_slots(self, count: int = 4) -> list[RectBox]:
        """4 special-guest portrait slots inside the team_setup screen (zero hardcoded names)."""
        start_x, end_x = 186.0, 882.0
        step = (end_x - start_x) / count
        pad = 12.0
        return [
            self.map_ref(start_x + i * step + pad, 294, start_x + (i + 1) * step - pad, 424, anchor="center")
            for i in range(count)
        ]
