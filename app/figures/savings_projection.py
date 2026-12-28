"""The Savings projections chart: history, then up to three lines into the future.

Fits the Savings page: the page callback gets a table from
`projections.build_projection`, and this file turns it into a chart. It never opens
the database and does no money math.

Heights are `Decimal` numbers (exact); Plotly only draws them. Hover text comes from
`format_money`. Lines use straight segments rather than the Dashboard's `spline`,
because a curve would bend around a resale step and suggest money moving in months
when it doesn't.
"""

from decimal import Decimal

import pandas as pd
import plotly.graph_objects as go

from app import theme
from app.figures import common
from finance.money import cents_to_decimal, format_money

NO_HISTORY_MESSAGE = "No data yet. Upload bank files to see a projection."
HOVER_TEMPLATE = "%{x}: %{hovertext}<extra>%{fullData.name}</extra>"
SOLID_LINE = "solid"


def _points(
    projection: pd.DataFrame, column: str
) -> tuple[list[str], list[Decimal], list[str]]:
    """Read one line's points from the table, skipping months it doesn't cover.

    Args:
        projection: The table from `projections.build_projection`.
        column: A column of whole cents, such as `baseline_cents`.

    Returns:
        The months, the exact `Decimal` heights, and the matching hover texts.
    """
    months = []
    heights = []
    hover_texts = []
    for row in projection.to_dict("records"):
        if pd.isna(row[column]):
            continue
        cents = int(row[column])
        months.append(row["month"])
        heights.append(cents_to_decimal(cents))
        hover_texts.append(format_money(cents, row["currency"]))
    return months, heights, hover_texts


def _line(
    projection: pd.DataFrame,
    column: str,
    name: str,
    color: str,
    dash: str = SOLID_LINE,
) -> go.Scatter:
    """Make one line of the chart.

    Markers keep a single month of history visible, since one point has no line.

    Args:
        projection: The table from `projections.build_projection`.
        column: The column to draw.
        name: The name in the legend.
        color: The line's color, from `app/theme.py`.
        dash: `solid`, or a dash style from `app/theme.py`.

    Returns:
        The line, ready to add to the figure.
    """
    months, heights, hover_texts = _points(projection, column)
    return go.Scatter(
        x=months,
        y=heights,
        name=name,
        mode="lines+markers",
        line={
            "color": color,
            "width": theme.LINE_WIDTH,
            "shape": "linear",
            "dash": dash,
        },
        marker={"color": color, "size": theme.SAVINGS_MARKER_SIZE},
        hovertext=hover_texts,
        hovertemplate=HOVER_TEMPLATE,
    )


def _lines_differ(projection: pd.DataFrame, first: str, second: str) -> bool:
    """Say whether two lines differ in any month.

    Args:
        projection: The table from `projections.build_projection`.
        first: One column of whole cents.
        second: Another column of whole cents.

    Returns:
        True if the two columns hold different amounts in at least one month.
    """
    # A month with a blank gives "unknown", which `any` skips.
    return bool((projection[first] != projection[second]).any())


def _lines_to_draw(projection: pd.DataFrame) -> list[go.Scatter]:
    """Decide which lines the chart shows, in legend order.

    History and Baseline are always drawn. The What-if line joins them only
    when it goes somewhere different from the baseline, and With resale only when it
    differs from What-if. The gap between those last two is the resale amount, so it
    reads as its own step rather than as monthly saving.

    Args:
        projection: The table from `projections.build_projection`.

    Returns:
        The two, three, or four lines.
    """
    lines = [
        _line(projection, "history_cents", "History", theme.SAVINGS_HISTORY_COLOR),
        _line(
            projection,
            "baseline_cents",
            "Baseline",
            theme.SAVINGS_BASELINE_COLOR,
            theme.SAVINGS_BASELINE_DASH,
        ),
    ]
    if _lines_differ(projection, "what_if_cents", "baseline_cents"):
        lines.append(
            _line(projection, "what_if_cents", "What-if", theme.SAVINGS_WHAT_IF_COLOR)
        )
    if _lines_differ(projection, "with_resale_cents", "what_if_cents"):
        lines.append(
            _line(
                projection,
                "with_resale_cents",
                "With resale",
                theme.SAVINGS_WITH_RESALE_COLOR,
            )
        )
    return lines


def build_savings_projection_figure(projection: pd.DataFrame) -> go.Figure:
    """Build the chart of cumulative savings.

    Args:
        projection: The table from `projections.build_projection`.

    Returns:
        The figure; with an empty table, a note instead.
    """
    if projection.empty:
        return common.empty_figure(NO_HISTORY_MESSAGE)

    figure = go.Figure(data=_lines_to_draw(projection))

    # Plotly would read "2025-01" as a date, so the x axis is told to treat months
    # as plain categories. The lines cover different months, so the order is given
    # outright instead of being left to whichever line comes first.
    figure.update_layout(
        showlegend=True,
        xaxis={
            "type": "category",
            "categoryorder": "array",
            "categoryarray": list(projection["month"]),
            "title": None,
        },
        yaxis_title="Saved so far",
    )
    return common.polish(figure, time_zoom=True)
