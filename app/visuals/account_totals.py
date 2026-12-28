"""Account Totals: what all cash accounts held at the end of each week, month or year.

One bar per period, newest at the top, made of one
piece per account (or per person), with a key beside it. It is drawn with plain page
elements, without Plotly, so it is there before anything has to be downloaded. The
figures come from `finance/account_totals.py`; nothing is added up here except what
the screen needs, such as how wide a piece is.

A bar, a line of the key and the hidden amounts beside each total all carry a small
note saying which account or person they stand for. The browser script `visuals.js`
reads it, so hovering and selecting happen without asking Python.
"""

import calendar
import dataclasses
import datetime
from collections.abc import Mapping, Sequence

from dash import html

from app import theme
from app.components import people_names
from app.visuals.visual import HALF_OR_FULL, Control, DrawContext, Source, Visual
from finance import account_totals, date_choices, queries
from finance.account_totals import (
    MONTH,
    NO_RATE,
    THIN,
    WEEK,
    YEAR,
    AccountTotals,
    BalancePart,
    Bar,
    CashAccount,
    Piece,
)
from finance.money import format_money_sign, format_whole_dollars
from finance.people import Household, can_compare_people

VIEW_ACCOUNTS = "accounts"
VIEW_PEOPLE = "people"
LONG_TERM_WORDS = "Include Long-Term Savings"

VIEW = Control(
    "view",
    "Show",
    ((VIEW_ACCOUNTS, "Accounts"), (VIEW_PEOPLE, "People")),
    VIEW_ACCOUNTS,
    can_show=can_compare_people,
)
LONG_TERM = Control(
    "long_term",
    LONG_TERM_WORDS,
    ((False, LONG_TERM_WORDS), (True, LONG_TERM_WORDS)),
    False,
    is_tick_box=True,
)
SIZE = Control(
    "size",
    "One bar per",
    ((WEEK, "Week"), (MONTH, "Month"), (YEAR, "Year")),
    MONTH,
    is_in_date_menu=True,
    button_word="by",
)

# The widest bar takes this much of its room, in hundredths of a percent.
WIDEST_BAR = 9200

STEPPED_UP_WORDS = {
    MONTH: "Over 60 weeks, so one bar per month.",
    YEAR: "Over 60 months, so one bar per year.",
}
UNPROVEN_MARK = "*"
MISSING_AMOUNT = "\u2013"
ESTIMATED_WORDS = "Estimated from values typed by you"
UNPROVEN_WORDS = "* Includes a balance whose sign is not proven yet"
FOOT_WORDS = "All in dollars, at each date's exchange rate. Credit cards are left out."
PEOPLE_HEADING = "People"


def read(
    source: Source, filters: queries.Filters, controls: Mapping[str, object]
) -> AccountTotals:
    """Read the bars for the chosen dates, step and long-term switch.

    Args:
        source: The connection.
        filters: The dates. A balance has no person or refund choice.
        controls: The switches.

    Returns:
        The accounts, the bars and what is missing from them.
    """
    return queries.get_account_totals(
        source.connection,
        filters.start_date,
        filters.end_date,
        controls[SIZE.key],
        controls[LONG_TERM.key],
        datetime.date.today(),
    )


# --- Words -----------------------------------------------------------------------


def _day_text(day: datetime.date, today: datetime.date) -> str:
    """Write "Nov 3", with the year only when it is not this year."""
    text = f"{calendar.month_abbr[day.month]} {day.day}"
    return text if day.year == today.year else f"{text}, {day.year}"


def _bar_label(day: datetime.date, size: str, two_years: bool) -> str:
    """Name a bar: "Dec 20" (a week), "Dec" (a month) or "2026" (a year)."""
    if size == YEAR:
        return str(day.year)
    month = calendar.month_abbr[day.month]
    if size == MONTH:
        return f"{month} {day.year}" if two_years else month
    text = f"{month} {day.day}"
    return f"{text}, {day.year}" if two_years else text


def _exact(cents: int) -> str:
    """Write an amount with its cents."""
    return format_money_sign(cents, queries.DEFAULT_REPORTING_CURRENCY)


def _marked(cents: int, is_proven: bool) -> str:
    """Write an amount with its cents, and the star when the sign is not proven."""
    return _exact(cents) + ("" if is_proven else UNPROVEN_MARK)


def _is_proven(bar: Bar) -> bool:
    """Say whether every amount in a bar's total has a proven sign."""
    return all(piece.is_proven for piece in bar.pieces if piece.cents is not None)


