"""The "Past balances" half of an opened account on the Accounts page.

It has three parts, all for the one opened account:

1. **The months**: what the account held at the end of each month, newest first.
   The newest few are shown; "Show all months" unfolds the rest. Estimates and
   unproven signs are named; hovering over a line says how it was found.
2. **Add a past value** (folded): a date and an amount, typed from an old
   screenshot or bank statement, or several pasted at once.
   `finance/past_values.py` checks and stores them. Under it stands the message,
   with a Replace button when a day already has another amount.
3. **Values you typed**: this account's typed values, each with a Remove button.
   The newest few are shown, the rest folded like the months.

This file only lays the pieces out and writes text. The page's callbacks
(`app/pages/data_accounts.py`) call `finance/` for the data.

A *pattern-matching ID* (`{"type": REMOVE_TYPE, "value": 3}`) lets one callback
listen to every Remove button at once, however many there are.
"""

import datetime

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import date_box, window_buttons
from finance import balance_history, money, typed_dates
from finance.past_values import DayTakenError, PastValue, SaveResult
from finance.sync import snapshots

DATE_ID = "history-date"
AMOUNT_ID = "history-amount"
SAVE_ID = "history-save"
MESSAGE_ID = "history-message"
LIST_ID = "history-list"
TABLE_ID = "history-table"
REMOVE_TYPE = "history-remove"
PASTE_ID = "history-paste"
SAVE_PASTED_ID = "history-save-pasted"
REPLACE_TYPE = "history-replace"
# Which form a Replace button belongs to.
ONE_VALUE = "one"
PASTED_VALUES = "pasted"

date_box.connect(DATE_ID)

SAVED_MESSAGE = "Saved {amount} for {day}."
ALREADY_SAVED_MESSAGE = "{amount} for {day} was already saved."
# Two lines, so that neither amount is cut from its currency.
TAKEN_TEXT = "{day} already has {old}."
REPLACE_QUESTION = "Replace it with {new}?"
NOTHING_SAVED_TEXT = "Nothing has been saved yet."
PASTE_HINT = "One date and amount on each line, such as 2025-11-30 24,692.89"
REMOVED_MESSAGE = "Removed."
ALREADY_REMOVED_MESSAGE = "That value was already removed."
INTRO_TEXT = (
    "Type what an account was worth at the end of a past day, from an old"
    " screenshot or bank statement. It is stored in this app only. Days worked out"
    " from a typed value are marked as estimates. For a credit card, type a"
    " balance owed with a minus sign, such as -1,234.56."
)
NO_VALUES_TEXT = "No values typed yet."
SAVED_BALANCE_USED_TEXT = "A saved balance is used for this day."
NO_HISTORY_TEXT = (
    "No balance history for this account yet. It needs a balance saved by a sync"
    " or a value typed here."
)
ESTIMATE_TEXT = "Estimate"

# How many months are shown before "Show all months".
MONTHS_SHOWN_FIRST = 4


def _day_text(day: datetime.date) -> str:
    """Write a day the way the Accounts page writes dates ("30 Jun 2025")."""
    return day.strftime("%d %b %Y")


def chosen_account(value: str | None) -> int | None:
    """Turn the hidden account box into an account id.

    Args:
        value: The box's value (text), or None.

    Returns:
        The id, or None when there is no account.
    """
    return int(value) if value else None


def _remove_button(value: PastValue) -> dbc.Button:
    """Build one value's Remove button.

    Args:
        value: The typed value.

    Returns:
        A small button whose ID carries the value's id.
    """
    button_id = {"type": REMOVE_TYPE, "value": value.past_value_id}
    return window_buttons.quiet_button("Remove", button_id, size="sm")


def _value_row(value: PastValue) -> html.Div:
    """Build one typed value's line: day, note, amount, Remove."""
    note = SAVED_BALANCE_USED_TEXT if value.saved_balance_used else ""
    cells = [
        html.Span(_day_text(value.value_date)),
        html.Span(note, className=theme.ACCOUNT_MARK_CLASS),
        html.Span(
            money.format_money(value.value_cents, value.currency),
            className=theme.ACCOUNT_AMOUNT_CLASS,
        ),
        _remove_button(value),
    ]
    return html.Div(cells, className=theme.MONTH_ROW_CLASS)


def _folded(rows: list, summary: str) -> list:
    """Show the first few rows and fold the rest under `summary`."""
    pieces = rows[:MONTHS_SHOWN_FIRST]
    if len(rows) > MONTHS_SHOWN_FIRST:
        # `html.Details` is the browser's own fold: no callback is needed.
        older = [html.Summary(summary), *rows[MONTHS_SHOWN_FIRST:]]
        pieces.append(html.Details(older, className=theme.MORE_MONTHS_CLASS))
    return pieces


def build_values_list(values: list[PastValue]) -> html.P | html.Div:
    """Build the list of one account's typed values.

    Args:
        values: That account's values, newest first.

    Returns:
        A line with a Remove button per value, or a short sentence when there
        are none.
    """
    if not values:
        return html.P(NO_VALUES_TEXT, className=theme.MUTED_TEXT_CLASS)

    rows = [_value_row(value) for value in values]
    return html.Div(
        [html.H4("Values you typed"), *_folded(rows, "Show all typed values")]
    )


