"""The shapes of a ring chart, worked out without a drawing library.

How it fits the app: `where_money_went.py` shows spending as a ring. Each slice is an
ordinary `<button>` as big as the whole ring, cut to its shape with the CSS property
`clip-path: polygon(...)`. The browser then also hears clicks and sees hovers only
inside that shape. Nothing has to be downloaded for it, so the ring is there at once.

A polygon is a list of corner points. A curve is drawn as many short straight lines;
with a corner every few degrees the eye sees a circle. The points are percentages of
the button's width and height, so the ring grows and shrinks with the window.

The numbers here are angles and places on the screen, not money, so ordinary decimal
numbers (floats) are fine.
"""

import dataclasses
import math
from collections.abc import Sequence

FULL_CIRCLE = 360.0
# The ring's outer and inner edge, as a share of the box's width (50 is the box's edge).
OUTER_RADIUS = 48.2
INNER_RADIUS = 30.5
MIDDLE = 50.0
# A corner at least every 3 degrees.
DEGREES_PER_CORNER = 3.0
# The thin gap between two slices, and the largest share of a slice it may take, so a
# very small group is still there.
GAP_DEGREES = 0.8
LARGEST_GAP_SHARE = 0.25


@dataclasses.dataclass(frozen=True)
class Slice:
    """Where one slice starts and ends, in degrees from the top, clockwise."""

    start: float
    end: float


def slices(amounts: Sequence[int]) -> list[Slice]:
    """Divide the circle among some amounts, in their order.

    Args:
        amounts: Whole cents, each above zero.

    Returns:
        One slice per amount. Together they fill the circle exactly.

    Raises:
        ValueError: If an amount is zero or below; it has no slice.
    """
    if any(amount <= 0 for amount in amounts):
        raise ValueError("only an amount above zero has a slice")
    total = sum(amounts)
    found = []
    # Adding up the cents, not the angles, means no small errors pile up: the last
    # slice ends at exactly 360 degrees.
    passed = 0
    for amount in amounts:
        start = FULL_CIRCLE * passed / total
        passed += amount
        found.append(Slice(start, FULL_CIRCLE * passed / total))
    return found


def _point(degrees: float, radius: float) -> str:
    """Write the point at an angle and a distance from the middle, in percent."""
    # 0 degrees is at the top and the angle grows clockwise, like on a clock.
    turn = math.radians(degrees)
    across = MIDDLE + radius * math.sin(turn)
    down = MIDDLE - radius * math.cos(turn)
    return f"{across:.2f}% {down:.2f}%"


def clip_path(one: Slice) -> str:
    """Write the CSS shape of a slice.

    The shape goes along the outer edge from start to end, and back along the inner
    edge. A slice of the whole circle works too: its two ends then touch at the top.

    Args:
        one: The slice.

    Returns:
        For example `polygon(50.00% 1.80%, ...)`.
    """
    size = one.end - one.start
    gap = 0.0
    if size < FULL_CIRCLE:
        gap = min(GAP_DEGREES, size * LARGEST_GAP_SHARE)
    start, end = one.start + gap / 2, one.end - gap / 2

    steps = max(1, math.ceil((end - start) / DEGREES_PER_CORNER))
    angles = [start + (end - start) * step / steps for step in range(steps + 1)]
    corners = [_point(angle, OUTER_RADIUS) for angle in angles]
    corners += [_point(angle, INNER_RADIUS) for angle in reversed(angles)]
    return f"polygon({', '.join(corners)})"
