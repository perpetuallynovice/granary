"""The window that asks before a transaction is deleted, and all its sentences.

How it fits the app: "Delete" in an opened row, or beside "Change category" for ticked
rows, opens this window on the Transactions page. It names the row, everything that goes
along, and everything that changes elsewhere. `finance/deleted.py` works all of that out
(a `DeletePlan`); this file only turns it into words. The callbacks are in
`app/pages/transactions.py`.

A sentence stands here only when it applies, so an ordinary row shows two lines.

A beginner's note on Undo: the message afterwards uses the line and the Undo button of
"Change category" (`bulk_category_window.py`). That file keeps a `DeletedNote` in the
app's memory and gives the button only its code.
"""

import datetime
from collections.abc import Iterable, Sequence

import dash_bootstrap_components as dbc
from dash import html

from app import theme
from app.components import window_buttons
from app.components.messages import count_text, date_text
from finance.deleted import DeletePlan, DeleteRow, RestingRefund
from finance.money import format_money_sign

# The `value` a click on "Delete" in an opened row sends (`transactions_list.js`).
DELETE_LINE = "delete"

WINDOW_ID = "transactions-delete-window"
TITLE_ID = "transactions-delete-title"
CONTENT_ID = "transactions-delete-content"
PROBLEM_ID = "transactions-delete-problem"
DELETE_ID = "transactions-delete-confirm"
CANCEL_ID = "transactions-delete-cancel"
# "Delete" in the line for ticked rows.
DELETE_TICKED_ID = "transactions-delete-ticked"

ONE_TITLE = "Delete this transaction?"
NOT_DELETED_MESSAGE = "Nothing was deleted: it could not be saved. Try again."

# What the "Delete" button remembers: the rows asked for, and a code for what it said.
_PART_SEPARATOR = "|"
_ID_SEPARATOR = ","


def write_question(plan: DeletePlan) -> str:
    """Write what a window asked about, for its "Delete" button to carry.

    Args:
        plan: What the window shows.

    Returns:
        The rows asked for and the plan's fingerprint, such as `4,9|0f3a...`.
    """
    asked = _ID_SEPARATOR.join(str(row.transaction_id) for row in plan.ticked)
    return f"{asked}{_PART_SEPARATOR}{plan.fingerprint}"


def read_question(value: str) -> tuple[list[int], str]:
    """Read back what `write_question` wrote.

    Args:
        value: The button's value.

    Returns:
        The rows asked for, and the fingerprint of what the window said.
    """
    asked, fingerprint = value.split(_PART_SEPARATOR)
    return [int(one) for one in asked.split(_ID_SEPARATOR)], fingerprint


# --- wording ------------------------------------------------------------------


def _day(iso_text: str, today: datetime.date) -> str:
    """Write a stored date as "Mar 3", with its year when that is another one."""
    return date_text(datetime.date.fromisoformat(iso_text), today)


def _month(iso_text: str, today: datetime.date) -> str:
    """Write the month of a stored date, such as "April"."""
    day = datetime.date.fromisoformat(iso_text)
    return f"{day:%B}" if day.year == today.year else f"{day:%B} {day.year}"


def _join(names: Sequence[str]) -> str:
    """Write a list of names, such as "A, B and C"."""
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _sums(amounts: Iterable[tuple[int, str]]) -> str:
    """Add amounts up, each currency by itself, such as "$300.00 and €50.00"."""
    totals: dict[str, int] = {}
    for cents, currency in amounts:
        totals[currency] = totals.get(currency, 0) + cents
    return _join([format_money_sign(cents, code) for code, cents in totals.items()])


def title_text(plan: DeletePlan) -> str:
    """Write the window's title.

    Args:
        plan: What would be deleted.

    Returns:
        "Delete this transaction?", or "Delete 5 transactions?" when several were
        asked for. The number counts everything that goes along.
    """
    if len(plan.ticked) == 1:
        return ONE_TITLE
    return f"Delete {len(plan.rows)} transactions?"


def _row_line(row: DeleteRow, today: datetime.date) -> html.P:
    """Name the row: date, text and amount."""
    amount = html.Strong(format_money_sign(row.amount_cents, row.currency))
    return html.P([f"{_day(row.txn_date, today)} · {row.description} · ", amount])


