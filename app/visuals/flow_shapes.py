"""The shapes of the Sankey, worked out without a drawing library.

How it fits the app: `money_flow.py` shows each stream as an ordinary `<button>` as big
as the whole drawing, cut to its shape with the CSS property `clip-path: polygon(...)`,
like the slices of the ring (`ring.py`). Names and amounts are ordinary page text beside
the drawing, so they never shrink with it.

The drawing has *columns*. Today there are three: the income ends, the middle bar and
the spending ends. Between two neighboring columns the streams of one side fan out from
the bar. A point is given in two units: across as a share of the drawing's width (the
drawing grows and shrinks with the card), and down in pixels (it keeps its height).

Words for a beginner:

- A *cubic curve* (Bezier curve) is drawn from four points: where it starts, where it
  ends, and two "handles" that say in which direction it leaves each end.
- A *binary search* finds where "no" turns into "yes" in an ordered row by trying the
  middle one and keeping only the half that can still hold the answer.
- The *normal* of a curve is the direction at right angles to it. Moving the center
  line half a thickness along the normal, to both sides, gives a stream that stays
  equally thick also where it is steep.

All numbers here are places on the screen, not money, so ordinary decimal numbers
(floats) are fine. Money comes in as whole cents and is only used as a proportion.
"""

import bisect
import dataclasses
import functools
import math
from collections.abc import Callable, Iterator, Sequence

# The three values to adjust by eye.
# The most an outer end may tilt, in degrees. With more than `STREAMS_AT_FULL_TILT`
# streams it is less, so that a crowded side stays calm.
MOST_TILT_DEGREES = 9.0
STREAMS_AT_FULL_TILT = 5
# The least space between two outer ends, in pixels.
STREAM_GAP = 6.0
# How round an outer end's corners are, in pixels.
CAP_RADIUS = 7.0

# The largest space between streams at the middle bar (see `lay_out`), in pixels.
MOST_MIDDLE_GAP = 12
# A very small amount is still drawn this thick, in pixels.
LEAST_THICKNESS = 2.0
# Room above the drawing for the words over the bar, and a little below.
TOP_ROOM = 48.0
BOTTOM_ROOM = 8.0
# Where the middle bar stands among three columns, as a share of the width.
MIDDLE_PLACE = 0.38
# How many straight pieces a curve is drawn with, and a rounded corner.
CURVE_STEPS = 40
CAP_STEPS = 5
# How far the handle at the outer end reaches, as a share of the stream's length.
END_HANDLE = 0.45
# How much of the drop from the bar the end handle may use: more would make the
# curve swing past its end and back.
END_HANDLE_MOST = 0.9
# When the streams do not fit even with the largest gap, the flow gets shorter, in
# steps of this much.
SHRINK = 0.9


@dataclasses.dataclass(frozen=True)
class Size:
    """One of the two drawings: for a wide card, or a narrow one.

    Attributes:
        name: `wide` or `narrow`.
        flow_height: The thickness of all streams together, in pixels.
        narrowest_width: The smallest width the drawing is shown at, in pixels. The
            tilt is worked out for it, so it never exceeds `MOST_TILT_DEGREES`.
        usual_width: The width it is usually shown at. The thickness is right there.
        left_row: The least height of a row of the left labels.
        right_row: The least height of a row of the right labels.
    """

    name: str
    flow_height: float
    narrowest_width: float
    usual_width: float
    left_row: float
    right_row: float


WIDE = Size("wide", 340.0, 300.0, 640.0, 50.0, 38.0)
NARROW = Size("narrow", 90.0, 90.0, 220.0, 50.0, 34.0)

Point = tuple[float, float]


@dataclasses.dataclass(frozen=True)
class Shape:
    """One stream as drawn.

    Attributes:
        column: The column of its outer end.
        position: Its place in that column, from the top.
        points: Its outline: (across in percent of the width, down in pixels).
        upper: The upper edge alone, from the bar to the outer end (for checks).
        lower: The lower edge alone, the same way.
        thickness: How thick it is, in pixels.
        row_top: Where the row of its label starts, in pixels.
        row_height: How high that row is.
    """

    column: int
    position: int
    points: tuple[Point, ...]
    upper: tuple[Point, ...]
    lower: tuple[Point, ...]
    thickness: float
    row_top: float
    row_height: float


@dataclasses.dataclass(frozen=True)
class Bar:
    """An upright bar in the middle: where it stands and how high it is."""

    across: float
    top: float
    height: float


@dataclasses.dataclass(frozen=True)
class Drawing:
    """Everything of one drawing.

    Attributes:
        height: Its height in pixels.
        shapes: Every stream.
        bars: Every column that is a single bar.
    """

    height: float
    shapes: tuple[Shape, ...]
    bars: tuple[Bar, ...]


