"""The window "Estimated spending", and every sentence about accounts outside the app.

How it fits the app: "Who carried what" and "Who paid" warn when money was sent to an
account the app does not know. Their link opens this window, where somebody types what
was spent from there. `finance/outside_estimates.py` checks and stores it. The callbacks
are in `app/pages/dashboard.py`; this file only builds the parts and writes the words.

The window shows one of two things: the list of all estimates, or the form for one.

A word a beginner needs: a *pattern-matching id* is an id written as a dictionary. The
buttons that open the window come and go with the charts, and one callback hears them
all because their ids have the same "type".
"""

import datetime
from collections.abc import Sequence

import dash_bootstrap_components as dbc
from dash import dcc, html

from app import theme
from app.components import date_box, people_choice, people_names, window_buttons
from finance.carried import WireWarning
from finance.money import format_money, format_money_sign, format_whole_dollars
from finance.outside_estimates import Estimate
from finance.people import Household
from finance.typed_dates import day_text

WINDOW_ID = "estimate-window"
CONTENT_ID = "estimate-content"
PROBLEM_ID = "estimate-problem"
# The number of the estimate in the form; None for a new one.
NUMBER_ID = "estimate-number"
PERSON_ID = "estimate-person"
ACCOUNT_ID = "estimate-account"
FIRST_DAY_ID = "estimate-first-day"
LAST_DAY_ID = "estimate-last-day"
AMOUNT_ID = "estimate-amount"
CURRENCY_ID = "estimate-currency"
FOR_ID = "estimate-for"
SAVE_ID = "estimate-save"
CANCEL_ID = "estimate-cancel"
# The "type" part of the buttons that open the window or change what it shows.
OPEN_TYPE = "estimate-open"
FORM_TYPE = "estimate-form"
REMOVE_TYPE = "estimate-remove"
# What an opening button asks for: the list, or else a person's id for a new estimate.
SHOW_LIST = ""

TITLE = "Estimated spending"
EXPLANATION = (
    "One estimated amount for the whole time. It counts only in Who carried what,"
    " always with the word estimate."
)
NONE_LEFT_TEXT = "There is no estimate."
ENTER_LABEL = "Enter an estimate"
ANOTHER_LABEL = "Enter another"
NOT_SAVED_MESSAGE = "Nothing was changed: it could not be saved. Try again."


# --- In the charts ------------------------------------------------------------


def open_button(label: str, show: str, where: str, title: str = "") -> html.Button:
    """Build an underlined word that opens the window.

    Args:
        label: The words.
        show: `SHOW_LIST`, or the id of the person a new estimate is for.
        where: Tells this button from every other one on the page.
        title: What a mouse resting on it shows.

    Returns:
        The button.
    """
    return html.Button(
        label,
        id={"type": OPEN_TYPE, "show": show, "where": where},
        type="button",
        title=title or None,
        className=theme.ESTIMATE_LINK_CLASS,
    )


def included_text(cents: int) -> str:
    """Say how much of a figure is an estimate: "incl. $2,800 estimate"."""
    return f"incl. {format_whole_dollars(cents)} estimate"


def build_included(cents: int, currency: str, where: str) -> html.Button | None:
    """Build the words beside a figure that holds an estimate.

    Args:
        cents: How much of the figure is an estimate.
        currency: Its currency.
        where: Tells this button from every other one on the page.

    Returns:
        The words, which open the list of estimates; None for a figure without one.
    """
    if not cents:
        return None
    exact = format_money_sign(cents, currency)
    return open_button(included_text(cents), SHOW_LIST, where, exact)


def warning_text(warning: WireWarning, currency: str, household: Household) -> str:
    """Say why somebody's Paid is lower than it may be."""
    amount = format_money_sign(warning.cents, currency)
    sender = household.name_of(warning.sender)
    receiver = household.name_of(warning.receiver)
    return (
        f"Lower by {amount} that {sender} sent to an account outside the app."
        f" What {receiver} spent from it is not entered."
    )


