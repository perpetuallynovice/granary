"""What the money is for: current use, short-term savings, or meant for later.

The first visual of the Investments page. It shows the value of all
brokerage accounts on the newest day, one bar per purpose with a piece per account, and
beside it each account with how it is divided. "Change" opens the window in
`app/components/split_window.py`, which belongs to this visual.

Only Current use may be called available cash. Money that is not divided or not marked
has its own line, because the app never guesses what it is for. The figures come from
`finance/queries.get_money_purpose`; drawn with plain page elements, without Plotly.
"""

import datetime
from collections.abc import Mapping, Sequence

from dash import html

from app import theme

# Imported for its callbacks: they are registered when the file is read, and the window
# then works on every page that shows this visual.
from app.components import (
    split_window,
    split_window_callbacks,  # noqa: F401
)
from app.visuals import account_parts
from app.visuals.frame import quiet_note
from app.visuals.visual import HALF_OR_FULL, DrawContext, Source, Visual
from finance import date_choices, money_purpose, queries
from finance.account_totals import LONG_TERM_KIND
from finance.investment_figures import AccountPurpose, MoneyPurpose
from finance.people import Household

TOTAL_LABEL = "Total value"
CASH_WORDS = "Counts as available cash"
TYPED_WORDS = "Hatched: typed by you."
CHANGE_TEXT = "Change"
MARK_TEXT = "Mark it"

# (field of `Parts`, its words, the quiet line below it, shown even at $0).
LINES = (
    ("current_use", "Current use", CASH_WORDS, True),
    ("savings", "Short-term savings", "", True),
    ("long_term", "Long-term", "", True),
    ("not_divided", "Not divided yet", "", False),
    ("not_marked", "Not marked yet", "", False),
)


def read(
    source: Source, _filters: queries.Filters, _controls: Mapping[str, object]
) -> MoneyPurpose:
    """Read the newest day. This visual has no dates and no switches."""
    return queries.get_money_purpose(source.connection, datetime.date.today())


# --- The bars --------------------


def _piece(one: AccountPurpose, cents: int, color: str) -> html.Button:
    """Build one account's piece of a bar. Its width grows with its cents."""
    classes = theme.HELD_PIECE_CLASS
    if one.parts.is_typed:
        classes += f" {theme.HATCHED_CLASS}"
    words = account_parts.exact(cents, one.parts.signs_proven)
    return html.Button(
        type="button",
        # The list beside the bars has the same accounts, for the keyboard.
        tabIndex=-1,
        title=f"{one.account.name}: {words}",
        className=classes,
        style={"flexGrow": cents, "backgroundColor": color},
        **account_parts.selects(one.account),
    )


def _line(
    words: str,
    below: str,
    shares: Sequence[tuple[AccountPurpose, int]],
    widest: int,
    colors: Mapping[int, str],
) -> html.Div:
    """Build one purpose: its words, its bar and its amount.

    Args:
        words: Its name.
        below: The quiet line under the name, or "".
        shares: Each account with its cents of this purpose, those with none left out.
        widest: The cents that a full bar stands for.
        colors: Account id -> color.

    Returns:
        The row.
    """
    total = sum(cents for _one, cents in shares)
    drawn = [(one, cents) for one, cents in shares if cents > 0]
    pieces = [
        _piece(one, cents, colors[one.account.account_id]) for one, cents in drawn
    ]
    held = sum(cents for _one, cents in drawn)
    # The width is only a position on the screen, so whole percent are exact enough.
    bar = html.Div(
        pieces,
        className=theme.INVEST_BAR_CLASS,
        style={"width": f"{held * 100 // widest}%"},
    )
    name = [html.Div(words, className=theme.INVEST_NAME_CLASS)]
    if below:
        name.append(html.Div(below, className=theme.INVEST_QUIET_CLASS))
    is_proven = all(one.parts.signs_proven for one, _cents in shares)
    return html.Div(
        [
            html.Div(name),
            html.Div(bar if pieces else None, className=theme.INVEST_TRACK_CLASS),
            account_parts.amount(total, is_proven),
        ],
        className=theme.PURPOSE_ROW_CLASS,
    )


def _lines(data: MoneyPurpose, colors: Mapping[int, str]) -> list[html.Div]:
    """Build a row per purpose. The two "not yet" rows only when they hold something."""
    found = []
    for field, words, below, is_always_shown in LINES:
        shares = [(one, getattr(one.parts, field)) for one in data.accounts]
        shares = [(one, cents) for one, cents in shares if cents != 0]
        if shares or is_always_shown:
            found.append((words, below, shares))
    widest = max(sum(max(cents, 0) for _one, cents in row[2]) for row in found)
    return [
        _line(words, below, shares, widest or 1, colors)
        for words, below, shares in found
    ]


# --- The accounts --------------------