@dataclasses.dataclass(frozen=True)
class _Fan:
    """The streams of one side: a bar, and the ends they fan out to.

    Attributes:
        bar_column: The column of the single bar.
        end_column: The column of the ends.
        thickness: The thickness of each stream.
        rows: The height of each end's row.
    """

    bar_column: int
    end_column: int
    thickness: tuple[float, ...]
    rows: tuple[float, ...]


def _column_places(count: int) -> list[float]:
    """Say where each column stands, as a share of the width (0 is left, 1 right)."""
    if count == 3:
        return [0.0, MIDDLE_PLACE, 1.0]
    return [number / (count - 1) for number in range(count)]


def _fans(
    columns: Sequence[Sequence[int]], size: Size, flow_height: float
) -> list[_Fan]:
    """Work out each side's thicknesses and rows.

    The columns between the first and the last one are bars. So the first column's
    streams run into the bar beside it, and every later pair fans out from a bar. With
    only two columns the first one is the bar.
    """
    total = max((sum(column) for column in columns), default=0) or 1
    fans = []
    for left in range(len(columns) - 1):
        right = left + 1
        flows_in = left == 0 and len(columns) > 2
        bar, ends = (right, left) if flows_in else (left, right)
        amounts = columns[ends]
        thickness = tuple(
            max(LEAST_THICKNESS, flow_height * cents / total) for cents in amounts
        )
        least = size.left_row if ends < bar else size.right_row
        rows = tuple(max(least, thick + STREAM_GAP) for thick in thickness)
        fans.append(_Fan(bar, ends, thickness, rows))
    return fans


