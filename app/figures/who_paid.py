"""The lines of "Who paid": what each person paid, month by month.

Like every figure file, this one never opens the database: it turns
`queries.WhoPaid` into a Plotly figure.

Only the dots can be clicked: they carry a `ChartTarget` in `customdata` (a Plotly
feature that hides a small piece of data on a point). Behind them stands one unseen
bar per month, as tall as the chart, so that the box with the month's figures shows
wherever the pointer is in that month. Those bars carry nothing to click.
"""

import dataclasses
from collections.abc import Sequence

import plotly.graph_objects as go

from app import theme
from app.components import people_names
from app.components.drill_down import month_text
from app.figures import common
from app.figures.income_by_month import month_labels
from finance.money import cents_to_decimal, format_whole_dollars
from finance.people import Household
from finance.queries import TARGET_SPENDING, ChartTarget, Move, WhoPaid

TOGETHER_WORD = "Together"
TOTAL_WORD = "Total"
HOVER_TEMPLATE = "%{hovertext}<extra></extra>"
# The empty room kept above the highest and below the lowest dot, as a part of the
# chart's whole spread, so that no dot is cut off.
EDGE_ROOM_PERCENT = 8
# The least the axis spans ($10): with every amount at zero, its labels would otherwise
# be fractions of a cent, which the short form writes as "20m".
LEAST_SPREAD_CENTS = 1000


@dataclasses.dataclass(frozen=True)
class Line:
    """One line of the chart.

    Attributes:
        key: The id of a person or of a set of several, or "" for everybody together.
        name: Its word in the totals above.
        color: The line's color.
        cents: One amount in whole cents per month.
        parts: What a click on each dot stands for.
    """

    key: str
    name: str
    color: str
    cents: Sequence[int]
    parts: Sequence[ChartTarget]


def lines(data: WhoPaid, is_combined: bool, household: Household) -> list[Line]:
    """Give one line per payer, or one for all of them together."""
    if is_combined:
        totals = [data.month_cents(month) for month in data.months]
        parts = [ChartTarget(TARGET_SPENDING, month=month) for month in data.months]
        color = theme.SHARED_COLOR
        return [Line("", TOGETHER_WORD, color, totals, parts)]
    found = []
    for payer in data.payers:
        parts = [
            ChartTarget(TARGET_SPENDING, month=month, counted_person=payer)
            for month in data.months
        ]
        cents = [data.cents[payer][month] for month in data.months]
        color = theme.family_of(household, payer).main
        found.append(
            Line(payer, people_names.owner_name(household, payer), color, cents, parts)
        )
    return found


def _moved_words(
    moves: Sequence[Move], month: str, person: str, household: Household
) -> str:
    """Say which transfers a person's month holds, or "" when it holds none.

    For example `, with $1,500 sent to Ana, after $200 from Ana`. The names are made
    safe for a Plotly text.
    """
    words = []
    for move in moves:
        if move.month == month and move.sender == person:
            amount = format_whole_dollars(move.cents)
            receiver = common.plain_text(household.name_of(move.receiver))
            words.append(f", with {amount} sent to {receiver}")
    for move in moves:
        if move.month == month and move.receiver == person:
            amount = format_whole_dollars(move.cents)
            sender = common.plain_text(household.name_of(move.sender))
            words.append(f", after {amount} from {sender}")
    return "".join(words)


def month_boxes(
    data: WhoPaid, drawn: Sequence[Line], household: Household
) -> list[str]:
    """Write the box of each month: the month, each line's amount and the total."""
    boxes = []
    for index, month in enumerate(data.months):
        words = month_text(month).split(" ")
        rows = [f"<b>{words[0][:3]} {words[1]}</b>"]
        for line in drawn:
            # The one line of "Combined" is the total itself.
            if line.key:
                amount = format_whole_dollars(line.cents[index])
                moved = _moved_words(data.moves, month, line.key, household)
                # Plotly reads a few HTML tags, so a name with "<" is escaped.
                rows.append(f"{common.plain_text(line.name)} {amount}{moved}")
        total = data.month_cents(month)
        rows.append(f"{TOTAL_WORD} {format_whole_dollars(total)}")
        boxes.append("<br>".join(rows))
    return boxes


def _height_range(drawn: Sequence[Line]) -> tuple[int, int]:
    """Give the lowest and highest cents the chart shows, with room around them."""
    amounts = [cents for line in drawn for cents in line.cents]
    lowest = min(0, *amounts)
    highest = max(0, *amounts)
    highest = max(highest, lowest + LEAST_SPREAD_CENTS)
    room = (highest - lowest) * EDGE_ROOM_PERCENT // 100
    return (lowest - room if lowest < 0 else 0), highest + room


def _month_areas(labels: list[str], boxes: list[str], ends: tuple[int, int]) -> go.Bar:
    """Make the unseen bars that answer the pointer between the dots."""
    low, high = (cents_to_decimal(cents) for cents in ends)
    return go.Bar(
        x=labels,
        y=[high - low] * len(labels),
        base=low,
        marker={"color": theme.TRANSPARENT},
        hovertext=boxes,
        hovertemplate=HOVER_TEMPLATE,
        # The box is computed per bar, not written on it.
        textposition="none",
    )


def _dots(labels: list[str], line: Line, boxes: list[str]) -> go.Scatter:
    """Make one line with a dot on every month."""
    return go.Scatter(
        x=labels,
        y=[cents_to_decimal(cents) for cents in line.cents],
        name=line.name,
        mode="lines+markers",
        line={"color": line.color, "width": theme.LINE_WIDTH},
        marker={"color": line.color, "size": 10},
        hovertext=boxes,
        hovertemplate=HOVER_TEMPLATE,
        customdata=[part.as_point() for part in line.parts],
    )


def build_who_paid_figure(
    data: WhoPaid, is_combined: bool, household: Household
) -> go.Figure:
    """Build the lines.

    Args:
        data: From `queries.get_who_paid`, with at least one month.
        is_combined: True draws one line for everybody together.
        household: The people, for their names and colors.

    Returns:
        The figure.
    """
    drawn = lines(data, is_combined, household)
    labels = month_labels(data.months)
    boxes = month_boxes(data, drawn, household)
    ends = _height_range(drawn)

    figure = go.Figure(_month_areas(labels, boxes, ends))
    for line in drawn:
        figure.add_trace(_dots(labels, line, boxes))

    # The names and totals above the chart are its key.
    figure.update_layout(
        showlegend=False,
        xaxis_type="category",
        xaxis_categoryorder="array",
        xaxis_categoryarray=labels,
    )
    figure = common.polish(figure, time_zoom=True)

    is_below_zero = ends[0] < 0
    figure.update_yaxes(
        title=None,
        # Few lines, written short: "$1k", "$2k".
        tickformat="$~s",
        nticks=5,
        range=[cents_to_decimal(cents) for cents in ends],
        zeroline=True,
        zerolinecolor=theme.CHART_NEUTRAL_COLOR if is_below_zero else theme.LINE_COLOR,
        zerolinewidth=1.5 if is_below_zero else 1,
    )
    # A dashed line at the month under the pointer. "closest" makes a click report
    # only the dot under the pointer.
    figure.update_xaxes(
        showspikes=True,
        spikemode="across",
        spikesnap="data",
        spikedash="dash",
        spikethickness=1,
        spikecolor=theme.CHART_NEUTRAL_COLOR,
    )
    figure.update_layout(
        hovermode=theme.CLICKABLE_HOVER_MODE,
        hoverlabel={"bgcolor": theme.MARKER_OUTLINE_COLOR},
    )
    return figure