def _amount(cents: int, is_proven: bool, class_name: str) -> html.Span:
    """Write whole dollars, with the star when the sign is not proven."""
    mark = "" if is_proven else UNPROVEN_MARK
    return html.Span(
        format_whole_dollars(cents) + mark,
        title=_marked(cents, is_proven),
        className=class_name,
    )


# --- What one part of the chart is ------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Shown:
    """One account or person as the chart shows it.

    Attributes:
        part: What it stands for, for selecting.
        name: Its name.
        color: Its color.
    """

    part: BalancePart
    name: str
    color: str


def _account_shown(account: CashAccount, colors: Mapping[int, str]) -> Shown:
    """Describe an account: its part, its name and its shade."""
    part = BalancePart(account.owner, account.account_id)
    return Shown(part, account.name, colors[account.account_id])


def _person_shown(person: str, household: Household) -> Shown:
    """Describe a person (or the shared money): part, shown name and main color."""
    color = theme.family_of(household, person).main
    return Shown(BalancePart(person), people_names.owner_name(household, person), color)


def _owners(accounts: Sequence[CashAccount], household: Household) -> list[str]:
    """List who has an account, in the order of the people, then shared."""
    return sorted({account.owner for account in accounts}, key=household.place_of)


# --- One bar ----------------------------------------------------------------------


def _piece_button(
    shown: Shown, cents: int, words: str, is_estimate: bool
) -> html.Button:
    """Build one piece of a bar. Its width grows with its cents."""
    classes = theme.HELD_PIECE_CLASS
    if is_estimate:
        classes += f" {theme.HATCHED_CLASS}"
    return html.Button(
        type="button",
        # The key has the same buttons with words, for keyboard and screen reader.
        tabIndex=-1,
        title=words,
        className=classes,
        style={"flexGrow": cents, "backgroundColor": shown.color},
        **{"data-part": shown.part.note()},
    )


def _account_words(
    account: CashAccount, piece: Piece, day: datetime.date, today: datetime.date
) -> str:
    """Write what hovering over an account's piece says."""
    words = f"{account.name}: {_exact(piece.cents)}"
    if piece.is_estimate:
        words += " (estimated)"
    if (day - piece.known_on).days > account_totals.OLD_FIGURE_DAYS:
        words += f" (last known {_day_text(piece.known_on, today)})"
    if not piece.is_proven:
        words += f" {UNPROVEN_MARK}"
    return words


def _account_pieces(
    bar: Bar, data: AccountTotals, colors: Mapping[int, str], today: datetime.date
) -> list[tuple[int, html.Button]]:
    """Build a piece for each account that holds more than nothing."""
    pieces = []
    for account, piece in zip(data.accounts, bar.pieces, strict=True):
        if piece.cents is None or piece.cents <= 0:
            continue
        shown = _account_shown(account, colors)
        words = _account_words(account, piece, bar.day, today)
        button = _piece_button(shown, piece.cents, words, piece.is_estimate)
        pieces.append((piece.cents, button))
    return pieces


def _person_pieces(
    bar: Bar, data: AccountTotals, household: Household
) -> list[tuple[int, html.Button]]:
    """Build each person's part: the sure money solid, the estimated hatched."""
    pieces = []
    for person in account_totals.people_of(bar, data.accounts, household):
        total = person.sure_cents + person.estimated_cents
        if total <= 0:
            continue
        shown = _person_shown(person.person, household)
        # When one of the two is below zero there is one piece with what is left,
        # hatched because it rests on an estimate.
        if person.sure_cents > 0 and person.estimated_cents > 0:
            split = [(person.sure_cents, False), (person.estimated_cents, True)]
        else:
            split = [(total, person.estimated_cents != 0)]
        for cents, is_estimate in split:
            words = f"{shown.name}: {_exact(cents)}"
            words += " (estimated)" if is_estimate else ""
            words += "" if person.is_proven else f" {UNPROVEN_MARK}"
            pieces.append((cents, _piece_button(shown, cents, words, is_estimate)))
    return pieces


def _total_words(bar: Bar, data: AccountTotals) -> str:
    """Write what hovering over a total says: the cents, and what lowers it."""
    lowering = [
        f"{account.name}: {_marked(piece.cents, piece.is_proven)}"
        for account, piece in zip(data.accounts, bar.pieces, strict=True)
        if piece.cents is not None and piece.cents < 0
    ]
    words = _marked(bar.total_cents, _is_proven(bar))
    if lowering:
        words += f", lowered by {', '.join(lowering)}"
    return words