def _refund_sentence(refund: RestingRefund, today: datetime.date) -> str:
    """Say what becomes of a refund whose purchase is deleted."""
    amount = format_money_sign(refund.amount_cents, refund.currency)
    return (
        f"Its refund of {amount} ({_day(refund.txn_date, today)}) stays, and counts by"
        f" itself in {_month(refund.txn_date, today)}."
    )


def _receipt_sentences(plan: DeletePlan, is_one: bool) -> list[str]:
    """Say that a broken-up receipt goes as a whole."""
    if not plan.receipts:
        return []
    if len(plan.receipts) > 1:
        count = len(plan.receipts)
        return [f"{count} receipts are broken up. All their pieces are deleted."]
    subject = "This receipt" if is_one else "1 receipt"
    count = plan.receipts[0].piece_count
    pieces = "Both pieces" if count == 2 else f"All {count} pieces"
    return [f"{subject} is broken up. {pieces} are deleted."]


def _purchase_sentences(plan: DeletePlan, today: datetime.date) -> list[str]:
    """Say what becomes of the purchases of a deleted refund."""
    sentences = []
    for counts_in_full, end in (
        (True, "in full again"),
        (False, "without this refund"),
    ):
        found = [
            one for one in plan.purchases_left if one.counts_in_full == counts_in_full
        ]
        if not found:
            continue
        days = _join([_day(one.txn_date, today) for one in found])
        words = (
            f"The purchase it belongs to ({days}) counts"
            if len(found) == 1
            else f"The purchases it belongs to ({days}) count"
        )
        sentences.append(f"{words} {end}.")
    return sentences


def _sentences_for_one(plan: DeletePlan, today: datetime.date) -> list[str]:
    """Write what goes along with one row, and what its refunds and transfer do."""
    sentences = []
    for half in plan.other_halves:
        day = _day(half.txn_date, today)
        sentences.append(
            f"This is half of a transfer. The other half ({day}, {half.account_name})"
            " is deleted too."
        )
    for sent in plan.sent_between_people:
        amount = format_money_sign(sent.amount_cents, sent.currency)
        sentences.append(f"Who paid no longer counts this {amount} as sent.")
    sentences += [_refund_sentence(one, today) for one in plan.resting_refunds]
    sentences += _purchase_sentences(plan, today)
    return sentences


def _sentences_for_several(plan: DeletePlan) -> list[str]:
    """Write the same for several rows, with numbers instead of names."""
    sentences = []
    halves = len(plan.other_halves)
    if halves:
        transfers = count_text(halves, "transfer", "transfers")
        half = "half" if halves == 1 else "halves"
        sentences.append(
            f"The {len(plan.ticked)} you ticked and the other {half} of {transfers}."
        )
    if plan.sent_between_people:
        sums = _sums(
            (one.amount_cents, one.currency) for one in plan.sent_between_people
        )
        sentences.append(f"Who paid no longer counts {sums} as sent.")
    refunds = len(plan.resting_refunds)
    if refunds == 1:
        sentences.append("1 refund stays, and counts by itself.")
    elif refunds:
        sentences.append(f"{refunds} refunds stay, and count by themselves.")
    in_full = sum(one.counts_in_full for one in plan.purchases_left)
    if in_full == 1:
        sentences.append("1 purchase counts in full again.")
    elif in_full:
        sentences.append(f"{in_full} purchases count in full again.")
    in_part = len(plan.purchases_left) - in_full
    if in_part == 1:
        sentences.append("1 purchase counts with fewer refunds.")
    elif in_part:
        sentences.append(f"{in_part} purchases count with fewer refunds.")
    return sentences


def _linked_sentences(plan: DeletePlan, is_one: bool) -> list[str]:
    """Say that items and flights stay."""
    sentences = []
    # Money that came in for an item is no cost.
    is_cost = all(row.amount_cents < 0 for row in plan.ticked)
    without = "without this cost" if is_cost else "without this amount"
    if not is_one:
        without = "without these amounts"
    for noun, names in (("item", plan.items), ("flight", plan.flights)):
        if not names:
            continue
        if is_one:
            words = f"The {noun if len(names) == 1 else noun + 's'} {_join(names)}"
        else:
            words = count_text(len(names), noun, noun + "s")
        verb = "stays" if len(names) == 1 else "stay"
        sentences.append(f"{words} {verb}, {without}.")
    return sentences