@functools.cache
def _weights(at: float) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Give how much each point of a cubic curve counts at `at`.

    The answer depends on `at` alone, so `functools.cache` keeps it: every stream is
    worked out at the same places along its curve.

    Returns:
        The weights of the four points (for the place) and of the three steps between
        them (for the direction).
    """
    rest = 1 - at
    of_points = (rest**3, 3 * rest**2 * at, 3 * rest * at**2, at**3)
    of_steps = (3 * rest**2, 6 * rest * at, 3 * at**2)
    return of_points, of_steps


def _curve(start: Point, handle: Point, far: Point, end: Point, at: float) -> Point:
    """Give the point of a cubic curve at `at` (0 is the start, 1 the end)."""
    a, b, c, d = _weights(at)[0]
    return (
        a * start[0] + b * handle[0] + c * far[0] + d * end[0],
        a * start[1] + b * handle[1] + c * far[1] + d * end[1],
    )


def _direction(start: Point, handle: Point, far: Point, end: Point, at: float) -> Point:
    """Give the direction of a cubic curve at `at`, one unit long."""
    a, b, c = _weights(at)[1]
    across = (
        a * (handle[0] - start[0]) + b * (far[0] - handle[0]) + c * (end[0] - far[0])
    )
    down = a * (handle[1] - start[1]) + b * (far[1] - handle[1]) + c * (end[1] - far[1])
    length = math.hypot(across, down) or 1.0
    return across / length, down / length


def _end_slope(
    end_y: float, center_y: float, farthest: float, count: int, size: Size
) -> float:
    """Give how much an outer end climbs or falls per pixel going outward.

    An end above the middle climbs, one below falls, the more the farther it is from
    the middle. The result is for the usual width.
    """
    if farthest == 0:
        return 0.0
    tilt = MOST_TILT_DEGREES * min(1.0, STREAMS_AT_FULL_TILT / count)
    tilt *= (end_y - center_y) / farthest
    # A slope on the narrowest drawing is flatter on a wider one by this much.
    return math.tan(math.radians(tilt)) * size.narrowest_width / size.usual_width


def _control_points(length: float, bar_y: float, end_y: float, slope: float) -> tuple:
    """Give the four points of a stream's center line, going outward from the bar.

    Args:
        length: The distance from the bar to the outer end, in pixels.
        bar_y: Height at the bar, where the stream is level.
        end_y: Height at the outer end.
        slope: The wanted slope at the outer end.

    Returns:
        Start, first handle, second handle and end; `x` counts from the bar outward.
    """
    reach = END_HANDLE * length
    climb = slope * reach
    most = END_HANDLE_MOST * (end_y - bar_y)
    # The end may only tilt the way the stream is already going.
    if climb * most <= 0:
        climb = 0.0
    elif abs(climb) > abs(most):
        climb = most
    return (
        (0.0, bar_y),
        (length / 2, bar_y),
        (length - reach, end_y - climb),
        (length, end_y),
    )


def _outline(controls: tuple, thickness: float) -> tuple[list[Point], list[Point]]:
    """Give a stream's upper and lower edge, with rounded corners at the outer end.

    Args:
        controls: From `_control_points`.
        thickness: The stream's thickness.

    Returns:
        The two edges, each from the bar outward, in pixels counted from the bar.
    """
    half = thickness / 2
    radius = min(CAP_RADIUS, half)
    end_x = controls[3][0]
    upper: list[Point] = []
    lower: list[Point] = []
    for step in range(CURVE_STEPS + 1):
        at = step / CURVE_STEPS
        x, y = _curve(*controls, at)
        along_x, along_y = _direction(*controls, at)
        # The normal: the direction turned by a quarter turn, pointing down.
        normal_x, normal_y = -along_y, along_x
        if x > end_x - radius * 1.5:
            continue
        upper.append((x - normal_x * half, y - normal_y * half))
        lower.append((x + normal_x * half, y + normal_y * half))

    # The two rounded corners, each a quarter circle from the edge to the end face.
    x, y = controls[3]
    along_x, along_y = _direction(*controls, 1.0)
    normal_x, normal_y = -along_y, along_x
    for edge, side in ((upper, -1.0), (lower, 1.0)):
        inward = half - radius
        center_x = x + side * normal_x * inward - along_x * radius
        center_y = y + side * normal_y * inward - along_y * radius
        for step in range(CAP_STEPS + 1):
            turn = math.pi / 2 * step / CAP_STEPS
            out = math.cos(turn) * side
            forward = math.sin(turn)
            edge.append(
                (
                    center_x + radius * (out * normal_x + forward * along_x),
                    center_y + radius * (out * normal_y + forward * along_y),
                )
            )
    return upper, lower


def _height_at(edge: Sequence[Point], across: float) -> float | None:
    """Give an edge's height at a place across, or None when it does not reach there.

    Args:
        edge: Points ordered from left to right.
        across: The place across.
    """
    if not edge[0][0] <= across <= edge[-1][0]:
        return None
    # `bisect` finds the first point at or right of the place without looking at all
    # of them. A point `(across,)` sorts just before every point at that place.
    right = max(bisect.bisect_left(edge, (across,)), 1)
    (x0, y0), (x1, y1) = edge[right - 1], edge[right]
    if x1 == x0:
        return y0
    return y0 + (y1 - y0) * (across - x0) / (x1 - x0)


def _covers(upper_stream: Shape, lower_stream: Shape) -> bool:
    """Say whether a stream reaches into the one below it anywhere along the way."""
    # A stream on the left runs from right to left; `_height_at` wants left to right.
    edge = lower_stream.upper
    if edge[0][0] > edge[-1][0]:
        edge = edge[::-1]
    for across, down in upper_stream.lower:
        neighbor = _height_at(edge, across)
        if neighbor is not None and down > neighbor + 0.05:
            return True
    return False


def _draw_fan(
    fan: _Fan,
    places: Sequence[float],
    center_y: float,
    gap: float,
    size: Size,
) -> Iterator[Shape]:
    """Draw one side's streams, from the top down, one at a time."""
    count = len(fan.thickness)
    bar_across = places[fan.bar_column]
    end_across = places[fan.end_column]
    length = abs(end_across - bar_across) * size.usual_width
    outward = 1 if end_across > bar_across else -1

    bar_top = center_y - (sum(fan.thickness) + gap * (count - 1)) / 2
    row_top = center_y - sum(fan.rows) / 2
    centers = []
    top = row_top
    for row in fan.rows:
        centers.append(top + row / 2)
        top += row
    farthest = max((abs(y - center_y) for y in centers), default=0.0)

    top = row_top
    for position, (thick, row, end_y) in enumerate(
        zip(fan.thickness, fan.rows, centers, strict=True)
    ):
        bar_y = bar_top + thick / 2
        bar_top += thick + gap
        slope = _end_slope(end_y, center_y, farthest, count, size)
        controls = _control_points(length, bar_y, end_y, slope)
        upper, lower = _outline(controls, thick)

        def as_percent(point: Point) -> Point:
            x, y = point
            share = bar_across + outward * x / size.usual_width
            return share * 100, y

        upper_points = tuple(as_percent(point) for point in upper)
        lower_points = tuple(as_percent(point) for point in lower)
        yield Shape(
            column=fan.end_column,
            position=position,
            points=(*upper_points, *reversed(lower_points)),
            upper=upper_points,
            lower=lower_points,
            thickness=thick,
            row_top=top,
            row_height=row,
        )
        top += row


