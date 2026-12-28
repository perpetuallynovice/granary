"""Holdings and dividends: one visual with three views.

Part of the Investments page.

- **Holdings**: what each account held on the last saved day in the dates.
- **Dividends**: dividends and interest per month, from the Schwab files.
- **Added by year**: money added and taken out per year, from the Schwab files.

The holdings are drawn with plain page elements, the other two with Plotly
(`app/figures/dividends.py` and `app/figures/added_by_year.py`).
"""

import datetime
from collections.abc import Mapping, Sequence

from dash import html

from app import theme
from app.figures.added_by_year import build_added_by_year_figure
from app.figures.dividends import build_dividends_figure
from app.visuals import account_parts, frame
from app.visuals.value_over_time import DATE_CHOICES
from app.visuals.visual import HALF_OR_FULL, Control, DrawContext, Source, Visual
from finance import date_choices, queries
from finance.investment_figures import (
    AccountHoldings,
    AddedByYear,
    Covered,
    Dividends,
    HoldingsOn,
)
from finance.money_purpose import Holding
from finance.people import Household

VIEW_HOLDINGS = "holdings"
VIEW_DIVIDENDS = "dividends"
VIEW_ADDED = "added"
VIEW = Control(
    "view",
    "Show",
    (
        (VIEW_HOLDINGS, "Holdings"),
        (VIEW_DIVIDENDS, "Dividends"),
        (VIEW_ADDED, "Added by year"),
    ),
    VIEW_HOLDINGS,
)
READERS = {
    VIEW_HOLDINGS: queries.get_holdings_on,
    VIEW_DIVIDENDS: queries.get_dividends,
    VIEW_ADDED: queries.get_added_by_year,
}

FIGURE_HEIGHT = 290
NOTHING = "\u2013"
BY_YEAR_WORDS = "Shown by year."
NO_ROWS_TEXT = "No Schwab file reaches into these dates."
NO_DIVIDENDS_TEXT = "No dividends or interest in these dates."
NO_MONEY_TEXT = "No money added or taken out in these dates."
NO_HOLDINGS_TEXT = "No holdings were saved in these dates."
NO_HOLDINGS_YET_TEXT = "No holdings were saved yet."
NOTHING_HELD_TEXT = "No holdings on this day."
OTHER_CURRENCY_WORDS = "a holding is in another currency"

# Shares are stored as whole hundred-millionths, so that parts of a share stay exact.
SHARE_DECIMALS = 8


def read(
    source: Source, filters: queries.Filters, controls: Mapping[str, object]
) -> HoldingsOn | Dividends | AddedByYear:
    """Read what the chosen view shows."""
    reader = READERS[controls[VIEW.key]]
    return reader(source.connection, filters.start_date, filters.end_date)


# --- Holdings --------------------


def shares_words(hundred_millionths: int) -> str:
    """Write a number of shares without needless zeros: "30 shares", "2.5 shares"."""
    whole, rest = divmod(abs(hundred_millionths), 10**SHARE_DECIMALS)
    decimals = f"{rest:0{SHARE_DECIMALS}d}".rstrip("0")
    text = f"{whole:,}.{decimals}" if decimals else f"{whole:,}"
    minus = "\u2212" if hundred_millionths < 0 else ""
    return f"{minus}{text} share{'' if text == '1' else 's'}"


def _holding_row(holding: Holding, is_proven: bool) -> html.Div:
    """Build one holding: its name, its symbol and shares, its value and its gain."""
    below = [holding.symbol] if holding.symbol else []
    if holding.shares_hundred_millionths:
        below.append(shares_words(holding.shares_hundred_millionths))
    gain = html.Span(NOTHING)
    if holding.gain_cents is not None:
        gain = account_parts.amount(
            holding.gain_cents, is_proven, theme.INVEST_QUIET_CLASS, is_change=True
        )
    name = [
        html.Div(holding.name),
        html.Div(" \u00b7 ".join(below), className=theme.INVEST_QUIET_CLASS),
    ]
    value = account_parts.amount(holding.value_cents, is_proven)
    return html.Div([html.Div(name), value, gain], className=theme.HOLDING_ROW_CLASS)


def _holdings_of(
    one: AccountHoldings, color: str, names_day: bool
) -> list[html.Button | html.Div]:
    """Build one account and its holdings."""
    beside = []
    if names_day:
        text = f"On {date_choices.range_text(one.day, one.day)}"
        beside.append(html.Span(text, className=theme.INVEST_QUIET_CLASS))
    rows = [_holding_row(holding, one.signs_proven) for holding in one.holdings]
    if not rows:
        rows = [html.Div(NOTHING_HELD_TEXT, className=theme.HOLDING_ROW_CLASS)]
    return [
        account_parts.account_button(one.account, color, beside),
        html.Div(rows, **account_parts.fades_with(one.account)),
    ]


def _no_holdings_text(data: HoldingsOn, end: datetime.date) -> str:
    """Say why there are no holdings in the dates."""
    if data.first_day is None:
        return NO_HOLDINGS_YET_TEXT
    if end < data.first_day:
        day = date_choices.range_text(data.first_day, data.first_day)
        return f"No holdings were saved before {day}."
    return NO_HOLDINGS_TEXT


