"""Change several rows: the line above the list, its window and its Undo.

How it fits the app: ticking rows on Transactions or Review shows "3 ticked · Change
category · Untick all" above the list. The window asks for one category, and after
saving the line says what changed and offers Undo. What can change, and how to take it
back, is decided by `finance/bulk_categories.py`; this file only builds the parts and
writes the sentences. The callbacks both pages share are in
`app/components/bulk_callbacks.py`; saving and Undo are in each page's own file.
Dash allows each ID only one meaning in the whole app, so the IDs carry the page.

A beginner's note on Undo: the *Undo note* (what each row had before) stays here in
the app's memory, under a random code. The Undo button carries only the code, so
two browser windows each take back their own change.
"""

import secrets
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import window_buttons
from finance.bulk_categories import RowCheck, RowRef, UndoNote, UndoResult
from finance.bulk_for import ForUndoNote

# The pages that have the line and the window.
TRANSACTIONS = "transactions"
REVIEW = "review"

# The parts that callbacks refer to. `part_id` makes a page's own ID from one.
BAR = "bar"
COUNT = "count"
CHANGE = "change"
UNTICK = "untick"
DONE = "done"
DONE_TEXT = "done-text"
UNDO = "undo"
WINDOW = "window"
TITLE = "title"
CHOICE = "choice"
NOTE = "note"
PROBLEM = "problem"
SAVE = "save"
CANCEL = "cancel"

CHOOSE_LABEL = "Choose a category"
NO_UNDO_MESSAGE = "This change can no longer be undone."
NOT_SAVED_MESSAGE = "Nothing was changed: the change could not be saved. Try again."
# How many changes can still be taken back; older notes are forgotten.
UNDO_NOTES_KEPT = 20


@dataclass(frozen=True)
class DeletedNote:
    """What Undo needs after deleting: the rows that were deleted together.

    Attributes:
        transaction_ids: What `deleted.delete` returned.
    """

    transaction_ids: tuple[int, ...]


# What the one Undo button can take back: a category, whom a cost is for, or deleting.
AnyNote = UndoNote | ForUndoNote | DeletedNote

# Code -> note, oldest first.
_undo_notes: OrderedDict[str, AnyNote] = OrderedDict()


def part_id(page: str, part: str) -> str:
    """Name one part of one page's line or window.

    Args:
        page: `TRANSACTIONS` or `REVIEW`.
        part: One of the part names above.

    Returns:
        The component ID, such as `review-bulk-save`.
    """
    return f"{page}-bulk-{part}"


def remember(note: AnyNote) -> str:
    """Keep a note for Undo and give the code that finds it again.

    Args:
        note: What `bulk_categories.change_category` or `bulk_for.change_for`
            returned, or a `DeletedNote`.

    Returns:
        A random code.
    """
    code = secrets.token_hex(8)
    _undo_notes[code] = note
    while len(_undo_notes) > UNDO_NOTES_KEPT:
        _undo_notes.popitem(last=False)
    return code


def find(code: str | None) -> AnyNote | None:
    """Give the note of a code.

    Args:
        code: The Undo button's code.

    Returns:
        The note, or None when it was used, forgotten, or never there.
    """
    return _undo_notes.get(code or "")


def forget(code: str | None) -> None:
    """Drop a note once it has been used, so each change is undone once.

    Args:
        code: The Undo button's code.
    """
    _undo_notes.pop(code or "", None)


def ticked_refs(selected: list[dict] | None) -> list[RowRef]:
    """Read which rows are ticked.

    Args:
        selected: The grid's `selectedRows`.

    Returns:
        `(transaction_id, split_id)` for each.
    """
    return [(row["transaction_id"], row["split_id"]) for row in selected or []]


def _rows(count: int) -> str:
    """Write "1 row" or "3 rows"."""
    return f"{count} row" if count == 1 else f"{count} rows"


def title_text(check: RowCheck) -> str:
    """Write the window's title, such as "Change 3 rows"."""
    return f"Change {_rows(len(check.can_change))}"


