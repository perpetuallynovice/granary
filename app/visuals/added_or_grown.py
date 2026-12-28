"""Added or grown: how much money was added to each account, and how much it grew.

Part of the Investments page. For each account it compares the first and
the last known value in the dates and says what lies between them: money added, money
taken out, and market movement (dividends, fees and prices). What the Schwab files do
not cover yet is "not sorted", with the reason.

Accounts are never added together: money moved from the brokerage to the Roth would
otherwise look like new money. The rules are in `finance/market_movement.py`.
"""

import datetime
from collections.abc import Mapping

from dash import html

from app import theme
from app.visuals import account_parts, frame
from app.visuals.value_over_time import DATE_CHOICES
from app.visuals.visual import HALF_OR_FULL, DrawContext, Source, Visual
from finance import date_choices, queries
from finance.investment_figures import AccountGrowth, AddedOrGrown
from finance.market_movement import (
    NOT_IN_FILES,
    SHARES_MOVED,
    UNKNOWN_ACTION,
    AccountChange,
    NotSorted,
    Reason,
)
from finance.money import format_whole_dollars

TWO_VALUES_WORDS = "Needs two known values"
RATE_WORDS = "Includes changes of the exchange rate."
SHARES_WORDS = "Shares were moved in or out."
NO_AMOUNT_WORDS = "A row has no amount."


def read(
    source: Source, filters: queries.Filters, _controls: Mapping[str, object]
) -> AddedOrGrown:
    """Read what happened to each account in the dates."""
    return queries.get_added_or_grown(
        source.connection, filters.start_date, filters.end_date
    )


# --- Words --------------------


def movement_words(change: AccountChange) -> list[str]:
    """Write out the movement in pieces, such as "Dividends $99" and "Prices +$831"."""
    words = []
    if change.dividends_cents:
        words.append(f"Dividends {format_whole_dollars(change.dividends_cents)}")
    if change.fees_cents:
        words.append(f"Fees {format_whole_dollars(change.fees_cents)}")
    if change.prices_cents:
        words.append(f"Prices {account_parts.with_plus(change.prices_cents)}")
    return words


def _unbroken(words: list[str]) -> list:
    """Join pieces with dots so that a line never breaks inside one of them."""
    parts: list = []
    for piece in words:
        if parts:
            parts.append(" \u00b7 ")
        parts.append(html.Span(piece, className="text-nowrap"))
    return parts


def reason_words(reason: Reason, today: datetime.date) -> str:
    """Say why something is not sorted."""
    if reason.kind == NOT_IN_FILES:
        days = [
            date_choices.short_range(first, last, today) for first, last in reason.days
        ]
        verb = "is" if len(days) == 1 else "are"
        return f"{', '.join(days)} {verb} in none of your Schwab files."
    if reason.kind == SHARES_MOVED:
        return SHARES_WORDS
    if reason.kind == UNKNOWN_ACTION:
        what = "this action" if len(reason.names) == 1 else "these actions"
        return f"The app does not know {what}: {', '.join(reason.names)}."
    return NO_AMOUNT_WORDS


def _is_only_newer(reason: Reason, known_up_to: datetime.date | None) -> bool:
    """Say whether a reason is just "after your last file".

    The sentence at the bottom says that already: how far the files run, or that there
    is no file.
    """
    if reason.kind != NOT_IN_FILES:
        return False
    return known_up_to is None or all(first > known_up_to for first, _ in reason.days)


# --- One account --------------------


def _row(
    words: str, below: list, cents: int, is_proven: bool, widest: int, color: str
) -> html.Div:
    """Build one line with a bar. The bar's length follows the size, not the sign."""
    name = [html.Div(words)]
    if below:
        name.append(html.Div(below, className=theme.INVEST_QUIET_CLASS))
    # Whole percent: only a position on the screen.
    width = f"{abs(cents) * 100 // widest}%"
    bar = html.Div(
        className=theme.INVEST_BAR_CLASS, style={"width": width, "background": color}
    )
    return html.Div(
        [
            html.Div(name),
            html.Div(bar if cents else None, className=theme.INVEST_TRACK_CLASS),
            account_parts.amount(cents, is_proven, is_change=True),
        ],
        className=theme.GROWN_ROW_CLASS,
    )


def _sorted_rows(change: AccountChange, widest: int, color: str) -> list[html.Div]:
    """Build the lines for money added, money taken out and market movement."""
    rows = [_row("Money added", [], change.added_cents, True, widest, color)]
    if change.taken_out_cents:
        out = -change.taken_out_cents
        rows.append(_row("Money taken out", [], out, True, widest, color))
    pale = theme.blend(color, theme.CARD_COLOR, theme.PALE_FRACTION)
    below = _unbroken(movement_words(change))
    is_proven = change.signs_proven
    rows.append(
        _row("Market movement", below, change.movement_cents, is_proven, widest, pale)
    )
    return rows


