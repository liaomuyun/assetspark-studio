"""Geometry uses normalized coordinates. Overlap percentages range from 0 to 100."""
import math
import textwrap
from copy import deepcopy
from typing import Any, Dict, List, Tuple

import numpy as np


def _rect(values):
    x, y, u, v = map(float, values)
    if not all(map(math.isfinite, (x, y, u, v))) or x > u or y > v:
        raise ValueError("Expected finite, ordered rectangle endpoints")
    return x, y, u, v


def rect_overlap_metrics(a_norm, b_norm) -> Dict[str, float]:
    x, y, u, v = _rect(a_norm)
    p, q, r, s = _rect(b_norm)
    area_a, area_b = (u-x)*(v-y), (r-p)*(s-q)
    intersection = max(0.0, min(u, r)-max(x, p)) * max(0.0, min(v, s)-max(y, q))
    union = area_a + area_b - intersection
    return dict(intersection_area=intersection,
                overlap_pct_of_a=100*intersection/area_a if area_a else 0.0,
                overlap_pct_of_b=100*intersection/area_b if area_b else 0.0,
                iou=intersection/union if union else 0.0)


def check_viewport_clipping(rect_norm, safe_margin_norm=(0.03, 0.03, 0.97, 0.97)) -> Dict[str, Any]:
    x, y, u, v = _rect(rect_norm)
    left, top, right, bottom = _rect(safe_margin_norm)
    overflow = dict(left=left-x, top=top-y, right=u-right, bottom=v-bottom)
    edges = [k for k, value in overflow.items() if value > 0]
    return dict(clipped=bool(edges), edges=edges, max_overflow_norm=max(0.0, *overflow.values()))


def wcag_contrast_ratio(fg_rgb: Tuple[int, int, int], bg_rgb_arr: np.ndarray) -> float:
    """Minimum WCAG 2.1 contrast against any supplied background pixel (sRGB 0..255)."""
    def luminance(rgb):
        channels = np.asarray(rgb, dtype=np.float64) / 255
        if channels.shape[-1:] != (3,) or not channels.size or not np.all((channels >= 0) & (channels <= 1)):
            raise ValueError("Expected nonempty RGB values in [0, 255]")
        linear = np.where(channels <= .04045, channels / 12.92, ((channels + .055) / 1.055) ** 2.4)
        return linear @ np.array([.2126, .7152, .0722])
    if np.shape(fg_rgb) != (3,):
        raise ValueError("Expected one foreground RGB triple")
    fg, bg = luminance(fg_rgb), luminance(bg_rgb_arr)
    return float(np.min((np.maximum(fg, bg) + .05) / (np.minimum(fg, bg) + .05)))


def check_text_truncation(text: str, max_chars_per_line: int, max_lines: int) -> Dict[str, Any]:
    """Character-budget estimate with word wrapping, long words and explicit line breaks."""
    if max_chars_per_line < 1 or max_lines < 1:
        raise ValueError("Line width and line count must be positive")
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        lines.extend(textwrap.wrap(line, width=max_chars_per_line) or [""])
    return dict(truncated=len(lines) > max_lines, required_lines=len(lines), max_lines=max_lines,
                overflow_lines=max(0, len(lines)-max_lines), visible_text="\n".join(lines[:max_lines]))


def aggregate_audit_report(report_name: str, entries: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Aggregate entries carrying a check status or gate_status, retaining all evidence."""
    counts = dict(PASS=0, WARN=0, BLOCKED=0, UNVERIFIED=0)
    for row in entries:
        status = row.get("gate_status", row.get("status", "UNVERIFIED"))
        if status == "FAIL":
            status = "BLOCKED"
        if status not in counts:
            raise ValueError(f"Unknown audit status: {status}")
        counts[status] += 1
    status = next((s for s in ("BLOCKED", "WARN", "UNVERIFIED", "PASS") if counts[s]), "UNVERIFIED")
    return dict(report_name=report_name, entries=deepcopy(entries), total_count=len(entries),
                counts=counts, gate_status=status)