def _draw(
    fans: Sequence[_Fan],
    places: Sequence[float],
    gap: float,
    size: Size,
    may_cover: bool = False,
) -> Drawing | None:
    """Draw everything with one thickness and one gap.

    Args:
        fans: Each side, from `_fans`.
        places: From `_column_places`.
        gap: The space between streams at the middle bar.
        size: Wide or narrow.
        may_cover: True draws even when streams cover each other.

    Returns:
        The drawing, or None as soon as one stream covers the one above it.
    """
    heights = [sum(fan.rows) for fan in fans]
    heights += [sum(fan.thickness) + gap * (len(fan.thickness) - 1) for fan in fans]
    tallest = max(heights, default=0.0)
    center_y = TOP_ROOM + tallest / 2

    shapes: list[Shape] = []
    for fan in fans:
        above = None
        for shape in _draw_fan(fan, places, center_y, gap, size):
            if above and not may_cover and _covers(above, shape):
                return None
            shapes.append(shape)
            above = shape
    bars = _bars(fans, places, center_y, gap)
    return Drawing(TOP_ROOM + tallest + BOTTOM_ROOM, tuple(shapes), bars)


def _first_that_works(
    count: int, attempt: Callable[[int], Drawing | None]
) -> Drawing | None:
    """Find the lowest number whose attempt gives a drawing, by binary search.

    This relies on the order: once a number works, every higher one works too. Here
    a higher number means a wider gap or thinner streams.

    Args:
        count: The numbers 0 to `count - 1` can be tried.
        attempt: Gives the drawing for a number, or None when streams collide.

    Returns:
        The drawing of the lowest number that works, or None when none does.
    """
    low, high = 0, count - 1
    best = None
    while low <= high:
        middle = (low + high) // 2
        drawing = attempt(middle)
        if drawing is None:
            low = middle + 1
        else:
            best, high = drawing, middle - 1
    return best


def _with_least_gap(
    fans: Sequence[_Fan], places: Sequence[float], size: Size
) -> Drawing | None:
    """Draw with the smallest gap that fits, or give None when the largest fails."""
    # The largest gap is tried alone first: if it fails, no other one needs a look.
    widest = _draw(fans, places, MOST_MIDDLE_GAP, size)
    if widest is None:
        return None
    narrower = _first_that_works(
        MOST_MIDDLE_GAP, lambda gap: _draw(fans, places, gap, size)
    )
    return narrower or widest


def lay_out(columns: Sequence[Sequence[int]], size: Size) -> Drawing:
    """Work out every shape of one drawing.

    Streams that keep their thickness must cover each other where they are steep
    unless there is a little space between them at the middle bar. So the smallest
    such space is looked for; if even `MOST_MIDDLE_GAP` is not enough, the whole flow
    gets a bit thinner.

    Args:
        columns: One list of whole cents per column, from left to right. The columns
            between the first and the last are bars; with two columns the first is.
        size: `WIDE` or `NARROW`.

    Returns:
        The drawing. No stream covers another one.
    """
    places = _column_places(len(columns))
    # The thicknesses to try, from the full one down. The last is so thin that very
    # small streams cannot get any thinner, so shrinking further would change little.
    flow_heights = [size.flow_height]
    while flow_heights[-1] >= LEAST_THICKNESS:
        flow_heights.append(flow_heights[-1] * SHRINK)

    def at_height(number: int) -> Drawing | None:
        fans = _fans(columns, size, flow_heights[number])
        return _with_least_gap(fans, places, size)

    # Most drawings fit at full thickness, so that is tried before searching.
    drawing = at_height(0) or _first_that_works(len(flow_heights), at_height)
    if drawing:
        return drawing
    thinnest = _fans(columns, size, flow_heights[-1])
    return _draw(thinnest, places, MOST_MIDDLE_GAP, size, may_cover=True)


def _bars(
    fans: Sequence[_Fan], places: Sequence[float], center_y: float, gap: float
) -> tuple[Bar, ...]:
    """Give each middle bar, as high as the thickest side that meets it."""
    heights: dict[int, float] = {}
    for fan in fans:
        side = sum(fan.thickness) + gap * (len(fan.thickness) - 1)
        heights[fan.bar_column] = max(side, heights.get(fan.bar_column, 0.0))
    return tuple(
        Bar(places[column] * 100, center_y - height / 2, height)
        for column, height in sorted(heights.items())
    )


def clip_path(shape: Shape) -> str:
    """Write the CSS shape of a stream.

    Args:
        shape: The stream.

    Returns:
        For example `polygon(38.00% 120.0px, ...)`.
    """
    corners = ", ".join(f"{x:.2f}% {y:.1f}px" for x, y in shape.points)
    return f"polygon({corners})"