def _not_sorted_row(
    part: NotSorted, one: AccountGrowth, today: datetime.date
) -> html.Div:
    """Build the line of something that is not sorted, with its reasons."""
    start = date_choices.short_day(part.start.day, today)
    if part.end == one.change.last:
        words = f"Since {start}, not sorted yet"
        reasons = [
            reason
            for reason in part.reasons
            if not _is_only_newer(reason, one.known_up_to)
        ]
    else:
        end = date_choices.short_day(part.end.day, today)
        words, reasons = f"{start} to {end}, not sorted", list(part.reasons)
    name = [html.Div(words)]
    name += [
        html.Div(reason_words(reason, today), className=theme.INVEST_QUIET_CLASS)
        for reason in reasons
    ]
    is_proven = part.start.signs_proven and part.end.signs_proven
    quiet = f"{theme.GROWN_ROW_CLASS} {theme.INVEST_QUIET_CLASS}"
    cents = account_parts.amount(part.cents, is_proven, is_change=True)
    return html.Div([html.Div(name), html.Div(), cents], className=quiet)


def _figures(
    one: AccountGrowth, widest: int, color: str, today: datetime.date
) -> tuple[str, list]:
    """Build an account's dates, and everything below its name."""
    change = one.change
    if change is None:
        return "", [html.Div(TWO_VALUES_WORDS, className=theme.INVEST_QUIET_CLASS)]
    # The values compared: up to the last day that is sorted, or all when nothing is.
    last = change.sorted_up_to or change.last
    dates = (
        f"{date_choices.short_day(change.first.day, today)} to"
        f" {date_choices.short_day(last.day, today)}"
    )
    values = [
        account_parts.amount(
            value.balance_cents, value.signs_proven, theme.INVEST_QUIET_CLASS
        )
        for value in (change.first, last)
    ]
    arrow = " \u2192 "
    parts: list = [
        html.Div([values[0], arrow, values[1]], className=theme.GROWN_VALUES_CLASS)
    ]
    if change.sorted_up_to is not None:
        parts += _sorted_rows(change, widest, color)
    parts += [_not_sorted_row(part, one, today) for part in change.not_sorted]
    if one.is_foreign:
        parts.append(html.Div(RATE_WORDS, className=theme.INVEST_QUIET_CLASS))
    return dates, parts


def _account(
    one: AccountGrowth, widest: int, color: str, today: datetime.date
) -> html.Div:
    """Build one account."""
    dates, parts = _figures(one, widest, color, today)
    beside = [html.Span(dates, className=theme.INVEST_QUIET_CLASS)]
    return html.Div(
        [
            account_parts.account_button(one.account, color, beside),
            html.Div(parts, **account_parts.fades_with(one.account)),
        ],
        className=theme.GROWN_ACCOUNT_CLASS,
    )


# --- The visual --------------------


def _widest(data: AddedOrGrown) -> int:
    """Give the cents that a full bar stands for: the largest amount of all accounts."""
    sizes = [1]
    for one in data.accounts:
        if one.change is not None:
            change = one.change
            sizes += [change.added_cents, change.taken_out_cents]
            sizes.append(abs(change.movement_cents))
    return max(sizes)


def draw(data: AddedOrGrown, context: DrawContext) -> html.Div | None:
    """Draw each account by itself, and say below how far the files reach.

    Args:
        data: From `read`.
        context: The people, for names and colors.

    Returns:
        The visual, or None when no account has a known value.
    """
    rate_line = account_parts.rate_line(data.without_rate)
    if not data.accounts:
        return html.Div(frame.quiet_note(rate_line)) if rate_line else None

    today = datetime.date.today()
    shown = [one.account for one in data.accounts]
    colors = account_parts.colors_of(context.household, data.color_accounts, shown)
    widest = _widest(data)
    parts: list = []
    for heading, own in account_parts.by_owner(
        data.accounts, lambda one: one.account, context.household
    ):
        parts += account_parts.owner_heading(heading)
        parts += [
            _account(one, widest, colors[one.account.account_id], today) for one in own
        ]
    changes = [one.change for one in data.accounts if one.change is not None]
    known = [(one.account, one.known_up_to, one.has_files) for one in data.accounts]
    lines = [
        *account_parts.known_lines(known, today),
        account_parts.star_line(all(change.signs_proven for change in changes)),
        rate_line,
    ]
    return html.Div([*parts, *account_parts.under(lines)], className=theme.INVEST_CLASS)


VISUAL = Visual(
    key="added-or-grown",
    title="Added or grown",
    widths=HALF_OR_FULL,
    height=578,
    read=read,
    draw=draw,
    empty_text="No known value yet.",
    follows_refunds=False,
    can_follow=("account_id", "person"),
    can_show=queries.can_show_investments,
    usual_dates=date_choices.LAST_12_MONTHS,
    date_choices=DATE_CHOICES,
)
