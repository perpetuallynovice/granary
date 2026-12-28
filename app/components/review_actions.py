"""What the buttons of the Review page do, for the list and for the cards.

How it fits the app: a callback reads what was pressed, calls one function here, and
shows the `Outcome`. The functions here call `finance/`, remember how to take the choice
back (`review_session.py`), and write the sentence for the screen. So both looks of the
page save, undo and report in exactly the same way.
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, replace

from app.components import review_session
from app.components.bulk_category_window import (
    NO_UNDO_MESSAGE,
    NOT_SAVED_MESSAGE,
    changed_text,
    undone_text,
)
from app.components.messages import count_text
from app.components.refund_window import read_link_value
from app.components.review_session import UndoStep
from app.components.transactions_grid import row_from_key
from finance import (
    bulk_categories,
    extra_categories,
    records,
    refund_links,
    review_choices,
    same_shop,
)
from finance.bulk_categories import BulkCategoryError, RowChoice
from finance.refund_guards import RowRef
from finance.same_shop import SameShopOffer

UNDONE_MESSAGE = "Undone."
LINKED_MESSAGE = "Linked to its purchase."
STAYS_BROKEN_UP_MESSAGE = (
    "The link is gone. The refund stays broken up, because one of its parts was"
    " changed since."
)
NO_PURCHASE_MESSAGE = "No purchase: not asked again."


@dataclass(frozen=True)
class Outcome:
    """What a button did.

    Attributes:
        text: The sentence to show; "" for nothing.
        undo_code: What the Undo button carries, or None when there is nothing to undo.
        is_refused: True when nothing was stored, so the text is an error.
        is_unchanged: True when nothing was stored because it was decided (or said)
            elsewhere already. A window closes then, and the choice before keeps its
            Undo.
        row_key: The row to show again after an Undo in Review Mode.
        offer: The shop's other rows that could be filed the same way, or None.
        filed_key: The row that led to the offer.
        last: After a refusal in Review Mode, the choice before it, whose Undo stays.
    """

    text: str
    undo_code: str | None = None
    is_refused: bool = False
    is_unchanged: bool = False
    row_key: str | None = None
    offer: SameShopOffer | None = None
    filed_key: str | None = None
    last: Outcome | None = None


def for_the_page(outcome: Outcome) -> Outcome:
    """Prepare an outcome for drawing the page again.

    Args:
        outcome: What a button did.

    Returns:
        The same; one that stored nothing is shown like a refusal, in a box of its own,
        so that the sentence and the Undo of the choice before it stay.
    """
    return replace(outcome, is_refused=True) if outcome.is_unchanged else outcome


def meanwhile_text(count: int) -> str:
    """Say how many rows were decided elsewhere in the meantime.

    Args:
        count: How many.

    Returns:
        The sentence, or "" for none.
    """
    if count == 0:
        return ""
    verb = "was" if count == 1 else "were"
    stay = "stays" if count == 1 else "stay"
    return f"{count} {verb} decided meanwhile and {stay}."


def _join(*sentences: str) -> str:
    """Put the sentences that are not empty after each other."""
    return " ".join(sentence for sentence in sentences if sentence)


def accept_ticked(connection: sqlite3.Connection, ticked: Sequence[dict]) -> Outcome:
    """Press "Accept ticked suggestions".

    Args:
        connection: The callback's own connection.
        ticked: The ticked rows of the grid. Each carries the suggestion that was on
            the screen, and exactly that one is stored.

    Returns:
        What to show.
    """
    shown = [
        RowChoice((row["transaction_id"], row["split_id"]), row["suggested_category"])
        for row in ticked
        if row.get("suggested_category")
    ]
    without = len(ticked) - len(shown)
    staying = ""
    if without:
        verb = "row has" if without == 1 else "rows have"
        stay = "stays" if without == 1 else "stay"
        staying = f"{without} ticked {verb} no suggestion and {stay}."
    try:
        result = review_choices.accept(connection, shown)
    except BulkCategoryError as error:
        return Outcome(str(error), is_refused=True)
    except sqlite3.Error:
        return Outcome(NOT_SAVED_MESSAGE, is_refused=True)
    saved = ""
    if result.saved:
        saved = f"Accepted {count_text(result.saved, 'suggestion', 'suggestions')}."
    return Outcome(
        _join(saved, staying, meanwhile_text(result.decided_meanwhile)),
        _remember_note(result.note),
        is_unchanged=result.note is None,
    )


def choose(
    connection: sqlite3.Connection,
    row: RowRef,
    description: str,
    category: str | None,
    extras: Sequence[str] | None = None,
) -> Outcome:
    """Store the category chosen for one row.

    Args:
        connection: The callback's own connection.
        row: The row or piece.
        description: The bank's text, for the sentence.
        category: The chosen category.
        extras: The extra categories, or None to leave them alone.

    Returns:
        What to show.
    """
    row_key = records.format_row_id(*row)
    if extras is not None and not category:
        # The Categories window was saved with an empty main box.
        text = extra_categories.CHOOSE_MAIN_MESSAGE
        return Outcome(text, is_refused=True, row_key=row_key)
    try:
        result = review_choices.choose(connection, row, category, extras)
    except BulkCategoryError as error:
        return Outcome(str(error), is_refused=True, row_key=row_key)
    except sqlite3.Error:
        return Outcome(NOT_SAVED_MESSAGE, is_refused=True, row_key=row_key)
    if result.note is None:
        return Outcome(meanwhile_text(result.decided_meanwhile), is_unchanged=True)
    saved_as = result.note.rows[0].category_after
    return Outcome(
        f"{description} saved as {saved_as}.", _remember_note(result.note, row_key)
    )


def with_offer(
    connection: sqlite3.Connection, tab: str | None, row: RowRef, outcome: Outcome
) -> Outcome:
    """Add the question "File the other 4 the same way?" when it applies.

    Args:
        connection: The callback's own connection.
        tab: This browser tab's code, which knows where "Not now" was said.
        row: The row that was just decided.
        outcome: What deciding it did.

    Returns:
        The same outcome, with the offer. Nothing is filed by asking.
    """
    # Without an Undo code nothing was stored, so there is nothing to go on from.
    if outcome.undo_code is None:
        return outcome
    not_now = review_session.not_now_shops(tab)
    offer = same_shop.find_offer(connection, row, not_now)
    return replace(outcome, offer=offer, filed_key=records.format_row_id(*row))


def file_the_rest(
    connection: sqlite3.Connection, rows: Sequence[RowRef], category: str
) -> Outcome:
    """Press "File 4 rows" in the window that listed them.

    Args:
        connection: The callback's own connection.
        rows: The listed rows that are ticked.
        category: The category in the window's title.

    Returns:
        What to show. One Undo takes all of them back.
    """
    try:
        result = review_choices.accept(
            connection, [RowChoice(row, category) for row in rows]
        )
    except BulkCategoryError as error:
        return Outcome(str(error), is_refused=True)
    except sqlite3.Error:
        return Outcome(NOT_SAVED_MESSAGE, is_refused=True)
    filed = ""
    if result.saved:
        filed = f"Filed {count_text(result.saved, 'row', 'rows')} as {category}."
    return Outcome(
        _join(filed, meanwhile_text(result.decided_meanwhile)),
        _remember_note(result.note),
        is_unchanged=result.note is None,
    )


def stop_offering(connection: sqlite3.Connection, shop_key: str) -> Outcome:
    """Press "Don't ask again" for a shop.

    Args:
        connection: The callback's own connection.
        shop_key: The shop.

    Returns:
        What to show.
    """
    try:
        is_new = same_shop.stop_offering(connection, shop_key)
    except sqlite3.Error:
        return Outcome(NOT_SAVED_MESSAGE, is_refused=True)
    if not is_new:
        # Another tab said it. Taking it back is not this press's to offer.
        return Outcome(f"Not asking for {shop_key} again.", is_unchanged=True)
    step = UndoStep(review_session.SHOP_STOPPED, shop_key=shop_key)
    return Outcome(f"Not asking for {shop_key} again.", review_session.remember(step))


def change_ticked(
    connection: sqlite3.Connection, rows: Sequence[RowRef], category: str | None
) -> Outcome:
    """Give all ticked rows one category ("Change category").

    Args:
        connection: The callback's own connection.
        rows: The ticked rows.
        category: The chosen category.

    Returns:
        What to show. Rows that were decided meanwhile are left alone and counted.
    """
    try:
        result = review_choices.accept(
            connection, [RowChoice(row, category or "") for row in rows]
        )
    except BulkCategoryError as error:
        return Outcome(str(error), is_refused=True)
    except sqlite3.Error:
        return Outcome(NOT_SAVED_MESSAGE, is_refused=True)
    changed = "" if result.note is None else changed_text(result.note)
    return Outcome(
        _join(changed, meanwhile_text(result.decided_meanwhile)),
        _remember_note(result.note),
        is_unchanged=result.note is None,
    )


def follow_rule_again(
    connection: sqlite3.Connection, row: RowRef, description: str
) -> Outcome:
    """Press "Use the rule's again" in the Categories window.

    Args:
        connection: The callback's own connection.
        row: The row or piece.
        description: The bank's text, for the sentence.

    Returns:
        What to show. The row still waits: only its extra categories changed.
    """
    row_key = records.format_row_id(*row)
    try:
        result = review_choices.follow_rule_again(connection, row)
    except BulkCategoryError as error:
        return Outcome(str(error), is_refused=True, row_key=row_key)
    except sqlite3.Error:
        return Outcome(NOT_SAVED_MESSAGE, is_refused=True, row_key=row_key)
    if result.note is None:
        return Outcome(meanwhile_text(result.decided_meanwhile), is_unchanged=True)
    return Outcome(
        f"{description} has its rule's extra categories again.",
        _remember_note(result.note, row_key),
        row_key=row_key,
    )


def delay(tab: str | None, row_key: str, description: str) -> Outcome:
    """Press Delay: the row goes to the end, in this browser tab only.

    Args:
        tab: This browser tab's code.
        row_key: The row, such as `7` or `9-3`.
        description: The bank's text, for the sentence.

    Returns:
        What to show. Nothing is written to the database.
    """
    earlier = review_session.delay(tab, row_key)
    step = UndoStep(review_session.DELAY, row_key=row_key, earlier_position=earlier)
    return Outcome(f"{description} delayed.", review_session.remember(step))


def link_refund(
    connection: sqlite3.Connection, row_key: str, shown_link: str, currency: str
) -> Outcome:
    """Press Link in the refund window. This is the only way to link from Review.

    Args:
        connection: The callback's own connection.
        row_key: The refund.
        shown_link: What the Link button carries: the purchase on the screen, and a
            code for the changes that were shown (`refund_window.link_value`).
        currency: The currency they were shown in.

    Returns:
        What to show. Refused when something changed since the window showed it.
    """
    purchase_key, fingerprint = read_link_value(shown_link)
    refund, purchase = row_from_key(row_key), row_from_key(purchase_key)
    try:
        link_id = refund_links.link_as_shown(
            connection, refund, purchase, fingerprint, currency
        )
    except refund_links.RefundLinkError as error:
        return Outcome(str(error), is_refused=True, row_key=row_key)
    except sqlite3.Error:
        return Outcome(NOT_SAVED_MESSAGE, is_refused=True, row_key=row_key)
    link = refund_links.read_link(connection, link_id)
    step = UndoStep(review_session.LINK, row_key=row_key, link_id=link_id, link=link)
    return Outcome(LINKED_MESSAGE, review_session.remember(step))


def say_no_purchase(connection: sqlite3.Connection, row_key: str) -> Outcome:
    """Press "No purchase": this money in is never asked about again.

    Args:
        connection: The callback's own connection.
        row_key: The money in.

    Returns:
        What to show.
    """
    row = row_from_key(row_key)
    try:
        is_new = refund_links.mark_no_purchase(connection, row)
    except refund_links.RefundLinkError as error:
        return Outcome(str(error), is_refused=True, row_key=row_key)
    except sqlite3.Error:
        return Outcome(NOT_SAVED_MESSAGE, is_refused=True, row_key=row_key)
    if not is_new:
        return Outcome(NO_PURCHASE_MESSAGE, is_unchanged=True)
    step = UndoStep(review_session.NO_PURCHASE, row_key=row_key, row=row)
    return Outcome(NO_PURCHASE_MESSAGE, review_session.remember(step))


def _remember_note(
    note: bulk_categories.UndoNote | None, row_key: str | None = None
) -> str | None:
    """Keep what is needed to take a change of categories back.

    Args:
        note: The note from `finance/`, or None when nothing changed.
        row_key: The row whose card comes back.

    Returns:
        The code for the Undo button, or None.
    """
    if note is None:
        return None
    step = UndoStep(review_session.CATEGORIES, row_key=row_key, note=note)
    return review_session.remember(step)


def undo(connection: sqlite3.Connection, tab: str | None, code: str | None) -> Outcome:
    """Press Undo: take one choice back.

    Args:
        connection: The callback's own connection.
        tab: This browser tab's code.
        code: What the Undo button carries.

    Returns:
        What to show. When the database could not be written the code stays usable.
    """
    step = review_session.take(code)
    if step is None:
        return Outcome(NO_UNDO_MESSAGE, is_refused=True)
    try:
        text = _take_back(connection, tab, step)
    except ValueError as error:
        # Every refusal in `finance` is written for the screen.
        return Outcome(str(error), is_refused=True, row_key=step.row_key)
    except sqlite3.Error:
        review_session.put_back(code, step)
        return Outcome(NOT_SAVED_MESSAGE, code, is_refused=True, row_key=step.row_key)
    return Outcome(text, row_key=step.row_key)


def _take_back(connection: sqlite3.Connection, tab: str | None, step: UndoStep) -> str:
    """Do the opposite of one choice.

    Args:
        connection: The callback's own connection.
        tab: This browser tab's code.
        step: What to take back.

    Returns:
        The sentence to show.
    """
    if step.kind == review_session.DELAY:
        review_session.undo_delay(tab, step.row_key, step.earlier_position)
        return UNDONE_MESSAGE
    if step.kind == review_session.LINK:
        is_whole = refund_links.unlink(connection, step.link_id, step.link)
        return UNDONE_MESSAGE if is_whole else STAYS_BROKEN_UP_MESSAGE
    if step.kind == review_session.SHOP_STOPPED:
        same_shop.offer_again(connection, [step.shop_key])
        return UNDONE_MESSAGE
    if step.kind == review_session.NO_PURCHASE:
        refund_links.clear_no_purchase(connection, step.row)
        return UNDONE_MESSAGE
    result = bulk_categories.undo_change(connection, step.note)
    # Rows that were changed again since are left alone, and that must be said.
    return undone_text(result) if result.kept else UNDONE_MESSAGE