def sentences(plan: DeletePlan, today: datetime.date) -> list[str]:
    """Write every sentence that applies, the most important first.

    Args:
        plan: What would be deleted.
        today: Today's date, to decide whether a date needs its year.

    Returns:
        The sentences, without the row's own line and the last one.
    """
    is_one = len(plan.ticked) == 1
    found = _sentences_for_one(plan, today) if is_one else _sentences_for_several(plan)
    found += _receipt_sentences(plan, is_one)
    found += _linked_sentences(plan, is_one)
    if plan.worked_out_balances:
        them = "it" if len(plan.rows) == 1 else "them"
        accounts = _join(plan.worked_out_balances)
        found.append(f"Past balances of {accounts} are worked out without {them}.")
    if plan.balances_from_typed_rows:
        accounts = _join(plan.balances_from_typed_rows)
        found.append(
            f"No bank row is left in {accounts}, so its past balances then come from"
            " the rows typed by hand."
        )
    return found


def build_content(plan: DeletePlan, today: datetime.date) -> list:
    """Build the inside of the window.

    Args:
        plan: What would be deleted.
        today: Today's date.

    Returns:
        A paragraph each: the row (for one), the sentences, and that it can be restored.
    """
    paragraphs = []
    if len(plan.ticked) == 1:
        paragraphs.append(_row_line(plan.ticked[0], today))
    paragraphs += [html.P(one) for one in sentences(plan, today)]
    them = "it" if len(plan.rows) == 1 else "them"
    last = f"You can restore {them} at any time."
    return [*paragraphs, html.P(last, className=theme.MUTED_TEXT_CLASS)]


def deleted_text(count: int) -> str:
    """Write the message after deleting.

    Args:
        count: How many transactions were deleted, with the other halves.

    Returns:
        "Deleted." or "5 transactions deleted.".
    """
    return "Deleted." if count == 1 else f"{count} transactions deleted."


def restored_text(count: int, back_already: int = 0) -> str:
    """Write the message after Undo.

    Args:
        count: How many transactions came back.
        back_already: How many had been restored elsewhere before.

    Returns:
        A sentence or two for the line above the list.
    """
    text = f"Undone. {count} transactions are back."
    if count == 1:
        text = "Undone. The transaction is back."
    if back_already:
        verb = "was" if back_already == 1 else "were"
        text += f" {back_already} {verb} restored before."
    return text


# --- building -----------------------------------------------------------------


def build_ticked_button() -> dbc.Button:
    """Build "Delete" for the line that shows how many rows are ticked."""
    return dbc.Button(
        "Delete",
        id=DELETE_TICKED_ID,
        color=theme.TEXT_BUTTON_COLOR,
        className=theme.QUIET_TEXT_BUTTON_CLASS,
    )


def build_window() -> dbc.Modal:
    """Build the (closed) window.

    Returns:
        A `dbc.Modal`. "Delete" is as quiet as "Cancel": a green button would invite.
    """
    # Only Dash's own button can take the focus when it appears, so that Enter cancels.
    cancel = html.Button(
        "Cancel",
        id=CANCEL_ID,
        type="button",
        autoFocus=True,
        className=theme.button_class(f"outline-{theme.SECONDARY_BUTTON_COLOR}"),
    )
    return dbc.Modal(
        [
            dbc.ModalHeader(dbc.ModalTitle(id=TITLE_ID), close_button=False),
            dbc.ModalBody([html.Div(id=CONTENT_ID), html.Div(id=PROBLEM_ID)]),
            dbc.ModalFooter(
                [window_buttons.quiet_button("Delete", DELETE_ID, value=""), cancel],
                className=theme.WINDOW_BUTTONS_CLASS,
            ),
        ],
        id=WINDOW_ID,
        class_name=theme.DELETE_WINDOW_CLASS,
        is_open=False,
        # No fading in and out. With it, an Escape in the very moment the window opens
        # leaves an invisible window over the page, and then nothing can be clicked.
        fade=False,
    )