def _draw_holdings(
    data: HoldingsOn, colors: Mapping[int, str], household: Household
) -> list:
    """Draw the holdings of each account."""
    days = {one.day for one in data.accounts}
    newest = max(days)
    # With one day for all accounts it stands once at the top, else beside each account.
    top = f"On {date_choices.range_text(newest, newest)}"
    head = html.Div(
        [
            html.Span(top if len(days) == 1 else ""),
            html.Span("Value"),
            html.Span("Since bought"),
        ],
        className=theme.HOLDING_HEAD_CLASS,
    )
    parts: list = [head]
    for heading, own in account_parts.by_owner(
        data.accounts, lambda one: one.account, household
    ):
        parts += account_parts.owner_heading(heading)
        for one in own:
            color = colors[one.account.account_id]
            parts += _holdings_of(one, color, names_day=len(days) > 1)
    is_proven = all(one.signs_proven for one in data.accounts)
    listed = html.Div(parts, className=theme.HOLDING_LIST_CLASS)
    return [listed, *account_parts.under([account_parts.star_line(is_proven)])]


# --- The two charts --------------------


def _file_lines(covered: Sequence[Covered], today: datetime.date) -> list[str]:
    """Say how far the files reach and which days they lack."""
    known = [(one.account, one.known_up_to, True) for one in covered]
    return [
        *account_parts.known_lines(known, today),
        *account_parts.missing_lines(covered, today),
    ]


def _late_starts(covered: Sequence[Covered], today: datetime.date) -> list[str]:
    """Name the accounts whose files start later than those of another account.

    The words under a year speak for all accounts together. Without this line, the bar
    of an account whose files start in the middle of a year would look like all of it.
    """
    first = min(one.first for one in covered)
    return [
        f"{one.account.name}: in your files from"
        f" {date_choices.short_day(one.first, today)}."
        for one in covered
        if one.first > first
    ]


def _draw_dividends(
    data: Dividends,
    colors: Mapping[int, str],
    today: datetime.date,
    household: Household,
) -> list:
    """Draw the bars of dividends, or say that there were none."""
    covered = [one.covered for one in data.accounts]
    lines = [BY_YEAR_WORDS] if data.by_year else []
    lines += _file_lines(covered, today)
    if not any(any(one.cents) for one in data.accounts):
        return [frame.quiet_note(NO_DIVIDENDS_TEXT), *account_parts.under(lines)]
    figure = build_dividends_figure(data, colors)
    return [
        account_parts.key([one.account for one in covered], colors, household),
        frame.chart(figure, FIGURE_HEIGHT, VISUAL),
        *account_parts.under(lines),
    ]


def _draw_added(
    data: AddedByYear,
    colors: Mapping[int, str],
    today: datetime.date,
    household: Household,
) -> list:
    """Draw the bars of money added and taken out, or say that there was none."""
    covered = [one.covered for one in data.accounts]
    lines = [*_file_lines(covered, today), *_late_starts(covered, today)]
    if not any(any(one.added) or any(one.taken_out) for one in data.accounts):
        return [frame.quiet_note(NO_MONEY_TEXT), *account_parts.under(lines)]
    figure = build_added_by_year_figure(data, colors)
    return [
        account_parts.key([one.account for one in covered], colors, household),
        frame.chart(figure, FIGURE_HEIGHT, VISUAL),
        *account_parts.under(lines),
    ]


def draw(data: HoldingsOn | Dividends | AddedByYear, context: DrawContext) -> html.Div:
    """Draw the chosen view.

    Args:
        data: From `read`.
        context: The dates, the chosen view and the people.

    Returns:
        The view, or a sentence that says why it is empty.
    """
    view = context.controls[VIEW.key]
    rate_line = account_parts.rate_line(data.without_rate)
    if view == VIEW_HOLDINGS and data.other_currency:
        names = ", ".join(data.other_currency)
        rate_line = f"{rate_line} Without {names} ({OTHER_CURRENCY_WORDS}).".strip()
    if not data.accounts:
        text = NO_ROWS_TEXT
        if view == VIEW_HOLDINGS:
            text = _no_holdings_text(data, context.filters.end_date)
            # Some were saved then; the line about the currency says all there is.
            text = "" if data.other_currency else text
        return html.Div(frame.quiet_note(f"{text} {rate_line}".strip()))

    today = datetime.date.today()
    # The two charts keep an account inside `covered`: what its files cover.
    is_holdings = view == VIEW_HOLDINGS
    shown = [
        one.account if is_holdings else one.covered.account for one in data.accounts
    ]
    colors = account_parts.colors_of(context.household, data.color_accounts, shown)
    if is_holdings:
        parts = _draw_holdings(data, colors, context.household)
    elif view == VIEW_DIVIDENDS:
        parts = _draw_dividends(data, colors, today, context.household)
    else:
        parts = _draw_added(data, colors, today, context.household)
    return html.Div(
        [*parts, *account_parts.under([rate_line])], className=theme.INVEST_CLASS
    )


VISUAL = Visual(
    key="holdings-dividends",
    title="Holdings and dividends",
    widths=HALF_OR_FULL,
    height=485,
    read=read,
    draw=draw,
    controls=(VIEW,),
    follows_refunds=False,
    can_follow=("account_id", "person"),
    can_show=queries.can_show_investments,
    usual_dates=date_choices.EVERYTHING,
    date_choices=DATE_CHOICES,
)