def _month_row(balance: balance_history.DailyBalance) -> html.Div:
    """Build one month's line: month, labels, amount.

    Args:
        balance: The balance at the end of that month.

    Returns:
        The line; hovering over it says how and for which day it was found.
    """
    labels = [ESTIMATE_TEXT if balance.is_estimate else ""]
    labels.append(snapshots.balance_mark(balance.signs_proven))
    cells = [
        html.Span(balance.day.strftime("%b %Y")),
        html.Span(
            " · ".join(label for label in labels if label),
            className=theme.ACCOUNT_MARK_CLASS,
        ),
        html.Span(
            money.format_money(balance.balance_cents, balance.currency),
            className=theme.ACCOUNT_AMOUNT_CLASS,
        ),
    ]
    how = f"{balance_history.HOW_TEXT[balance.how]}, {_day_text(balance.day)}"
    return html.Div(cells, title=how, className=theme.MONTH_ROW_CLASS)


def build_months(balances: list[balance_history.DailyBalance]) -> html.P | html.Div:
    """Build the month-end balances of the opened account.

    Args:
        balances: From `queries.get_month_end_balances` (newest first).

    Returns:
        The newest months, the rest folded under "Show all months", or a
        sentence when the account has no history.
    """
    if not balances:
        return html.P(NO_HISTORY_TEXT, className=theme.MUTED_TEXT_CLASS)

    rows = [_month_row(balance) for balance in balances]
    return html.Div(_folded(rows, "Show all months"))


def _paste_fold() -> html.Details:
    """Build the folded box for pasting several values."""
    return html.Details(
        [
            html.Summary("Paste several"),
            html.P(PASTE_HINT, className=theme.MUTED_TEXT_CLASS),
            dbc.Textarea(id=PASTE_ID, rows=5),
            dbc.Button("Save all", id=SAVE_PASTED_ID, className="mt-2"),
        ],
        className=theme.MORE_MONTHS_CLASS,
    )


def _add_form(today: datetime.date) -> html.Details:
    """Build the folded "Add a past value" form.

    Args:
        today: The last day the calendar offers.

    Returns:
        The fold holding the explanation, the date, the amount, Save, and the box
        for pasting several.
    """
    return html.Details(
        [
            html.Summary("Add a past value", className=theme.BUTTON_SUMMARY_CLASS),
            html.P(INTRO_TEXT, className=theme.MUTED_TEXT_CLASS),
            dbc.Label("Date"),
            date_box.build(DATE_ID, last_allowed=today),
            dbc.Label("Amount in its currency", className="mt-2"),
            dbc.Input(id=AMOUNT_ID, placeholder="for example 12,345.67"),
            dbc.Button("Save value", id=SAVE_ID, className="mt-2"),
            _paste_fold(),
        ],
        className=theme.ADD_FOLD_CLASS,
    )


def saved_message(result: SaveResult) -> dbc.Alert:
    """Say what was saved, one line per value, naming the day and the amount.

    Args:
        result: From `past_values`.

    Returns:
        A success box.
    """
    lines = []
    for text, entries in (
        (SAVED_MESSAGE, result.saved),
        (ALREADY_SAVED_MESSAGE, result.already),
    ):
        for entry in entries:
            amount = money.format_money(entry.value_cents, result.currency)
            day = typed_dates.day_text(entry.value_date)
            lines.append(html.Div(text.format(amount=amount, day=day)))
    return dbc.Alert(lines, color=theme.SUCCESS_COLOR, dismissable=True)


def replace_offer(taken: DayTakenError, form: str) -> dbc.Alert:
    """Ask before replacing: the old and new amounts, and a Replace button.

    Args:
        taken: What `past_values` raised.
        form: `ONE_VALUE` or `PASTED_VALUES`, so Replace saves the same form again.

    Returns:
        A warning box. The button's id carries the confirmation, so it replaces
        only what this box says.
    """
    lines = []
    for one in taken.replacements:
        day = typed_dates.day_text(one.value_date)
        old = money.format_money(one.old_cents, taken.currency)
        new = money.format_money(one.new_cents, taken.currency)
        lines.append(html.Div(TAKEN_TEXT.format(day=day, old=old)))
        lines.append(html.Div(REPLACE_QUESTION.format(new=new)))
    button_id = {"type": REPLACE_TYPE, "form": form, "seen": taken.confirmation}
    button = window_buttons.quiet_button(
        "Replace", button_id, size="sm", className="mt-2"
    )
    return dbc.Alert(
        [*lines, html.Div(NOTHING_SAVED_TEXT), button], color=theme.WARNING_COLOR
    )


def build_section(
    values: list[PastValue],
    month_ends: list[balance_history.DailyBalance],
    today: datetime.date,
) -> html.Div:
    """Build the whole "Past balances" half of an opened account.

    Args:
        values: This account's typed values, newest first.
        month_ends: Its month-end balances, newest first.
        today: Today's date: the date picker offers nothing later.

    Returns:
        The heading with the form, a message area, the months and the typed values.
    """
    return html.Div(
        [
            html.Div(
                [html.H3("Past balances"), _add_form(today)],
                className=theme.PANEL_HEADING_CLASS,
            ),
            # The message stands under the form's buttons, not below the months.
            html.Div(id=MESSAGE_ID, className="mt-2"),
            html.Div(build_months(month_ends), id=TABLE_ID),
            html.Div(build_values_list(values), id=LIST_ID),
        ]
    )