def left_alone_text(ticked: int, check: RowCheck) -> str:
    """Say which ticked rows will stay as they are, and why.

    Args:
        ticked: How many rows are ticked.
        check: What `bulk_categories.check_rows` found.

    Returns:
        The sentence, or "" when every ticked row can change.
    """
    reasons = [
        (check.transfers, "is a paired transfer", "are paired transfers"),
        (
            check.linked_refunds,
            "is a refund linked to its purchase",
            "are refunds linked to their purchases",
        ),
        (check.gone, "is not in the list any more", "are not in the list any more"),
    ]
    words = [
        f"{count} {one if count == 1 else many}"
        for count, one, many in reasons
        if count
    ]
    if not words:
        return ""
    staying = ticked - len(check.can_change)
    verb = "stays as it is" if staying == 1 else "stay as they are"
    noun = "ticked row" if ticked == 1 else "ticked rows"
    return f"{staying} of the {ticked} {noun} {verb}: {', '.join(words)}."


def changed_text(note: UndoNote) -> str:
    """Write the message after a change, such as "Changed 3 rows to Groceries."."""
    # Every row of such a change got the same category.
    return f"Changed {_rows(len(note.rows))} to {note.rows[0].category_after}."


def undone_text(result: UndoResult) -> str:
    """Write the message after Undo.

    Args:
        result: What `bulk_categories.undo_change` did.

    Returns:
        The sentence or two for the line above the list.
    """
    restored = _rows(result.restored)
    if not result.kept:
        verb = "is as it was" if result.restored == 1 else "are as they were"
        return f"Undone. {restored} {verb}."
    verb = "was changed again since and stays"
    if result.kept > 1:
        verb = "were changed again since and stay"
    return f"Undone for {restored}. {result.kept} {verb}."


def build_line_parts(page: str, more_buttons: Sequence[dbc.Button] = ()) -> list:
    """Build the two parts of the line above the list, both hidden at first.

    Args:
        page: The page they belong to.
        more_buttons: "Change who it is for" and "Delete", on the page that has them.
            "Untick all" beside them is as quiet as they are.

    Returns:
        The "3 ticked" part and the "Changed 3 rows ... Undo" part.
    """
    link = {"color": theme.LINK_BUTTON_COLOR, "size": "sm"}
    untick_look = link
    if more_buttons:
        untick_look = {
            "color": theme.TEXT_BUTTON_COLOR,
            "className": theme.QUIET_TEXT_BUTTON_CLASS,
        }
    ticked = html.Div(
        [
            html.Span(id=part_id(page, COUNT)),
            dbc.Button(
                "Change category",
                id=part_id(page, CHANGE),
                color=theme.SUCCESS_COLOR,
                size="sm",
            ),
            *more_buttons,
            dbc.Button("Untick all", id=part_id(page, UNTICK), **untick_look),
        ],
        id=part_id(page, BAR),
        hidden=True,
        className=theme.BULK_LINE_CLASS,
    )
    done = html.Div(
        [
            html.Span(id=part_id(page, DONE_TEXT)),
            dbc.Button("Undo", id=part_id(page, UNDO), value="", **link),
        ],
        id=part_id(page, DONE),
        hidden=True,
        className=theme.BULK_LINE_CLASS,
    )
    return [ticked, done]


def build_window(page: str) -> dbc.Modal:
    """Build the (closed) window that asks for the category.

    Args:
        page: The page it belongs to.

    Returns:
        A `dbc.Modal` the page's callbacks open and fill.
    """
    body = [
        dbc.Select(id=part_id(page, CHOICE), options=[], placeholder=CHOOSE_LABEL),
        html.P(id=part_id(page, NOTE), className="mt-3 mb-0"),
        html.Div(id=part_id(page, PROBLEM)),
    ]
    buttons = [
        dbc.Button(
            "Save", id=part_id(page, SAVE), color=theme.SUCCESS_COLOR, disabled=True
        ),
        window_buttons.quiet_button("Cancel", part_id(page, CANCEL)),
    ]
    return dbc.Modal(
        [
            dbc.ModalHeader(dbc.ModalTitle(id=part_id(page, TITLE))),
            dbc.ModalBody(body),
            dbc.ModalFooter(buttons),
        ],
        id=part_id(page, WINDOW),
        is_open=False,
    )
