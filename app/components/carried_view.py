"""The inside of "Who carried what" on Overview.

For each person it shows three figures: what they paid, whose cost it was, and their
income; and gifts as a fourth, when there are any. It shows no total, difference, share
or order of who did more, on purpose: it helps two people to talk, and is not a bill.
The figures come from `finance/carried.py`; here they are only laid out.

The same pieces serve both widths of the card, and `fern.css` arranges them:

- wide: a column for each figure, a row for each person, their names once at the left;
- narrow: a block for each figure, with every person's name in it.

So the names are drawn twice, and one of the two is always hidden. In the wide card
every piece says in which row and column of the grid it belongs (`_at`). So all figures
of a person stay on one line, also when something stands under one of them.
"""

from dash import dcc, html

from app import theme
from app.components import brokerage_money_view, estimate_window
from finance.carried import Carried, PersonLine
from finance.money import format_money_sign, format_whole_dollars
from finance.people import Household
from finance.typed_dates import day_text

SETTINGS_ADDRESS = "/settings"
CHANGE_LABEL = "Change"
# A figure: the heading, the field of a person's line, and the field that says how much
# of it is an estimate ("" when it never holds one).
FIGURES = (
    ("Paid", "paid_cents", "paid_estimate_cents"),
    ("Their costs", "costs_cents", "costs_estimate_cents"),
    ("Income", "income_cents", ""),
)
GIFTS = ("Gifts", "gift_cents", "")
PAID = FIGURES[0]
CHART = "carried"
OUTSIDE_NOTE = (
    "What was spent from an account outside the app is missing here, unless it was"
    " entered."
)
DECIDE_LABEL = "Decide on Transfers"
SEE_ESTIMATE_LABEL = "See the estimate"
JOINT_NOTE = "Costs from joint accounts count in equal parts."
# Between the parts of the note about whom the costs were for.
SEPARATOR = " · "


def _figures(data: Carried) -> tuple[tuple[str, str, str], ...]:
    """Give the figures that are shown: Gifts only when there are any."""
    return (*FIGURES, GIFTS) if data.has_gifts else FIGURES


def _at(row: int, column: int = 1) -> dict:
    """Say where a piece belongs in the wide card, for `fern.css` to read.

    Row 1 has the headings. Each person has two rows: the figures, and what has to be
    said about them.
    """
    return {"--row": row, "--column": column}


def _row_of(position: int) -> int:
    """Give the row with the figures of the first, second, ... person (from 0)."""
    return 2 + 2 * position


def _widest(data: Carried) -> int:
    """Give the cents that the longest bar stands for: one scale for all figures."""
    sizes = [getattr(line, one[1]) for line in data.lines for one in _figures(data)]
    # At least 1, so that a household without any figures divides by something.
    return max(1, *sizes)


def _line(
    line: PersonLine,
    figure: tuple[str, str, str],
    widest: int,
    currency: str,
    household: Household,
) -> html.Div:
    """Build one person's figure: the name, the amount, a thin bar and the estimate."""
    _words, field, estimate_field = figure
    cents = getattr(line, field)
    estimate = getattr(line, estimate_field) if estimate_field else 0
    where = f"{field}-{line.person}"
    included = estimate_window.build_included(estimate, currency, where)
    name = household.name_of(line.person)
    family = household.color_family_of(line.person)
    # The width is only a place on the screen, so whole percent are exact enough. A
    # figure below zero has no bar.
    bar = html.Div(
        className=theme.CARRIED_BAR_CLASSES[family],
        style={"width": f"{max(cents, 0) * 100 // widest}%"},
    )
    return html.Div(
        [
            html.Span(name, className=theme.CARRIED_NAME_CLASS, title=name),
            html.Span(
                format_whole_dollars(cents),
                className=theme.CARRIED_AMOUNT_CLASS,
                title=format_money_sign(cents, currency),
            ),
            html.Div(bar, className=theme.CARRIED_TRACK_CLASS),
            included and html.Div(included, className=theme.CARRIED_ESTIMATE_CLASS),
        ],
        className=theme.CARRIED_LINE_CLASS,
    )


def _warnings(data: Carried, person: str, household: Household) -> html.Div | None:
    """Build what has to be said about one person's Paid, or None."""
    found = [
        estimate_window.build_warning(one, data.currency, household, CHART)
        for one in data.outside.warnings
        if one.receiver == person
    ]
    return html.Div(found, className=theme.CARRIED_WARNINGS_CLASS) if found else None


def _block(
    data: Carried, column: int, figure: tuple[str, str, str], household: Household
) -> html.Div:
    """Build one figure of everybody, under its heading."""
    widest = _widest(data)
    parts = [html.H3(figure[0], style=_at(1, column))]
    for position, line in enumerate(data.lines):
        row = _row_of(position)
        drawn = _line(line, figure, widest, data.currency, household)
        drawn.style = _at(row, column)
        parts.append(drawn)
        warnings = _warnings(data, line.person, household) if figure == PAID else None
        if warnings:
            warnings.style = _at(row + 1, column)
            parts.append(warnings)
    return html.Div(parts, className=theme.CARRIED_BLOCK_CLASS)


def _names(data: Carried, household: Household) -> html.Div:
    """Build the names at the left of the wide card.

    A screen reader skips them, because each figure has its person's name already.
    """
    names = [household.name_of(line.person) for line in data.lines]
    return html.Div(
        [
            html.Div(name, title=name, style=_at(_row_of(position)))
            for position, name in enumerate(names)
        ],
        className=theme.CARRIED_NAMES_CLASS,
        **{"aria-hidden": "true"},
    )