def _method_words(one: AccountPurpose) -> str:
    """Say how an account is divided."""
    if one.account.kind == LONG_TERM_KIND:
        return "Long-term"
    if one.method is None or one.parts.not_divided:
        return "Not divided yet"
    if one.method == money_purpose.METHOD_HOLDINGS:
        return "By holding"
    savings = one.savings_percent
    return f"{savings}% savings, {money_purpose.WHOLE - savings}% current use"


def _open_button(text: str, one: AccountPurpose, place: str, spot: str) -> html.Button:
    """Build a button that opens the window for one account."""
    return html.Button(
        text,
        id=split_window.open_id(place, one.account.account_id, spot),
        type="button",
        n_clicks=0,
        className=theme.PURPOSE_CHANGE_CLASS,
        # Several accounts have the same button, so a screen reader hears which one.
        **{"aria-label": f"{text}: {one.account.name}"},
    )


def _account(
    one: AccountPurpose, color: str, place: str, today: datetime.date
) -> html.Div:
    """Build one account: its name and value, and below it how it is divided."""
    value = account_parts.amount(one.parts.total, one.parts.signs_proven)
    words = [_method_words(one)]
    if one.as_of is not None:
        words.append(f"as of {date_choices.short_day(one.as_of, today)}")
    below: list = [" \u00b7 ".join(words)]
    if one.can_be_divided:
        change = _open_button(CHANGE_TEXT, one, place, split_window.SPOT_CHANGE)
        below += [" \u00b7 ", change]
    return html.Div(
        [
            account_parts.account_button(one.account, color, [value]),
            html.Div(
                below,
                className=theme.INVEST_QUIET_CLASS,
                **account_parts.fades_with(one.account),
            ),
        ],
        className=theme.PURPOSE_ACCOUNT_CLASS,
    )


def _accounts(
    data: MoneyPurpose,
    colors: Mapping[int, str],
    place: str,
    today: datetime.date,
    household: Household,
) -> html.Div:
    """Build the list of accounts, under their owners once there are two."""
    parts: list = []
    for heading, own in account_parts.by_owner(
        data.accounts, lambda one: one.account, household
    ):
        parts += account_parts.owner_heading(heading)
        parts += [
            _account(one, colors[one.account.account_id], place, today) for one in own
        ]
    return html.Div(parts)


# --- Under the bars --------------------


def unmarked_words(names: Sequence[str]) -> str:
    """Name what has no mark: "A is not marked yet." or "A, B and C are ..."."""
    if len(names) == 1:
        return f"{names[0]} is not marked yet."
    return f"{', '.join(names[:-1])} and {names[-1]} are not marked yet."


def _notes(data: MoneyPurpose, place: str) -> list[html.P]:
    """Ask for the missing marks, one quiet note per account."""
    return [
        html.P(
            [
                f"{unmarked_words(one.unmarked)} ",
                _open_button(MARK_TEXT, one, place, split_window.SPOT_NOTE),
            ],
            className=theme.PURPOSE_NOTE_CLASS,
        )
        for one in data.accounts
        if one.unmarked
    ]


def no_value_line(names: Sequence[str]) -> str:
    """Name the accounts without any known value."""
    return f"No value yet: {', '.join(names)}" if names else ""


def draw(data: MoneyPurpose, context: DrawContext) -> html.Div | None:
    """Draw the total, the bars, the accounts and what has to be said below them.

    Args:
        data: From `read`.
        context: The place, for the ids of the buttons.

    Returns:
        The visual, or None without any account.
    """
    missing = [
        no_value_line(data.without_value),
        account_parts.rate_line(data.without_rate),
    ]
    if not data.accounts:
        lines = [quiet_note(line) for line in missing if line]
        return html.Div(lines) if lines else None

    today = datetime.date.today()
    shown = [one.account for one in data.accounts]
    colors = account_parts.colors_of(context.household, data.color_accounts, shown)
    is_proven = all(one.parts.signs_proven for one in data.accounts)
    is_typed = any(one.parts.is_typed for one in data.accounts)
    total = account_parts.amount(data.total_cents, is_proven, theme.PURPOSE_TOTAL_CLASS)
    bars = html.Div(
        [
            html.Div(TOTAL_LABEL, className=theme.INVEST_QUIET_CLASS),
            total,
            *_lines(data, colors),
        ]
    )
    accounts = _accounts(data, colors, context.place, today, context.household)
    said = [TYPED_WORDS if is_typed else "", account_parts.star_line(is_proven)]
    return html.Div(
        [
            html.Div([bars, accounts], className=theme.PURPOSE_BODY_CLASS),
            *_notes(data, context.place),
            *account_parts.under([*said, *missing]),
        ],
        className=theme.INVEST_CLASS,
    )


VISUAL = Visual(
    key=split_window.VISUAL_KEY,
    title="What the money is for",
    widths=HALF_OR_FULL,
    height=451,
    read=read,
    draw=draw,
    empty_text="No investment accounts yet.",
    follows_refunds=False,
    can_follow=("account_id", "person"),
    can_show=queries.can_show_investments,
    window=split_window.build,
    has_dates=False,
)
