"""The lines of "Value over time": what is known about each account, and nothing else.

Like every figure file, this one never opens the database and has no callbacks: it turns
known values into a Plotly figure.

- A **solid** line joins values that syncs saved, day after day.
- A **circle** is a value typed from an old screenshot.
- A **dotted** line joins two values when either was typed, or when more than 7 days lie
  between them. Nothing is known in between, so pointing at it gives no amount.

A line in Plotly can only be pointed at where it has a point. The dotted line therefore
gets points along it that say "Not known between ...". Their height is a position on
the screen, no amount, and it is never written anywhere. All points that can be pointed
at are on one invisible line per account, drawn over the visible ones.

All drawings of one account carry the account in `meta`; `visuals.js` reads it to fade
the whole line, and to select the account on a click.
"""

import datetime
from collections.abc import Mapping, Sequence
from decimal import Decimal

import plotly.graph_objects as go

from app import theme
from app.figures import common
from app.visuals.account_parts import exact, part_of
from finance import date_choices
from finance.investment_figures import AccountValues, ValuePoint
from finance.money import cents_to_decimal

# A longer time than this without a sync is dotted.
MOST_DAYS_BETWEEN_SYNCS = 7
# How many invisible points a dotted stretch has at most.
HOVER_POINTS = 24
# A chart of one or two days would show hours, so it always shows this many days.
FEWEST_DAYS_SHOWN = 7

LINE_WIDTH = 3
DOTTED_WIDTH = 2
CIRCLE_SIZE = 11
DOT_SIZE = 7
HOVER_TEMPLATE = "%{hovertext}<extra></extra>"


def is_dotted(earlier: ValuePoint, later: ValuePoint) -> bool:
    """Say whether nothing is known between two neighboring values."""
    is_long = (later.day - earlier.day).days > MOST_DAYS_BETWEEN_SYNCS
    return earlier.is_typed or later.is_typed or is_long


def value_words(name: str, point: ValuePoint) -> str:
    """Write what pointing at a value says."""
    day = date_choices.range_text(point.day, point.day)
    words = f"{name}, {day}: {exact(point.cents, point.signs_proven)}"
    return f"{words} (typed)" if point.is_typed else words


def _gap_words(earlier: ValuePoint, later: ValuePoint, today: datetime.date) -> str:
    """Write what pointing at the dotted line says. It never has an amount."""
    first = date_choices.short_day(earlier.day, today)
    last = date_choices.short_day(later.day, today)
    return f"Not known between {first} and {last}"


def _trace(values: AccountValues, **look: object) -> go.Scatter:
    """Make one drawing of an account, with the note that says whose it is."""
    return go.Scatter(meta=part_of(values.account).as_point(), showlegend=False, **look)


def _lines(values: AccountValues, color: str, dotted: bool) -> go.Scatter:
    """Draw the solid or the dotted stretches between neighboring values."""
    days: list = []
    heights: list = []
    for earlier, later in zip(values.points, values.points[1:], strict=False):
        if is_dotted(earlier, later) != dotted:
            continue
        # The empty third point keeps this stretch apart from the next one.
        days += [earlier.day, later.day, None]
        heights += [
            cents_to_decimal(earlier.cents),
            cents_to_decimal(later.cents),
            None,
        ]
    look = {"color": color, "width": LINE_WIDTH}
    if dotted:
        look = {"color": color, "width": DOTTED_WIDTH, "dash": "dot"}
    return _trace(values, x=days, y=heights, mode="lines", line=look, hoverinfo="skip")