def _total(bar: Bar, data: AccountTotals) -> html.Span | None:
    """Write a bar's total, or nothing when no account has an amount."""
    if bar.total_cents is None:
        return None
    mark = "" if _is_proven(bar) else UNPROVEN_MARK
    return html.Span(
        format_whole_dollars(bar.total_cents) + mark,
        title=_total_words(bar, data),
        className=theme.HELD_TOTAL_CLASS,
    )


def _bar_notes(bar: Bar, data: AccountTotals, household: Household) -> list[str]:
    """Say what a bar lacks: a whole person, or an account without a rate.

    Somebody who lives alone is never named here: a bar without any figure of theirs
    is not drawn at all.
    """
    notes = [
        f"No data for {household.name_of(person.person)} yet"
        for person in account_totals.people_of(bar, data.accounts, household)
        if person.is_missing and household.is_person(person.person)
    ]
    notes += [
        f"without {account.name} (no exchange rate)"
        for account, piece in zip(data.accounts, bar.pieces, strict=True)
        if piece.why_missing == NO_RATE
    ]
    return notes


def _beside(shown: Shown, cents: int, is_proven: bool) -> html.Span:
    """Build the hidden amount shown beside a total while its part is bright."""
    dot = html.Span(className=theme.GROUP_DOT_CLASS, style={"background": shown.color})
    name = html.Span(shown.name, className=theme.HELD_BESIDE_NAME_CLASS)
    return html.Span(
        [dot, name, _amount(cents, is_proven, theme.HELD_BESIDE_AMOUNT_CLASS)],
        hidden=True,
        className=theme.HELD_BESIDE_CLASS,
        **{"data-amount-for": shown.part.note()},
    )


def _amounts_beside(
    bar: Bar,
    data: AccountTotals,
    view: str,
    colors: Mapping[int, str],
    household: Household,
) -> list[html.Span]:
    """Build a hidden amount for each account and person of this bar.

    The people are there on Accounts too, so that a person selected on another copy
    of this chart shows their amount here. With one person nobody can be selected.
    """
    amounts = []
    if view == VIEW_ACCOUNTS:
        for account, piece in zip(data.accounts, bar.pieces, strict=True):
            if piece.cents is not None:
                shown = _account_shown(account, colors)
                amounts.append(_beside(shown, piece.cents, piece.is_proven))
    if not can_compare_people(household):
        return amounts
    for person in account_totals.people_of(bar, data.accounts, household):
        if not person.has_amount:
            continue
        cents = person.sure_cents + person.estimated_cents
        amounts.append(
            _beside(_person_shown(person.person, household), cents, person.is_proven)
        )
    return amounts


def _width(hundredths: int) -> str:
    """Write hundredths of a percent as CSS, such as "92.00%"."""
    whole, rest = divmod(hundredths, 100)
    return f"{whole}.{rest:02d}%"


def _has_bar(bar: Bar, pieces: list[tuple[int, html.Button]]) -> bool:
    """Say whether a row draws a bar: a total above zero, with pieces to make it of."""
    return bar.total_cents is not None and bar.total_cents > 0 and bool(pieces)


