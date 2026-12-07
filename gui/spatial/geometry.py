"""Responsive sizing rules for the central stage and its peripheral rails."""
from __future__ import annotations


def rail_widths(
    window_width: int,
    *,
    left_collapsed: bool = False,
    right_collapsed: bool = False,
) -> tuple[int, int]:
    """Return compact rail widths while reserving at least 65% for the stage."""
    if isinstance(window_width, bool) or not isinstance(window_width, int) or window_width < 1:
        raise ValueError("window_width must be a positive integer")
    if not isinstance(left_collapsed, bool) or not isinstance(right_collapsed, bool):
        raise ValueError("collapsed flags must be booleans")

    usable_width = max(1, window_width - 40)
    left = 0 if left_collapsed else max(128, round(window_width * 0.13))
    right = 0 if right_collapsed else max(140, round(window_width * 0.16))
    max_rails = usable_width * 0.35
    total = left + right
    if total > max_rails and total:
        scale = max_rails / total
        left = round(left * scale)
        right = round(right * scale)
    return left, right


def stage_change_allowed(
    current_id: str | None,
    target_id: str,
    *,
    pinned: bool = False,
    frozen: bool = False,
    automatic: bool = False,
) -> bool:
    if not isinstance(target_id, str) or not target_id:
        raise ValueError("target_id must be a non-empty string")
    if not all(isinstance(value, bool) for value in (pinned, frozen, automatic)):
        raise ValueError("stage change flags must be booleans")
    if automatic and frozen:
        return False
    return not pinned or current_id == target_id