def build_warning(
    warning: WireWarning, currency: str, household: Household, chart: str
) -> html.Div:
    """Build the yellow line about money of which nothing is entered.

    Args:
        warning: Who sent how much to whom.
        currency: The currency of the amount.
        household: The people, for their names.
        chart: The chart it stands in, so that no two buttons have the same id.

    Returns:
        The line, with the link to enter an estimate for the receiver.
    """
    where = f"{chart}-{warning.sender}"
    return build_attention(
        f"{warning_text(warning, currency, household)} ",
        open_button(ENTER_LABEL, warning.receiver, where),
    )


def build_attention(*parts: object) -> html.Div:
    """Build a yellow line with the mark "!"."""
    mark = html.Span("!", className=theme.ATTENTION_MARK_CLASS)
    return html.Div(
        [mark, html.Span(list(parts))], className=theme.ATTENTION_LINE_CLASS
    )


# --- The window ---------------------------------------------------------------


def build_window() -> dbc.Modal:
    """Build the (closed) window. A callback fills it when it opens."""
    return dbc.Modal(
        [
            dbc.ModalHeader(dbc.ModalTitle(TITLE)),
            dbc.ModalBody(
                [
                    html.P(EXPLANATION, className=theme.MUTED_TEXT_CLASS),
                    html.Div(id=PROBLEM_ID, role="alert"),
                    html.Div(id=CONTENT_ID),
                ]
            ),
        ],
        id=WINDOW_ID,
        is_open=False,
        # No fading, for the reason in `delete_window.build_window`: an Escape in the
        # moment the window opens would leave an invisible window over the page.
        fade=False,
    )


def _quiet(label: str, component_id: dict) -> dbc.Button:
    """Build an underlined button of the window."""
    return dbc.Button(
        label,
        id=component_id,
        color=theme.TEXT_BUTTON_COLOR,
        className=theme.QUIET_TEXT_BUTTON_CLASS,
    )


def _list_line(estimate: Estimate, household: Household) -> html.Div:
    """Build one estimate of the list, with its two buttons."""
    name = f"{household.name_of(estimate.person_id)}, {estimate.account_name}"
    whom = people_names.for_text(household, household.members_of(estimate.for_people))
    days = f"{day_text(estimate.first_day)} to {day_text(estimate.last_day)}"
    amount = format_money(estimate.amount_cents, estimate.currency)
    number = estimate.estimate_id
    return html.Div(
        [
            html.Div([html.Strong(name), html.Strong(amount)]),
            html.P(f"{days} · For: {whom}", className=theme.MUTED_TEXT_CLASS),
            html.Div(
                [
                    _quiet("Change", {"type": FORM_TYPE, "estimate": number}),
                    _quiet("Remove", {"type": REMOVE_TYPE, "estimate": number}),
                ]
            ),
        ],
        className=theme.ESTIMATE_LINE_CLASS,
    )


def build_list(
    estimates: Sequence[Estimate],
    household: Household,
    starting_day: datetime.date | None,
) -> html.Div:
    """Build the list of all estimates.

    Args:
        estimates: From `outside_estimates.list_estimates`.
        household: The people.
        starting_day: The day "Who carried what" counts from, or None.

    Returns:
        A block for each, and the button for another one.
    """
    lines = [_list_line(one, household) for one in estimates]
    if not lines:
        lines = [html.P(NONE_LEFT_TEXT)]
    if starting_day and any(one.first_day < starting_day for one in estimates):
        text = f"Only the part since {day_text(starting_day)} counts."
        lines.append(html.P(text, className=theme.MUTED_TEXT_CLASS))
    another = _quiet(ANOTHER_LABEL, {"type": FORM_TYPE, "estimate": 0})
    return html.Div([*lines, another])


