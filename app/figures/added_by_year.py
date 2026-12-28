"""The bars of "Added by year": money added above the line, money taken out below it.

Like every figure file, this one never opens the database and has no callbacks. Each
account has its own pair of bars per year, side by side and never added together: money
moved from one account to the other would otherwise look like new money.
"""

import datetime
from collections.abc import Mapping, Sequence
from decimal import Decimal

import plotly.graph_objects as go

from app import theme
from app.figures import common
from app.visuals.account_parts import exact, part_of
from finance import date_choices
from finance.account_totals import CashAccount
from finance.investment_figures import AddedByYear, PartYear
from finance.money import cents_to_decimal, format_whole_dollars

HOVER_TEMPLATE = "%{hovertext}<extra></extra>"
# Room above and below the bars for the amounts, in percent of the tallest bar.
ROOM_PERCENT = 18
# How strong the zero line is: 0 cannot be seen, 1 is as dark as the words.
ZERO_LINE_OPACITY = 0.4
# The empty part between two years, and between two accounts of one year (0 to 1).
GAP_BETWEEN_YEARS = 0.5
GAP_BETWEEN_ACCOUNTS = 0.15


def year_label(year: int, part: PartYear | None) -> str:
    """Write a year, and which part of it counts when that is not all of it."""
    if part is None:
        return str(year)
    # The year stands on the line above, so the days are written without it.
    in_year = datetime.date(year, 1, 1)
    first = date_choices.short_day(part.first, in_year) if part.first else ""
    last = date_choices.short_day(part.last, in_year) if part.last else ""
    if first and last:
        return f"{year}<br>{first} to {last}"
    return f"{year}<br>from {first}" if first else f"{year}<br>until {last}"


def _bars(
    account: CashAccount,
    labels: Sequence[str],
    years: Sequence[int],
    cents: Sequence[int],
    words: str,
    color: str,
) -> go.Bar:
    """Make one account's bars: money added, or (below zero) money taken out."""
    name = common.plain_text(account.name)
    return go.Bar(
        x=list(labels),
        y=[cents_to_decimal(one) if one else None for one in cents],
        # The two sets of one account share a place beside the other accounts.
        offsetgroup=str(account.account_id),
        marker={"color": color, "cornerradius": theme.BAR_CORNER_RADIUS},
        text=[format_whole_dollars(one) if one else "" for one in cents],
        textposition="outside",
        textfont={"weight": 600},
        # Never write an amount smaller to fit the width of its bar.
        constraintext="none",
        cliponaxis=False,
        hovertext=[
            f"{name}, {year}, {words}: {exact(abs(one))}"
            for year, one in zip(years, cents, strict=True)
        ],
        hovertemplate=HOVER_TEMPLATE,
        meta=part_of(account).as_point(),
        showlegend=False,
    )


def _height_range(data: AddedByYear) -> list[Decimal]:
    """Give the ends of the upright axis, with room for the amounts."""
    highest = max(cents for one in data.accounts for cents in one.added)
    lowest = max(cents for one in data.accounts for cents in one.taken_out)
    room = max(highest, lowest) * ROOM_PERCENT // 100
    bottom = lowest + room if lowest else 0
    return [cents_to_decimal(-bottom), cents_to_decimal(highest + room)]


def build_added_by_year_figure(
    data: AddedByYear, colors: Mapping[int, str]
) -> go.Figure:
    """Build the bars.

    Args:
        data: The years and each account's amounts.
        colors: Account id -> color.

    Returns:
        The figure. The key above it is built by the visual.
    """
    labels = [year_label(year, data.part_years.get(year)) for year in data.years]
    figure = go.Figure()
    for one in data.accounts:
        account = one.covered.account
        color = colors[account.account_id]
        pale = theme.blend(color, theme.CARD_COLOR, theme.PALE_FRACTION)
        below = [-cents for cents in one.taken_out]
        figure.add_trace(_bars(account, labels, data.years, one.added, "added", color))
        figure.add_trace(_bars(account, labels, data.years, below, "taken out", pale))

    figure.update_layout(barmode="group", xaxis_type="category")
    figure = common.polish(figure)
    figure.update_layout(bargap=GAP_BETWEEN_YEARS, bargroupgap=GAP_BETWEEN_ACCOUNTS)
    # The amounts stand at the bars, so the axis needs only its zero line.
    figure.update_yaxes(
        title=None,
        showgrid=False,
        showticklabels=False,
        zeroline=True,
        zerolinecolor=theme.faded_color(theme.CHART_NEUTRAL_COLOR, ZERO_LINE_OPACITY),
        range=_height_range(data),
    )
    figure.update_layout(hovermode=theme.CLICKABLE_HOVER_MODE)
    return figure