def _gap_points(
    earlier: ValuePoint, later: ValuePoint, today: datetime.date
) -> list[tuple[datetime.date, Decimal, str]]:
    """Give points along one dotted stretch: the day, the height and the words."""
    length = (later.day - earlier.day).days
    steps = min(length, HOVER_POINTS)
    rise = later.cents - earlier.cents
    words = _gap_words(earlier, later, today)
    points = []
    for step in range(1, steps):
        days = length * step // steps
        height = cents_to_decimal(earlier.cents + rise * days // length)
        points.append((earlier.day + datetime.timedelta(days=days), height, words))
    return points


def _hover_line(values: AccountValues, color: str, today: datetime.date) -> go.Scatter:
    """Draw the invisible line that pointing at the chart really finds.

    One line needs far less work from the browser than a dot for every day.
    """
    points = []
    earlier = None
    for point in values.points:
        if earlier is not None and is_dotted(earlier, point):
            points += _gap_points(earlier, point, today)
        words = value_words(values.account.name, point)
        points.append((point.day, cents_to_decimal(point.cents), words))
        earlier = point
    days, heights, words = zip(*points, strict=True)
    return _trace(
        values,
        x=days,
        y=heights,
        mode="lines",
        line={"color": theme.TRANSPARENT, "width": DOTTED_WIDTH},
        # Plotly reads a few HTML tags in its texts, so a name with "<" is escaped.
        hovertext=[common.plain_text(text) for text in words],
        hovertemplate=HOVER_TEMPLATE,
        # The line has no color of its own to take the box's color from.
        hoverlabel={"bgcolor": color},
    )


def _marks(values: AccountValues, color: str) -> go.Scatter:
    """Draw a circle for each typed value.

    A saved value inside a solid line needs no mark. One that touches no solid line
    gets a dot, or nobody would see it.
    """
    alone = _days_without_a_line(values)
    points = [one for one in values.points if one.is_typed or one.day in alone]
    return _trace(
        values,
        x=[point.day for point in points],
        y=[cents_to_decimal(point.cents) for point in points],
        mode="markers",
        marker={
            "size": [CIRCLE_SIZE if one.is_typed else DOT_SIZE for one in points],
            "color": [theme.CARD_COLOR if one.is_typed else color for one in points],
            "line": {"color": color, "width": DOTTED_WIDTH},
            # Marks of different sizes would else be drawn a little see-through.
            "opacity": 1,
        },
        hoverinfo="skip",
    )


def _days_without_a_line(values: AccountValues) -> set[datetime.date]:
    """Find the saved values that touch no solid line, so they need a dot to be seen."""
    touched = set()
    for earlier, later in zip(values.points, values.points[1:], strict=False):
        if not is_dotted(earlier, later):
            touched |= {earlier.day, later.day}
    return {point.day for point in values.points if not point.is_typed} - touched


def _set_dates(figure: go.Figure, days: Sequence[datetime.date]) -> None:
    """Write the time axis: months, or days when only a few weeks are shown."""
    has_two_years = min(days).year != max(days).year
    month = "%b %Y" if has_two_years else "%b"
    figure.update_xaxes(
        type="date",
        # Which words Plotly writes depends on the step it chose between two marks. The
        # first line that fits counts, and a step of one month ("M1") fits both.
        tickformatstops=[
            {"dtickrange": ["M1", None], "value": month},
            {"dtickrange": [None, "M1"], "value": "%b %-d"},
        ],
    )
    missing = FEWEST_DAYS_SHOWN - (max(days) - min(days)).days
    if missing > 0:
        start = min(days) - datetime.timedelta(days=missing)
        end = max(days) + datetime.timedelta(days=1)
        figure.update_xaxes(range=[start, end])


def build_value_over_time_figure(
    accounts: Sequence[AccountValues], colors: Mapping[int, str], today: datetime.date
) -> go.Figure:
    """Build the lines.

    Args:
        accounts: The accounts with at least one value.
        colors: Account id -> color.
        today: Today's date; its year is not written.

    Returns:
        The figure. The key above it is built by the visual.
    """
    figure = go.Figure()
    for values in accounts:
        color = colors[values.account.account_id]
        drawings = (
            _lines(values, color, dotted=True),
            _lines(values, color, dotted=False),
            _marks(values, color),
            _hover_line(values, color, today),
        )
        # An account without typed values, say, has no circles to draw.
        figure.add_traces([one for one in drawings if one.x])

    figure = common.polish(figure, time_zoom=True)
    # "~s" shortens thousands: $5k, $10k.
    figure.update_yaxes(title=None, tickformat="$~s", rangemode="tozero")
    common.draw_zero_line(figure)
    _set_dates(figure, [point.day for values in accounts for point in values.points])
    figure.update_layout(hovermode=theme.CLICKABLE_HOVER_MODE)
    return figure