def _field(label: str, control: object, field_id: str) -> html.Div:
    """Build a line of the form: the label at the left, the control beside it."""
    return html.Div(
        [html.Label(label, htmlFor=field_id), html.Div(control)],
        className=theme.ESTIMATE_FIELD_CLASS,
    )


def _for_choice(household: Household, chosen: Sequence[str]) -> object:
    """Build the menu, or the tick boxes, for whom it was."""
    options = [
        {
            "label": people_names.for_text(household, household.members_of(one)),
            "value": one,
        }
        for one in dict.fromkeys((household.everyone_id, *household.person_ids))
    ]
    return people_choice.build(FOR_ID, household, options, chosen, is_in_a_row=True)


def _money_boxes(old: Estimate | None, currency: str) -> html.Div:
    """Build the boxes for the amount and its currency."""
    typed = f"{old.amount_cents // 100:,}.{old.amount_cents % 100:02}" if old else ""
    return html.Div(
        [
            dbc.Input(
                id=AMOUNT_ID, inputMode="decimal", autocomplete="off", value=typed
            ),
            # Only a screen reader reads this label out; everybody else sees "USD".
            html.Label("Currency", htmlFor=CURRENCY_ID, className="visually-hidden"),
            dbc.Input(
                id=CURRENCY_ID,
                value=old.currency if old else currency,
                maxLength=3,
                autocomplete="off",
            ),
        ],
        className=theme.ESTIMATE_MONEY_CLASS,
    )


def _form_buttons(old: Estimate | None) -> html.Div:
    """Build Save and Cancel, and Remove for an estimate that is stored."""
    buttons = [
        dbc.Button("Save", id=SAVE_ID, color=theme.SUCCESS_COLOR),
        window_buttons.quiet_button("Cancel", CANCEL_ID),
    ]
    if old:
        button_id = {"type": REMOVE_TYPE, "estimate": old.estimate_id}
        buttons.append(_quiet("Remove", button_id))
    return html.Div(buttons, className=theme.ESTIMATE_BUTTONS_CLASS)


def _day_box(box_id: str, day: datetime.date | None, today: datetime.date) -> html.Div:
    """Build one of the two date boxes; the calendar offers no later day than today."""
    return date_box.build(box_id, day=day, last_allowed=today)


def _person_menu(household: Household, chosen: str | None) -> dbc.Select:
    """Build the menu that says who paid."""
    options = [{"label": one.name, "value": one.person_id} for one in household.people]
    return dbc.Select(id=PERSON_ID, options=options, value=chosen)


def build_form(
    household: Household,
    today: datetime.date,
    estimate: Estimate | None = None,
    person_id: str | None = None,
    currency: str = "",
) -> html.Div:
    """Build the form for one estimate.

    Args:
        household: The people.
        today: Today's date.
        estimate: The estimate to change, or None for a new one.
        person_id: Who paid, for a new one.
        currency: The currency a new one starts with.

    Returns:
        The fields and the buttons.
    """
    old = estimate
    whom = household.members_of(old.for_people) if old else household.starting_ids
    person = _person_menu(household, old.person_id if old else person_id)
    account = dbc.Input(
        id=ACCOUNT_ID,
        value=old.account_name if old else "",
        placeholder="Such as: Old bank",
        autocomplete="off",
    )
    first = _day_box(FIRST_DAY_ID, old.first_day if old else None, today)
    last = _day_box(LAST_DAY_ID, old.last_day if old else None, today)
    return html.Div(
        [
            dcc.Store(id=NUMBER_ID, data=old.estimate_id if old else None),
            _field("Person", person, PERSON_ID),
            _field("Account", account, ACCOUNT_ID),
            _field("From", first, FIRST_DAY_ID),
            _field("Until", last, LAST_DAY_ID),
            _field("Amount", _money_boxes(old, currency), AMOUNT_ID),
            _field("For", _for_choice(household, whom), FOR_ID),
            _form_buttons(old),
        ]
    )
