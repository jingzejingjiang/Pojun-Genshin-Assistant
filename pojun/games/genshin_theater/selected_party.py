"""Read the four selected portraits for team-page prefetching only."""
from __future__ import annotations

from PIL import Image

from ...core.resolution_adapter import ResolutionAdapter
from .roster_scan import _identify


def read_selected_party(frame: Image.Image) -> list[str]:
    """Return a confident complete row in slot order, or [] to discard prefetch."""
    if frame.width < 640 or frame.height < 360:
        return []
    layout = ResolutionAdapter(*frame.size)

    def box(x, top, bottom):
        return layout.map_ref(.75*x, .75*top, .75*(x+164), .75*bottom).as_tuple()

    # The level strip of an unfilled slot is pale but contains only "--".
    # Reject incomplete teams before invoking the shared avatar matcher.
    columns = (1466, 1671, 1876, 2081)
    for x in columns:
        level = frame.resize((82, 18), Image.Resampling.BILINEAR, box(x, 1228, 1264))
        histogram = level.convert("L").histogram()
        if sum(histogram[:160]) < 52 or sum(histogram[196:]) < 1000:
            return []

    names = []
    try:
        for x in columns:
            tile = frame.resize((115, 115), Image.Resampling.BILINEAR, box(x, 1063, 1227))
            name = _identify(tile.convert("RGB").tobytes())
            if not name or name in names:
                return []
            names.append(name)
    except (ImportError, OSError, RuntimeError, ValueError):
        return []
    return names