def _row(
    bar: Bar,
    label: str,
    pieces: list[tuple[int, html.Button]],
    widest: int,
    data: AccountTotals,
    beside: list[html.Span],
    is_thin: bool,
    household: Household,
) -> html.Div:
    """Build one row: the bar's name, its pieces, its total and its notes."""
    held = sum(cents for cents, _button in pieces)
    track = []
    if _has_bar(bar, pieces):
        track.append(
            html.Div(
                [button for _cents, button in pieces],
                className=theme.HELD_BAR_CLASS,
                style={"width": _width(held * WIDEST_BAR // widest)},
            )
        )
    # Thin bars leave no room for notes; they are said once under the chart.
    notes = [] if is_thin else _bar_notes(bar, data, household)
    exact_day = date_choices.range_text(bar.day, bar.day)
    line = html.Div(
        [
            html.Div(_total(bar, data), className=theme.HELD_SUM_CLASS),
            html.Div(beside, className=theme.HELD_AFTER_CLASS),
        ],
        className=theme.HELD_LINE_CLASS,
    )
    parts = [
        html.Div(label, title=exact_day, className=theme.HELD_LABEL_CLASS),
        html.Div(track, className=theme.HELD_TRACK_CLASS),
        line,
    ]
    # Under the total, so that what appears beside it can never push them around.
    if notes:
        parts.append(
            html.Div(
                [html.Span(note) for note in notes], className=theme.HELD_NOTES_CLASS
            )
        )
    return html.Div(parts, className=theme.HELD_ROW_CLASS)


def _rows(
    data: AccountTotals,
    view: str,
    colors: Mapping[int, str],
    size_class: str,
    today: datetime.date,
    household: Household,
) -> tuple[list[html.Div], bool]:
    """Build every row, newest first, and say whether any drawn piece is hatched."""
    pieces_of = []
    for bar in data.bars:
        if view == VIEW_ACCOUNTS:
            pieces_of.append(_account_pieces(bar, data, colors, today))
        else:
            pieces_of.append(_person_pieces(bar, data, household))
    widest = max(
        (sum(cents for cents, _button in pieces) for pieces in pieces_of), default=0
    )
    two_years = len({day.year for day in data.days.days}) > 1
    is_hatched = any(
        theme.HATCHED_CLASS in button.className
        for bar, pieces in zip(data.bars, pieces_of, strict=True)
        if _has_bar(bar, pieces)
        for _cents, button in pieces
    )
    rows = [
        _row(
            bar,
            _bar_label(bar.day, data.days.size, two_years),
            pieces,
            widest or 1,
            data,
            _amounts_beside(bar, data, view, colors, household),
            size_class == THIN,
            household,
        )
        for bar, pieces in zip(data.bars, pieces_of, strict=True)
    ]
    return rows, is_hatched


# --- The key ----------------------------------------------------------------------


def _key_line(
    shown: Shown, cents: int | None, is_proven: bool, old_day: str | None
) -> html.Button:
    """Build one line of the key: color, name, amount in the newest bar."""
    dot = html.Span(className=theme.GROUP_DOT_CLASS, style={"background": shown.color})
    name = [html.Span(shown.name)]
    if old_day:
        quiet = theme.HELD_AS_OF_CLASS
        name.append(html.Span(f"as of {old_day}", className=quiet))
    if cents is None:
        amount = html.Span(MISSING_AMOUNT, className=theme.GROUP_AMOUNT_CLASS)
    else:
        amount = _amount(cents, is_proven, theme.GROUP_AMOUNT_CLASS)
    return html.Button(
        [dot, html.Span(name, className=theme.GROUP_NAME_CLASS), amount],
        type="button",
        className=theme.GROUP_LINE_CLASS,
        **{"data-part": shown.part.note(), "aria-pressed": "false"},
    )


def _account_key(
    data: AccountTotals,
    colors: Mapping[int, str],
    today: datetime.date,
    household: Household,
) -> list:
    """Build a line for each account, under its owner when there are several people."""
    newest = data.bars[0]
    lines: list = []
    for owner in _owners(data.accounts, household):
        if can_compare_people(household):
            lines.append(
                html.H3(
                    people_names.owner_name(household, owner),
                    className=theme.HELD_HEADING_CLASS,
                )
            )
        for account, piece in zip(data.accounts, newest.pieces, strict=True):
            if account.owner != owner:
                continue
            old_day = None
            age = None if piece.known_on is None else (newest.day - piece.known_on).days
            if age is not None and age > account_totals.OLD_FIGURE_DAYS:
                old_day = _day_text(piece.known_on, today)
            shown = _account_shown(account, colors)
            lines.append(_key_line(shown, piece.cents, piece.is_proven, old_day))
    return lines


def _people_key(data: AccountTotals, household: Household) -> list:
    """Build one line for each person, and one for shared accounts."""
    lines: list = [html.H3(PEOPLE_HEADING, className=theme.HELD_HEADING_CLASS)]
    newest = data.bars[0]
    for person in account_totals.people_of(newest, data.accounts, household):
        total = person.sure_cents + person.estimated_cents
        cents = total if person.has_amount else None
        shown = _person_shown(person.person, household)
        lines.append(_key_line(shown, cents, person.is_proven, None))
    return lines


def _explanations(data: AccountTotals, is_hatched: bool) -> list:
    """Explain the marks that are really on the chart."""
    drawn = [piece for bar in data.bars for piece in bar.pieces]
    with_amount = [piece for piece in drawn if piece.cents is not None]
    found = []
    if is_hatched:
        square = html.Span(
            className=f"{theme.GROUP_DOT_CLASS} {theme.HATCHED_CLASS}",
            style={"backgroundColor": theme.MAIN_GREEN},
        )
        found.append(html.P([square, html.Span(ESTIMATED_WORDS)]))
    if not all(piece.is_proven for piece in with_amount):
        found.append(html.P(UNPROVEN_WORDS))
    if data.without_balance:
        found.append(html.P(f"No balance yet: {', '.join(data.without_balance)}"))
    found.append(html.P(FOOT_WORDS))
    return found


# --- Under the chart --------------------------------------------------------------


def _late_lines(data: AccountTotals) -> list[str]:
    """Name each late account: one no bar speaks for (every shared one, too)."""
    names = {account.account_id: account.name for account in data.accounts}
    return [
        f"Without {names[late.account_id]} before "
        f"{date_choices.range_text(late.first_day, late.first_day)}."
        for late in data.late_starts
    ]


def _thin_bar_lines(data: AccountTotals, household: Household) -> list[str]:
    """Say once what thin bars have no room to say."""
    people: list[str] = []
    without_rate: list[str] = []
    # Oldest bar first, so that the names come in a steady order.
    for bar in reversed(data.bars):
        for person in account_totals.people_of(bar, data.accounts, household):
            is_named = person.person in people
            is_one_person = household.is_person(person.person)
            if person.is_missing and is_one_person and not is_named:
                people.append(person.person)
        for account, piece in zip(data.accounts, bar.pieces, strict=True):
            if piece.why_missing == NO_RATE and account.name not in without_rate:
                without_rate.append(account.name)

    lines = []
    for person in people:
        first = _first_figure_of(person, data)
        month = f"{calendar.month_abbr[first.month]} {first.year}"
        lines.append(f"No data for {household.name_of(person)} before {month}.")
    lines += [
        f"Some bars are without {name} (no exchange rate)." for name in without_rate
    ]
    return lines


def _first_figure_of(person: str, data: AccountTotals) -> datetime.date:
    """Give the first day on which one of a person's accounts has a figure.

    It may lie after the last bar drawn.
    """
    return min(
        data.first_days[account.account_id]
        for account in data.accounts
        if account.owner == person
    )


def draw(data: AccountTotals, context: DrawContext) -> html.Div | None:
    """Draw the bars, the key and the sentences under them.

    Args:
        data: From `read`.
        context: The switches.

    Returns:
        The chart, or None when there is no bar to draw.
    """
    if not data.bars:
        return None
    view = context.controls[VIEW.key]
    today = datetime.date.today()
    household = context.household
    colors = theme.account_colors(household, data.all_accounts)
    size_class = account_totals.bar_size_class(len(data.bars))

    if view == VIEW_ACCOUNTS:
        key = _account_key(data, colors, today, household)
    else:
        key = _people_key(data, household)
    under = _late_lines(data)
    if size_class == THIN:
        under += _thin_bar_lines(data, household)

    parts: list = []
    if data.days.size != data.days.wanted_size:
        stepped = STEPPED_UP_WORDS[data.days.size]
        parts.append(html.P(stepped, className=theme.HELD_STEPPED_CLASS))
    rows, is_hatched = _rows(data, view, colors, size_class, today, household)
    parts.append(
        html.Div(
            [
                html.Div(rows, className=theme.HELD_ROWS_CLASS),
                html.Div(
                    [*key, *_explanations(data, is_hatched)],
                    className=theme.HELD_KEY_CLASS,
                ),
            ],
            className=theme.HELD_BODY_CLASS,
        )
    )
    parts += [html.P(line, className=theme.HELD_UNDER_CLASS) for line in under]
    return html.Div(
        parts,
        className=f"{theme.HELD_CHART_CLASS} {theme.HELD_SIZE_CLASSES[size_class]}",
    )


VISUAL = Visual(
    key="account-totals",
    title="Account Totals",
    widths=HALF_OR_FULL,
    height=612,
    read=read,
    draw=draw,
    empty_text="No balances in these dates.",
    controls=(VIEW, LONG_TERM, SIZE),
    follows_refunds=False,
    can_follow=("account_id", "person"),
    can_show=queries.can_show_account_totals,
    usual_dates=date_choices.LAST_12_MONTHS,
    date_choices=(
        date_choices.LAST_12_MONTHS,
        date_choices.THIS_YEAR,
        date_choices.CUSTOM,
    ),
)
