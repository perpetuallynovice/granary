"""The bars of "Dividends": dividends and interest per month, stacked by account.

Like every figure file, this one never opens the database and has no callbacks. Over a
very long time each bar is a year. Every set of bars carries its account in `meta`;
`visuals.js` reads it to select and fade it.
"""

import calendar
import datetime
from collections.abc import Mapping

import plotly.graph_objects as go

from app import theme
from app.figures import common
from app.visuals.account_parts import exact, part_of
from finance.investment_figures import AccountDividends, Dividends
from finance.money import cents_to_decimal

HOVER_TEMPLATE = "%{hovertext}<extra></extra>"
# The gap between two stacked pieces, in pixels.
PIECE_GAP = 2
# How Plotly writes a stretch of time.
ONE_MONTH = "M1"
ONE_YEAR = "M12"
# Up to this many bars, each one has its name below it. Else Plotly leaves some out.
MOST_NAMED_BARS = 14


def _long_label(day: datetime.date, by_year: bool) -> str:
    """Write a period for the hover box: "March 2026" or "2026"."""
    if by_year:
        return str(day.year)
    return f"{calendar.month_name[day.month]} {day.year}"


def _bars(data: Dividends, one: AccountDividends, color: str) -> go.Bar:
    """Make one account's bars. A period with nothing has no bar."""
    name = common.plain_text(one.covered.account.name)
    words = [
        f"{name}, {_long_label(day, data.by_year)}: {exact(cents)}"
        for day, cents in zip(data.periods, one.cents, strict=True)
    ]
    return go.Bar(
        x=list(data.periods),
        # Each bar stands for a whole month or year and is as wide as one.
        xperiod=ONE_YEAR if data.by_year else ONE_MONTH,
        y=[cents_to_decimal(cents) if cents else None for cents in one.cents],
        # A line in the card's color leaves a small gap between two stacked pieces.
        marker={
            "color": color,
            "cornerradius": theme.BAR_CORNER_RADIUS,
            "line": {"color": theme.CARD_COLOR, "width": PIECE_GAP},
        },
        hovertext=words,
        hovertemplate=HOVER_TEMPLATE,
        meta=part_of(one.covered.account).as_point(),
        showlegend=False,
    )


def build_dividends_figure(data: Dividends, colors: Mapping[int, str]) -> go.Figure:
    """Build the stacked bars.

    Args:
        data: The periods and each account's amounts.
        colors: Account id -> color.

    Returns:
        The figure. The key above it is built by the visual.
    """
    figure = go.Figure()
    for one in data.accounts:
        figure.add_trace(_bars(data, one, colors[one.covered.account.account_id]))

    figure.update_layout(barmode="relative")
    figure = common.polish(figure)
    figure.update_yaxes(title=None, tickformat="$,.0f", rangemode="tozero")
    common.draw_zero_line(figure)
    # The year stands on a second line, only where it begins.
    figure.update_xaxes(
        type="date",
        ticklabelmode="period",
        tickformat="%Y" if data.by_year else "%b\n%Y",
    )
    if len(data.periods) <= MOST_NAMED_BARS:
        figure.update_xaxes(dtick=ONE_YEAR if data.by_year else ONE_MONTH)
    figure.update_layout(hovermode=theme.CLICKABLE_HOVER_MODE)
    return figure
