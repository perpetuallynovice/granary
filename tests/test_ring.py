"""Tests for the ring's shapes and for "Where the money went"."""

import datetime
import json
import math
import re

import pytest
from dash import html
from household import TWO

from app.visuals import ring, where_money_went
from app.visuals.visual import DrawContext
from app.visuals.where_money_went import GroupLine, MoneyWent
from finance import queries

YEAR = queries.Filters(datetime.date(2026, 1, 1), datetime.date(2026, 12, 31))


def corners(path: str) -> list[tuple[float, float]]:
    """Read the points of a clip-path back, as shares of the box."""
    pairs = re.findall(r"([\d.]+)% ([\d.]+)%", path)
    return [(float(across), float(down)) for across, down in pairs]


def draw(groups: list[tuple[str, int]], left_out: int = 0) -> html.Div:
    """Draw some invented groups, with 1,000 dollars of income."""
    lines = tuple(GroupLine(name, cents) for name, cents in groups)
    spent = sum(line.cents for line in lines)
    data = MoneyWent(lines, queries.MoneySummary("USD", 100_000, spent, left_out))
    context = DrawContext("one", "Title", "in 2026", YEAR, {}, {"Food": 2}, TWO)
    return where_money_went.draw(data, context)


def found(component: object, class_name: str) -> list:
    """Find the components with a class, in order."""
    result = []
    if class_name in (getattr(component, "className", None) or "").split():
        result.append(component)
    children = getattr(component, "children", None)
    for child in children if isinstance(children, (list, tuple)) else [children]:
        if hasattr(child, "to_plotly_json"):
            result += found(child, class_name)
    return result


@pytest.mark.parametrize(
    "amounts", [[1], [1, 1, 1], [1_320_000, 648_000, 1], [7, 5, 3, 2, 1, 1, 1]]
)
def test_the_slices_fill_the_circle(amounts: list[int]) -> None:
    """Each starts where the one before ends, and the last ends at the top."""
    found_slices = ring.slices(amounts)
    assert found_slices[0].start == 0
    assert found_slices[-1].end == 360
    for before, after in zip(found_slices, found_slices[1:], strict=False):
        assert before.end == after.start
    total = sum(amounts)
    for one, amount in zip(found_slices, amounts, strict=True):
        assert one.end - one.start == pytest.approx(360 * amount / total)


@pytest.mark.parametrize("amount", [0, -5])
def test_an_amount_without_a_slice_is_refused(amount: int) -> None:
    """A group that got more back than it spent has no slice."""
    with pytest.raises(ValueError):
        ring.slices([100, amount])


def test_one_group_is_a_full_ring() -> None:
    """The shape goes all the way round, outside and inside."""
    points = corners(ring.clip_path(ring.slices([500])[0]))
    distances = [math.dist(point, (50, 50)) for point in points]
    half = len(points) // 2
    assert all(
        value == pytest.approx(ring.OUTER_RADIUS, abs=0.02)
        for value in distances[:half]
    )
    assert all(
        value == pytest.approx(ring.INNER_RADIUS, abs=0.02)
        for value in distances[half:]
    )
    # It reaches all four sides.
    assert min(x for x, _ in points) == pytest.approx(
        ring.MIDDLE - ring.OUTER_RADIUS, abs=0.1
    )
    assert max(y for _, y in points) == pytest.approx(
        ring.MIDDLE + ring.OUTER_RADIUS, abs=0.1
    )


def test_a_tiny_group_still_has_a_shape() -> None:
    """One cent of a million is thin, but it is there and inside the box."""
    tiny = ring.slices([100_000_000, 1])[1]
    points = corners(ring.clip_path(tiny))
    assert len(points) == 4
    assert all(0 <= value <= 100 for point in points for value in point)


def test_a_group_below_zero_is_in_the_list_only() -> None:
    """It has a minus and no slice, so the list still adds up to the total."""
    drawn = draw([("Food", 50_000), ("Shopping", -11_900)])
    assert len(found(drawn, "fern-ring-slice")) == 1
    lines = found(drawn, "fern-group-line")
    assert len(lines) == 2
    assert found(lines[1], "fern-group-amount")[0].children == "\u2212$119"
    assert found(drawn, "fern-ring-total")[0].children == "$381"


def test_only_refunds_give_a_list_and_no_ring() -> None:
    """The total is below zero and is still written."""
    drawn = draw([("Shopping", -11_900)])
    assert found(drawn, "fern-ring-slice") == []
    assert len(found(drawn, "fern-group-line")) == 1
    assert found(drawn, "fern-ring-total")[0].children == "\u2212$119"


def test_nothing_shows_a_sentence_and_the_totals() -> None:
    """Income without spending is all kept."""
    drawn = draw([])
    assert "No spending in these dates." in str(drawn)
    amounts = [one.children for one in found(drawn, "fern-total-amount")]
    assert amounts == ["$1,000", "$0", "$1,000"]


def test_kept_is_green_only_above_zero() -> None:
    """Spending more than came in is written in the ordinary text color."""
    assert len(found(draw([("Food", 50_000)]), "fern-total-good")) == 1
    assert found(draw([("Food", 150_000)]), "fern-total-good") == []
    assert found(draw([("Food", 100_000)]), "fern-total-good") == []


def test_left_out_rows_are_named() -> None:
    """Rows without a rate are in no figure, so the chart says how many."""
    assert "2 rows could not be converted to USD" in str(draw([("Food", 1)], 2))
    assert "could not be converted" not in str(draw([("Food", 1)]))


def test_the_cents_show_on_a_hover() -> None:
    """The amount itself is in whole dollars."""
    amount = found(draw([("Food", 123_456)]), "fern-group-amount")[0]
    assert (amount.children, amount.title) == ("$1,235", "$1,234.56")


@pytest.mark.parametrize("name", ["<b>Food</b>", 'Kira\'s "best"', "Food \U0001f355"])
def test_a_strange_name_is_shown_as_typed(name: str) -> None:
    """Its slice and its line stand for exactly that group."""
    drawn = draw([(name, 5_000)])
    line = found(drawn, "fern-group-line")[0]
    assert found(line, "fern-group-name")[0].children == name
    for button in (line, found(drawn, "fern-ring-slice")[0]):
        part = json.loads(getattr(button, "data-part"))
        assert part == {"kind": "spending", "category_group": name}


def test_the_middle_names_the_period_and_waits_for_a_group() -> None:
    """Each group has its own hidden middle, shown while it is selected."""
    middles = found(draw([("Food", 5_000), ("Fun", 100)]), "fern-ring-middle")
    assert found(middles[0], "fern-ring-label")[0].children == "Spent in 2026"
    assert getattr(middles[0], "hidden", None) is None
    assert [one.hidden for one in middles[1:]] == [True, True]
