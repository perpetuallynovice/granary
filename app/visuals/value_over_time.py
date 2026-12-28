"""Value over time: one line per brokerage account, made of known values only.

Part of the Investments page. Account Totals on Overview fills the time
between two typed values with estimates; this visual does not, and says so. The figure
is built in `app/figures/value_over_time.py`.
"""

import datetime
from collections.abc import Mapping, Sequence

from dash import html

from app import theme
from app.figures.value_over_time import build_value_over_time_figure
from app.visuals import account_parts, frame
from app.visuals.visual import HALF_OR_FULL, DrawContext, Source, Visual
from finance import date_choices, queries
from finance.investment_figures import AccountValues, ValuesOverTime

TYPED_WORDS = "\u25cb Typed by you. Nothing is known between the circles."
FIGURE_HEIGHT = 290
# The dates of the three visuals that have any.
DATE_CHOICES = (
    date_choices.LAST_12_MONTHS,
    date_choices.THIS_YEAR,
    date_choices.EVERYTHING,
    date_choices.CUSTOM,
)


def read(
    source: Source, filters: queries.Filters, _controls: Mapping[str, object]
) -> ValuesOverTime:
    """Read the known values in the dates."""
    return queries.get_values_over_time(
        source.connection, filters.start_date, filters.end_date
    )


def saved_lines(accounts: Sequence[AccountValues]) -> list[str]:
    """Say since when balances are saved every day: once, or per account."""
    first_days = {values.first_saved_day for values in accounts}
    if len(first_days) == 1:
        [day] = first_days
        text = date_choices.range_text(day, day) if day else ""
        return [f"Saved every day since {text}."] if day else []
    lines = []
    for values in accounts:
        day = values.first_saved_day
        if day is not None:
            text = date_choices.range_text(day, day)
            lines.append(f"{values.account.name}: saved every day since {text}.")
    return lines


def draw(data: ValuesOverTime, context: DrawContext) -> html.Div | None:
    """Draw the key, the lines and the sentences below them.

    Args:
        data: From `read`.
        context: The people, for their colors.

    Returns:
        The visual, or None when no account has a value in the dates.
    """
    rate_line = account_parts.rate_line(data.without_rate)
    if not data.accounts:
        return html.Div(frame.quiet_note(rate_line)) if rate_line else None

    shown = [one.account for one in data.accounts]
    colors = account_parts.colors_of(context.household, data.color_accounts, shown)
    newest = {
        values.account.account_id: account_parts.amount(
            values.points[-1].cents, values.points[-1].signs_proven
        )
        for values in data.accounts
    }
    figure = build_value_over_time_figure(data.accounts, colors, datetime.date.today())
    points = [point for values in data.accounts for point in values.points]
    lines = [TYPED_WORDS] if any(point.is_typed for point in points) else []
    lines += saved_lines(data.accounts)
    lines.append(account_parts.star_line(all(point.signs_proven for point in points)))
    return html.Div(
        [
            account_parts.key(
                [values.account for values in data.accounts],
                colors,
                context.household,
                newest,
            ),
            frame.chart(figure, FIGURE_HEIGHT, VISUAL),
            *account_parts.under([" ".join(line for line in lines if line), rate_line]),
        ],
        className=theme.INVEST_CLASS,
    )


VISUAL = Visual(
    key="value-over-time",
    title="Value over time",
    widths=HALF_OR_FULL,
    height=427,
    read=read,
    draw=draw,
    empty_text="No known value in these dates.",
    time_zoom=True,
    follows_refunds=False,
    can_follow=("account_id", "person"),
    can_show=queries.can_show_investments,
    usual_dates=date_choices.LAST_12_MONTHS,
    date_choices=DATE_CHOICES,
)
