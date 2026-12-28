"""Tests for the shapes of the Sankey: geometry only, no money."""

import itertools
import math

import pytest

from app.visuals import flow_shapes
from app.visuals.flow_shapes import NARROW, WIDE, Shape, Size, lay_out

SIZES = [WIDE, NARROW]
TOTAL = 1_000_000


def split(count: int, weights: list[int] | None = None) -> list[int]:
    """Helper: `count` whole-cent amounts that add up to TOTAL."""
    chosen = weights or [1] * count
    amounts = [TOTAL * weight // sum(chosen) for weight in chosen]
    amounts[0] += TOTAL - sum(amounts)
    return amounts


def household(outgoing: list[int], incoming: list[int] | None = None) -> list:
    """Helper: the three columns of the real chart."""
    return [incoming or split(2, [52, 48]), [TOTAL], outgoing]


CASES = {
    "one": split(1),
    "five": split(5),
    "twelve": split(12),
    "thirty": split(30),
    "one huge": split(12, [500] + [1] * 11),
    "two huge": split(12, [300, 300] + [1] * 10),
    "three": split(3, [70, 20, 10]),
    "sample": split(13, [325, 21, 90, 37, 19, 8, 7, 8, 2, 3, 3, 3, 800]),
}


def thickness_across(shape: Shape, size: Size) -> list[float]:
    """Helper: the distance from each point of the upper edge to the lower edge."""
    scale = size.usual_width / 100
    lower = [(x * scale, y) for x, y in shape.lower]
    found = []
    # The last third before the outer end is left out: there the corner is rounded on
    # purpose, so an edge point is measured against the round, not the other edge.
    start_x, end_x = shape.upper[0][0] * scale, shape.upper[-1][0] * scale
    for x, y in shape.upper:
        if abs(x * scale - end_x) < 0.35 * abs(end_x - start_x):
            continue
        found.append(
            min(
                _to_segment((x * scale, y), a, b)
                for a, b in zip(lower, lower[1:], strict=False)
            )
        )
    return found


def _to_segment(point, start, end) -> float:
    """Helper: the distance from a point to a straight piece."""
    (px, py), (ax, ay), (bx, by) = point, start, end
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    at = 0.0 if length == 0 else ((px - ax) * dx + (py - ay) * dy) / length
    at = max(0.0, min(1.0, at))
    return math.hypot(px - ax - at * dx, py - ay - at * dy)


def height_at(edge, across: float) -> float | None:
    """Helper: an edge's height at a place across, found the slow and plain way."""
    for (x0, y0), (x1, y1) in itertools.pairwise(edge):
        if min(x0, x1) <= across <= max(x0, x1) and x1 != x0:
            return y0 + (y1 - y0) * (across - x0) / (x1 - x0)
    return None


def covered(drawing: flow_shapes.Drawing) -> bool:
    """Helper: whether any stream covers its neighbor, measured here again."""
    by_column: dict[int, list[Shape]] = {}
    for shape in drawing.shapes:
        by_column.setdefault(shape.column, []).append(shape)
    for streams in by_column.values():
        for above, below in itertools.pairwise(streams):
            for x, y in above.lower:
                neighbor = height_at(below.upper, x)
                if neighbor is not None and y > neighbor + 0.1:
                    return True
    return False


@pytest.mark.parametrize("size", SIZES, ids=lambda size: size.name)
@pytest.mark.parametrize("name", CASES)
def test_no_stream_covers_another(size: Size, name: str) -> None:
    """Check: along the whole length."""
    drawing = lay_out(household(CASES[name]), size)
    assert not covered(drawing)


@pytest.mark.parametrize("size", SIZES, ids=lambda size: size.name)
@pytest.mark.parametrize("name", CASES)
def test_a_stream_is_equally_thick_and_no_edge_turns_back(
    size: Size, name: str
) -> None:
    """Check: a stream is equally thick and no edge turns back."""
    for shape in lay_out(household(CASES[name]), size).shapes:
        for distance in thickness_across(shape, size):
            # Within 3 in 100: on the inside of a strong bend the nearest point of
            # the other edge is a little closer, and a curve is drawn in pieces.
            assert distance == pytest.approx(shape.thickness, rel=0.03, abs=0.8)
        outward = 1 if shape.column == 2 else -1
        for edge in (shape.upper, shape.lower):
            across = [outward * x for x, _y in edge]
            assert all(b >= a - 0.01 for a, b in itertools.pairwise(across))


@pytest.mark.parametrize("count", [1, 5, 12])
def test_ends_tilt_at_most_nine_degrees_and_less_when_crowded(count: int) -> None:
    """Check: on the narrowest card each drawing is used for."""
    most = flow_shapes.MOST_TILT_DEGREES * min(1, 5 / count)
    for size in SIZES:
        for shape in lay_out(household(split(count)), size).shapes:
            if shape.column != 2:
                continue
            # The end face stands at right angles to the stream, so it tells the tilt.
            # The two points where the rounded corners begin lie straight across.
            start = -(flow_shapes.CAP_STEPS + 1)
            (x0, y0), (x1, y1) = shape.upper[start], shape.lower[start]
            usual = (x1 - x0) / 100 * size.usual_width
            slope = abs(usual / (y1 - y0)) * size.usual_width / size.narrowest_width
            assert math.degrees(math.atan(slope)) <= most + 0.3


@pytest.mark.parametrize("size", SIZES, ids=lambda size: size.name)
def test_label_rows_never_overlap(size: Size) -> None:
    """Check: each end has a row of its own, high enough for its label."""
    drawing = lay_out(household(CASES["sample"]), size)
    for column, least in ((0, size.left_row), (2, size.right_row)):
        rows = [shape for shape in drawing.shapes if shape.column == column]
        for above, below in itertools.pairwise(rows):
            assert above.row_top + above.row_height <= below.row_top + 0.01
        assert all(shape.row_height >= least for shape in rows)
    assert all(0 <= y <= drawing.height for s in drawing.shapes for _x, y in s.points)


def test_a_very_small_stream_is_two_pixels_thick() -> None:
    """Check: a very small stream is two pixels thick."""
    drawing = lay_out(household([TOTAL - 1, 1]), WIDE)
    smallest = [shape for shape in drawing.shapes if shape.column == 2][-1]
    assert smallest.thickness == flow_shapes.LEAST_THICKNESS


@pytest.mark.parametrize(
    "columns",
    [
        [[TOTAL], split(4)],
        [split(3), [TOTAL], [TOTAL], split(5)],
    ],
    ids=["two", "four"],
)
def test_the_drawing_takes_any_number_of_columns(columns: list) -> None:
    """Check: the drawing takes any number of columns."""
    drawing = lay_out(columns, WIDE)
    assert not covered(drawing)
    assert drawing.bars and drawing.shapes


def test_a_side_without_streams_draws_the_bar_alone() -> None:
    """Check: an empty column is allowed."""
    assert len(lay_out([[], [TOTAL], split(2)], WIDE).shapes) == 2


def test_the_css_shape_is_across_in_percent_and_down_in_pixels() -> None:
    """Check: the text the style uses."""
    shape = lay_out(household(split(2)), WIDE).shapes[0]
    text = flow_shapes.clip_path(shape)
    assert text.startswith("polygon(") and text.endswith("px)")
    assert "%" in text


# The most attempts one drawing may take: one at full thickness, about six to find how
# much thinner, and up to five gaps at each. Trying one by one took hundreds.
MOST_ATTEMPTS = 35


def uneven(count: int, shape: str) -> list[int]:
    """Helper: invented categories of very different sizes, adding up to TOTAL."""
    if shape == "long tail":
        # A rent far above the rest, and each later one smaller than the one before.
        return split(
            count, [3000] + [900 // (place + 1) ** 2 + 1 for place in range(1, count)]
        )
    # Big and small mixed, not in order of size.
    return split(count, [1 + (place * 37 % count) ** 4 for place in range(count)])


@pytest.mark.parametrize("size", SIZES, ids=lambda size: size.name)
@pytest.mark.parametrize("shape", ["long tail", "mixed"])
@pytest.mark.parametrize("count", [17, 25, 40])
def test_many_uneven_categories_are_laid_out_with_little_work(
    monkeypatch: pytest.MonkeyPatch, count: int, shape: str, size: Size
) -> None:
    """Check: nothing overlaps, and the number of attempts stays small.

    Attempts are counted instead of seconds, so a busy computer cannot fail this.
    """
    attempts = []
    draw_once = flow_shapes._draw

    def counted(*arguments, **named):
        attempts.append(1)
        return draw_once(*arguments, **named)

    monkeypatch.setattr(flow_shapes, "_draw", counted)

    drawing = lay_out(household(uneven(count, shape)), size)

    assert not covered(drawing)
    assert len([one for one in drawing.shapes if one.column == 2]) == count
    assert min(one.thickness for one in drawing.shapes) >= 2
    assert len(attempts) <= MOST_ATTEMPTS