def for_whom_text(data: Carried, household: Household) -> str:
    """Say whom the costs were for.

    Args:
        data: The figures.
        household: The people, for their names.

    Returns:
        `For everybody $21,000 · for Ana $1,200 · for Ben $1,800`, or "" without any
        costs. When "everybody" meant different people over time, or only others than
        today, it names them: `For everybody (Ana and Ben) $21,000`. A figure that holds
        an estimate says so: `For everybody $23,800 (incl. $2,800 estimate)`.
    """
    meanings = [
        line.set_id
        for line in data.costs
        if line.is_everybody and not household.is_person(line.set_id)
    ]
    is_plain = meanings == [data.everybody_now]
    pieces = []
    for line in data.costs:
        name = household.name_of(line.set_id)
        if line.is_everybody and line.set_id in meanings:
            name = "everybody" if is_plain else f"everybody ({name})"
        piece = f"for {name} {format_whole_dollars(line.cents)}"
        if line.estimate_cents:
            piece += f" ({estimate_window.included_text(line.estimate_cents)})"
        pieces.append(piece)
    text = SEPARATOR.join(pieces)
    return text[:1].upper() + text[1:]


def _count(number: int, noun: str) -> str:
    """Write "1 cost" or "2 costs"."""
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _left_out_text(number: int, noun: str) -> str:
    """Say how many amounts have no exchange rate, or "" when all have one."""
    if number == 0:
        return ""
    verb = "is" if number == 1 else "are"
    return f"{_count(number, noun)} without an exchange rate {verb} left out."


def _unexplained(deposits: int, wires: int) -> list:
    """Say how much brokerage money nobody has explained, with a link; [] for none."""
    parts = [
        _count(number, noun)
        for number, noun in ((deposits, "deposit"), (wires, "wire"))
        if number
    ]
    if not parts:
        return []
    is_one = deposits + wires == 1
    link = dcc.Link("not explained", href=brokerage_money_view.PATH)
    return [
        f"{' and '.join(parts)} of a brokerage account {'is' if is_one else 'are'} ",
        link,
        f", so {'it does' if is_one else 'they do'} not count here.",
    ]


def _waiting(number: int) -> list:
    """Say how many amounts wait for a decision, with a link; [] for none."""
    if not number:
        return []
    link = dcc.Link(DECIDE_LABEL, href=brokerage_money_view.TRANSFERS_PATH)
    if number == 1:
        return ["1 amount may be a transfer and does not count until then. ", link]
    return [f"{number} amounts may be transfers and do not count until then. ", link]


def _overlap(position: int, estimate_name: str, account_name: str) -> html.Div:
    """Warn that an estimate and an account may count the same spending."""
    return estimate_window.build_attention(
        f"The estimate for {estimate_name} and the account {account_name} may count"
        " the same spending. ",
        estimate_window.open_button(
            SEE_ESTIMATE_LABEL, estimate_window.SHOW_LIST, f"overlap-{position}"
        ),
    )


def outside_notes(data: Carried) -> list:
    """Write the lines about money outside the bank accounts, only those that apply.

    Args:
        data: The figures.

    Returns:
        What each line holds: words and links.
    """
    outside = data.outside
    found: list = [
        _unexplained(data.deposits, data.wires),
        _waiting(outside.waiting),
        [OUTSIDE_NOTE] if outside.has_wire else [],
    ]
    found += [
        [
            f"The files of {one.account_name} go to {day_text(one.last_day)}. A later"
            " deposit in a bank account may be money moved from there."
        ]
        for one in outside.files_end
    ]
    return [parts for parts in found if parts]


def notes(data: Carried, household: Household) -> list[str]:
    """Write the quiet lines under the figures, only those that apply.

    Args:
        data: The figures.
        household: The people, for their names.

    Returns:
        The sentences, from top to bottom.
    """
    found = [
        for_whom_text(data, household),
        JOINT_NOTE if data.has_joint_costs else "",
        _left_out_text(data.costs_left_out, "cost"),
        _left_out_text(data.others_left_out, "other amount"),
    ]
    return [text for text in found if text]


def build(data: Carried, household: Household) -> html.Div:
    """Build everything under the title.

    Args:
        data: The figures.
        household: The people: their names, order and colors.

    Returns:
        The starting day, the figures and the quiet lines.
    """
    since = html.Div(
        [
            f"Since {day_text(data.first_day)}{SEPARATOR}",
            dcc.Link(CHANGE_LABEL, href=SETTINGS_ADDRESS),
        ],
        className=theme.CARRIED_SINCE_CLASS,
    )
    # The names are column 1, so the figures begin with column 2.
    figures = _figures(data)
    blocks = [
        _block(data, column, figure, household)
        for column, figure in enumerate(figures, start=2)
    ]
    body = html.Div(
        [_names(data, household), *blocks],
        className=theme.CARRIED_BODY_CLASS,
        style={"--figures": len(figures)},
    )
    below = [html.P(one) for one in [*notes(data, household), *outside_notes(data)]]
    below += [
        _overlap(position, *names)
        for position, names in enumerate(data.outside.overlaps)
    ]
    parts = [since, body]
    if below:
        parts.append(html.Div(below, className=theme.CARRIED_NOTES_CLASS))
    return html.Div(parts, className=theme.CARRIED_CLASS)
