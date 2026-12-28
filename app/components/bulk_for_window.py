"""The window "Who are these 6 costs for?", and all its sentences.

How it fits the app: on Transactions, ticking rows shows a line above the list with
"Change who it is for". The button opens this window. Which rows can change, and how to
take the change back, is decided by `finance/bulk_for.py`; this file only builds the
parts and writes the words. The callbacks are in `app/pages/transactions.py`.

The message afterwards and its Undo button are the ones of "Change category"
(`bulk_category_window.py`), because the line shows one message at a time.
"""

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import people_choice, people_names, window_buttons
from finance import cost_for
from finance.bulk_for import ForUndoNote, RowCheck
from finance.people import Household, can_compare_people, can_tick_people

OPEN_ID = "transactions-for-open"
WINDOW_ID = "transactions-for-window"
TITLE_ID = "transactions-for-title"
CHOICE_ID = "transactions-for-choice"
NOTE_ID = "transactions-for-note"
PROBLEM_ID = "transactions-for-problem"
SAVE_ID = "transactions-for-save"
CANCEL_ID = "transactions-for-cancel"

OPEN_LABEL = "Change who it is for"
NOT_SAVED_MESSAGE = "Nothing was changed: it could not be saved. Try again."
# Bootstrap's "do not show" class, for a household of one.
_HIDDEN_CLASS = "d-none"

# Reason -> what stays, for one row and for several.
_STAYING = {
    cost_for.TRANSFER: ("is a transfer", "are transfers"),
    cost_for.IS_INCOME: ("is income", "are income"),
    cost_for.LINKED_REFUND: (
        "is a refund that follows its purchase",
        "are refunds that follow their purchases",
    ),
    cost_for.GONE: ("is not in the list any more", "are not in the list any more"),
}


# --- Words ------------------------------------------------------------------------


def title_text(ticked: int) -> str:
    """Write the window's title, such as "Who are these 6 costs for?"."""
    return (
        "Who is this cost for?" if ticked == 1 else f"Who are these {ticked} costs for?"
    )


def staying_text(ticked: int, check: RowCheck) -> str:
    """Say which ticked rows stay as they are, and why.

    Args:
        ticked: How many rows are ticked.
        check: What `bulk_for.check_rows` found.

    Returns:
        The sentence, or "" when every ticked row can change.
    """
    if not check.staying:
        return ""
    reasons = [
        f"{count} {_STAYING[reason][0 if count == 1 else 1]}"
        for reason, count in check.staying.items()
    ]
    staying = sum(check.staying.values())
    verb = "stays as it is" if staying == 1 else "stay as they are"
    rows = "ticked row" if ticked == 1 else "ticked rows"
    return f"{staying} of the {ticked} {rows} {verb}: {', '.join(reasons)}."


def changed_text(household: Household, note: ForUndoNote) -> str:
    """Write the message after a change, such as "3 rows are for Ben now."."""
    count = len(note.rows)
    rows = "1 row is" if count == 1 else f"{count} rows are"
    whom = household.names_of(note.person_ids)
    return f"{rows} for {whom} now."


# --- The parts --------------------------------------------------------------------


def start_value(household: Household) -> str | list[str]:
    """Say what is chosen when the window opens: everybody who is there now.

    Args:
        household: The people.

    Returns:
        The id of a set for the menu, or a list of people for the tick boxes.
    """
    now_here = household.starting_ids
    if can_tick_people(household):
        return list(now_here)
    return household.set_of(now_here) or household.everyone_id


def build_open_button(household: Household) -> dbc.Button:
    """Build the button in the line for ticked rows, as quiet as "Delete" beside it.

    Args:
        household: The people. In a household of one the button is hidden: every cost
            is for that person.
    """
    look = theme.QUIET_TEXT_BUTTON_CLASS
    if not can_compare_people(household):
        look = _HIDDEN_CLASS
    return dbc.Button(
        OPEN_LABEL, id=OPEN_ID, color=theme.TEXT_BUTTON_COLOR, className=look
    )


def build_window(household: Household) -> dbc.Modal:
    """Build the (closed) window.

    Args:
        household: The people.

    Returns:
        A `dbc.Modal` that the page's callbacks open and fill.
    """
    options = [
        {
            "label": people_names.for_text(household, household.members[one]),
            "value": one,
        }
        for one in dict.fromkeys((household.everyone_id, *household.person_ids))
    ]
    choice = people_choice.build(
        CHOICE_ID, household, options, household.starting_ids, is_in_a_row=True
    )
    save = dbc.Button("Save", id=SAVE_ID, color=theme.SUCCESS_COLOR, disabled=True)
    return dbc.Modal(
        [
            dbc.ModalHeader(dbc.ModalTitle(id=TITLE_ID)),
            dbc.ModalBody(
                [
                    html.Div(choice, className=theme.PEOPLE_ROW_CLASS),
                    html.P(id=NOTE_ID, className="mb-0"),
                    html.Div(id=PROBLEM_ID),
                ]
            ),
            dbc.ModalFooter([save, window_buttons.quiet_button("Cancel", CANCEL_ID)]),
        ],
        id=WINDOW_ID,
        is_open=False,
        # No fading, for the reason in `delete_window.build_window`: an Escape in the
        # moment the window opens would leave an invisible window over the page.
        fade=False,
    )
